;==============================================================================
; io_sleep_wdt.asm  --  Low-power push-button counter with SLEEP, wake-on-
;                       pin-change and watchdog supervision
;
; Hardware (PIC12C508A, internal 4 MHz RC, /MCLR internal, WDT ENABLED):
;   GP3 <- push button to GND (weak pull-up)   -- wake-on-change source
;   GP2 -> green LED  ("count" display)
;   GP4 -> red LED    (heartbeat / error)
;   GP0, GP1 unused inputs held high by weak pull-ups (they are also
;   wake-on-change pins, so they must not float); GP5 unused, driven low.
;
; Operation:
;   The part spends almost all its time in SLEEP.  On the 12C508A every
;   wake-up from SLEEP is a RESET, so the reset code decodes STATUS to find
;   out WHY it is running:
;     GPWUF=1                 -> woke from SLEEP by the button (pin change)
;     GPWUF=0, /TO=1          -> power-on reset
;     /TO=0, /PD=0            -> watchdog woke us from SLEEP (~2.3 s tick)
;     /TO=0, /PD=1            -> watchdog reset while AWAKE: firmware hung!
;   This decode is done before any CLRWDT (CLRWDT sets /TO and /PD).
;
;   * Power-on: clear counters, 200 ms lamp test (both LEDs), sleep.
;   * Button wake: debounce, press_count = 1..5 (wraps 5 -> 1), flash the
;     green LED press_count times, then stay awake in an "active" loop for
;     up to 5 s of inactivity, counting further presses, then sleep.
;   * WDT wake: every 4th WDT wake-up (~9 s) blip the red LED for 10 ms.
;   * WDT crash: flash red LED 5 times quickly, then re-initialise.
;
; RAM survives a wake-up reset (it is only undefined after power-on), which
; is why press_count and beat_cnt keep their values across SLEEP.
;
; OPTION = 0000 1111b : /GPWU=0 (wake-on-change ON), /GPPU=0 (pull-ups ON),
;                       T0CS=0, T0SE=0, PSA=1 (prescaler -> WDT), PS=111
;                       (WDT period = 18 ms nominal * 128 ~= 2.3 s)
; TRIS   = 0000 1011b : GP0, GP1, GP3 inputs; GP2, GP4, GP5 outputs
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_ON & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
ms_cnt      equ     0x07        ; delay_ms: milliseconds left
dly         equ     0x08        ; delay_ms: inner counter
fl_cnt      equ     0x09        ; flashes left
press_count equ     0x0A        ; button presses 1..5 (kept across SLEEP)
beat_cnt    equ     0x0B        ; number of WDT wake-ups (kept across SLEEP)
idle_cnt    equ     0x0C        ; active-mode inactivity timer (x 100 ms)

LED_G       equ     GP2
LED_R       equ     GP4
BTN         equ     GP3

OPTION_VAL  equ     b'00001111'
TRIS_VAL    equ     b'00001011'

;------------------------------------------------------------------------------
; Reset vector (after the OSCCAL movlw at 0x1FF).  Every wake-up lands here.
;------------------------------------------------------------------------------
        org     0x000
        movwf   OSCCAL
        movlw   OPTION_VAL          ; OPTION and TRIS are reset to all-ones by
        option                      ; every reset, so set them up each time
        clrf    GPIO
        movlw   TRIS_VAL
        tris    GPIO

        btfsc   STATUS, GPWUF       ; woke from SLEEP on pin change?
        goto    wake_pin
        btfsc   STATUS, NOT_TO      ; /TO = 1 and no GPWUF -> power-on reset
        goto    power_on
        btfss   STATUS, NOT_PD      ; /TO = 0 : watchdog time-out ...
        goto    wake_wdt            ; ... /PD = 0: it woke us from SLEEP
        goto    wdt_crash           ; ... /PD = 1: WDT reset while running

;------------------------------------------------------------------------------
; delay_ms -- W = milliseconds (0 = 256).  Kicks the watchdog every ms.
;   per ms: clrwdt + 2 + (249*4-1) + decfsz + goto = 1001 cycles
;   total : 1001*W + 2 cycles (+2 for the CALL)
;------------------------------------------------------------------------------
delay_ms:
        movwf   ms_cnt
dms_outer:
        clrwdt
        movlw   D'249'
        movwf   dly
