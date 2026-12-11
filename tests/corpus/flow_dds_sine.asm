;==============================================================================
; flow_dds_sine.asm -- direct digital synthesis sine-wave generator
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us / instruction)
;
; Hardware
;   5-bit R-2R ladder DAC on the five output pins.  Because GP3 is
;   input-only the DAC bits are NOT contiguous in GPIO:
;       DAC bit0 = GP0, bit1 = GP1, bit2 = GP2, bit3 = GP4, bit4 = GP5
;   The sine table therefore stores values already "spread" around bit 3:
;       gpio = (level & 0x07) | ((level & 0x18) << 1)
;   GP3 <- push button to GND (weak pull-up): cycles the output frequency
;          250 Hz -> 500 Hz -> 1 kHz -> 2 kHz -> 250 Hz ...  (starts at 1 kHz)
;
; DDS engine
;   16-bit phase accumulator acc_hi:acc_lo += 16-bit tuning word every sample.
;   The top 5 bits of the accumulator (acc_hi >> 3) index a 32-entry sine
;   table.  The sample loop is ISOCHRONOUS: exactly 22 cycles per pass on
;   every path, so  fs = 1 MHz / 22 = 45454.5 Hz  and
;   f_out = fs * tuning_word / 65536   (tw = 1442 -> 1000.1 Hz)
;   A button press leaves the loop (output freezes during debounce).
;
; Control-flow features exercised
;   * 32-entry RETLW sine table (andlw 0x1F / addwf PCL,F)
;   * a RETLW table of 16-bit constants stored as interleaved hi/lo byte
;     pairs, indexed with 2*sel and 2*sel+1
;   * a tight loop whose cycle count is the whole point (isochronous)
;   * "btfss / goto $-1" wait idiom
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC
        __idlocs 0xD05E

BTN     equ     GP3

        cblock  0x07
          acc_lo                ; 0x07 phase accumulator, low byte
          acc_hi                ; 0x08 phase accumulator, high byte
          tw_lo                 ; 0x09 tuning word, low byte
          tw_hi                 ; 0x0A tuning word, high byte
          tmp                   ; 0x0B scratch (index shifting, table index)
          sel                   ; 0x0C frequency select 0..3
          dcnt                  ; 0x0D debounce inner counter
          dcnt2                 ; 0x0E debounce outer counter
        endc

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; sine_table -- W = phase (low 5 bits used) -> W = DAC code in GPIO bit layout
;   level = round(15.5 + 15.5*sin(2*pi*i/32)), spread around GP3
;------------------------------------------------------------------------------
sine_table:
        andlw   0x1F
        addwf   PCL,F
        retlw   0x20            ;  0: level 16
        retlw   0x23            ;  1: level 19
        retlw   0x25            ;  2: level 21
        retlw   0x30            ;  3: level 24
        retlw   0x32            ;  4: level 26
        retlw   0x34            ;  5: level 28
        retlw   0x36            ;  6: level 30
        retlw   0x37            ;  7: level 31
        retlw   0x37            ;  8: level 31
        retlw   0x37            ;  9: level 31
        retlw   0x36            ; 10: level 30
        retlw   0x34            ; 11: level 28
        retlw   0x32            ; 12: level 26
        retlw   0x30            ; 13: level 24
        retlw   0x25            ; 14: level 21
        retlw   0x23            ; 15: level 19
        retlw   0x20            ; 16: level 16
        retlw   0x14            ; 17: level 12
        retlw   0x12            ; 18: level 10
        retlw   0x07            ; 19: level  7
        retlw   0x05            ; 20: level  5
        retlw   0x03            ; 21: level  3
        retlw   0x01            ; 22: level  1
        retlw   0x00            ; 23: level  0
        retlw   0x00            ; 24: level  0
        retlw   0x00            ; 25: level  0
        retlw   0x01            ; 26: level  1
        retlw   0x03            ; 27: level  3
        retlw   0x05            ; 28: level  5
        retlw   0x07            ; 29: level  7
        retlw   0x12            ; 30: level 10
        retlw   0x14            ; 31: level 12

