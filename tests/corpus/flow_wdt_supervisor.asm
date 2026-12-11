;==============================================================================
; flow_wdt_supervisor.asm  --  watchdog-supervised LED chaser
;
; Hardware (PIC12C508A, internal 4 MHz RC, /MCLR internal, WDT ENABLED):
;   GP0, GP1, GP2, GP4 -> LEDs (active high)
;   GP3 <- push button to GND (weak pull-up): reverses the chase direction
;   GP5 unused, driven low
;
; The source uses MPASM conveniences that gpasm also accepts: function-like
; #define, SET-variable updates (i += 1, i++), #v() label generation inside
; a WHILE loop, and special mnemonics (TSTF, SKPNZ, ADDCF, NEGF, LCALL).
;
; Reset handling: STATUS /TO tells a watchdog time-out from power-on, and is
; tested before the first CLRWDT (which sets /TO again).  wdt_count lives in
; RAM, so it survives a watchdog reset; power-on clears it.  After a
; watchdog reset all LEDs flash once for 200 ms.  The prescaler is moved to
; TMR0, so the watchdog times out after its nominal 18 ms; the delay loop
; and the button wait both execute CLRWDT well inside that window.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _IntRC_OSC & _WDT_ON & _CP_OFF & _MCLRE_OFF

#define LED_OF(n)       (1 << ((n) + ((n) == 3)))       ; LED 0..3 -> GP0,GP1,GP2,GP4
#define LEDS(a,b,c,d)   ((a)*LED_OF(0) | (b)*LED_OF(1) | (c)*LED_OF(2) | (d)*LED_OF(3))
STEPS           equ     .8
OPTION_VAL      equ     b'10000111'     ; no wake-on-change, pull-ups on, TMR0 1:256
TRIS_VAL        equ     b'00001000'     ; GP3 input, everything else output

        cblock  0x07
          index                 ; 0x07 pattern number 0..STEPS-1
          step                  ; 0x08 +1 or -1 (0xFF)
          wdt_count             ; 0x09 watchdog resets since power-on (retained)
          d_outer               ; 0x0A delay_ms counters
          d_inner               ; 0x0B
          ticks_lo              ; 0x0C 16-bit count of chase steps
          ticks_hi              ; 0x0D
        endc

;------------------------------------------------------------------------------
        org     0x000
        movwf   OSCCAL                  ; factory calibration from the reset vector
        btfss   STATUS, NOT_TO          ; /TO = 0: the watchdog timed out
        goto    after_watchdog
        clrf    wdt_count               ; power-on: start counting from zero
        goto    setup
after_watchdog:
        incf    wdt_count, F
        goto    setup

;------------------------------------------------------------------------------
; pattern: W = index 0..STEPS-1 -> LED bits.  The table rows are generated
; by an assembly-time loop; #v(i) names each row pat0..pat7.
pattern:
        addwf   PCL, F
i = 0
        while i < STEPS
pat#v(i) retlw  LED_OF(i & 3) | (i >> 2) * LED_OF((i + 2) & 3)
i += 1
        endw
        if pat#v(STEPS - 1) - pattern != STEPS
        error "pattern table size does not match STEPS"
        endif

;------------------------------------------------------------------------------
; delay_ms: W = milliseconds (0 = 256).  Clears the watchdog every ms.
delay_ms:
        movwf   d_outer
dm_outer:
        movlw   .199
        movwf   d_inner
dm_inner:
        clrwdt
        nop
        decfsz  d_inner, F
        goto    dm_inner
        decfsz  d_outer, F
        goto    dm_outer
        retlw   0

;------------------------------------------------------------------------------
setup:
        clrwdt                          ; required before moving the prescaler
        movlw   OPTION_VAL
        option
        clrf    GPIO
        movlw   TRIS_VAL
        tris    GPIO
        clrf    index
        clrf    ticks_lo
        clrf    ticks_hi
        movlw   1
        movwf   step
        tstf    wdt_count               ; any watchdog resets so far?
        skpnz
        goto    main_loop
        movlw   LEDS(1, 1, 1, 1)        ; yes: flash every LED once
        movwf   GPIO
        movlw   .200
        call    delay_ms

main_loop:
        movf    index, W
        lcall   pattern                 ; single-page part: no PAGESEL code
        movwf   GPIO
        movlw   .100
        call    delay_ms
        movlw   1                       ; 16-bit step counter
        addwf   ticks_lo, F
        addcf   ticks_hi, F
        btfsc   GPIO, GP3               ; button down (low)?
        goto    advance
        negf    step, F                 ; reverse: step = -step
wait_release:
        clrwdt
        btfss   GPIO, GP3
        goto    wait_release
advance:
        movf    step, W
        addwf   index, F
        movlw   STEPS - 1
        andwf   index, F
        goto    main_loop

        end
