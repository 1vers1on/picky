;==============================================================================
; flow_traffic_fsm.asm -- pelican-crossing traffic light, written as a state
;                         machine dispatched through a computed-GOTO table.
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us / instruction)
;
; Hardware
;   GP0 -> car RED lamp        GP4 -> pedestrian RED ("don't walk")
;   GP1 -> car AMBER lamp      GP5 -> pedestrian GREEN ("walk")
;   GP2 -> car GREEN lamp      GP3 <- pedestrian request button to GND
;
; Timebase
;   TMR0 runs from the instruction clock with a 1:256 prescaler (256 us per
;   count).  wait_tick polls TMR0 until it reaches 195 and then clears it,
;   giving one "tick" of ~50 ms (195*256 us = 49.92 ms + polling slop).
;   Baseline PICs have no TMR0 overflow flag, hence the polling compare.
;
; State machine (state variable masked with ANDLW 0x07 -> 8 GOTO slots)
;   0 CAR_GREEN    : car green / ped red.  Leave when min-green time (10 s)
;                    has expired AND a pedestrian request is latched.
;   1 CAR_AMBER    : 3 s
;   2 PED_WALK     : car red / ped green, 5 s (clears the request latch)
;   3 PED_FLASH    : car red / ped green flashing ~2.5 Hz, 3 s
;   4 CAR_REDAMBER : car red+amber / ped red, 1 s, then back to 0
;   5..7 invalid   : -> st_fault (recover to state 4 = safe restart)
;
; Control-flow features exercised
;   * computed GOTO jump table (andlw 0x07 / addwf PCL,F / 8x goto), with
;     several slots pointing at the same handler
;   * a second RETLW table (state durations) indexed by the same state number
;   * handlers that are entered by GOTO and leave by GOTO (no call/return)
;   * goto_state: a shared "function" entered with GOTO, not CALL
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

;----- lamp bit masks (written as whole-port values to GPIO) -------------------
CAR_RED   equ   0x01            ; GP0
CAR_AMB   equ   0x02            ; GP1
CAR_GRN   equ   0x04            ; GP2
PED_RED   equ   0x10            ; GP4
PED_GRN   equ   0x20            ; GP5
BTN       equ   GP3             ; request button, active low

TICK_CNT  equ   D'195'          ; TMR0 counts per tick (195*256us ~ 50 ms)

;----- flags bits -----
F_REQ     equ   0               ; pedestrian request latched

;----- RAM ---------------------------------------------------------------------
        cblock  0x07
          state                 ; 0x07 current state number (0..4 valid)
          timer                 ; 0x08 ticks remaining in current state
          flags                 ; 0x09 bit0 = pedestrian request latched
        endc

;==============================================================================
        org     0x000
        movwf   OSCCAL          ; factory calibration from 0x1FF
        goto    init

;------------------------------------------------------------------------------
; state_time -- RETLW table: W = state -> W = state duration in 50 ms ticks
;------------------------------------------------------------------------------
state_time:
        andlw   0x07
        addwf   PCL,F
        retlw   D'200'          ; 0 CAR_GREEN    minimum 10 s
        retlw   D'60'           ; 1 CAR_AMBER     3 s
        retlw   D'100'          ; 2 PED_WALK      5 s
        retlw   D'60'           ; 3 PED_FLASH     3 s
        retlw   D'20'           ; 4 CAR_REDAMBER  1 s
        retlw   0               ; 5 (invalid)
        retlw   0               ; 6 (invalid)
        retlw   0               ; 7 (invalid)

;------------------------------------------------------------------------------
; wait_tick -- block until the next ~50 ms tick (TMR0 >= 195), then restart TMR0
;------------------------------------------------------------------------------
wait_tick:
        movlw   TICK_CNT
        subwf   TMR0,W          ; W = TMR0 - 195 ; C=1 when TMR0 >= 195
        btfss   STATUS,C
        goto    wait_tick
        clrf    TMR0            ; restart the tick (also clears the prescaler)
        retlw   0

