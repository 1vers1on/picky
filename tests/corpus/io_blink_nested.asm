;==============================================================================
; io_blink_nested.asm  --  Classic "hello world" LED blinker for PIC12C508A
;
; Hardware:
;   GP0 (pin 7) -> 330R -> LED_A -> GND
;   GP1 (pin 6) -> 330R -> LED_B -> GND   (lit when LED_A is dark)
;   Internal 4 MHz RC oscillator, /MCLR internally tied (GP3 is a plain input).
;
; Behaviour:
;   1. At power-up both LEDs give a quick "double flash" signature
;      (2 x 50 ms on / 50 ms off) using a 2-level nested delay.
;   2. Then LED_A and LED_B alternate forever, each state lasting ~500 ms,
;      i.e. each LED blinks at ~1 Hz with 50 % duty.  The 500 ms delay is a
;      classic 3-level nested DECFSZ loop with the "decfsz / goto $-1" inner
;      loop idiom.
;
; The LED port is driven from a shadow register (gp_shadow) to avoid
; read-modify-write problems on GPIO.
;
; This file simulates a full chip dump: it contains the factory OSCCAL
; "movlw" at the reset vector 0x1FF.
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM (general purpose registers start at 0x07)
;------------------------------------------------------------------------------
d1          equ     0x07        ; innermost delay counter
d2          equ     0x08        ; middle delay counter
d3          equ     0x09        ; outer delay counter
gp_shadow   equ     0x0A        ; shadow copy of GPIO output latch
flash_cnt   equ     0x0B        ; number of start-up flashes remaining

LED_A       equ     GP0
LED_B       equ     GP1

;------------------------------------------------------------------------------
; Reset: the chip executes the OSCCAL "movlw" at 0x1FF then wraps to 0x000.
;------------------------------------------------------------------------------
        org     0x000
        movwf   OSCCAL              ; store factory oscillator calibration

init:
        clrf    gp_shadow           ; all outputs low
        clrf    GPIO
        movlw   b'00111100'         ; GP0, GP1 outputs; GP2..GP5 inputs
        tris    GPIO

;------------------------------------------------------------------------------
; Start-up signature: flash both LEDs twice (50 ms on / 50 ms off).
;------------------------------------------------------------------------------
        movlw   2
        movwf   flash_cnt
startup_flash:
        movlw   (1<<LED_A)|(1<<LED_B)
        movwf   GPIO                ; both LEDs on
        call    delay_50ms
        clrf    GPIO                ; both LEDs off
        call    delay_50ms
        decfsz  flash_cnt, f
        goto    startup_flash

        movlw   (1<<LED_A)          ; LED_A on, LED_B off to start
        movwf   gp_shadow
        movwf   GPIO

;------------------------------------------------------------------------------
; Main loop: swap the two LEDs every ~500 ms.
;------------------------------------------------------------------------------
main_loop:
        call    delay_500ms
        movlw   (1<<LED_A)|(1<<LED_B)
        xorwf   gp_shadow, f        ; toggle both bits in the shadow
        movf    gp_shadow, W
        movwf   GPIO                ; copy to the port
        goto    main_loop

;------------------------------------------------------------------------------
; delay_500ms -- 3-level nested DECFSZ delay.
;   d3 = 4 outer passes, d2 = 200 middle passes, d1 = 207 inner passes.
;   inner loop  : 3*207-1           = 620 cycles
;   middle pass : 2 + 620 + 3       = 625 cycles  (last pass 624)
;   outer pass  : 2 + 200*625-1 + 3 = 125004 cycles (last pass 125003)
;   total       : 2 + (4*125004 - 1) + 2 (retlw) = 500019 cycles
;               : 500021 cycles including the CALL  (= 500.021 ms @ 4 MHz)
;   Main loop period (call + 4 instr + goto) = 500027 cycles per LED toggle.
;   Destroys W, d1, d2, d3.  Returns W = 0.
;------------------------------------------------------------------------------
delay_500ms:
        movlw   D'4'
        movwf   d3
dl5_outer:
        movlw   D'200'
        movwf   d2
dl5_mid:
        movlw   D'207'
        movwf   d1
        decfsz  d1, f               ; inner: decfsz / goto $-1
        goto    $-1
        decfsz  d2, f
        goto    dl5_mid
        decfsz  d3, f
        goto    dl5_outer
        retlw   0

;------------------------------------------------------------------------------
; delay_50ms -- 2-level nested delay.
;   d2 = 65, d1 = 255:
;   inner : 3*255-1 = 764 ; middle pass: 2 + 764 + 3 = 769 (last 768)
;   total : 2 + 65*769 - 1 + 2 (retlw) = 49988 cycles, 49990 with CALL.
;------------------------------------------------------------------------------
delay_50ms:
        movlw   D'65'
        movwf   d2
dl50_mid:
        movlw   D'255'
        movwf   d1
        decfsz  d1, f
        goto    $-1
        decfsz  d2, f
        goto    dl50_mid
        retlw   0

;------------------------------------------------------------------------------
; Factory oscillator calibration value (present in a dump of a real part).
;------------------------------------------------------------------------------
        org     0x1FF
        movlw   0x90

        end
