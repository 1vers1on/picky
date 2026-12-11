;==============================================================================
; flow_morse_beacon.asm -- Morse code beacon ("CQ CQ DE PIC K", repeating)
;
; Target : PIC12C508A, 4 MHz CRYSTAL (XT oscillator, 1 us per instruction)
;          GP4/GP5 are used by the crystal (OSC2/OSC1), so only GP0-GP3 exist.
;          The internal-RC calibration value is NOT used, so there is no
;          "movwf OSCCAL" at 0x000 - the first instruction is a GOTO.
;
; Hardware
;   GP0 -> keying LED (on while an element is sent)
;   GP1 -> piezo transducer (1 kHz square wave while keyed)
;   GP2    unused input
;   GP3 <- speed jumper to GND (weak pull-up): open = 12 WPM (100 ms dit),
;          fitted = 20 WPM (60 ms dit).  Read once at power-up.
;
; Morse timing: dit = 1 unit, dah = 3 units, 1 unit between elements,
;               3 units between letters, 7 units between words,
;               30 units of silence before the message repeats.
;
; Data structures
;   msg_table   : RETLW string "CQ CQ DE PIC K" terminated by RETLW 0,
;                 indexed by msg_idx (no masking - the terminator ends it)
;   morse_table : 26 RETLW entries for 'A'..'Z'.  Each byte holds the
;                 elements MSB first (0 = dit, 1 = dah) followed by a single
;                 1 "end marker" bit and zero padding.  E.g. 'A' (.-) =
;                 0 1 1 00000 = 0x60.  The byte is shifted left until only the
;                 marker remains (== 0x80).
;
; Control-flow features exercised
;   * two RETLW tables chained: string table -> char -> Morse pattern table
;   * table index range-checked with SUBWF/carry before the call
;   * key_units FALLS THROUGH into gap_units (two functions, shared tail;
;     gap_units is also CALLed directly)
;   * exact 1 kHz tone loop (500 cycles per half period)
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _XT_OSC

LED     equ     GP0
PIEZO   equ     GP1
JUMPER  equ     GP3

        cblock  0x07
          msg_idx               ; 0x07 index into msg_table
          ch                    ; 0x08 current ASCII character
          code                  ; 0x09 Morse pattern being shifted (also temp index)
          units                 ; 0x0A unit counter (key_units / gap_units)
          halves                ; 0x0B tone half-period counter
          dcnt                  ; 0x0C inner delay counter
          dms                   ; 0x0D millisecond counter (delay_ms)
          unit_ms               ; 0x0E dit length in ms (100 or 60)
          unit_halves           ; 0x0F 500us tone half-periods per dit (200 or 120)
        endc

;==============================================================================
        org     0x000
        goto    init            ; crystal clock: OSCCAL value ignored

;------------------------------------------------------------------------------
; msg_table -- W = index -> W = ASCII character, 0 = end of message
;------------------------------------------------------------------------------
msg_table:
        addwf   PCL,F
        dt      "CQ CQ DE PIC K", 0

;------------------------------------------------------------------------------
; morse_table -- W = letter index 0..25 ('A'..'Z') -> W = Morse pattern
;------------------------------------------------------------------------------
morse_table:
        addwf   PCL,F
        retlw   b'01100000'     ; A  .-
        retlw   b'10001000'     ; B  -...
        retlw   b'10101000'     ; C  -.-.
        retlw   b'10010000'     ; D  -..
        retlw   b'01000000'     ; E  .
        retlw   b'00101000'     ; F  ..-.
        retlw   b'11010000'     ; G  --.
        retlw   b'00001000'     ; H  ....
        retlw   b'00100000'     ; I  ..
        retlw   b'01111000'     ; J  .---
        retlw   b'10110000'     ; K  -.-
        retlw   b'01001000'     ; L  .-..
        retlw   b'11100000'     ; M  --
        retlw   b'10100000'     ; N  -.
        retlw   b'11110000'     ; O  ---
        retlw   b'01101000'     ; P  .--.
        retlw   b'11011000'     ; Q  --.-
        retlw   b'01010000'     ; R  .-.
        retlw   b'00010000'     ; S  ...
        retlw   b'11000000'     ; T  -
        retlw   b'00110000'     ; U  ..-
        retlw   b'00011000'     ; V  ...-
        retlw   b'01110000'     ; W  .--
        retlw   b'10011000'     ; X  -..-
        retlw   b'10111000'     ; Y  -.--
        retlw   b'11001000'     ; Z  --..

