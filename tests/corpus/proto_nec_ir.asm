;==========================================================================
; proto_nec_ir.asm  --  NEC infrared remote decoder, 4-channel toggle relay
;
; Target : PIC12C508A @ 4 MHz internal RC, MCLR off, GP3 weak pull-up on
; Pins   : GP3 = IR receiver output (TSOP38238, idle high, LOW during burst)
;          GP0, GP1, GP2, GP4 = relay / LED outputs (toggled by keys 1..4)
;          GP5 = status LED (flashes ~8 ms on every accepted frame/repeat)
;
; NEC frame (times at the receiver output, active low):
;   9 ms low (AGC burst) + 4.5 ms high  -> data frame
;   9 ms low + 2.25 ms high + 562 us low -> repeat code (key held)
;   data: 32 bits LSB first: address, ~address, command, ~command
;   bit : 562 us low + 562 us high = '0',  562 us low + 1687 us high = '1'
;
; Measurement: TMR0 runs from the instruction clock through the 1:64
; prescaler -> 1 tick = 64 us.  Each pulse is timed by clearing TMR0 at
; the edge and reading it at the next edge (polling).
;   leader low  accepted if 125..156 ticks (8.0 .. 10.0 ms)
;   leader high >= 53 ticks (3.4 ms) = data frame, else repeat code
;   data space  >= 17 ticks (1.09 ms) = '1', else '0'
;   any pulse >= 250 ticks (16 ms) = timeout, frame discarded
;
; Key map (cheap 21-key "Car MP3" remote, address 0x00):
;   0x0C "1" -> toggle GP0     0x18 "2" -> toggle GP1
;   0x5E "3" -> toggle GP2     0x08 "4" -> toggle GP4
;   0x16 "0" -> all four outputs off
; Repeat codes only flash the status LED (no auto-repeat of toggles).
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

IR      equ     3               ; GP3 input
STAT    equ     5               ; GP5 status LED
REMOTE  equ     0x00            ; expected NEC address byte

TOUT    equ     0               ; flags: pulse measurement timed out

        cblock  0x07
            flags               ; 0x07
            ticks               ; 0x08 last measured pulse width (64 us units)
            bit_cnt             ; 0x09
            byte_cnt            ; 0x0A
            ir_buf:4            ; 0x0B..0x0E address, ~address, command, ~command
        endc
ir_addr  equ    ir_buf+0
ir_addrn equ    ir_buf+1
ir_cmd   equ    ir_buf+2
ir_cmdn  equ    ir_buf+3

        org     0x000
        movwf   OSCCAL
        goto    main

;--------------------------------------------------------------------------
; meas_low: time the current LOW period on GP3.
;   out: ticks = TMR0 when the line went high, flags.TOUT if >= 250 ticks
;--------------------------------------------------------------------------
meas_low:
        clrf    TMR0            ; also clears the prescaler
        bcf     flags,TOUT
ml_loop:
        btfsc   GPIO,IR         ; burst over?
        goto    ml_done
        movlw   D'250'
        subwf   TMR0,W          ; C = 1 when TMR0 >= 250
        btfss   STATUS,C
        goto    ml_loop
        bsf     flags,TOUT
ml_done:
        movf    TMR0,W
        movwf   ticks
        retlw   0

;--------------------------------------------------------------------------
; meas_high: time the current HIGH period on GP3 (same outputs)
;--------------------------------------------------------------------------
meas_high:
        clrf    TMR0
        bcf     flags,TOUT
mh_loop:
        btfss   GPIO,IR         ; next burst started?
        goto    mh_done
        movlw   D'250'
        subwf   TMR0,W
        btfss   STATUS,C
        goto    mh_loop
        bsf     flags,TOUT
mh_done:
        movf    TMR0,W
        movwf   ticks
        retlw   0

;--------------------------------------------------------------------------
; flash_status: status LED on for 128 TMR0 ticks (8.2 ms)
;--------------------------------------------------------------------------
flash_status:
        bsf     GPIO,STAT
        clrf    TMR0
fs_wait:
        btfss   TMR0,7          ; wait until TMR0 reaches 128
        goto    fs_wait
        bcf     GPIO,STAT
        retlw   0