;==============================================================================
init:
        movlw   CAR_RED | PED_RED
        movwf   GPIO            ; safe lamp state before enabling outputs
        movlw   b'10000111'     ; OPTION: no wake-up, pull-ups ON (GP3 button),
        option                  ;  T0CS=0 (internal clock; GP2 usable as output),
                                ;  PSA=0 prescaler->TMR0, PS=111 -> 1:256
        movlw   b'00001000'     ; TRIS: only GP3 is an input
        tris    GPIO
        clrf    flags
        clrf    TMR0
        movlw   4               ; power-up: start in CAR_REDAMBER (1 s) -> green
        goto    goto_state

;==============================================================================
; main loop: one pass per 50 ms tick
;==============================================================================
main_loop:
        call    wait_tick
        btfss   GPIO,BTN        ; button pressed?  (active low)
        bsf     flags,F_REQ     ; yes -> latch the request
        movf    timer,F         ; count the state timer down to zero (not below)
        btfss   STATUS,Z
        decf    timer,F
        ; ---- dispatch on state ----
        movf    state,W
        andlw   0x07            ; keep the jump inside the 8-entry table
        addwf   PCL,F
        goto    st_car_green    ; 0
        goto    st_car_amber    ; 1
        goto    st_ped_walk     ; 2
        goto    st_ped_flash    ; 3
        goto    st_car_redamber ; 4
        goto    st_fault        ; 5 invalid
        goto    st_fault        ; 6 invalid
        goto    st_fault        ; 7 invalid

;------------------------------------------------------------------------------
; goto_state -- entered with GOTO.  W = new state.  Loads the state's duration
; from state_time and returns to the main loop.
;------------------------------------------------------------------------------
goto_state:
        movwf   state
        call    state_time      ; W = duration (ticks) for the new state
        movwf   timer
        goto    main_loop

;----- state 0: cars green ---------------------------------------------------
st_car_green:
        movlw   CAR_GRN | PED_RED
        movwf   GPIO
        movf    timer,F         ; minimum green time still running?
        btfss   STATUS,Z
        goto    main_loop
        btfss   flags,F_REQ     ; anyone waiting to cross?
        goto    main_loop
        movlw   1               ; -> CAR_AMBER
        goto    goto_state

;----- state 1: cars amber ---------------------------------------------------
st_car_amber:
        movlw   CAR_AMB | PED_RED
        movwf   GPIO
        movf    timer,F
        btfss   STATUS,Z
        goto    main_loop
        movlw   2               ; -> PED_WALK
        goto    goto_state

;----- state 2: pedestrians walk ---------------------------------------------
st_ped_walk:
        movlw   CAR_RED | PED_GRN
        movwf   GPIO
        bcf     flags,F_REQ     ; request served
        movf    timer,F
        btfss   STATUS,Z
        goto    main_loop
        movlw   3               ; -> PED_FLASH
        goto    goto_state

;----- state 3: pedestrian green flashing ------------------------------------
st_ped_flash:
        movlw   CAR_RED         ; ped green off ...
        btfsc   timer,2         ; ... unless bit 2 of the countdown is set
        iorlw   PED_GRN         ;     (toggles every 4 ticks = 200 ms)
        movwf   GPIO
        movf    timer,F
        btfss   STATUS,Z
        goto    main_loop
        movlw   4               ; -> CAR_REDAMBER
        goto    goto_state

;----- state 4: cars red+amber (get ready) -----------------------------------
st_car_redamber:
        movlw   CAR_RED | CAR_AMB | PED_RED
        movwf   GPIO
        movf    timer,F
        btfss   STATUS,Z
        goto    main_loop
        movlw   0               ; -> CAR_GREEN
        goto    goto_state

;----- states 5..7: corrupted state variable ---------------------------------
st_fault:
        movlw   CAR_RED | PED_RED   ; everything to red
        movwf   GPIO
        movlw   4                   ; restart the cycle safely via red+amber
        goto    goto_state

        end
