;==============================================================================
; edge_01_lp_wdt_beacon.asm  --  ultra-low-power WDT-driven LED beacon
;
; Category : edge  (config group 1: LP oscillator, WDT ON, CP OFF, MCLRE ON,
;                   __idlocs present, NO OSCCAL word at 0x1FF in this image)
;
; Hardware : 32.768 kHz watch crystal on GP4/GP5 (LP mode)
;            -> Fosc/4 = 8192 Hz, one instruction cycle = 122.07 us
;            GP0 = beacon LED (active high)
;            GP1 = push button to GND (weak pull-up), wakes the part from SLEEP
;            GP2 = status/heartbeat LED (active high)
;            GP3 = /MCLR (MCLRE on)
;
; Operation: The PIC spends almost all its time in SLEEP.  The watchdog
;   (18 ms nominal * 1:128 prescaler = ~2.3 s) wakes it up.  On the 12-bit
;   core EVERY wake-up is a device reset: execution restarts at 0x1FF/0x000.
;   The firmware therefore decodes STATUS (GPWUF, /TO, /PD) at the top of the
;   reset code to find out WHY it is running:
;       GPWUF=1              -> button pressed while asleep -> toggle enable
;       /TO=1                -> power-on (or MCLR) reset     -> cold start
;       /TO=0, /PD=0         -> normal WDT wake from SLEEP    -> beacon flash
;       /TO=0, /PD=1         -> WDT expired while AWAKE       -> crash report
;   RAM survives WDT/pin-change resets, so wake_cnt and flags persist.
;
; Tricky points for a disassembler:
;   * SLEEP never "falls through" on this core (wake = reset).  The word after
;     SLEEP is the first instruction of an unrelated subroutine (flash_a).
;   * delay returns via RETLW 0, so W == 0 after every call.  cold_start calls
;     delay three times in a row relying on that: each call is a 256-loop delay.
;   * Clock is 32.768 kHz, NOT 4 MHz: all timings scale by 122.07 us/cycle.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _LP_OSC & _WDT_ON & _CP_OFF & _MCLRE_ON      ; = 0xFFC
        __idlocs 0x0108                                        ; firmware v1.08

;------------------------------------------------------------------ pins
LED_A   equ     GP0             ; beacon LED
BTN     equ     GP1             ; button (active low, pin-change wake source)
LED_B   equ     GP2             ; status / heartbeat LED

;------------------------------------------------------------------ RAM
wake_cnt equ    0x07            ; number of periodic wake-ups (persists in RAM)
flags   equ     0x08            ; bit0 = beacon enabled, bit1 = crash logged
dly     equ     0x09            ; delay loop counter
blinks  equ     0x0A            ; crash-indication blink counter

F_EN    equ     0               ; flags.0 : beacon enabled
F_CRASH equ     1               ; flags.1 : a WDT-while-awake event happened

;==============================================================================
        org     0x000
reset:
        movwf   OSCCAL          ; habit: store factory cal (meaningless in LP mode)
        movlw   b'00001111'     ; OPTION: /GPWU=0 (wake-on-change ON), /GPPU=0
                                ; (pull-ups ON), T0CS=0 (GP2 = I/O), T0SE=0,
                                ; PSA=1 (prescaler -> WDT), PS=111 (1:128)
        option
        movlw   b'00111010'     ; TRIS: GP0,GP2 outputs; GP1 input; GP3..5 n/a
        tris    GPIO

        ;---- decode reset cause.  STATUS keeps GPWUF,/TO,/PD from the reset.
        btfsc   STATUS,GPWUF    ; woke from SLEEP because GP1 changed?
        goto    button_wake
        btfsc   STATUS,NOT_TO   ; /TO = 0 means the watchdog fired
        goto    cold_start      ; /TO = 1 (and no GPWUF): power-on / MCLR
        btfss   STATUS,NOT_PD   ; /PD = 0 : it was sleeping -> normal tick
        goto    beacon_tick
        ; else /TO=0,/PD=1 : WDT expired while running -> firmware was stuck.
        ; (falls through into wdt_crash)

