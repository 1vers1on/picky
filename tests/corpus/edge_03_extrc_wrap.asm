;==============================================================================
; edge_03_extrc_wrap.asm  --  pedestrian-crossing traffic light whose main
;                              loop deliberately RUNS OFF THE END OF MEMORY
;
; Category : edge  (config group 3: external RC oscillator, WDT ON, CP ON,
;                   MCLRE OFF; chip-dump OSCCAL MOVLW at 0x1FF)
;
; Hardware : external RC on GP5/OSC1, ~4 MHz nominal (frequency depends on R/C)
;            GP0 = red lamp, GP1 = amber lamp, GP2 = green lamp,
;            GP4 = pedestrian WALK lamp (GP4 is plain I/O in ExtRC mode),
;            GP3 = pedestrian request button to GND (weak pull-up; MCLRE off)
;
; Structure (the interesting part):
;   The main loop body lives at the very top of program memory (0x1F6..0x1FE).
;   Its last instruction (MOVWF GPIO at 0x1FE) is NOT a branch: execution
;   falls into 0x1FF (the factory MOVLW calibration word) and the 9-bit PC
;   wraps to 0x000.  The code at 0x000 is therefore BOTH the reset entry AND
;   the "loop back" path of the main loop.  It re-asserts OPTION/TRIS every
;   pass, kicks the watchdog, checks a RAM signature (0xA5) to tell a warm
;   pass from a cold start, and jumps back up to main_top.
;   There is also an explicit "GOTO 0x1FF" used as a software restart.
;
;   Every pass of the loop takes ~50 ms (tick_50ms); state durations are
;   counted in ticks:  green >= 10 s (200), amber 3 s (60),
;   red+WALK 8 s (160), red+amber 2 s (40).  Green is extended until the
;   pedestrian button has been pressed.
;
; Tricky points:
;   * no MOVWF OSCCAL at 0x000 (RC oscillator, calibration irrelevant); W
;     arriving at 0x000 (= 0x3C from the MOVLW at 0x1FF) is ignored.
;   * /TO is tested BEFORE CLRWDT (CLRWDT would set /TO=1 again).
;   * fall-through from 0x1FE -> 0x1FF -> 0x000 is the normal control flow.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _ExtRC_OSC & _WDT_ON & _CP_ON & _MCLRE_OFF    ; = 0xFE7

;------------------------------------------------------------------ pins
RED     equ     GP0
AMBER   equ     GP1
GREEN   equ     GP2
BUTTON  equ     GP3
WALK    equ     GP4

;------------------------------------------------------------------ RAM
state   equ     0x07            ; 0 green, 1 amber, 2 red+walk, 3 red+amber
timer   equ     0x08            ; ticks left in the current state
flags   equ     0x09            ; bit0 = pedestrian request latched
magic   equ     0x0A            ; 0xA5 once RAM has been initialised
t1      equ     0x0B            ; tick delay counters
t2      equ     0x0C
F_REQ   equ     0

OPT_VAL equ     b'10001100'     ; /GPWU=1, /GPPU=0 (pull-up on GP3), T0CS=0,
                                ; PSA=1 prescaler->WDT, PS=100 (1:16) ~288 ms WDT
TRIS_VAL equ    b'00101000'     ; GP0,1,2,4 outputs; GP3 input; GP5 = OSC1

;==============================================================================
; 0x000: reset entry AND loop-back target of the main loop (via 0x1FF wrap)
;==============================================================================
        org     0x000
entry:
        btfss   STATUS,NOT_TO   ; watchdog reset? (test before CLRWDT!)
        goto    cold_init       ;   yes: full re-initialisation
        clrwdt                  ; once per ~50 ms pass
        movlw   OPT_VAL         ; refresh OPTION and TRIS every pass
        option                  ; (EMI robustness)
        movlw   TRIS_VAL
        tris    GPIO
        movlw   0xA5            ; RAM signature present?
        xorwf   magic,W
        btfss   STATUS,Z
        goto    cold_init       ; no: first pass after power-up
        goto    main_top        ; yes: continue the main loop at 0x1F6

;------------------------------------------------------------------------------
; next_state: advance the light sequence (called when timer reaches 0).
; Computed GOTO on state (masked to 0..3).  Stack depth 2 (calls state_time).
;------------------------------------------------------------------------------
next_state:
        movf    state,W
        andlw   0x03
        addwf   PCL,F
        goto    ns_green        ; 0
        goto    ns_amber        ; 1
        goto    ns_red          ; 2
        goto    ns_redamber     ; 3
