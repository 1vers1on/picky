;==============================================================================
; edge_06_pcl_writes.asm  --  4-mode LED effect box built on PCL tricks
;
; Category : edge  (config group 6: internal RC, WDT OFF, CP ON, MCLRE ON;
;                   no OSCCAL word at 0x1FF in this image)
;
; Hardware : internal 4 MHz RC -> 1 us per cycle
;            GP0, GP1, GP2, GP4 = four LEDs (active high)
;            GP5 = mode button to GND (external pull-up)
;            GP3 = /MCLR
;
; Operation: four display effects, ~100 ms per frame:
;     mode 0 chase (one LED walks), 1 blink all, 2 4-bit binary counter,
;     3 pseudo-random (8-bit Galois LFSR, taps 0xB8).
;   Short press of GP5 = next mode.  Holding GP5 for ~2 s = soft reset.
;
; Every way of writing PCL that the 12-bit core allows appears here:
;   * ADDWF PCL,F   jump table whose index (mode) is NOT masked     (run_effect)
;   * MOVF  PCL,W   reading PCL (= address of the MOVF + 1)          (show)
;   * MOVWF PCL     software "return" through a RAM-saved address,
;                   because show already runs at stack depth 2      (frame_delay)
;   * MOVWF PCL     constant jump executed from 0x1xx: lands in 0x0xx
;                   because every PCL write clears PC<8>             (init)
;   * INCF  PCL,F   unconditional skip of the next word              (fx_blink)
;   * BSF   PCL,0   conditional skip: at an ODD address, PCL reads even,
;                   so setting bit 0 jumps to address+2              (fx_random)
;   * CLRF  PCL     soft reset to 0x000 after reloading W from OSCCAL (check_button)
;   * DECF  PCL,F   jump to itself = halt                            (fatal)
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_ON & _MCLRE_ON   ; = 0xFF2

;------------------------------------------------------------------ RAM
mode    equ     0x07            ; current effect 0..3
phase   equ     0x08            ; effect step counter
lfsr    equ     0x09            ; LFSR state (never 0)
pat     equ     0x0A            ; pattern being shown
sw_ret  equ     0x0B            ; software-call return address (low 8 bits)
d1      equ     0x0C            ; delay counters
d2      equ     0x0D
hold    equ     0x0E            ; button hold time in 10 ms ticks

;==============================================================================
        org     0x000
        movwf   OSCCAL          ; factory calibration (W from 0x1FF)
        goto    init            ; init lives in the upper half (0x100)

;------------------------------------------------------------------------------
; run_effect: dispatch on mode.  The index is NOT masked: main_loop has
; already verified mode < 4.  Exactly four GOTO entries follow.
;------------------------------------------------------------------------------
run_effect:
        movf    mode,W
        addwf   PCL,F
        goto    fx_chase        ; mode 0
        goto    fx_blink        ; mode 1
        goto    fx_count        ; mode 2
        goto    fx_random       ; mode 3

fx_chase:                       ; one LED walks GP0 -> GP1 -> GP2 -> GP4
        incf    phase,F
        movf    phase,W
        call    bit_of          ; W = 1 << (phase & 3)
        call    show
        retlw   0

fx_blink:                       ; all LEDs on / off alternately
        incf    phase,F
        movlw   0x0F            ; all on ...
        btfss   phase,0         ; odd phase -> skip the INCF and load "all off"
        incf    PCL,F           ; even phase: jump over the next word
        movlw   0x00            ; all off
        call    show
        retlw   0

fx_count:                       ; 4-bit binary up-counter (show ignores bits 4..7)
        incf    phase,F
        movf    phase,W
        call    show
        retlw   0

fx_random:                      ; 8-bit Galois LFSR, polynomial taps 0xB8
        bcf     STATUS,C
        rrf     lfsr,F          ; shift right, old bit 0 -> C
        btfsc   STATUS,C
        bsf     PCL,0           ; (odd address) C=1: jump to $+2, skipping the GOTO
        goto    fr_show         ; C=0: no feedback
        movlw   0xB8            ; C=1: apply the feedback taps
        xorwf   lfsr,F
fr_show:
        movf    lfsr,W
        call    show
        retlw   0

;------------------------------------------------------------------------------
; bit_of: W = n -> W = 1 << (n & 3)
;------------------------------------------------------------------------------
bit_of:
        andlw   0x03
        addwf   PCL,F
        retlw   0x01
        retlw   0x02
        retlw   0x04
        retlw   0x08

