;==============================================================================
; flow_highpage_main.asm -- 5-LED pattern player whose main program lives in
;                           the UPPER half of program memory (0x100-0x1FE).
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us / instruction)
;
; Hardware
;   LED1..LED5 on GP0, GP1, GP2, GP4, GP5 (active high)
;   GP3 <- MODE push button to GND (weak pull-up)
;
; Behaviour
;   Every ~120 ms a new frame is shown.  The MODE button (edge detected,
;   sampled once per frame) cycles through four effects:
;     0  bar graph fill/empty   (bar_table)
;     1  "Knight Rider" scanner (scan_table)
;     2  all LEDs blinking      (computed, no table)
;     3  pseudo-random sparkle  (8-bit Galois LFSR, taps 0xB8)
;
; Why the odd layout?  (this is the point of the test)
;   * CALL can only reach 0x000-0x0FF and any write to PCL clears PC bit 8.
;     So every subroutine, every RETLW table and every target of the
;     computed jump sits in 0x000-0x0FF, while init/main_loop live at 0x100+.
;   * The three tables are packed so that the LAST table entry is at 0x0FF.
;   * Mode dispatch: mode_vector (RETLW table) returns the LOW BYTE of the
;     handler address, and main does "movwf PCL" -> jump to 0x0xx.  Handler
;     addresses therefore only appear as RETLW literals, never as GOTO/CALL
;     operands; a disassembler has to treat those literals as code pointers.
;   * Handlers are entered by a jump and leave with "goto show" back into the
;     upper half (no call/return involved).
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

BTN     equ     GP3
ALL_LED equ     b'00110111'     ; GP0,1,2,4,5
F_HELD  equ     0               ; flags bit: button was down last frame

        cblock  0x07
          mode                  ; 0x07 current effect 0..3
          step                  ; 0x08 frame counter / pattern index
          out                   ; 0x09 shadow of the LED port
          lfsr                  ; 0x0A pseudo-random generator state
          flags                 ; 0x0B bit0 = button held
          dms                   ; 0x0C delay_ms counter
        endc

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init            ; main code is in the upper half

;------------------------------------------------------------------------------
; delay_ms -- W milliseconds using TMR0 (prescaler 1:4 -> 250 counts = 1 ms)
;   Approximate: clearing TMR0 also clears the prescaler and costs 2 counts.
;------------------------------------------------------------------------------
delay_ms:
        movwf   dms
dm_next:
        clrf    TMR0
dm_wait:
        movlw   D'250'
        subwf   TMR0,W          ; C = (TMR0 >= 250)
        btfss   STATUS,C
        goto    dm_wait
        decfsz  dms,F
        goto    dm_next
        retlw   0

;------------------------------------------------------------------------------
; Mode handlers.  Reached ONLY through "movwf PCL" in main_loop.
; Each one computes the new LED pattern in W and jumps to 'show' (0x1xx).
;------------------------------------------------------------------------------
h_bar:                          ; mode 0
        movf    step,W
        call    bar_table
        goto    show

h_scan:                         ; mode 1
        movf    step,W
        call    scan_table
        goto    show

h_blink:                        ; mode 2: on for one frame, off for the next
        movlw   0
        btfsc   step,0
        movlw   ALL_LED
        goto    show

h_random:                       ; mode 3: Galois LFSR x^8+x^6+x^5+x^4+1
        bcf     STATUS,C
        rrf     lfsr,F          ; shift right, old bit0 -> C
        movlw   0xB8
        btfsc   STATUS,C
        xorwf   lfsr,F          ; apply taps when a 1 fell out
        movf    lfsr,W
        andlw   ALL_LED         ; never drive the GP3 position
        goto    show

;==============================================================================
; Tables packed against the end of the lower half: last entry is at 0x0FF.
;==============================================================================
        org     0x0E6

;----- mode_vector: W = mode -> W = low byte of handler address --------------
mode_vector:
        andlw   0x03
        addwf   PCL,F
        retlw   low h_bar
        retlw   low h_scan
        retlw   low h_blink
        retlw   low h_random

;----- bar_table: bar graph fills up then empties from the bottom -------------
bar_table:
        andlw   0x07
        addwf   PCL,F
        retlw   b'00000001'
        retlw   b'00000011'
        retlw   b'00000111'
        retlw   b'00010111'
        retlw   b'00110111'
        retlw   b'00110110'
        retlw   b'00110100'
        retlw   b'00110000'

;----- scan_table: single LED sweeping back and forth -------------------------
scan_table:
        andlw   0x07
        addwf   PCL,F
        retlw   b'00000001'
        retlw   b'00000010'
        retlw   b'00000100'
        retlw   b'00010000'
        retlw   b'00100000'
        retlw   b'00010000'
        retlw   b'00000100'
        retlw   b'00000010'     ; <- this is address 0x0FF

;==============================================================================
; Upper half: initialisation and main loop
;==============================================================================
        org     0x100
init:
        clrf    GPIO
        movlw   b'10000001'     ; OPTION: no wake-up, pull-ups ON (GP3),
        option                  ;  T0CS=0 (GP2 = output), PSA=0 -> TMR0, 1:4
        movlw   b'00001000'     ; TRIS: GP3 input, LEDs outputs
        tris    GPIO
        clrf    mode
        clrf    step
        clrf    flags
        movlw   0x5A            ; any non-zero LFSR seed
        movwf   lfsr

main_loop:
        movf    mode,W
        call    mode_vector     ; W = handler address (low byte)
        movwf   PCL             ; computed jump into the lower half

show:                           ; W = LED pattern from the handler
        movwf   out
        movwf   GPIO
        incf    step,F          ; next frame
        movlw   D'120'
        call    delay_ms        ; frame time ~120 ms
        ; ---- MODE button: act on the press edge only ----
        btfsc   GPIO,BTN
        goto    btn_up
        btfsc   flags,F_HELD    ; still held from last frame?
        goto    main_loop
        bsf     flags,F_HELD
        incf    mode,F          ; next effect (mode_vector masks to 0..3)
        clrf    step            ; restart the pattern
        goto    main_loop
btn_up:
        bcf     flags,F_HELD
        goto    main_loop

;==============================================================================
        org     0x1FF
        movlw   0x8C            ; factory OSCCAL value

        end
