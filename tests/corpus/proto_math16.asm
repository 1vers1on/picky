;==========================================================================
; proto_math16.asm  --  multi-precision math library + power-on self test
;
; Target : PIC12C508A @ 4 MHz internal RC
; Pins   : GP0 = green LED (all tests passed)
;          GP1 = red LED   (a test failed: blinks the test number)
;
; Library (all subroutines live below 0x100 because CALL can only reach
; the first 256 words; the main program is placed at 0x100):
;   inc16    acc += 1                         (16-bit, carry via Z)
;   add16    acc += arg   C = carry out (17th bit), correct even when
;                         arg_hi = 0xFF thanks to the INCFSZ idiom
;   sub16    acc -= arg   C = 1 no borrow / 0 borrow
;   cmp16    compare acc with arg (unsigned) -> STATUS: C = (acc >= arg),
;            Z = (acc == arg).  Result returned in flags: RETLW leaves STATUS alone
;   mul8x8   prod_hi:prod_lo = W * mul_b     (shift-and-add, mul_b destroyed)
;   div16_8  num_hi:num_lo / divisor -> quotient in num, remainder in rem
;            (restoring division, handles 9-bit partial remainder)
;   bin2bcd  bin_hi:bin_lo -> bcd2:bcd1:bcd0 (5 packed BCD digits)
;            shift-and-add-3 ("double dabble", AN526 style), adjust
;            via FSR/INDF and the "add 3, test bit 3" trick (no ADDLW!)
;
; Self test vectors (test number = value shown by red LED blinks):
;   1  inc16   0x00FF + 1        = 0x0100
;   2  add16   0x12F0 + 0x0E25   = 0x2115, C = 0
;   3  add16   0x0001 + 0xFFFF   = 0x0000, C = 1   (INCFSZ skip path)
;   4  sub16   0x1000 - 0x0001   = 0x0FFF, C = 1   (no borrow)
;   5  sub16   0x0005 - 0x0006   = 0xFFFF, C = 0   (borrow)
;   6  cmp16   0x1234 ? 0x1235   -> C = 0 (less), Z = 0
;   7  cmp16   0xBEEF ? 0xBEEF   -> Z = 1, C = 1
;   8  mul8x8  200 * 100         = 20000 = 0x4E20
;   9  div16_8 50000 / 7         = 7142 = 0x1BE6, remainder 6
;  10  div16_8 0xFFFF / 200      = 327 = 0x0147, remainder 135 (0x87)
;                                  (partial remainder overflows 8 bits -> div_force)
;  11  bin2bcd 65535             = 06 55 35
;
; On success: green LED on, CPU sleeps.  On failure: red LED blinks
; <test number> times, 1.5 s pause, repeat forever.
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_ON & _CP_OFF & _WDT_OFF & _IntRC_OSC

LED_OK  equ     0
LED_ERR equ     1

        cblock  0x07
            acc_lo              ; 0x07 16-bit accumulator
            acc_hi              ; 0x08
            arg_lo              ; 0x09 16-bit argument
            arg_hi              ; 0x0A
            mul_b               ; 0x0B multiplier (destroyed)
            prod_lo             ; 0x0C 16-bit product
            prod_hi             ; 0x0D
            divisor             ; 0x0E
            rem                 ; 0x0F remainder
            count               ; 0x10 loop counter for mul/div/bcd
            bcd0                ; 0x11 tens:units
            bcd1                ; 0x12 thousands:hundreds
            bcd2                ; 0x13 ten-thousands
            temp                ; 0x14 bcd adjust scratch
            test_no             ; 0x15 current self-test number
            blink               ; 0x16 blink counter
            ms_cnt              ; 0x17
            ms_inner            ; 0x18
            rep                 ; 0x19
        endc
; aliases (same RAM reused by different routines)
num_lo  equ     acc_lo          ; dividend / quotient
num_hi  equ     acc_hi
bin_lo  equ     acc_lo          ; bin2bcd input (destroyed)
bin_hi  equ     acc_hi

;--------------------------------------------------------------------------
; CHECK reg, value : if reg != value goto fail
;--------------------------------------------------------------------------
CHECK   macro   reg, value
        movf    reg,W
        xorlw   value
        btfss   STATUS,Z
        goto    fail
        endm

; LOAD16 reg_lo, reg_hi, constant
LOAD16  macro   rlo, rhi, val
        movlw   low (val)
        movwf   rlo
        movlw   high (val)
        movwf   rhi
        endm

        org     0x000
        movwf   OSCCAL
        goto    main            ; main is in the upper half (0x100)

;==========================================================================
; inc16: acc = acc + 1
;==========================================================================
inc16:
        incf    acc_lo,F
        btfsc   STATUS,Z        ; low byte wrapped to 0 -> carry into high
        incf    acc_hi,F
        retlw   0