;------------------------------------------------------------------------------
; wdt_crash: log the crash and blink LED_B three times (short on, long off)
;------------------------------------------------------------------------------
wdt_crash:
        bsf     flags,F_CRASH
        movlw   3
        movwf   blinks
wc_loop:
        bsf     GPIO,LED_B
        movlw   .41             ; 3*41+4 = 127 cycles ~ 15.5 ms
        call    delay
        bcf     GPIO,LED_B
        movlw   .0              ; 0 -> 256 loops: 772 cycles ~ 94 ms
        call    delay
        decfsz  blinks,F
        goto    wc_loop
        goto    go_sleep

;------------------------------------------------------------------------------
; cold_start: power-on initialisation, both LEDs on for ~280 ms as greeting
;------------------------------------------------------------------------------
cold_start:
        clrf    GPIO            ; LEDs off (output latch is random at POR)
        clrf    wake_cnt
        clrf    flags
        bsf     flags,F_EN      ; beacon enabled by default
        movlw   (1<<LED_A)|(1<<LED_B)
        movwf   GPIO            ; both LEDs on
        clrw                    ; W = 0 -> 256-loop delay
        call    delay           ; 772 cycles
        call    delay           ; W is still 0 (delay ends with RETLW 0)
        call    delay           ; third 772-cycle delay, total ~283 ms
        clrf    GPIO
        goto    go_sleep

;------------------------------------------------------------------------------
; beacon_tick: periodic WDT wake-up.  Flash LED_A; every 8th tick also blink
; LED_B as a heartbeat.
;------------------------------------------------------------------------------
beacon_tick:
        btfss   flags,F_EN      ; beacon disabled by the user?
        goto    go_sleep        ;   yes: straight back to sleep
        incf    wake_cnt,F
        call    flash_a         ; ~50 ms flash on GP0
        movf    wake_cnt,W
        andlw   0x07            ; every 8th wake-up (~18 s) ...
        btfss   STATUS,Z
        goto    go_sleep
        bsf     GPIO,LED_B      ; ... heartbeat flash on GP2
        movlw   .135            ; 3*135+4 = 409 cycles ~ 50 ms
        call    delay
        bcf     GPIO,LED_B
        goto    go_sleep

;------------------------------------------------------------------------------
; button_wake: woke because GP1 changed -> toggle beacon enable.
;------------------------------------------------------------------------------
button_wake:
        movlw   1<<F_EN
        xorwf   flags,F         ; toggle enabled flag
        bsf     GPIO,LED_A      ; acknowledge while the button is held
bw_wait:
        clrwdt                  ; keep the 2.3 s watchdog fed while held
        btfss   GPIO,BTN        ; wait for release (GP1 back high)
        goto    bw_wait
        movlw   .82             ; 3*82+4 = 250 cycles ~ 30 ms release debounce
        call    delay
        bcf     GPIO,LED_A
        ; falls through into go_sleep

;------------------------------------------------------------------------------
; go_sleep: latch the port (wake-on-change compares against the last read)
; and power down.  SLEEP never returns: the next wake-up is a device reset.
;------------------------------------------------------------------------------
go_sleep:
        movf    GPIO,W          ; read GPIO so the mismatch latch is current
        sleep                   ; ---- execution never continues past here ----

;------------------------------------------------------------------------------
; flash_a: LED_A on for ~50 ms.  Uses delay -> stack depth 2 from caller.
;   Cycles incl. CALL and RETLW: 2+1+1+409+1+2 = 416
;------------------------------------------------------------------------------
flash_a:
        bsf     GPIO,LED_A
        movlw   .135
        call    delay
        bcf     GPIO,LED_A
        retlw   0

;------------------------------------------------------------------------------
; delay: W = loop count (0 means 256).  Leaf routine, returns W = 0.
;   Cycles incl. CALL and RETLW = 3*W + 4  (W=0 -> 772)
;------------------------------------------------------------------------------
delay:
        movwf   dly
d_loop: decfsz  dly,F
        goto    d_loop
        retlw   0

        end
