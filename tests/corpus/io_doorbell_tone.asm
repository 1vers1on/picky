;==============================================================================
; io_doorbell_tone.asm  --  "Ding-dong" doorbell with cycle-exact tone loop
;
; Hardware (PIC12C508A, internal 4 MHz RC so GP4/GP5 are free I/O pins):
;   GP4, GP5 -> piezo sounder connected BETWEEN the two pins (bridge drive:
;               the pins are always driven in anti-phase, doubling the
;               voltage swing across the piezo)
;   GP0      -> "ringing" LED, lit while a tone is playing
;   GP3      <- bell push button to GND, weak pull-up
;   GP1      unused input (pull-up), GP2 unused, driven low
;
; tone routine:
;   W = half-period constant N (1..255), dur = number of full periods.
;   Each half period is EXACTLY 4*N + 6 instruction cycles in both halves
;   (the high half is padded with goto $+1 / nop to match the low half's
;   decfsz/goto loop-back), so
;       f = 1 MHz / (8*N + 12)        @ 4 MHz clock
;   Notes used:
;       N = 61   -> 250 cy half, 2000.0 Hz  (power-on chirp, 100 periods = 50 ms)
;       N = 188  -> 758 cy half,  659.6 Hz  (E5 "ding", 250 periods ~ 379 ms)
;       N = 237  -> 954 cy half,  524.1 Hz  (C5 "dong", 255 periods ~ 487 ms)
;
; Behaviour:
;   power-up: 50 ms 2 kHz chirp.
;   button press (20 ms debounce): ding (E5) -> 30 ms gap -> dong (C5).
;   If the button is STILL held after the dong, a warble alarm alternates
;   E5/C5 (40 + 32 periods) until it is released.
;   After release (20 ms debounce) wait for the next press.
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
half_n      equ     0x07        ; tone half-period constant
dcnt        equ     0x08        ; tone inner loop counter
dur         equ     0x09        ; tone length in full periods
ms_cnt      equ     0x0A        ; delay_ms counter
dly         equ     0x0B        ; delay_ms inner counter

BTN         equ     GP3
PIEZO_A     equ     b'00010001' ; GP4=1 GP5=0, LED (GP0) on
PIEZO_B     equ     b'00100001' ; GP4=0 GP5=1, LED (GP0) on

N_CHIRP     equ     D'61'       ; 2000.0 Hz
N_E5        equ     D'188'      ;  659.6 Hz
N_C5        equ     D'237'      ;  524.1 Hz

        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; tone -- square wave on GP4/GP5 (anti-phase).  W = N, dur = periods.
;   A->B : movwf A, movf, movwf, 4N-1, goto $+1, nop, movlw      = 4N+6
;   B->A : movwf B, movf, movwf, 4N-1, decfsz, goto, movlw        = 4N+6
;   Total for one call: 1 + dur*(8N+12) - 1 + 2(retlw) = dur*(8N+12)+2
;   (+2 for the CALL).
;------------------------------------------------------------------------------
tone:
        movwf   half_n
t_period:
        movlw   PIEZO_A
        movwf   GPIO                ; edge A: GP4 high, GP5 low
        movf    half_n, W
        movwf   dcnt
t_hi:
        nop
        decfsz  dcnt, f
        goto    t_hi                ; 4N-1 cycles
        goto    $+1                 ; pad 3 cycles so both halves are equal
        nop
        movlw   PIEZO_B
        movwf   GPIO                ; edge B: GP4 low, GP5 high
        movf    half_n, W
        movwf   dcnt
t_lo:
        nop
        decfsz  dcnt, f
        goto    t_lo                ; 4N-1 cycles
        decfsz  dur, f
        goto    t_period
        retlw   0

;------------------------------------------------------------------------------
; delay_ms -- W = milliseconds: 1 + W*(2 + 248*4-1 + 3) - 1 + 2
;           = 996*W + 2 cycles (+2 CALL)  (~1 ms per unit)
;------------------------------------------------------------------------------
delay_ms:
        movwf   ms_cnt
dms_lp:
        movlw   D'248'
        movwf   dly
dms_in:
        nop
        decfsz  dly, f
        goto    dms_in
        decfsz  ms_cnt, f
        goto    dms_lp
        retlw   0

;------------------------------------------------------------------------------
; Initialisation
;------------------------------------------------------------------------------
init:
        movlw   b'10011111'         ; weak pull-ups ON (GP3 button)
        option
        clrf    GPIO                ; piezo pins both low (no DC on piezo)
        movlw   b'00001010'         ; GP1, GP3 inputs; GP0, GP2, GP4, GP5 outputs
        tris    GPIO

        movlw   D'100'              ; power-on chirp: 2 kHz, 50 ms
        movwf   dur
        movlw   N_CHIRP
        call    tone
        clrf    GPIO

;------------------------------------------------------------------------------
; Main loop
;------------------------------------------------------------------------------
wait_press:
        btfsc   GPIO, BTN           ; wait for GP3 low
        goto    wait_press
        movlw   D'20'
        call    delay_ms            ; 20 ms debounce
        btfsc   GPIO, BTN
        goto    wait_press          ; bounce/noise, ignore

        movlw   D'250'              ; "ding": E5 for 250 periods
        movwf   dur
        movlw   N_E5
        call    tone
        clrf    GPIO
        movlw   D'30'               ; short gap
        call    delay_ms
        movlw   D'255'              ; "dong": C5 for 255 periods
        movwf   dur
        movlw   N_C5
        call    tone
        clrf    GPIO

warble:                             ; still held -> alarm warble
        btfsc   GPIO, BTN
        goto    wait_release
        movlw   D'40'
        movwf   dur
        movlw   N_E5
        call    tone
        movlw   D'32'
        movwf   dur
        movlw   N_C5
        call    tone
        goto    warble

wait_release:
        clrf    GPIO                ; silence, LED off
        btfss   GPIO, BTN           ; wait for GP3 high (released)
        goto    wait_release
        movlw   D'20'
        call    delay_ms            ; release debounce
        goto    wait_press

        end