;==========================================================================
; add16: acc = acc + arg ; C = carry out of bit 15
;==========================================================================
add16:
        movf    arg_lo,W
        addwf   acc_lo,F        ; low bytes, C = carry
        movf    arg_hi,W
        btfsc   STATUS,C
        incfsz  arg_hi,W        ; W = arg_hi + 1; if that is 0 (arg_hi = FF)
        addwf   acc_hi,F        ; skip: adding 0x100 leaves acc_hi, C stays 1
        retlw   0

;==========================================================================
; sub16: acc = acc - arg ; C = 1 if no borrow
;==========================================================================
sub16:
        movf    arg_lo,W
        subwf   acc_lo,F        ; C = 0 -> borrow from high byte
        movf    arg_hi,W
        btfss   STATUS,C
        incfsz  arg_hi,W        ; borrow: subtract arg_hi + 1 instead
        subwf   acc_hi,F
        retlw   0

;==========================================================================
; cmp16: unsigned compare acc ? arg, result in STATUS (C, Z), regs unchanged
;==========================================================================
cmp16:
        movf    arg_hi,W
        subwf   acc_hi,W        ; acc_hi - arg_hi
        btfss   STATUS,Z
        goto    cmp_done        ; high bytes differ: C already the answer
        movf    arg_lo,W
        subwf   acc_lo,W        ; equal high bytes: decide on low bytes
cmp_done:
        retlw   0               ; RETLW does not modify STATUS