;------------------------------------------------------------------------------
; show: W = 4-bit pattern (bit0..2 -> GP0..GP2, bit3 -> GP4), then wait one
; ~100 ms frame.  show is CALLed from fx_* which were reached from a CALL of
; run_effect: the 2-level stack is full, so the delay is entered with a
; software call: the return address is taken from PCL and saved in RAM.
;------------------------------------------------------------------------------
show:
        movwf   pat
        andlw   0x07            ; bits 0..2 map straight to GP0..GP2
        btfsc   pat,3
        iorlw   1<<GP4          ; bit 3 -> GP4
        movwf   GPIO
        movf    PCL,W           ; W = low(address of this MOVF + 1)
        movwf   sw_ret          ; save it
        goto    frame_delay     ; software call: returns to sw_ret + 2
        retlw   0               ; <- frame_delay comes back here

;------------------------------------------------------------------------------
; frame_delay: ~100 ms, "returns" by writing PCL.  Only callable from code in
; 0x000-0x0FF (PCL writes clear PC<8>).  Uses no stack.
;   130 passes: 129*771 + 770 + 2 setup = 100231 cycles, + return 4 cycles.
;------------------------------------------------------------------------------
frame_delay:
        movlw   .130
        movwf   d1
fd_o:   clrf    d2
fd_i:   decfsz  d2,F
        goto    fd_i
        decfsz  d1,F
        goto    fd_o
        incf    sw_ret,F        ; saved PCL value + 2 = word after the GOTO
        incf    sw_ret,W
        movwf   PCL             ; software return

;------------------------------------------------------------------------------
; wait_10ms: leaf delay, 13 passes: 12*771 + 770 + 2 + 2(retlw) + 2(call) = 10028
;------------------------------------------------------------------------------
wait_10ms:
        movlw   .13
        movwf   d1
w10_o:  clrf    d2
w10_i:  decfsz  d2,F
        goto    w10_i
        decfsz  d1,F
        goto    w10_o
        retlw   0

;------------------------------------------------------------------------------
; check_button: short press -> next mode (returns W=1); no press -> W=0;
; held ~2 s -> soft reset (never returns).
;------------------------------------------------------------------------------
check_button:
        btfsc   GPIO,GP5        ; pressed (low)?
        retlw   0
        clrf    hold
cb_wait:
        call    wait_10ms
        btfsc   GPIO,GP5        ; released?
        goto    cb_short
        incf    hold,F
        movlw   .200            ; 200 * 10 ms = 2 s
        subwf   hold,W
        btfss   STATUS,C
        goto    cb_wait
        ; ---- long press: restart from 0x000.  W = current OSCCAL so the
        ;      MOVWF OSCCAL at 0x000 rewrites the same calibration value.
        movf    OSCCAL,W
        clrf    PCL             ; jump to 0x000
cb_short:
        incf    mode,F
        btfsc   mode,2          ; 4 -> wrap to 0
        clrf    mode
        clrf    phase
        retlw   1

;------------------------------------------------------------------------------
; main loop (reached from init through a PCL write)
;------------------------------------------------------------------------------
main_loop:
        movlw   4
        subwf   mode,W          ; C = 1 if mode >= 4 (RAM corrupted)
        btfsc   STATUS,C
        goto    fatal
        call    run_effect      ; one ~100 ms frame
        call    check_button
        goto    main_loop

;------------------------------------------------------------------------------
; fatal: all LEDs on, halt.  DECF PCL,F writes PCL = own address.
;------------------------------------------------------------------------------
fatal:
        movlw   (1<<GP0)|(1<<GP1)|(1<<GP2)|(1<<GP4)
        movwf   GPIO
        decf    PCL,F           ; jump to itself forever

;==============================================================================
; init: placed in the upper half; leaves through a PCL write, which clears
; PC<8>, so "movwf PCL" with W = low(main_loop) lands at main_loop in 0x0xx.
;==============================================================================
        org     0x100
init:
        movlw   b'11011111'     ; OPTION: /GPWU=1, /GPPU=1 (no pull-ups), T0CS=0
        option                  ; (GP2 = I/O), T0SE=1, PSA=1, PS=111
        clrf    GPIO
        movlw   b'00101000'     ; GP0,GP1,GP2,GP4 outputs; GP3,GP5 inputs
        tris    GPIO
        clrf    mode
        clrf    phase
        movlw   1
        movwf   lfsr            ; LFSR seed (must be non-zero)
        movlw   low main_loop
        movwf   PCL             ; = goto main_loop (0x0xx, not 0x1xx!)

        end
