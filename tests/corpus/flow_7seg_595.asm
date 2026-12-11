;==============================================================================
; flow_7seg_595.asm -- hexadecimal up-counter on a 7-segment display driven
;                      through a 74HC595 shift register.
;
; Target : PIC12C508A @ 4 MHz internal RC  (1 us per instruction cycle)
;
; Hardware
;   GP0 -> 74HC595 SER   (pin 14, serial data)
;   GP1 -> 74HC595 SRCLK (pin 11, shift clock, rising edge)
;   GP2 -> 74HC595 RCLK  (pin 12, storage/latch clock, rising edge)
;   GP3 <- push button to GND ("HOLD"), uses the internal weak pull-up
;   GP4, GP5 unused (driven low as outputs)
;   595 outputs QA..QG -> segments a..g of a COMMON-CATHODE display, QH = dp
;
; Behaviour
;   Shows 0,1,2,...,9,A,b,C,d,E,F,0,... advancing every ~500 ms.
;   While the HOLD button is held down (GP3 low) the count is frozen.
;
; Control-flow features exercised (for the disassembler test corpus)
;   * RETLW lookup table entered with "andlw 0x0F / addwf PCL,F"
;   * call depth exactly 2: main -> shift_out -> clock_pulse
;   * a counted delay loop with an exact, documented cycle count
;   * factory OSCCAL "movlw" at the reset vector 0x1FF (simulated chip dump)
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

;----- pin assignments ---------------------------------------------------------
SER     equ     GP0             ; serial data to 595
SRCLK   equ     GP1             ; shift clock
RCLK    equ     GP2             ; latch clock
BTN     equ     GP3             ; HOLD button, active low

;----- RAM (general purpose registers start at 0x07) ---------------------------
        cblock  0x07
          digit                 ; 0x07 current hex digit 0..15
          sreg                  ; 0x08 byte being shifted out (destroyed)
          bitcnt                ; 0x09 bit counter for shift_out
          dly_ms                ; 0x0A outer counter of delay_ms (milliseconds)
          dly_in                ; 0x0B inner counter of delay_ms
        endc

;==============================================================================
; Reset: execution starts at 0x1FF (factory MOVLW cal value), wraps to 0x000
;==============================================================================
        org     0x000
        movwf   OSCCAL          ; store factory oscillator calibration
        goto    init

;------------------------------------------------------------------------------
; seg_table -- convert a hex digit to a 7-segment pattern
;   in : W = digit (only low nibble used)
;   out: W = segment bits  (bit0=a ... bit6=g, bit7=dp), 1 = segment lit
;   Must live in 0x000-0x0FF because ADDWF PCL clears PC bit 8.
;------------------------------------------------------------------------------
seg_table:
        andlw   0x0F            ; clamp index to 0..15 so we never jump past table
        addwf   PCL,F           ; PC = (address of next instr) + W
        retlw   0x3F            ; 0   a b c d e f
        retlw   0x06            ; 1     b c
        retlw   0x5B            ; 2   a b   d e   g
        retlw   0x4F            ; 3   a b c d     g
        retlw   0x66            ; 4     b c     f g
        retlw   0x6D            ; 5   a   c d   f g
        retlw   0x7D            ; 6   a   c d e f g
        retlw   0x07            ; 7   a b c
        retlw   0x7F            ; 8   all
        retlw   0x6F            ; 9   a b c d   f g
        retlw   0x77            ; A   a b c   e f g
        retlw   0x7C            ; b       c d e f g
        retlw   0x39            ; C   a     d e f
        retlw   0x5E            ; d     b c d e   g
        retlw   0x79            ; E   a     d e f g
        retlw   0x71            ; F   a       e f g

;------------------------------------------------------------------------------
; shift_out -- clock W into the 74HC595, MSB first, then pulse the latch.
;   in : W = byte (bit7 ends up on QH/dp, bit0 on QA/segment a)
;   out: W = 0 (RETLW 0)
;   uses: sreg, bitcnt.  Calls clock_pulse => call depth 2 from main.
;------------------------------------------------------------------------------
shift_out:
        movwf   sreg
        movlw   8
        movwf   bitcnt
so_loop:
        bcf     GPIO,SER        ; assume data bit = 0
        rlf     sreg,F          ; MSB -> Carry
        btfsc   STATUS,C
        bsf     GPIO,SER        ; data bit = 1
        call    clock_pulse     ; rising edge on SRCLK shifts SER in (depth 2)
        decfsz  bitcnt,F
        goto    so_loop
        bsf     GPIO,RCLK       ; rising edge on RCLK copies shift reg to outputs
        bcf     GPIO,RCLK
        retlw   0

;------------------------------------------------------------------------------
; clock_pulse -- one positive pulse on SRCLK (leaf routine)
;------------------------------------------------------------------------------
clock_pulse:
        bsf     GPIO,SRCLK
        bcf     GPIO,SRCLK
        retlw   0

;------------------------------------------------------------------------------
; delay_ms -- busy-wait W milliseconds (W=0 means 256 ms)
;   Inner loop: 248*(nop+decfsz+goto = 4) + last pass (nop + skip = 3) = 995
;   Per ms    : movlw + movwf + 995 + decfsz + goto            = 1000 cycles
;   Total from first instruction to end of RETLW: 1000*W + 2 cycles
;   (add 2 for the CALL itself, i.e. "call delay_ms" costs 1000*W + 4)
;------------------------------------------------------------------------------
delay_ms:
        movwf   dly_ms
dm_outer:
        movlw   D'249'
        movwf   dly_in
dm_inner:
        nop
        decfsz  dly_in,F
        goto    dm_inner
        decfsz  dly_ms,F
        goto    dm_outer
        retlw   0

;==============================================================================
; init -- port and timer setup
;==============================================================================
init:
        clrf    GPIO            ; all outputs low before enabling drivers
        movlw   b'10001111'     ; OPTION: /GPWU=1 (no wake-up), /GPPU=0 (pull-ups ON
        option                  ;  for GP3 button), T0CS=0 (frees GP2 for output!),
                                ;  T0SE=0, PSA=1 (prescaler -> WDT), PS=111
        movlw   b'00001000'     ; TRIS: GP3 input, GP0,1,2,4,5 outputs
        tris    GPIO
        clrf    digit           ; start counting at 0

;==============================================================================
; main loop
;==============================================================================
main_loop:
        movf    digit,W
        call    seg_table       ; W = 7-seg pattern for digit
        call    shift_out       ; push it to the display (nests to clock_pulse)
        movlw   D'250'
        call    delay_ms        ; 250 ms
        movlw   D'250'
        call    delay_ms        ; +250 ms = ~0.5 s per count
hold:
        btfss   GPIO,BTN        ; button pressed (GP3 low)?  -> freeze
        goto    hold            ; spin until released
        incf    digit,F         ; next digit
        movlw   0x0F
        andwf   digit,F         ; wrap 15 -> 0
        goto    main_loop

;==============================================================================
; factory calibration word at the reset vector (as found in a chip read-out)
;==============================================================================
        org     0x1FF
        movlw   0x70            ; OSCCAL value programmed by Microchip

        end
