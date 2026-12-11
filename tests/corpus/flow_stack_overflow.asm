;==============================================================================
; flow_stack_overflow.asm -- "ding-dong" door chime WITH A DELIBERATE BUG:
;                            the call chain is 3 levels deep, which
;                            overflows the PIC12C508A's 2-level stack.
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us / instruction)
;
; Hardware
;   GP0 -> LED (lit while the chime plays)
;   GP2 -> piezo sounder
;   GP3 <- door-bell push button to GND (weak pull-up)
;
; Intended behaviour
;   Wait for a debounced press, play "ding" (784 Hz, ~255 ms) then "dong"
;   (660 Hz, ~386 ms) with the LED on, wait for release, repeat.
;
; ACTUAL behaviour (the bug -- documented on purpose for the test corpus)
;   main_loop  --call-->  play_chime  --call-->  play_tone  --call-->  half_period
;      level 1               level 2                level 3  <-- too deep!
;   The baseline stack holds only two return addresses.  The third CALL
;   pushes level-1 (the return into main_loop) off the bottom of the stack.
;   On each RETLW the stack's level-2 entry is copied into level 1, so after
;   the returns unwind, the stack contains two copies of play_chime's return
;   address-after-the-second-"call play_tone".  play_chime's final RETLW then
;   returns to its own "bcf GPIO,LED" instead of to main_loop, and the CPU
;   spins forever in the 2-instruction loop  bcf GPIO,LED / retlw 0.
;   => The chime plays exactly once after power-up, then the device is dead
;      (LED off, button ignored) until reset.  WDT is off, nothing recovers.
;
;   Note the legal 2-deep chain for contrast:
;   main_loop -> wait_press -> delay_1ms.
;
;   Fix (not applied): inline half_period into play_tone, or make play_chime
;   part of main_loop (enter it with GOTO).
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

LED     equ     GP0
PIEZO   equ     GP2
BTN     equ     GP3

        cblock  0x07
          period                ; 0x07 half-period loop count for half_period
          cycles                ; 0x08 number of tone cycles left
          dcnt                  ; 0x09 delay inner counter
          dbc                   ; 0x0A debounce sample counter
        endc

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; half_period -- wait 3*period + 5 cycles including CALL/RETLW (leaf)
;------------------------------------------------------------------------------
half_period:
        movf    period,W
        movwf   dcnt
hp_loop:
        decfsz  dcnt,F
        goto    hp_loop
        retlw   0

;------------------------------------------------------------------------------
; play_tone -- square wave on GP2.   W = number of cycles, 'period' preset.
;   one cycle = 2*(3*period+5) + 5 = 6*period + 15 cycles
;------------------------------------------------------------------------------
play_tone:
        movwf   cycles
pt_loop:
        bsf     GPIO,PIEZO
        call    half_period     ; *** 3rd stack level when reached via play_chime
        bcf     GPIO,PIEZO
        call    half_period
        decfsz  cycles,F
        goto    pt_loop
        retlw   0

;------------------------------------------------------------------------------
; play_chime -- LED on, "ding" + "dong", LED off.
;------------------------------------------------------------------------------
play_chime:
        bsf     GPIO,LED
        movlw   D'210'          ; 6*210+15 = 1275 cycles -> 784 Hz (G5)
        movwf   period
        movlw   D'200'          ; 200 cycles = ~255 ms
        call    play_tone       ; "ding"
        movlw   D'250'          ; 6*250+15 = 1515 cycles -> 660 Hz (E5)
        movwf   period
        movlw   D'255'          ; 255 cycles = ~386 ms
        call    play_tone       ; "dong"
        bcf     GPIO,LED        ; <-- BUG: final RETLW comes back HERE forever
        retlw   0

;------------------------------------------------------------------------------
; delay_1ms -- 1001 cycles including CALL and RETLW
;------------------------------------------------------------------------------
delay_1ms:
        movlw   D'249'
        movwf   dcnt
d1_loop:
        nop
        decfsz  dcnt,F
        goto    d1_loop
        retlw   0

;------------------------------------------------------------------------------
; wait_press -- return after the button has read LOW for 20 consecutive
;               1 ms samples (debounced press).  Legal 2-level nesting.
;------------------------------------------------------------------------------
wait_press:
        movlw   D'20'
        movwf   dbc
wp_loop:
        btfsc   GPIO,BTN        ; released / bouncing?
        goto    wait_press      ;   -> restart the 20 ms count
        call    delay_1ms
        decfsz  dbc,F
        goto    wp_loop
        retlw   0

;==============================================================================
init:
        clrf    GPIO
        movlw   b'10011111'     ; OPTION: no wake-up, pull-ups ON (GP3 button),
        option                  ;  T0CS=0 (GP2 drives the piezo), T0SE=1, PSA=1
        movlw   b'00111010'     ; TRIS: GP0 and GP2 outputs, the rest inputs
        tris    GPIO

main_loop:
        call    wait_press      ; debounced press
        call    play_chime      ; level 1 -> overflows inside (see header)
release:
        btfss   GPIO,BTN        ; wait for the button to be released
        goto    release         ; (never reached after the first chime)
        goto    main_loop

        end
