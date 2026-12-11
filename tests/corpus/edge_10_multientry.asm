;==============================================================================
; edge_10_multientry.asm  --  Morse "fox hunt" beacon built from subroutines
;                              with several entry points that fall through
;                              into each other
;
; Category : edge  (config group 10: internal RC, WDT OFF, CP OFF, MCLRE ON;
;                   chip-dump OSCCAL word at 0x1FF)
;
; Hardware : internal 4 MHz RC -> 1 us per cycle
;            GP0 = transmitter key / LED (active high)
;            GP1 = active buzzer (self-oscillating, on while keyed)
;            GP3 = /MCLR
;
; Operation: repeats forever:
;     2 s carrier (long tone for direction finding),
;     "CQ DE PICKY" in Morse at 12 WPM (1 unit = 100 ms),
;     3 s pause.
;   The message is stored pre-encoded: byte = (pattern << 3) | length,
;   pattern bit 0 = first element, 1 = dah; 0x00 = word space; 0xFF = end.
;
; Multi-entry routines (all of them return with RETLW 0, W ignored):
;   dah   -> W=3, GOTO tone
;   dit   -> W=1, falls through into tone
;   tone  -> key W units, then FALLS THROUGH into gap1
;   gap1  -> W=1, falls through into gapw
;   gapw  -> W units of silence, RETLW
;   delay_100ms -> W=100, falls through into delay_ms
;   delay_ms    -> W milliseconds (exact: 1000*W + 4 cycles incl. call)
; Maximum stack depth is exactly 2: main -> dit/dah/tone/gapw -> delay_100ms.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_ON  ; = 0xFFA

;------------------------------------------------------------------ RAM
msg_idx equ     0x07            ; index into the message table
chcode  equ     0x08            ; current character code (shifted while sending)
elems   equ     0x09            ; elements left in the current character
units   equ     0x0A            ; units left in the current tone / gap
ms_cnt  equ     0x0B            ; delay_ms outer counter
us_cnt  equ     0x0C            ; delay_ms inner counter

KEY     equ     GP0
BUZ     equ     GP1

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; msg_char: W = index -> encoded character.  Index NOT masked; the table is
; terminated by 0xFF which the caller checks.  12 entries.
;------------------------------------------------------------------------------
msg_char:
        addwf   PCL,F
        retlw   0x2C            ; C  -.-.
        retlw   0x5C            ; Q  --.-
        retlw   0x00            ; word space
        retlw   0x0B            ; D  -..
        retlw   0x01            ; E  .
        retlw   0x00            ; word space
        retlw   0x34            ; P  .--.
        retlw   0x02            ; I  ..
        retlw   0x2C            ; C  -.-.
        retlw   0x2B            ; K  -.-
        retlw   0x6C            ; Y  -.--
        retlw   0xFF            ; end of message

;------------------------------------------------------------------------------
; Element generator with five entry points.
;------------------------------------------------------------------------------
dah:                            ; ENTRY: dash = 3 units key-down + 1 unit gap
        movlw   3
        goto    tone
dit:                            ; ENTRY: dot = 1 unit key-down + 1 unit gap
        movlw   1               ;   (falls through into tone)
tone:                           ; ENTRY: W units key-down + 1 unit gap
        movwf   units
        bsf     GPIO,KEY
        bsf     GPIO,BUZ
tn_lp:  call    delay_100ms
        decfsz  units,F
        goto    tn_lp
        bcf     GPIO,KEY
        bcf     GPIO,BUZ
                                ;   (falls through into gap1)
gap1:                           ; ENTRY: 1 unit of silence
        movlw   1               ;   (falls through into gapw)
gapw:                           ; ENTRY: W units of silence
        movwf   units
gp_lp:  call    delay_100ms
        decfsz  units,F
        goto    gp_lp
        retlw   0

;------------------------------------------------------------------------------
; Delay with two entry points (leaf routine).
;   delay_ms   : W ms.  1 ms = 2 + 995 + 3 = 1000 cycles per outer pass (last
;                pass 999).  Incl. CALL/RETLW: 1000*W + 4 cycles (W=0 -> 256 ms)
;   delay_100ms: W = 100 then falls through: 100005 cycles incl. CALL/RETLW
;------------------------------------------------------------------------------
delay_100ms:
        movlw   .100            ;   (falls through into delay_ms)
delay_ms:
        movwf   ms_cnt
dm_outer:
        movlw   .249
        movwf   us_cnt
dm_inner:
        nop                     ; 4 cycles per inner pass
        decfsz  us_cnt,F
        goto    dm_inner
        decfsz  ms_cnt,F
        goto    dm_outer
        retlw   0

;==============================================================================
init:
        movlw   b'11011111'     ; OPTION: no wake-up, no pull-ups, T0CS=0,
        option                  ; PSA=1, PS=111
        clrf    GPIO
        movlw   b'00111100'     ; GP0, GP1 outputs
        tris    GPIO
        movlw   .50
        call    delay_ms        ; 50 ms power-up settling (second entry point)

main:
        movlw   .20             ; 2 s carrier for direction finding
        call    tone            ; (third entry point of the element generator)
        clrf    msg_idx
next_char:
        movf    msg_idx,W
        call    msg_char
        movwf   chcode
        incf    msg_idx,F
        xorlw   0xFF            ; end marker?
        btfsc   STATUS,Z
        goto    msg_end
        movf    chcode,W        ; 0 = word space
        btfsc   STATUS,Z
        goto    word_space
        andlw   0x07            ; number of elements
        movwf   elems
el_loop:
        btfss   chcode,3        ; current element: bit 3 (0 = dit, 1 = dah)
        call    dit
        btfsc   chcode,3
        call    dah
        rrf     chcode,F        ; next element into bit 3
        decfsz  elems,F
        goto    el_loop
        movlw   2               ; element gap (1) + 2 = 3-unit letter gap
        call    gapw
        goto    next_char
word_space:
        movlw   4               ; letter gap (3) + 4 = 7-unit word gap
        call    gapw
        goto    next_char
msg_end:
        movlw   .30             ; 3 s pause before repeating
        call    gapw
        goto    main

        org     0x1FF
        movlw   0x2E            ; factory OSCCAL value (chip dump)

        end