dms_inner:
        nop
        decfsz  dly, f
        goto    dms_inner
        decfsz  ms_cnt, f
        goto    dms_outer
        retlw   0

;------------------------------------------------------------------------------
; flash_green -- flash the green LED W times, 150 ms on / 150 ms off.
; Call depth: caller -> flash_green -> delay_ms (2 levels, the maximum).
;------------------------------------------------------------------------------
flash_green:
        movwf   fl_cnt
fg_loop:
        bsf     GPIO, LED_G
        movlw   D'150'
        call    delay_ms
        bcf     GPIO, LED_G
        movlw   D'150'
        call    delay_ms
        decfsz  fl_cnt, f
        goto    fg_loop
        retlw   0

;------------------------------------------------------------------------------
; Watchdog reset while awake (should never happen): show an error, then
; re-initialise as if powered up.
;------------------------------------------------------------------------------
wdt_crash:
        movlw   D'5'
        movwf   fl_cnt
crash_lp:
        bsf     GPIO, LED_R         ; 5 fast red flashes (50 ms / 50 ms)
        movlw   D'50'
        call    delay_ms
        bcf     GPIO, LED_R
        movlw   D'50'
        call    delay_ms
        decfsz  fl_cnt, f
        goto    crash_lp
                                    ; fall through into power_on

;------------------------------------------------------------------------------
; Power-on reset: RAM is undefined, clear the counters, lamp test.
;------------------------------------------------------------------------------
power_on:
        clrf    press_count
        clrf    beat_cnt
        movlw   (1<<LED_G)|(1<<LED_R)
        movwf   GPIO                ; both LEDs on
        movlw   D'200'
        call    delay_ms
        goto    go_sleep

;------------------------------------------------------------------------------
; Periodic watchdog wake-up from SLEEP.
;------------------------------------------------------------------------------
wake_wdt:
        incf    beat_cnt, f
        movf    beat_cnt, W
        andlw   0x03                ; only every 4th wake-up (~9 s)
        btfss   STATUS, Z
        goto    go_sleep
        bsf     GPIO, LED_R         ; 10 ms heartbeat blip
        movlw   D'10'
        call    delay_ms
        goto    go_sleep

;------------------------------------------------------------------------------
; Woken by the button (pin change on GP3).
;------------------------------------------------------------------------------
wake_pin:
        bcf     STATUS, GPWUF       ; acknowledge the wake-up flag
        goto    btn_down            ; treat it as a (to be debounced) press

;------------------------------------------------------------------------------
; Active mode: stay awake while the user keeps pressing the button.
; Main loop with CLRWDT; 50 x 100 ms = 5 s inactivity timeout.
;------------------------------------------------------------------------------
active_mode:
        movlw   D'50'
        movwf   idle_cnt
active_loop:
        clrwdt                      ; kick the watchdog
        btfss   GPIO, BTN           ; button pressed (low)?
        goto    btn_down
        movlw   D'100'
        call    delay_ms
        decfsz  idle_cnt, f
        goto    active_loop
        goto    go_sleep            ; 5 s idle -> sleep

btn_down:
        movlw   D'20'               ; 20 ms debounce
        call    delay_ms
        btfsc   GPIO, BTN
        goto    active_loop         ; released already: it was a glitch
        incf    press_count, f      ; count 1..5
        movlw   D'6'
        xorwf   press_count, W
        movlw   D'1'                ; (movlw leaves Z alone)
        btfsc   STATUS, Z
        movwf   press_count         ; 6 wraps to 1
        movf    press_count, W
        call    flash_green         ; show the count
wait_rel:
        clrwdt                      ; button may be held for a long time
        btfss   GPIO, BTN
        goto    wait_rel
        movlw   D'20'               ; release debounce
        call    delay_ms
        goto    active_mode

;------------------------------------------------------------------------------
; Enter low-power SLEEP.  Wake-up (pin change or WDT) resets the chip, so
; the instruction after SLEEP is never reached in normal operation.
;------------------------------------------------------------------------------
go_sleep:
        clrf    GPIO                ; LEDs off
        movf    GPIO, W             ; read GPIO: latch pin levels for the
                                    ; wake-on-change comparator
        sleep
        goto    go_sleep            ; defensive, not normally executed

        end