ns_green:
        btfss   flags,F_REQ     ; nobody waiting -> stay green, restart timer
        goto    reload
        movlw   1               ; -> amber
        goto    set_state
ns_amber:
        movlw   2               ; -> red + WALK
        goto    set_state
ns_red:
        bcf     flags,F_REQ     ; request has been served
        movlw   3               ; -> red + amber
        goto    set_state
ns_redamber:
        movlw   0               ; -> green
set_state:
        movwf   state
reload:
        movf    state,W
        call    state_time      ; W = duration of the new state in ticks
        movwf   timer
        retlw   0

;------------------------------------------------------------------------------
; lamp_pattern: W = state (0..3) -> W = GPIO pattern
;------------------------------------------------------------------------------
lamp_pattern:
        andlw   0x03
        addwf   PCL,F
        retlw   (1<<GREEN)              ; 0: green          0x04
        retlw   (1<<AMBER)              ; 1: amber          0x02
        retlw   (1<<RED)|(1<<WALK)      ; 2: red + WALK     0x11
        retlw   (1<<RED)|(1<<AMBER)     ; 3: red + amber    0x03

;------------------------------------------------------------------------------
; state_time: W = state (0..3) -> W = duration in 50 ms ticks
;------------------------------------------------------------------------------
state_time:
        andlw   0x03
        addwf   PCL,F
        retlw   .200            ; green minimum 10 s
        retlw   .60             ; amber 3 s
        retlw   .160            ; red + WALK 8 s
        retlw   .40             ; red + amber 2 s

;------------------------------------------------------------------------------
; tick_50ms: ~50 ms busy wait (cycle exact, but RC clock is not accurate).
;   outer pass = 1 + (3*256-1) + 3 = 771 cycles, last pass 770
;   65 passes: 64*771 + 770 = 50114, + 2 setup + 2 retlw + 2 call = 50120
;------------------------------------------------------------------------------
tick_50ms:
        movlw   .65
        movwf   t1
tk_out: clrf    t2              ; 256 inner iterations
tk_in:  decfsz  t2,F
        goto    tk_in
        decfsz  t1,F
        goto    tk_out
        retlw   0

;------------------------------------------------------------------------------
; cold_init: first pass after power-up or after a watchdog reset
;------------------------------------------------------------------------------
cold_init:
        clrwdt                  ; clear /TO so the next pass is not "WDT" again
        movlw   OPT_VAL
        option
        movlw   TRIS_VAL
        tris    GPIO
        clrf    GPIO
        clrf    flags
        clrf    state           ; start in green
        movlw   .200
        movwf   timer
        btfsc   GPIO,BUTTON     ; button stuck/held at power-up?
        goto    ci_ok
        ; ---- stuck button: blink amber 5 times, then restart via the reset vector
        movlw   5
        movwf   timer
ci_blink:
        movlw   1<<AMBER
        xorwf   GPIO,F          ; toggle amber
        call    tick_50ms
        clrwdt
        decfsz  timer,F
        goto    ci_blink
        goto    0x1FF           ; software restart: MOVLW cal, wrap to 0x000
ci_ok:
        movlw   0xA5
        movwf   magic           ; mark RAM as initialised
        goto    main_top

;==============================================================================
; Main loop body, placed so that its last word is 0x1FE.
;==============================================================================
        org     0x1F6
main_top:
        call    tick_50ms       ; one 50 ms tick per pass
        btfss   GPIO,BUTTON     ; pedestrian button pressed (low)?
        bsf     flags,F_REQ     ;   latch the request
        decfsz  timer,F         ; current state finished?
        goto    out_lamps       ;   no
        call    next_state      ;   yes: advance + reload timer
out_lamps:
        movf    state,W
        call    lamp_pattern
        movwf   GPIO            ; 0x1FE: NOT a branch -> falls into 0x1FF ...

;------------------------------------------------------------------------------
; 0x1FF: factory OSCCAL word (chip dump).  Executed at the end of EVERY main
; loop pass; PC then wraps to 0x000 (entry).
;------------------------------------------------------------------------------
        org     0x1FF
        movlw   0x3C

        end
