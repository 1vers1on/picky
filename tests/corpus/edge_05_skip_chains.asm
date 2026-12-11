;==============================================================================
; edge_05_skip_chains.asm  --  two-button combination lock
;
; Category : edge  (config group 5: internal RC, WDT OFF, CP OFF, MCLRE OFF;
;                   chip-dump OSCCAL word at 0x1FF)
;
; Hardware : internal 4 MHz RC -> 1 us per cycle
;            GP0 = door strike solenoid (output, 1 = energised = unlocked)
;            GP1 = green "open" LED     (output)
;            GP2 = piezo buzzer         (output, driven with a ~2 kHz square wave)
;            GP3 = key "A" to GND       (input, weak pull-up; MCLRE off)
;            GP4 = key "B" to GND       (input, external pull-up)
;            GP5 = door switch to GND   (input, external pull-up; low = closed)
;
; Operation: the user enters an 8-key sequence of A/B.  The secret code is
;   A B B A B A A B  (0 = A, 1 = B) held in a RETLW table.  A wrong key gives
;   three beeps and restarts entry; the correct code gives one beep and
;   energises the strike.  The strike is released when the door is opened
;   (unless both keys are held) or after a 5 s timeout.
;
; Control-flow constructs a disassembler must get right:
;   * skip-over-skip chain:   BTFSC / BTFSS / GOTO          (main_loop)
;   * three-deep skip chain:  BTFSS / BTFSC / BTFSS / GOTO  (ul_loop)
;   * BTFSC immediately followed by GOTO into the MIDDLE of a table (is_locked)
;   * a skip instruction that is the LAST word before a table: door_closed's
;     BTFSC falls into / skips over table entries 0 and 1, so those two RETLWs
;     are reached both as code and as table data (code_digit via MOVWF PCL).
;   * DECFSZ whose skipped instruction is a CALL (beep_n)
;   * a skip over a MOVLW: conditional constant (key_down)
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF ; = 0xFEA

;------------------------------------------------------------------ RAM
pos     equ     0x07            ; number of correct keys entered so far (0..8)
digit   equ     0x08            ; key just entered (0 = A, 1 = B)
tmp     equ     0x09            ; scratch for code_digit
flags   equ     0x0A            ; bit0 = locked
bcount  equ     0x0B            ; beeps remaining (beep_n)
mask    equ     0x0C            ; GPIO toggle mask used by beep / beep_gap
d1      equ     0x0D            ; delay counters
d2      equ     0x0E
relock  equ     0x0F            ; unlock timeout counter (20 ms ticks)
F_LOCKED equ    0

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; code_digit: W = position 0..7 -> W = expected key (0 = A, 1 = B).
; The table is entered with MOVWF PCL so it does not need to follow the
; dispatch instruction directly.
;------------------------------------------------------------------------------
code_digit:
        movwf   tmp
        movlw   low code_tbl
        addwf   tmp,W           ; W = code_tbl + position
        movwf   PCL             ; computed jump (PC<8> cleared)

;------------------------------------------------------------------------------
; door_closed: returns W = 1 if the door switch (GP5) is closed (low), else 0.
; It re-uses the first two words of code_tbl (which happen to be 0 and 1):
; the BTFSC is the last instruction before the table.
;------------------------------------------------------------------------------
door_closed:
        btfsc   GPIO,GP5        ; closed (low) -> skip to "retlw 1"
code_tbl:
        retlw   0x00            ; [0] A   (also door_closed: open   -> 0)
        retlw   0x01            ; [1] B   (also door_closed: closed -> 1)
        retlw   0x01            ; [2] B
        retlw   0x00            ; [3] A
        retlw   0x01            ; [4] B
        retlw   0x00            ; [5] A
        retlw   0x00            ; [6] A
        retlw   0x01            ; [7] B

;------------------------------------------------------------------------------
; is_locked: returns W = 1 if locked, 0 if unlocked, by jumping straight into
; the middle of code_tbl (entry 4 = retlw 1, entry 3 = retlw 0).
;------------------------------------------------------------------------------
is_locked:
        btfsc   flags,F_LOCKED  ; unlocked -> skip the first GOTO
        goto    code_tbl+4      ; locked   -> "retlw 0x01"
        goto    code_tbl+3      ; unlocked -> "retlw 0x00"

;------------------------------------------------------------------------------
; beep_n: W = number of beeps (1..255).  ~50 ms tone + ~50 ms pause each, but
; no pause after the last beep: DECFSZ skips the CALL when the count hits 0.
; Stack depth 2 (beep / beep_gap are leaves).
;------------------------------------------------------------------------------
beep_n:
        movwf   bcount
bn_loop:
        call    beep            ; ~50 ms tone
        decfsz  bcount,F
        call    beep_gap        ; ~50 ms silence (skipped after the last beep)
        movf    bcount,F
        btfss   STATUS,Z
        goto    bn_loop
        retlw   0