;------------------------------------------------------------------------------
; tw_table -- tuning words, big-endian byte pairs.  W = 2*sel -> high byte,
;             W = 2*sel+1 -> low byte.   tw = round(f * 65536 / 45454.5)
;------------------------------------------------------------------------------
tw_table:
        andlw   0x07
        addwf   PCL,F
        retlw   high D'360'     ; sel 0:  250 Hz  (tw 0x0168)
        retlw   low  D'360'
        retlw   high D'721'     ; sel 1:  500 Hz  (tw 0x02D1)
        retlw   low  D'721'
        retlw   high D'1442'    ; sel 2: 1000 Hz  (tw 0x05A2)
        retlw   low  D'1442'
        retlw   high D'2884'    ; sel 3: 2000 Hz  (tw 0x0B44)
        retlw   low  D'2884'

;------------------------------------------------------------------------------
; load_tw -- tw_hi:tw_lo = tuning word for frequency index 'sel'
;------------------------------------------------------------------------------
load_tw:
        bcf     STATUS,C
        rlf     sel,W           ; W = 2*sel
        movwf   tmp
        call    tw_table        ; high byte   (depth 2: main -> load_tw -> table)
        movwf   tw_hi
        incf    tmp,W           ; 2*sel + 1
        call    tw_table        ; low byte
        movwf   tw_lo
        retlw   0

;------------------------------------------------------------------------------
; debounce -- ~20 ms busy wait: 26 * (clrf + 256*3-1 + decfsz/goto 3) + ovh
;------------------------------------------------------------------------------
debounce:
        movlw   D'26'
        movwf   dcnt2
db_outer:
        clrf    dcnt            ; 0 -> 256 inner passes
db_inner:
        decfsz  dcnt,F
        goto    db_inner
        decfsz  dcnt2,F
        goto    db_outer
        retlw   0

;==============================================================================
init:
        clrf    GPIO            ; DAC = 0
        movlw   b'10001111'     ; OPTION: no wake-up, pull-ups ON (button),
        option                  ;  T0CS=0 so GP2 can be a DAC output, PSA=1
        movlw   b'00001000'     ; TRIS: GP3 input, GP0,1,2,4,5 = DAC outputs
        tris    GPIO
        clrf    acc_lo
        clrf    acc_hi
        movlw   2               ; start at 1 kHz
        movwf   sel
        call    load_tw

;==============================================================================
; sample_loop -- 22 cycles on the "button not pressed" path, every pass:
;   16-bit add           6   (btfsc/incf pair is always 2 cycles)
;   index = acc_hi>>3    4
;   call sine_table      7   (call 2, andlw 1, addwf PCL 2, retlw 2)
;   movwf GPIO           1
;   btfss (skips)        2
;   goto sample_loop     2
;------------------------------------------------------------------------------
sample_loop:
        movf    tw_lo,W         ; acc += tw  (16-bit add with carry)
        addwf   acc_lo,F
        btfsc   STATUS,C
        incf    acc_hi,F
        movf    tw_hi,W
        addwf   acc_hi,F
        rrf     acc_hi,W        ; W = acc_hi >> 3 (top bits garbage,
        movwf   tmp             ;     masked by andlw 0x1F in sine_table)
        rrf     tmp,F
        rrf     tmp,W
        call    sine_table
        movwf   GPIO            ; update the DAC
        btfss   GPIO,BTN        ; button pressed?
        goto    btn_down
        goto    sample_loop

;----- button handling (leaves the isochronous loop) ---------------------------
btn_down:
        call    debounce
        btfsc   GPIO,BTN        ; still pressed after 20 ms?
        goto    sample_loop     ; no: glitch, ignore
        incf    sel,F           ; next frequency 0..3
        movlw   0x03
        andwf   sel,F
        call    load_tw
        btfss   GPIO,BTN        ; wait for release
        goto    $-1
        call    debounce
        goto    sample_loop

        end
