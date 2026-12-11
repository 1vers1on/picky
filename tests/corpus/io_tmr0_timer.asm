;==============================================================================
; io_tmr0_timer.asm  --  TMR0-timed status blinker (no software delay loops)
;
; Hardware (PIC12C508A, internal 4 MHz RC):
;   GP2 -> status LED (1 Hz blink, 50 % duty)      [GP2 is shared with T0CKI]
;   GP0 -> "blip" LED, 400 us flash at the start of every second
;   GP1 -> "10 second" LED, toggles every 10 seconds (20 s period)
;
; Timer setup:
;   OPTION = 1101 0001b
;     /GPWU=1 (no wake on change), /GPPU=1 (no pull-ups),
;     T0CS=0  (TMR0 clocked from Fosc/4 -> GP2 becomes a normal I/O pin),
;     T0SE=1, PSA=0 (prescaler assigned to TMR0), PS=001 -> 1:4
;   => one TMR0 tick = 4 instruction cycles = 4 us, overflow every 1.024 ms.
;
; Two TMR0 polling techniques are used:
;   tmr_wait_ms  : preloads TMR0 and detects the 255->0 overflow by watching
;                  TMR0 bit 7 go 0 -> 1 -> 0 (there is no T0IF on baseline).
;   wait_ticks   : free-running TMR0, elapsed = TMR0 - start (mod 256),
;                  compared with the requested tick count using SUBWF / C.
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
ms_cnt      equ     0x07        ; ms remaining in tmr_wait_ms
ticks       equ     0x08        ; requested tick count for wait_ticks
t_start     equ     0x09        ; TMR0 snapshot at start of wait_ticks
elapsed     equ     0x0A        ; TMR0 - t_start
seconds     equ     0x0B        ; seconds counter 0..9

LED_BLIP    equ     GP0
LED_10S     equ     GP1
LED_STAT    equ     GP2

OPTION_VAL  equ     b'11010001' ; T0CS=0, PSA=0, prescaler 1:4
TMR0_PRE    equ     D'8'        ; 248 ticks (992 cycles) + overhead ~= 1 ms

        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; tmr_wait_ms -- wait W milliseconds (W=0 -> 256 ms) using TMR0.
;   Each millisecond: TMR0 is preloaded with 8, then we wait for bit 7 to
;   set (TMR0 >= 128) and then to clear again (TMR0 wrapped to 0).
;   248 ticks * 4 cycles + 2-cycle write inhibit + loop/poll overhead
;   ~= 1002 cycles per ms (a few cycles of polling jitter), so
;   W=250 gives ~250.5 ms and one main-loop pass ~1.0024 s.
;------------------------------------------------------------------------------
tmr_wait_ms:
        movwf   ms_cnt
twm_loop:
        movlw   TMR0_PRE
        movwf   TMR0                ; preload (also clears the prescaler)
twm_wait_hi:
        btfss   TMR0, 7             ; wait for TMR0 to reach 128
        goto    twm_wait_hi
twm_wait_lo:
        btfsc   TMR0, 7             ; wait for TMR0 to roll over to 0
        goto    twm_wait_lo
        decfsz  ms_cnt, f
        goto    twm_loop
        retlw   0

;------------------------------------------------------------------------------
; wait_ticks -- wait W TMR0 ticks (4 us each) without disturbing TMR0.
;   elapsed = TMR0 - t_start ; loop while elapsed < ticks.
;   Valid for 1..255 ticks.
;------------------------------------------------------------------------------
wait_ticks:
        movwf   ticks
        movf    TMR0, W
        movwf   t_start             ; remember start time
wt_loop:
        movf    t_start, W
        subwf   TMR0, W             ; W = TMR0 - t_start (mod 256)
        movwf   elapsed
        movf    ticks, W
        subwf   elapsed, W          ; C = 1 when elapsed >= ticks
        btfss   STATUS, C
        goto    wt_loop
        retlw   0

;------------------------------------------------------------------------------
; Initialisation
;------------------------------------------------------------------------------
init:
        movlw   OPTION_VAL
        option                      ; TMR0 internal clock, 1:4 prescaler
        clrf    GPIO
        movlw   b'00111000'         ; GP0, GP1, GP2 outputs; GP3..GP5 inputs
        tris    GPIO
        clrf    seconds

;------------------------------------------------------------------------------
; Main loop: one pass per second
;------------------------------------------------------------------------------
main:
        bsf     GPIO, LED_STAT      ; status LED on for 500 ms
        bsf     GPIO, LED_BLIP      ; short blip on GP0
        movlw   D'100'
        call    wait_ticks          ; 100 ticks = 400 us
        bcf     GPIO, LED_BLIP

        movlw   D'250'
        call    tmr_wait_ms
        movlw   D'250'
        call    tmr_wait_ms         ; ~500 ms

        bcf     GPIO, LED_STAT      ; status LED off for 500 ms
        movlw   D'250'
        call    tmr_wait_ms
        movlw   D'250'
        call    tmr_wait_ms

        incf    seconds, f          ; count seconds 0..9
        movlw   D'10'
        xorwf   seconds, W
        btfss   STATUS, Z
        goto    main
        clrf    seconds             ; every 10 s: toggle GP1
        movlw   (1<<LED_10S)
        xorwf   GPIO, f
        goto    main

        end
