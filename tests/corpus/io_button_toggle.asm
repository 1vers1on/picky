;==============================================================================
; io_button_toggle.asm  --  Debounced push-button LED controller
;
; Hardware (PIC12C508A, internal 4 MHz RC, /MCLR disabled so GP3 is an input):
;   GP3 (pin 4) <- push button to GND, uses the internal weak pull-up
;                  (button released = 1, pressed = 0)
;   GP0 (pin 7) -> 330R -> LED -> GND
;
; Behaviour:
;   * The button is sampled once per ~1 ms tick.  A change of the raw pin
;     level is only accepted after it has been stable for 20 consecutive
;     samples (~20 ms "integrating" debounce), on both press and release.
;   * SHORT press (released before ~1 s): toggles the LED on/off.
;   * LONG press (held >= 1024 ticks, ~1 s): enters BLINK mode, the LED
;     flashes at 2 Hz (toggles every 250 ticks).  The release that ends a
;     long press does nothing.
;   * A short press while in BLINK mode leaves blink mode with the LED off.
;
; OPTION = 1001 1111b : /GPWU=1 (wake-up off), /GPPU=0 (weak pull-ups ON),
;                       T0CS=0, T0SE=1, PSA=1 (prescaler to WDT), PS=111
; TRIS   = 0011 1110b : GP0 output, everything else input
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
flags       equ     0x07        ; state flags, see F_* below
db_cnt      equ     0x08        ; debounce: consecutive "different" samples
hold_lo     equ     0x09        ; ms the button has been held (16 bit)
hold_hi     equ     0x0A
blink_cnt   equ     0x0B        ; ms counter for blink mode
dly         equ     0x0C        ; delay_1ms loop counter
gp_shadow   equ     0x0D        ; GPIO output shadow

; flag bits
F_PRESSED   equ     0           ; debounced button state (1 = pressed)
F_BLINK     equ     1           ; blink mode active
F_LONG      equ     2           ; current press already handled as long press

; pins
LED         equ     GP0
BTN         equ     GP3

DEBOUNCE_MS equ     D'20'
LONG_HI     equ     D'4'        ; hold_hi == 4  -> 1024 ms
BLINK_MS    equ     D'250'

        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; delay_1ms -- ~1 ms tick: 2 + 245*4-1 + 2 = 983 cycles, 985 with CALL.
; Together with the main loop overhead one loop pass is ~1.0 ms.
;------------------------------------------------------------------------------
delay_1ms:
        movlw   D'245'
        movwf   dly
d1ms_lp:
        nop
        decfsz  dly, f
        goto    d1ms_lp
        retlw   0

;------------------------------------------------------------------------------
; blink_tick -- called every tick while in blink mode.
; Toggles the LED every BLINK_MS ticks (2 Hz blink).
;------------------------------------------------------------------------------
blink_tick:
        incf    blink_cnt, f
        movlw   BLINK_MS
        xorwf   blink_cnt, W
        btfss   STATUS, Z
        retlw   0                   ; not yet
        clrf    blink_cnt
        movlw   (1<<LED)
        xorwf   gp_shadow, f        ; toggle LED in shadow
        movf    gp_shadow, W
        movwf   GPIO
        retlw   0

;------------------------------------------------------------------------------
; Initialisation
;------------------------------------------------------------------------------
init:
        movlw   b'10011111'         ; weak pull-ups on, wake-up off, T0CS=0
        option
        clrf    gp_shadow
        clrf    GPIO
        movlw   b'00111110'         ; GP0 output, GP1..GP5 inputs
        tris    GPIO
        clrf    flags
        clrf    db_cnt
        clrf    blink_cnt

;------------------------------------------------------------------------------
; Main loop -- one pass per ~1 ms
;------------------------------------------------------------------------------
main_loop:
        call    delay_1ms
        btfsc   flags, F_BLINK
        call    blink_tick

        ; compare raw pin (active low) with the debounced state
        btfss   GPIO, BTN
        goto    sample_down
sample_up:                          ; raw = released
        btfss   flags, F_PRESSED
        goto    no_change           ; stable: released and still released
        goto    differs
sample_down:                        ; raw = pressed
        btfsc   flags, F_PRESSED
        goto    still_held          ; stable: pressed and still pressed

differs:                            ; raw level differs from debounced level
        incf    db_cnt, f
        movlw   DEBOUNCE_MS
        subwf   db_cnt, W           ; C = (db_cnt >= 20)
        btfss   STATUS, C
        goto    main_loop           ; not stable long enough yet
        clrf    db_cnt
        movlw   (1<<F_PRESSED)
        xorwf   flags, f            ; accept the new debounced state
        btfss   flags, F_PRESSED
        goto    on_release

on_press:                           ; debounced press edge
        clrf    hold_lo
        clrf    hold_hi
        bcf     flags, F_LONG
        goto    main_loop

on_release:                         ; debounced release edge
        btfsc   flags, F_LONG
        goto    main_loop           ; end of a long press: ignore
        btfss   flags, F_BLINK
        goto    toggle_led
        bcf     flags, F_BLINK      ; short press in blink mode: stop, LED off
        bcf     gp_shadow, LED
        goto    update_led
toggle_led:                         ; short press: toggle the LED
        movlw   (1<<LED)
        xorwf   gp_shadow, f
update_led:
        movf    gp_shadow, W
        movwf   GPIO
        goto    main_loop

still_held:                         ; button held: measure hold time
        clrf    db_cnt
        btfsc   flags, F_LONG
        goto    main_loop           ; long press already handled
        incf    hold_lo, f          ; 16-bit increment
        btfsc   STATUS, Z
        incf    hold_hi, f
        movlw   LONG_HI
        xorwf   hold_hi, W
        btfss   STATUS, Z
        goto    main_loop
        bsf     flags, F_LONG       ; held ~1 s: long press -> blink mode
        bsf     flags, F_BLINK
        clrf    blink_cnt
        goto    main_loop

no_change:
        clrf    db_cnt              ; bounce/noise: restart debounce count
        goto    main_loop

        org     0x1FF
        movlw   0x7C                ; factory OSCCAL value

        end
