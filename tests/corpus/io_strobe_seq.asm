;==============================================================================
; io_strobe_seq.asm  --  4-channel emergency-light / police strobe sequencer
;
; Hardware (PIC12C508A, internal 4 MHz RC, /MCLR off):
;   GP0 -> red LED       (bit value 0x01)
;   GP1 -> blue LED      (bit value 0x02)
;   GP2 -> white LED     (bit value 0x04)   [needs T0CS=0 in OPTION]
;   GP4 -> amber LED     (bit value 0x10)
;   GP3 <- MODE push button to GND, weak pull-up enabled
;   GP5 -> unused, driven low
;
; Operation:
;   * A free-running 8-bit counter 'tick' is incremented every ~10 ms.
;   * step = (tick >> 2) & 15, i.e. the light pattern advances every 4 ticks
;     (~40 ms); one pattern is 16 steps (~640 ms) and repeats.
;   * Four patterns (mode 0..3) are stored in one 64-entry RETLW table,
;     indexed by mode*16 + step; the table byte is written straight to GPIO.
;       mode 0: police triple-flash, red then blue
;       mode 1: wig-wag  (red+amber / blue+white, 160 ms each)
;       mode 2: "Knight Rider" chase red-blue-white-amber and back
;       mode 3: all-LED double strobe
;   * The MODE button is sampled every tick into an 8-bit shift register;
;     the bit pattern xxxxx011 (released, then pressed for 2 consecutive
;     samples) is a debounced press: mode = (mode+1) & 3 and the pattern
;     restarts at step 0 (tick cleared).
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF

;------------------------------------------------------------------------------
; RAM
;------------------------------------------------------------------------------
ms_cnt      equ     0x07        ; delay_ms outer counter
dly         equ     0x08        ; delay_ms inner counter
tick        equ     0x09        ; free running 10 ms counter
mode        equ     0x0A        ; selected pattern 0..3
btn_hist    equ     0x0B        ; button sample history, bit0 = newest
tmp         equ     0x0C        ; scratch

BTN         equ     GP3

        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; pattern_lookup -- W = mode*16 + step (0..63) -> W = GPIO pattern.
; Lives below 0x100 because ADDWF PCL,F clears PC bit 8.
;------------------------------------------------------------------------------
pattern_lookup:
        andlw   0x3F
        addwf   PCL, F
        ; --- mode 0: police triple flash (red x3, blue x3) -----------------
        retlw   0x01
        retlw   0x00
        retlw   0x01
        retlw   0x00
        retlw   0x01
        retlw   0x00
        retlw   0x00
        retlw   0x00
        retlw   0x02
        retlw   0x00
        retlw   0x02
        retlw   0x00
        retlw   0x02
        retlw   0x00
        retlw   0x00
        retlw   0x00
        ; --- mode 1: wig-wag (red+amber / blue+white) -----------------------
        retlw   0x11
        retlw   0x11
        retlw   0x11
        retlw   0x11
        retlw   0x06
        retlw   0x06
        retlw   0x06
        retlw   0x06
        retlw   0x11
        retlw   0x11
        retlw   0x11
        retlw   0x11
        retlw   0x06
        retlw   0x06
        retlw   0x06
        retlw   0x06
        ; --- mode 2: chase R-B-W-A-W-B-R-off ---------------------------------
        retlw   0x01
        retlw   0x02
        retlw   0x04
        retlw   0x10
        retlw   0x04
        retlw   0x02
        retlw   0x01
        retlw   0x00
        retlw   0x01
        retlw   0x02
        retlw   0x04
        retlw   0x10
        retlw   0x04
        retlw   0x02
        retlw   0x01
        retlw   0x00
        ; --- mode 3: all-LED double strobe -----------------------------------
        retlw   0x17
        retlw   0x00
        retlw   0x17
        retlw   0x00
        retlw   0x00
        retlw   0x00
        retlw   0x00
        retlw   0x00
        retlw   0x17
        retlw   0x00
        retlw   0x17
        retlw   0x00
        retlw   0x00
        retlw   0x00
        retlw   0x00
        retlw   0x00

;------------------------------------------------------------------------------
; delay_ms -- W = milliseconds.  Inner loop padded with "goto $+1",
; 5 cycles per pass: per ms 2 + 199*5-1 + 3 = 999 cycles.
; total = 999*W + 2 cycles (+2 for the CALL).
;------------------------------------------------------------------------------
delay_ms:
        movwf   ms_cnt
dm_lp:
        movlw   D'199'
        movwf   dly
dm_in:
        goto    $+1
        decfsz  dly, f
        goto    dm_in
        decfsz  ms_cnt, f
        goto    dm_lp
        retlw   0

;------------------------------------------------------------------------------
; check_button -- shift-register debounce of the MODE button on GP3.
;------------------------------------------------------------------------------
check_button:
        bcf     STATUS, C
        btfss   GPIO, BTN           ; GP3 low = pressed
        bsf     STATUS, C           ; C = 1 when pressed
        rlf     btn_hist, f         ; shift sample in at bit 0
        movf    btn_hist, W
        andlw   0x07                ; look at the last 3 samples
        xorlw   b'011'              ; released, pressed, pressed?
        btfss   STATUS, Z
        retlw   0                   ; no new press
        incf    mode, f             ; next pattern, wrap 0..3
        movlw   0x03
        andwf   mode, f
        clrf    tick                ; restart sequence at step 0
        retlw   1                   ; W=1: mode changed

;------------------------------------------------------------------------------
; Initialisation
;------------------------------------------------------------------------------
init:
        movlw   b'10011111'         ; /GPPU=0 pull-ups on, T0CS=0 (GP2 = I/O)
        option
        clrf    GPIO
        movlw   b'00001000'         ; GP3 input, all others outputs
        tris    GPIO
        clrf    tick
        clrf    mode
        clrf    btn_hist

;------------------------------------------------------------------------------
; Main loop, one pass per ~10 ms tick
;------------------------------------------------------------------------------
main_loop:
        movlw   D'10'
        call    delay_ms
        incf    tick, f
        call    check_button

        rrf     tick, W             ; step = (tick >> 2) & 0x0F
        movwf   tmp
        rrf     tmp, W
        andlw   0x0F
        movwf   tmp
        swapf   mode, W             ; W = mode * 16
        andlw   0x30
        iorwf   tmp, W              ; index = mode*16 + step
        call    pattern_lookup
        movwf   GPIO                ; drive the four lamps
        goto    main_loop

        org     0x1FF
        movlw   0xA4                ; factory OSCCAL value

        end
