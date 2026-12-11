;==============================================================================
; io_pwm_fader.asm  --  "Breathing" LED cross-fader with software PWM
;
; Hardware (PIC12C508A, internal 4 MHz RC):
;   GP0 -> LED A (brightness = duty)
;   GP1 -> LED B (brightness = 1 - duty, i.e. the two LEDs cross-fade)
;
; How it works:
;   * pwm_frame produces ONE 256-step PWM frame.  Every step is exactly
;     9 instruction cycles whichever way the compare goes (the
;     "movlw / btfss / movlw" select idiom has equal-length paths), so a
;     frame is 255*9 + 8 + overhead = 2308 cycles incl. CALL/RETLW
;     -> PWM frequency ~ 433 Hz.  GP0 is high while pwm_cnt < duty.
;   * The brightness LEVEL (0..31) is mapped to an 8-bit duty cycle through
;     a gamma-correction lookup table (retlw table, computed goto).
;   * Each level is held for 16 PWM frames (~37 ms); the level ramps
;     0 -> 31 then back 31 -> 0 (direction flag), so a full breathe cycle is
;     62 level steps ~= 2.3 s.
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
pwm_cnt     equ     0x07        ; PWM step counter 0..255 inside a frame
duty        equ     0x08        ; current 8-bit duty (from gamma table)
level       equ     0x09        ; brightness level 0..31
frames      equ     0x0A        ; frames left at the current level
flags       equ     0x0B        ; bit 0: ramp direction

F_DOWN      equ     0           ; 1 = ramping down

FRAMES_PER_LEVEL equ D'16'
MAX_LEVEL   equ     D'31'

        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; gamma -- W = level (0..31) -> W = duty (0..255), gamma ~2.2.
; Must sit in the first 256 words: ADDWF PCL clears PC bit 8.
;------------------------------------------------------------------------------
gamma:
        andlw   0x1F                ; keep index in range
        addwf   PCL, F
        retlw   D'0'
        retlw   D'1'
        retlw   D'1'
        retlw   D'2'
        retlw   D'3'
        retlw   D'5'
        retlw   D'7'
        retlw   D'10'
        retlw   D'13'
        retlw   D'17'
        retlw   D'21'
        retlw   D'26'
        retlw   D'32'
        retlw   D'38'
        retlw   D'44'
        retlw   D'52'
        retlw   D'60'
        retlw   D'68'
        retlw   D'77'
        retlw   D'87'
        retlw   D'97'
        retlw   D'108'
        retlw   D'120'
        retlw   D'132'
        retlw   D'145'
        retlw   D'159'
        retlw   D'173'
        retlw   D'188'
        retlw   D'204'
        retlw   D'220'
        retlw   D'237'
        retlw   D'255'

;------------------------------------------------------------------------------
; pwm_frame -- output one 256-step PWM frame using 'duty'.
;   step: movf, subwf, movlw, (btfss skip | btfss + movlw), movwf,
;         incfsz, goto = 9 cycles in both paths (last step 8).
;   Total incl. CALL and RETLW: 2 + 1 + 255*9 + 8 + 2 = 2308 cycles.
;------------------------------------------------------------------------------
pwm_frame:
        clrf    pwm_cnt
pwm_step:
        movf    duty, W
        subwf   pwm_cnt, W          ; C = 1 when pwm_cnt >= duty
        movlw   (1<<GP1)            ; assume "off" phase: LED B on
        btfss   STATUS, C
        movlw   (1<<GP0)            ; pwm_cnt < duty: LED A on
        movwf   GPIO
        incfsz  pwm_cnt, f
        goto    pwm_step
        retlw   0

;------------------------------------------------------------------------------
; Initialisation
;------------------------------------------------------------------------------
init:
        clrf    GPIO
        movlw   b'00111100'         ; GP0, GP1 outputs
        tris    GPIO
        clrf    level
        clrf    flags               ; start ramping up

;------------------------------------------------------------------------------
; Main loop
;------------------------------------------------------------------------------
main:
        movf    level, W
        call    gamma               ; W = gamma[level]
        movwf   duty
        movlw   FRAMES_PER_LEVEL
        movwf   frames
frame_loop:
        call    pwm_frame
        decfsz  frames, f
        goto    frame_loop

        btfsc   flags, F_DOWN
        goto    go_down
go_up:
        incf    level, f
        movlw   MAX_LEVEL
        xorwf   level, W
        btfsc   STATUS, Z
        bsf     flags, F_DOWN       ; reached the top: reverse
        goto    main
go_down:
        decf    level, f            ; Z set when level reaches 0
        btfsc   STATUS, Z
        bcf     flags, F_DOWN       ; reached the bottom: reverse
        goto    main

        end