;------------------------------------------------------------------------------
; delay_ms -- W milliseconds (exactly 1000*W + 2 cycles excluding the CALL)
;------------------------------------------------------------------------------
delay_ms:
        movwf   dms
dms_outer:
        movlw   D'249'
        movwf   dcnt
dms_inner:
        nop
        decfsz  dcnt,F
        goto    dms_inner
        decfsz  dms,F
        goto    dms_outer
        retlw   0

;------------------------------------------------------------------------------
; key_units -- key the transmitter for W units, then 1 unit of silence.
;   LED on + 1 kHz tone on GP1 (500-cycle half period, exact):
;     movlw+xorwf+movlw+movwf (4) + 3*164-1 (491) + goto $+1 (2)
;     + decfsz+goto (3) = 500 cycles
;   Falls through into gap_units with W = 1.
;------------------------------------------------------------------------------
key_units:
        movwf   units
        bsf     GPIO,LED
ku_unit:
        movf    unit_halves,W   ; half periods per unit (200 -> 100 ms)
        movwf   halves
ku_half:
        movlw   1<<PIEZO
        xorwf   GPIO,F          ; toggle piezo
        movlw   D'164'
        movwf   dcnt
ku_wait:
        decfsz  dcnt,F
        goto    ku_wait
        goto    $+1             ; 2-cycle pad
        decfsz  halves,F
        goto    ku_half
        decfsz  units,F
        goto    ku_unit
        bcf     GPIO,LED        ; key up
        bcf     GPIO,PIEZO
        movlw   1               ; one unit inter-element gap ...
                                ; ... FALL THROUGH into gap_units
;------------------------------------------------------------------------------
; gap_units -- W units of silence (W * unit_ms milliseconds)
;------------------------------------------------------------------------------
gap_units:
        movwf   units
gu_loop:
        movf    unit_ms,W
        call    delay_ms        ; depth 2 (main -> gap_units/key_units -> delay_ms)
        decfsz  units,F
        goto    gu_loop
        retlw   0

;==============================================================================
init:
        clrf    GPIO
        movlw   b'10111111'     ; OPTION: no wake-up, pull-ups ON (GP3 jumper),
        option                  ;  T0CS=1 (TMR0 unused), PSA=1, PS=111
        movlw   b'00111100'     ; TRIS: GP0, GP1 outputs; GP2, GP3 inputs
        tris    GPIO
        movlw   D'100'          ; default 12 WPM: 100 ms dit
        movwf   unit_ms
        movlw   D'200'
        movwf   unit_halves
        btfsc   GPIO,JUMPER     ; jumper fitted (GP3 low)?
        goto    restart         ; no -> keep 12 WPM
        movlw   D'60'           ; yes -> 20 WPM: 60 ms dit
        movwf   unit_ms
        movlw   D'120'
        movwf   unit_halves

;==============================================================================
restart:
        clrf    msg_idx         ; start of message
next_char:
        movf    msg_idx,W
        call    msg_table       ; W = next character
        movwf   ch
        movf    ch,F            ; end-of-string (0)?
        btfsc   STATUS,Z
        goto    msg_end
        incf    msg_idx,F
        movf    ch,W
        xorlw   ' '             ; word space?
        btfsc   STATUS,Z
        goto    word_space
        ; ---- letter: range check 'A'..'Z' then look up its pattern ----
        movlw   'A'
        subwf   ch,W            ; W = ch - 'A' ; C=0 (borrow) if ch < 'A'
        btfss   STATUS,C
        goto    next_char       ; below 'A': ignore
        movwf   code            ; code = letter index
        movlw   D'26'
        subwf   code,W          ; index - 26 ; C=1 if index >= 26
        btfsc   STATUS,C
        goto    next_char       ; above 'Z': ignore
        movf    code,W
        call    morse_table
        movwf   code            ; code = Morse pattern
elem_loop:
        movf    code,W
        xorlw   0x80            ; only the end marker left?
        btfsc   STATUS,Z
        goto    char_done
        bcf     STATUS,C
        rlf     code,F          ; next element -> Carry (1 = dah)
        movlw   1               ; dit: 1 unit
        btfsc   STATUS,C
        movlw   3               ; dah: 3 units
        call    key_units       ; send element + 1 unit gap
        goto    elem_loop
char_done:
        movlw   2               ; +2 => 3-unit gap between letters
        call    gap_units
        goto    next_char
word_space:
        movlw   4               ; +4 after the 3-unit letter gap => 7 units
        call    gap_units
        goto    next_char
msg_end:
        movlw   D'30'           ; long pause, then repeat the message
        call    gap_units
        goto    restart

        end
