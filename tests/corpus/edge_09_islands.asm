;==============================================================================
; edge_09_islands.asm  --  button press counter with 9600 baud serial output,
;                          laid out as separate code islands separated by
;                          unprogrammed (0xFFF) gaps
;
; Category : edge  (config group 9: XT oscillator, WDT OFF, CP OFF, MCLRE OFF;
;                   NOT a chip dump: 0x1FF is left unprogrammed)
;
; Hardware : 4.000 MHz crystal on GP4/GP5 (XT) -> 1 us per cycle
;            GP0 = serial TX, 9600 baud 8N1, idle high (bit-banged, 104 cycles
;                  per bit = 9615 baud, +0.16 %)
;            GP1 = LED, toggles on every counted press
;            GP3 = push button to GND (weak pull-up; MCLRE off)
;
; Operation: at reset prints "R\r\n".  Every debounced press of GP3 increments
;   an 8-bit counter, toggles the LED and prints "N" + two hex digits + CR LF,
;   e.g. "N0A\r\n".
;
; Memory map (gaps are NOT programmed, i.e. read back as 0xFFF = XORLW 0xFF):
;   island A 0x000..0x007  reset / init, GOTO main (into island D)
;   island B 0x020..0x045  uart_tx, send_crlf, send_hex, delay_20ms
;   island C 0x080..0x091  hex_digit RETLW table (ADDWF PCL,F at 0x081)
;   island D 0x100..0x114  main loop (upper half: GOTO-only)
;   island E 0x180..0x182  selftest: DEAD CODE, never referenced (bring-up
;                          leftover that streams 'U' forever)
;   0x1FF                  not present in this image (assembler output, not a
;                          read-back of a real chip, so no OSCCAL MOVLW)
;
; Tricky points:
;   * BCF STATUS,PA0 before the GOTO to 0x100 is a 16C5x paging habit with no
;     effect on the single-page 12C508A; GOTO reaches 0x100 directly.
;   * send_crlf ends in a GOTO uart_tx (tail call): uart_tx's RETLW returns to
;     send_crlf's caller.
;   * the selftest island has no references and must be reported as
;     unreachable, not as a function.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _XT_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF    ; = 0xFE9

;------------------------------------------------------------------ RAM
tx_byte equ     0x07            ; shift register for uart_tx
bit_cnt equ     0x08            ; bits left (start + 8 data + stop = 10)
dly     equ     0x09            ; bit delay counter
hex_tmp equ     0x0A            ; byte being printed by send_hex
presses equ     0x0B            ; press counter
d1      equ     0x0C            ; delay_20ms counters
d2      equ     0x0D

TX      equ     GP0
LED     equ     GP1
BTN     equ     GP3

;==============================================================================
; island A: reset
;==============================================================================
        org     0x000
reset:
        movlw   b'10011111'     ; OPTION: /GPWU=1, /GPPU=0 (pull-up on GP3),
        option                  ; T0CS=0, T0SE=1, PSA=1, PS=111
        movlw   1<<TX
        movwf   GPIO            ; TX idle (high) BEFORE the pin becomes an output
        movlw   b'00111100'     ; GP0 (TX), GP1 (LED) outputs
        tris    GPIO
        bcf     STATUS,PA0      ; "page 0" -- no effect on the 12C508A
        goto    main            ; -> island D

;==============================================================================
; island B: serial output + delay
;==============================================================================
        org     0x020
;------------------------------------------------------------------------------
; uart_tx: W = byte, sent LSB first as 8N1 on GP0.
;   104 cycles per bit (output section is a constant 4 cycles either way).
;   Incl. CALL/RETLW: 1047 cycles (stop bit time continues after return).
;------------------------------------------------------------------------------
uart_tx:
        movwf   tx_byte
        movlw   .10             ; start + 8 data + stop
        movwf   bit_cnt
        bcf     STATUS,C        ; first bit sent = start bit (0)
tx_bit:
        btfss   STATUS,C        ; drive GP0 = C (constant 4 cycles)
        bcf     GPIO,TX
        btfsc   STATUS,C
        bsf     GPIO,TX
        movlw   .31             ; 3*31-1 = 92 cycle delay
        movwf   dly
tx_dly: decfsz  dly,F
        goto    tx_dly
        nop                     ; trim to exactly 104 cycles per bit
        bsf     STATUS,C        ; a 1 is shifted in -> becomes the stop bit
        rrf     tx_byte,F       ; C = next data bit (LSB first)
        decfsz  bit_cnt,F
        goto    tx_bit
        retlw   0

;------------------------------------------------------------------------------
; send_crlf: sends 0x0D 0x0A.  Second character via TAIL CALL (goto uart_tx).
;------------------------------------------------------------------------------
send_crlf:
        movlw   0x0D
        call    uart_tx
        movlw   0x0A
        goto    uart_tx         ; uart_tx's RETLW returns to our caller

;------------------------------------------------------------------------------
; send_hex: W = byte -> two ASCII hex digits, high nibble first
;------------------------------------------------------------------------------
send_hex:
        movwf   hex_tmp
        swapf   hex_tmp,W       ; high nibble first
        call    hex_digit       ; (island C)
        call    uart_tx
        movf    hex_tmp,W
        call    hex_digit
        call    uart_tx
        retlw   0

;------------------------------------------------------------------------------
; delay_20ms: 26 passes: 25*771 + 770 + 2 + 2 + 2 = 20051 cycles incl. call
;------------------------------------------------------------------------------
delay_20ms:
        movlw   .26
        movwf   d1
dl_o:   clrf    d2
dl_i:   decfsz  d2,F
        goto    dl_i
        decfsz  d1,F
        goto    dl_o
        retlw   0

;==============================================================================
; island C: hex digit table
;==============================================================================
        org     0x080
hex_digit:                      ; W = nibble (upper bits ignored) -> ASCII
        andlw   0x0F
        addwf   PCL,F
        dt      "0123456789ABCDEF"

;==============================================================================
; island D: main program (upper half -> reachable only by GOTO)
;==============================================================================
        org     0x100
main:
        clrf    presses
        movlw   'R'             ; reset banner "R\r\n"
        call    uart_tx
        call    send_crlf
wait_press:
        btfsc   GPIO,BTN        ; idle high; pressed = low
        goto    wait_press
        call    delay_20ms      ; debounce
        btfsc   GPIO,BTN        ; still pressed?
        goto    wait_press      ;   no: it was a glitch
        incf    presses,F
        movlw   1<<LED
        xorwf   GPIO,F          ; toggle LED
        movlw   'N'
        call    uart_tx
        movf    presses,W
        call    send_hex        ; two hex digits
        call    send_crlf
wait_release:
        btfss   GPIO,BTN
        goto    wait_release
        call    delay_20ms      ; release debounce
        goto    wait_press

;==============================================================================
; island E: bring-up self test, left in the image but NEVER referenced
;==============================================================================
        org     0x180
selftest:
        movlw   'U'             ; 0x55: alternating bits, handy for a scope
        call    uart_tx
        goto    selftest

        end