;--------------------------------------------------------------------------
; do_command: act on ir_cmd.  "switch" built from chained XORLWs: after
; each XORLW the next constant is XORed with the previous one, so W is
; compared against each key code without reloading ir_cmd.
;--------------------------------------------------------------------------
do_command:
        movf    ir_cmd,W
        xorlw   0x0C            ; W = cmd ^ 0x0C
        btfsc   STATUS,Z
        goto    key_1
        xorlw   0x0C ^ 0x18     ; W = cmd ^ 0x18
        btfsc   STATUS,Z
        goto    key_2
        xorlw   0x18 ^ 0x5E     ; W = cmd ^ 0x5E
        btfsc   STATUS,Z
        goto    key_3
        xorlw   0x5E ^ 0x08     ; W = cmd ^ 0x08
        btfsc   STATUS,Z
        goto    key_4
        xorlw   0x08 ^ 0x16     ; W = cmd ^ 0x16
        btfsc   STATUS,Z
        goto    key_0
        retlw   0               ; unknown key: ignore
key_1:
        movlw   b'00000001'
        goto    toggle
key_2:
        movlw   b'00000010'
        goto    toggle
key_3:
        movlw   b'00000100'
        goto    toggle
key_4:
        movlw   b'00010000'
toggle:
        xorwf   GPIO,F          ; flip the selected output
        retlw   0
key_0:
        movlw   b'11101000'     ; clear GP0,1,2,4 keep GP3/GP5
        andwf   GPIO,F
        retlw   0

;==========================================================================
main:
        ; OPTION: /GPWU=1, /GPPU=0 (pull-ups ON for GP3), T0CS=0, T0SE=0,
        ;         PSA=0 (prescaler -> TMR0), PS=101 (1:64)
        movlw   b'10000101'
        option
        clrf    GPIO
        movlw   b'00001000'     ; everything output except GP3
        tris    GPIO
        clrf    flags

wait_frame:
        btfsc   GPIO,IR         ; idle (high): wait for the AGC burst
        goto    wait_frame
        call    meas_low        ; leader burst
        btfsc   flags,TOUT
        goto    wait_release
        movlw   D'125'          ; < 8 ms ?  -> noise
        subwf   ticks,W
        btfss   STATUS,C
        goto    wait_frame
        movlw   D'157'          ; > 10 ms ? -> not NEC
        subwf   ticks,W
        btfsc   STATUS,C
        goto    wait_frame
        call    meas_high       ; leader space
        btfsc   flags,TOUT
        goto    wait_frame
        movlw   D'53'           ; 4.5 ms frame or 2.25 ms repeat?
        subwf   ticks,W
        btfss   STATUS,C
        goto    repeat_code

        ; ---- receive 4 bytes, LSB first, into ir_buf via FSR ----
        movlw   ir_buf
        movwf   FSR
        movlw   4
        movwf   byte_cnt
rx_byte:
        movlw   8
        movwf   bit_cnt
rx_bit:
        call    meas_low        ; 562 us mark (width not checked)
        btfsc   flags,TOUT
        goto    wait_release
        call    meas_high       ; space: short = 0, long = 1
        btfsc   flags,TOUT
        goto    wait_frame
        movlw   D'17'
        subwf   ticks,W         ; C = (ticks >= 17) = bit value
        rrf     INDF,F          ; LSB first: bits enter at the top
        decfsz  bit_cnt,F
        goto    rx_bit
        incf    FSR,F
        decfsz  byte_cnt,F
        goto    rx_byte

        ; ---- validate ----
        movf    ir_cmd,W
        xorwf   ir_cmdn,W
        xorlw   0xFF            ; command must equal ~(~command)
        btfss   STATUS,Z
        goto    wait_frame
        movf    ir_addr,W
        xorlw   REMOTE          ; our remote's address?
        btfss   STATUS,Z
        goto    wait_frame
        call    do_command
        call    flash_status
        goto    wait_frame

repeat_code:
        call    flash_status    ; key held: just blink
        goto    wait_frame

wait_release:
        btfss   GPIO,IR         ; stuck low (>16 ms): wait for line to go idle
        goto    wait_release
        goto    wait_frame

        end
