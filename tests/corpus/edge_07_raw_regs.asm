;==============================================================================
; edge_07_raw_regs.asm  --  8-step pattern sequencer written with RAW register
;                           numbers, INDF/FSR buffers, TMR0 as a plain RAM
;                           byte and STATUS.PA0 abused as a user flag
;
; Category : edge  (config group 7: internal RC, WDT ON, CP OFF, MCLRE OFF;
;                   no OSCCAL word at 0x1FF in this image)
;
; Hardware : internal 4 MHz RC -> 1 us per cycle
;            GP0, GP1, GP4, GP5 = LEDs (profile 0) / GP0, GP1 only (profile 1)
;            GP2 = T0CKI, tied to GND (TMR0 is clocked from it -> never counts)
;            GP3 = button to GND (weak pull-up).  Held at power-up = profile 1,
;                  pressed while running = reverse playback direction.
;
; Operation:
;   1. clear RAM 0x07..0x1F through INDF/FSR (FSR<7:5> read back as 1, so the
;      end test masks with 0x1F)
;   2. read the profile jumper (GP3) and fetch TRIS and OPTION values from a
;      RETLW table -> TRIS and OPTION are executed with a W that is only known
;      at run time (two possible values each)
;   3. copy 8 patterns from a RETLW table into a RAM ring buffer 0x10..0x17
;      through INDF
;   4. play the ring buffer forever: one step every ~150 ms; the step delay
;      uses TMR0 (register 1) as an ordinary loop counter.  The playback
;      direction is stored in STATUS bit 5 (PA0) which has no hardware effect
;      on the single-page PIC12C508A (it is a plain R/W bit here).
;
; Register map used (no symbolic names on purpose):
;   0x00 INDF, 0x01 TMR0 (scratch counter), 0x03 STATUS (bit 5 = direction
;   flag, bit 2 = Z), 0x04 FSR (play pointer), 0x06 GPIO,
;   0x08 inner delay counter, 0x1F profile table index,
;   0x10..0x17 pattern ring buffer.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_ON & _CP_OFF & _MCLRE_OFF  ; = 0xFEE

;==============================================================================
        org     0x000
        movwf   5               ; OSCCAL <- factory calibration
        goto    start

;------------------------------------------------------------------------------
; cfg_tbl: W = index -> configuration byte
;   [0] TRIS profile 0  : GP0,GP1,GP4,GP5 outputs        0x0C
;   [1] OPTION profile 0: T0CS=1, pull-ups on, WDT 1:8   0xAB
;   [2] TRIS profile 1  : GP0,GP1 outputs only            0x3C
;   [3] OPTION profile 1: T0CS=1, pull-ups on, WDT 1:32  0xAD
;------------------------------------------------------------------------------
cfg_tbl:
        addwf   2,F             ; ADDWF PCL,F
        retlw   b'00001100'
        retlw   b'10101011'
        retlw   b'00111100'
        retlw   b'10101101'

;------------------------------------------------------------------------------
; pat_tbl: W = step (0..7) -> LED pattern ("Knight Rider" on GP0,GP1,GP4,GP5)
;------------------------------------------------------------------------------
pat_tbl:
        andlw   7
        addwf   2,F
        retlw   0x01            ; GP0
        retlw   0x02            ; GP1
        retlw   0x10            ; GP4
        retlw   0x20            ; GP5
        retlw   0x20            ; GP5
        retlw   0x10            ; GP4
        retlw   0x02            ; GP1
        retlw   0x01            ; GP0

;------------------------------------------------------------------------------
; wait_1ms: leaf delay.  2 + (4*248+3) + 2 = 999 cycles, 1001 with the CALL.
;------------------------------------------------------------------------------
wait_1ms:
        movlw   .249
        movwf   0x08
w1:     nop
        decfsz  0x08,F
        goto    w1
        retlw   0

;==============================================================================
start:
        clrwdt
        ;---- 1. clear general purpose RAM 0x07..0x1F via INDF
        movlw   0x07
        movwf   4               ; FSR = 0x07
clr_lp: clrf    0               ; INDF = 0
        incf    4,F             ; FSR++
        movf    4,W
        andlw   0x1F            ; FSR<7:5> read as 1: only the low 5 bits count
        btfss   3,2             ; Z set -> wrapped past 0x1F, done
        goto    clr_lp

        ;---- 2. profile select: GP3 low at power-up -> profile 1 (index 2)
        movlw   0
        btfss   6,3             ; GP3 high -> keep index 0
        movlw   2
        movwf   0x1F            ; profile index (raw address 0x1F)
        call    cfg_tbl         ; W = TRIS value for the profile
        tris    6               ; TRIS GPIO with a run-time W
        incf    0x1F,W
        call    cfg_tbl         ; W = OPTION value for the profile
        option                  ; OPTION with a run-time W
        clrf    6               ; all LEDs off

        ;---- 3. copy 8 patterns into the ring buffer 0x10..0x17
        movlw   0x10
        movwf   4
cp_lp:  movf    4,W
        call    pat_tbl         ; pat_tbl masks with 7 -> step 0..7
        movwf   0               ; *FSR = pattern
        incf    4,F
        btfss   4,3             ; FSR = 0x18 (bit 3 set) -> buffer full
        goto    cp_lp
        movlw   0x10
        movwf   4               ; play pointer = first slot
        bcf     3,5             ; direction flag (STATUS.PA0) = forward ...
        movf    0x1F,F          ; ... profile 1 (index 2)?
        btfss   3,2
        bsf     3,5             ; ... then start in reverse (sets PA0: no paging!)
st_rel: clrwdt
        btfss   6,3             ; wait until the power-up button is released
        goto    st_rel

        ;---- 4. playback loop
play:
        clrwdt
        movf    0,W             ; W = *FSR (current pattern)
        movwf   6               ; GPIO = pattern
        movlw   .150
        movwf   1               ; TMR0 used as a scratch loop counter
pd_lp:  clrwdt                  ; WDT may be as short as 1:8 (~144 ms nominal)
        call    wait_1ms
        decfsz  1,F             ; 150 * ~1 ms
        goto    pd_lp

        btfsc   6,3             ; button pressed (GP3 low)?
        goto    advance
        movlw   0x20
        xorwf   3,F             ; toggle STATUS bit 5 (PA0) = direction flag
rel_lp: clrwdt
        btfss   6,3             ; wait for release
        goto    rel_lp

advance:
        btfsc   3,5             ; PA0 set -> play backwards
        goto    step_back
        incf    4,F             ; FSR++
        goto    wrap
step_back:
        decf    4,F             ; FSR--
wrap:
        movf    4,W
        andlw   0x07
        iorlw   0x10            ; keep FSR inside 0x10..0x17
        movwf   4
        goto    play

        end