;==========================================================================
; mul8x8: prod_hi:prod_lo = W * mul_b   (unsigned, 8 iterations)
;   Each step: shift multiplier bit out into C, conditionally add the
;   multiplicand to the high byte, then shift the 16-bit product right
;   (the add's carry becomes product bit 15).
;==========================================================================
mul8x8:
        clrf    prod_hi
        clrf    prod_lo
        movwf   temp            ; keep multiplicand
        movlw   8
        movwf   count
        movf    temp,W          ; W = multiplicand for the whole loop
mul_loop:
        rrf     mul_b,F         ; C = next multiplier bit (LSB first)
        btfsc   STATUS,C
        addwf   prod_hi,F       ; add multiplicand, C = overflow
        rrf     prod_hi,F
        rrf     prod_lo,F
        decfsz  count,F
        goto    mul_loop
        retlw   0

;==========================================================================
; div16_8: num_hi:num_lo / divisor
;   out: num_hi:num_lo = quotient, rem = remainder
;   divisor = 0 -> quotient 0xFFFF (undefined result, not checked)
;==========================================================================
div16_8:
        clrf    rem
        movlw   D'16'
        movwf   count
div_loop:
        bcf     STATUS,C
        rlf     num_lo,F        ; shift dividend/quotient left ...
        rlf     num_hi,F
        rlf     rem,F           ; ... into the partial remainder
        movf    divisor,W
        btfsc   STATUS,C        ; remainder overflowed 8 bits (>= 256)?
        goto    div_force       ;   then it is certainly >= divisor
        subwf   rem,W           ; W = rem - divisor, C = no borrow
        btfss   STATUS,C
        goto    div_next        ; rem < divisor: quotient bit = 0
        movwf   rem
        bsf     num_lo,0        ; quotient bit = 1
        goto    div_next
div_force:
        subwf   rem,F           ; (256 + rem) - divisor fits in 8 bits
        bsf     num_lo,0
div_next:
        decfsz  count,F
        goto    div_loop
        retlw   0

;==========================================================================
; bin2bcd: bin_hi:bin_lo (destroyed) -> bcd2 (0..6) : bcd1 : bcd0
;==========================================================================
bin2bcd:
        bcf     STATUS,C
        movlw   D'16'
        movwf   count
        clrf    bcd0
        clrf    bcd1
        clrf    bcd2
bcd_loop:
        rlf     bin_lo,F        ; shift the 40-bit chain bcd2:bcd1:bcd0:bin
        rlf     bin_hi,F
        rlf     bcd0,F
        rlf     bcd1,F
        rlf     bcd2,F
        decfsz  count,F
        goto    bcd_adjust
        retlw   0               ; 16 shifts done
bcd_adjust:
        movlw   bcd0            ; adjust the two low BCD bytes via FSR
        movwf   FSR
        call    adj_bcd         ; (stack level 2)
        incf    FSR,F           ; -> bcd1
        call    adj_bcd
        goto    bcd_loop

; adj_bcd: for each nibble of INDF: if nibble >= 5 add 3
adj_bcd:
        movlw   0x03
        addwf   INDF,W
        movwf   temp
        btfsc   temp,3          ; (low nibble + 3) >= 8  <=>  nibble >= 5
        movwf   INDF
        movlw   0x30
        addwf   INDF,W
        movwf   temp
        btfsc   temp,7          ; same test for the high nibble
        movwf   INDF
        retlw   0

;==========================================================================
; delay_ms: W = ms ; "movlw N / call delay_ms" = 1000*N + 5 cycles
;==========================================================================
delay_ms:
        movwf   ms_cnt
dms_outer:
        movlw   D'249'
        movwf   ms_inner
dms_inner:
        nop
        decfsz  ms_inner,F
        goto    dms_inner
        decfsz  ms_cnt,F
        goto    dms_outer
        retlw   0

;==========================================================================
; MAIN  (upper half of program memory: reachable by GOTO only)
;==========================================================================
        org     0x100
main:
        movlw   b'11011111'     ; T0CS=0: GP2 is a normal I/O pin
        option
        clrf    GPIO
        movlw   b'11111100'     ; GP0, GP1 outputs
        tris    GPIO

        ; ---- 1: inc16 ----
        movlw   1
        movwf   test_no
        LOAD16  acc_lo, acc_hi, 0x00FF
        call    inc16
        CHECK   acc_lo, 0x00
        CHECK   acc_hi, 0x01

        ; ---- 2: add16 without carry ----
        incf    test_no,F
        LOAD16  acc_lo, acc_hi, 0x12F0
        LOAD16  arg_lo, arg_hi, 0x0E25
        call    add16
        btfsc   STATUS,C
        goto    fail
        CHECK   acc_lo, 0x15
        CHECK   acc_hi, 0x21

        ; ---- 3: add16 with carry out, arg_hi = 0xFF ----
        incf    test_no,F
        LOAD16  acc_lo, acc_hi, 0x0001
        LOAD16  arg_lo, arg_hi, 0xFFFF
        call    add16
        btfss   STATUS,C
        goto    fail
        CHECK   acc_lo, 0x00
        CHECK   acc_hi, 0x00

        ; ---- 4: sub16, no borrow ----
        incf    test_no,F
        LOAD16  acc_lo, acc_hi, 0x1000
        LOAD16  arg_lo, arg_hi, 0x0001
        call    sub16
        btfss   STATUS,C
        goto    fail
        CHECK   acc_lo, 0xFF
        CHECK   acc_hi, 0x0F

        ; ---- 5: sub16 with borrow ----
        incf    test_no,F
        LOAD16  acc_lo, acc_hi, 0x0005
        LOAD16  arg_lo, arg_hi, 0x0006
        call    sub16
        btfsc   STATUS,C
        goto    fail
        CHECK   acc_lo, 0xFF
        CHECK   acc_hi, 0xFF

        ; ---- 6: cmp16 less-than ----
        incf    test_no,F
        LOAD16  acc_lo, acc_hi, 0x1234
        LOAD16  arg_lo, arg_hi, 0x1235
        call    cmp16
        btfsc   STATUS,C        ; must be "below"
        goto    fail
        btfsc   STATUS,Z
        goto    fail

        ; ---- 7: cmp16 equal ----
        incf    test_no,F
        LOAD16  acc_lo, acc_hi, 0xBEEF
        LOAD16  arg_lo, arg_hi, 0xBEEF
        call    cmp16
        btfss   STATUS,Z
        goto    fail
        btfss   STATUS,C
        goto    fail

        ; ---- 8: mul8x8 ----
        incf    test_no,F
        movlw   D'100'
        movwf   mul_b
        movlw   D'200'
        call    mul8x8
        CHECK   prod_lo, 0x20
        CHECK   prod_hi, 0x4E

        ; ---- 9: div16_8 ----
        incf    test_no,F
        LOAD16  num_lo, num_hi, D'50000'
        movlw   7
        movwf   divisor
        call    div16_8
        CHECK   num_lo, 0xE6
        CHECK   num_hi, 0x1B
        CHECK   rem, 6

        ; ---- 10: div16_8 with remainder overflow path ----
        incf    test_no,F
        LOAD16  num_lo, num_hi, 0xFFFF
        movlw   D'200'
        movwf   divisor
        call    div16_8
        CHECK   num_lo, 0x47
        CHECK   num_hi, 0x01
        CHECK   rem, 0x87

        ; ---- 11: bin2bcd ----
        incf    test_no,F
        LOAD16  bin_lo, bin_hi, D'65535'
        call    bin2bcd
        CHECK   bcd0, 0x35
        CHECK   bcd1, 0x55
        CHECK   bcd2, 0x06

        ; ---- all passed ----
pass:
        bsf     GPIO,LED_OK
        sleep                   ; LED keeps its state during SLEEP
        goto    pass

        ; ---- failure: blink test number on red LED forever ----
fail:
        bcf     GPIO,LED_OK
fail_loop:
        movf    test_no,W
        movwf   blink
fail_blink:
        bsf     GPIO,LED_ERR
        movlw   D'200'
        call    delay_ms
        bcf     GPIO,LED_ERR
        movlw   D'250'
        call    delay_ms
        decfsz  blink,F
        goto    fail_blink
        movlw   6               ; 6 x 250 ms = 1.5 s gap between groups
        movwf   rep
fail_gap:
        movlw   D'250'
        call    delay_ms
        decfsz  rep,F
        goto    fail_gap
        goto    fail_loop

        end
