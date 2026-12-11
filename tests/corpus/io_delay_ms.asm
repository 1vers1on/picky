;==============================================================================
; io_delay_ms.asm  --  "Heartbeat" LED using a library of calibrated delays
;
; Hardware (PIC12C508A, internal 4 MHz RC, 1 us per instruction cycle):
;   GP0 -> LED "heart" (active high)
;   GP1 -> LED "activity" (active high)
;   GP2 -> scope / logic-analyser sync output (short pulse once per beat)
;
; Behaviour (one beat ~= 1.02 s, i.e. ~59 beats per minute):
;   GP0 on 50 ms ("lub"), off 100 ms, on 50 ms ("dub"), off,
;   then an 11 us sync pulse on GP2, an 800 ms pause (4 x 200 ms),
;   then a ~20 ms flash on GP1 and repeat.  Exact beat period: 1020047 cycles.
;
; Delay routines demonstrated (different coding styles on purpose):
;   delay_ms       W-parameterised: W = number of milliseconds (0 means 256)
;                  calls delay_1ms_core once per millisecond -> exactly
;                  1000 cycles per ms.  Call depth main->delay_ms->core = 2,
;                  which uses the whole 2-level hardware stack.
;   delay_1ms_core NOP-padded inner loop (4 cycles per pass).
;   delay_20ms_up  16-bit COUNT-UP delay using INCFSZ (counts towards 0).
;   delay_10us     straight-line padding with "goto $+1" (2-cycle NOP).
;
; GP2 is shared with T0CKI, so OPTION must clear T0CS before GP2 can be
; used as an output.
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF
        __idlocs 0x1234

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
ms_cnt      equ     0x07        ; milliseconds remaining in delay_ms
inner       equ     0x08        ; inner loop counter of delay_1ms_core
cnt_lo      equ     0x09        ; count-up delay, low byte
cnt_hi      equ     0x0A        ; count-up delay, high byte
rep         equ     0x0B        ; repeat counter for the long pause

HEART       equ     GP0
ACT         equ     GP1
SYNC        equ     GP2

        org     0x000
        movwf   OSCCAL              ; factory calibration value from 0x1FF
        goto    start

;------------------------------------------------------------------------------
; delay_ms -- wait W milliseconds (W = 0 gives 256 ms).
;   Each pass: call(2) + core(995) + decfsz(1) + goto(2) = 1000 cycles.
;   Last pass: call(2) + core(995) + decfsz skip(2)      =  999 cycles.
;   Total inside routine = 1 (movwf) + 1000*W - 1 + 2 (retlw) = 1000*W + 2
;   From "movlw n / call delay_ms" to return: 1000*n + 5 cycles.
;------------------------------------------------------------------------------
delay_ms:
        movwf   ms_cnt
dms_loop:
        call    delay_1ms_core
        decfsz  ms_cnt, f
        goto    dms_loop
        retlw   0

;------------------------------------------------------------------------------
; delay_1ms_core -- 995 cycles from first instruction to end of RETLW.
;   2 (setup) + 248 passes * 4 - 1 + 2 (retlw) = 995  (997 with the CALL)
;------------------------------------------------------------------------------
delay_1ms_core:
        movlw   D'248'
        movwf   inner
d1_loop:
        nop                         ; pad inner loop to 4 cycles per pass
        decfsz  inner, f
        goto    d1_loop
        retlw   0

;------------------------------------------------------------------------------
; delay_10us -- 10 cycles including the CALL (2) and RETLW (2).
;------------------------------------------------------------------------------
delay_10us:
        goto    $+1                 ; 2-cycle "NOP"
        goto    $+1
        goto    $+1
        retlw   0

;------------------------------------------------------------------------------
; delay_20ms_up -- 16-bit count-up delay.  The counter pair is preset to a
; negative value and incremented until it rolls over to zero.
;   cnt_hi:cnt_lo preset 0xE6:0x10 -> 26 high-byte steps, low byte first
;   counts 0x10..0xFF (240 passes) then 25 more full rounds of 256.
;   setup 4 + first round 240*3-1 + 3 + 24 rounds * 770 + last 767+2 + retlw 2
;   = 19977 cycles; 19979 cycles including the CALL (~20 ms).
;------------------------------------------------------------------------------
delay_20ms_up:
        movlw   0x10
        movwf   cnt_lo
        movlw   0xE6
        movwf   cnt_hi
du_loop:
        incfsz  cnt_lo, f           ; count low byte up to 0
        goto    du_loop
        incfsz  cnt_hi, f           ; carry into high byte; done when it hits 0
        goto    du_loop
        retlw   0

;------------------------------------------------------------------------------
; Initialisation
;------------------------------------------------------------------------------
start:
        movlw   b'11011111'         ; OPTION: /GPWU=1 /GPPU=1 T0CS=0 (GP2 = I/O)
        option                      ;         T0SE=1 PSA=1 PS=111
        clrf    GPIO
        movlw   b'00111000'         ; GP0, GP1, GP2 outputs; GP3..GP5 inputs
        tris    GPIO

;------------------------------------------------------------------------------
; Main loop: one heartbeat per pass
;------------------------------------------------------------------------------
main:
        bsf     GPIO, HEART         ; "lub"
        movlw   D'50'
        call    delay_ms
        bcf     GPIO, HEART
        movlw   D'100'
        call    delay_ms
        bsf     GPIO, HEART         ; "dub"
        movlw   D'50'
        call    delay_ms
        bcf     GPIO, HEART

        bsf     GPIO, SYNC          ; sync pulse: high for 11 cycles (11 us)
        call    delay_10us
        bcf     GPIO, SYNC

        movlw   D'4'                ; 4 x 200 ms = 800 ms pause
        movwf   rep
pause:
        movlw   D'200'
        call    delay_ms
        decfsz  rep, f
        goto    pause

        bsf     GPIO, ACT           ; short activity flash
        call    delay_20ms_up
        bcf     GPIO, ACT
        goto    main

        end