;------------------------------------------------------------------------------
; beep / beep_gap: two entry points sharing one 200-half-period loop.
;   beep:     toggles GP2 every 252 cycles -> ~1984 Hz for ~50 ms (50407 cyc)
;   beep_gap: same timing with a zero toggle mask -> silence
;------------------------------------------------------------------------------
beep_gap:
        movlw   0               ; XOR mask 0 = no change on the pin
        goto    bp_common
beep:
        movlw   1<<GP2          ; XOR mask for the buzzer pin
bp_common:
        movwf   mask
        movlw   .200            ; 200 half periods
        movwf   d1
bp_half:
        movf    mask,W
        xorwf   GPIO,F          ; toggle buzzer (or not)
        movlw   .82
        movwf   d2
bp_dly: decfsz  d2,F
        goto    bp_dly
        decfsz  d1,F
        goto    bp_half
        retlw   0

;------------------------------------------------------------------------------
; wait_20ms: ~20 ms debounce delay (leaf).
;   26 outer passes: 25*771 + 770 = 20045, +2 setup, +2 retlw, +2 call = 20051
;------------------------------------------------------------------------------
wait_20ms:
        movlw   .26
        movwf   d1
w20_o:  clrf    d2              ; 256 inner iterations
w20_i:  decfsz  d2,F
        goto    w20_i
        decfsz  d1,F
        goto    w20_o
        retlw   0

;==============================================================================
init:
        movlw   b'10001111'     ; OPTION: /GPWU=1, /GPPU=0 (pull-up on GP3),
        option                  ; T0CS=0 (GP2 = I/O), PSA=1, PS=111
        clrf    GPIO            ; strike off, LED off, buzzer low
        movlw   b'00111000'     ; GP0,GP1,GP2 outputs; GP3,GP4,GP5 inputs
        tris    GPIO
        clrf    pos
        bsf     flags,F_LOCKED

main_loop:
        call    is_locked       ; W = 1 locked / 0 unlocked (RETLW: Z not set!)
        iorlw   0               ; set Z from W
        btfsc   STATUS,Z
        goto    unlocked

        ; ---- skip-over-skip chain: goto key_down if A down OR B down ----
        btfsc   GPIO,GP3        ; A down (low)  -> skip the B test, take the GOTO
        btfss   GPIO,GP4        ; A up: B up (high) -> skip the GOTO
        goto    key_down
        goto    main_loop

key_down:
        call    wait_20ms       ; debounce
        movlw   0               ; assume key A ...
        btfsc   GPIO,GP3        ; ... A still down -> keep 0
        movlw   1               ; ... otherwise it was B
        movwf   digit
wait_up:                        ; wait until both keys are released
        btfss   GPIO,GP3
        goto    wait_up
        btfss   GPIO,GP4
        goto    wait_up
        call    wait_20ms

        movf    pos,W
        call    code_digit      ; expected key for this position
        xorwf   digit,W
        btfss   STATUS,Z
        goto    wrong
        incf    pos,F
        btfss   pos,3           ; 8 keys done?
        goto    main_loop
        ; ---- correct code ----
        clrf    pos
        bcf     flags,F_LOCKED
        movlw   1
        call    beep_n          ; one beep
        goto    main_loop

wrong:
        clrf    pos
        movlw   3
        call    beep_n          ; three beeps
        goto    main_loop

;------------------------------------------------------------------------------
; unlocked: energise strike, wait up to 250 * ~20 ms = ~5 s
;------------------------------------------------------------------------------
unlocked:
        bsf     GPIO,GP0        ; strike on
        bsf     GPIO,GP1        ; green LED on
        movlw   .250
        movwf   relock
ul_loop:
        call    wait_20ms
        ; ---- three-deep chain: keep the strike energised (goto ul_keep) if
        ;      (A down AND B down) OR door still closed; otherwise release.
        btfss   GPIO,GP3        ; (1) A up            -> skip (2)
        btfsc   GPIO,GP4        ; (2) A down, B down  -> skip (3)
        btfss   GPIO,GP5        ; (3) door open (high)-> skip the GOTO
        goto    ul_keep
        goto    relock_now      ; door opened, no manual hold
ul_keep:
        call    door_closed     ; (informational: LED shows door state)
        movwf   tmp
        btfsc   tmp,0
        bsf     GPIO,GP1        ; door closed -> LED on
        btfss   tmp,0
        bcf     GPIO,GP1        ; door open (held by keys) -> LED off
        decfsz  relock,F
        goto    ul_loop
relock_now:
        bcf     GPIO,GP0        ; strike off
        bcf     GPIO,GP1        ; LED off
        bsf     flags,F_LOCKED
        goto    main_loop

        org     0x1FF
        movlw   0x30            ; factory OSCCAL value (chip dump)

        end
