;==========================================================================
; proto_uart_tx.asm  --  bit-banged UART transmitter, 9600 baud 8N1
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us per instruction cycle)
; Pins   : GP0 = TX (idle high, TTL level -> MAX232 / USB-serial RX)
;          all other pins unused (inputs)
;
; What it does:
;   After a 100 ms power-up settle delay it transmits the string
;   "Hello, PIC!\r\n" (stored as a RETLW table) and then waits ~1 second
;   before sending it again, forever.
;
; Timing:
;   One bit at 9600 baud = 104.17 us  ->  104 instruction cycles
;   (actual rate 9615 baud, +0.16 % error).  uart_putc is fully cycle
;   counted so that every edge (start, data, stop) is exactly 104 cycles
;   after the previous one, independent of the data value.
;
;   delay_w  : W = N  ->  "movlw N / call delay_w" costs 3*N + 5 cycles
;   delay_ms : W = N  ->  "movlw N / call delay_ms" costs 1000*N + 5 cycles
;
; Stack: main -> uart_putc -> delay_w  (2 levels, the hardware maximum)
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

TX_PIN  equ     0               ; GP0 is the serial output

;--------------------------------------------------------------------------
; RAM (general purpose registers start at 0x07)
;--------------------------------------------------------------------------
        cblock  0x07
            tx_byte             ; 0x07 byte being shifted out (destroyed)
            bit_cnt             ; 0x08 data-bit counter 8..1
            dly_cnt             ; 0x09 delay_w loop counter
            msg_idx             ; 0x0A index into the message table
            ms_cnt              ; 0x0B delay_ms outer counter (milliseconds)
            ms_inner            ; 0x0C delay_ms inner counter
            rep_cnt             ; 0x0D counts 250 ms chunks of the 1 s pause
        endc

;==========================================================================
; Reset: the PIC12C508A starts at 0x1FF (factory MOVLW cal value), then
; wraps to 0x000 with the calibration constant in W.
;==========================================================================
        org     0x000
reset_vec:
        movwf   OSCCAL          ; store factory oscillator calibration
        goto    main

;--------------------------------------------------------------------------
; get_msg_char: W = index (0..13)  ->  W = character, 0 = end of string
; Computed GOTO table: must live in 0x000-0x0FF because writing PCL
; clears PC bit 8.  'dt' generates one RETLW per character.
;--------------------------------------------------------------------------
get_msg_char:
        addwf   PCL,F           ; jump to entry #W
        dt      "Hello, PIC!", 0x0D, 0x0A, 0

;--------------------------------------------------------------------------
; delay_w: busy wait.  Entry W = N (1..255; 0 behaves as 256)
; Cost including the caller's "movlw N" and the CALL: 3*N + 5 cycles
;   movlw 1, call 2, movwf 1, (N-1)*3 loop, last decfsz 2, retlw 2
;--------------------------------------------------------------------------
delay_w:
        movwf   dly_cnt
dw_loop:
        decfsz  dly_cnt,F
        goto    dw_loop
        retlw   0

;--------------------------------------------------------------------------
; uart_putc: transmit W as 8N1 at 9600 baud on GP0, LSB first.
; Every bit is exactly 104 cycles long.  Returns W = 0 (RETLW).
;
; Edge timing (cycle numbers relative to the BCF that starts the start bit):
;   start bit edge  t = 0
;   data bit n edge t = 104*(n+1)   (bcf/bsf at offset 4 of each tx_loop pass)
;   stop bit edge   t = 936
;--------------------------------------------------------------------------
uart_putc:
        movwf   tx_byte         ; byte to send
        movlw   8
        movwf   bit_cnt         ; 8 data bits
        bcf     GPIO,TX_PIN     ; ---- START BIT (line low) ----
        movlw   D'31'           ; 3*31+5 = 98 cycles
        call    delay_w
        nop                     ; 98 + 1 = 99, so tx_loop starts at t=100
tx_loop:
        rrf     tx_byte,F       ; C = next data bit (LSB first)
        btfsc   STATUS,C
        goto    tx_one
        nop                     ; balance the GOTO of the '1' path
        bcf     GPIO,TX_PIN     ; data bit = 0  (offset 4)
        goto    tx_next
tx_one:
        bsf     GPIO,TX_PIN     ; data bit = 1  (offset 4)
        goto    tx_next         ; 2-cycle filler: both paths reach tx_next at offset 7
tx_next:
        movlw   D'29'           ; 3*29+5 = 92 cycles
        call    delay_w
        goto    $+1             ; 2-cycle NOP
        decfsz  bit_cnt,F       ; offset 101
        goto    tx_loop         ; loop period = 104 cycles
        ; last data bit: decfsz skipped (2 cycles), now at offset 103.
        nop                     ; pad 5 cycles so the stop bit edge is
        goto    $+1             ; 104 cycles after the last data edge
        goto    $+1
        bsf     GPIO,TX_PIN     ; ---- STOP BIT (line high) ----
        movlw   D'31'           ; hold stop level 98 cycles before returning
        call    delay_w         ; (the caller's own overhead completes the bit)
        retlw   0

;--------------------------------------------------------------------------
; delay_ms: W = number of milliseconds (1..255)
; Inner loop 249 * 4 - 1 = 995 cycles, +5 overhead = 1000 cycles per ms.
; Cost including caller's movlw + call: 1000*N + 5 cycles.
;--------------------------------------------------------------------------
delay_ms:
        movwf   ms_cnt
dms_outer:
        movlw   D'249'
        movwf   ms_inner
dms_inner:
        nop
        decfsz  ms_inner,F
        goto    dms_inner
        decfsz  ms_cnt,F
        goto    dms_outer
        retlw   0

;==========================================================================
; main program
;==========================================================================
main:
        ; OPTION: /GPWU=1 (wake-up off), /GPPU=1 (pull-ups off),
        ; T0CS=0 (TMR0 internal, GP2 usable as I/O), T0SE=1,
        ; PSA=1 (prescaler to WDT), PS=111
        movlw   b'11011111'
        option
        bsf     GPIO,TX_PIN     ; preset latch high (idle/mark) BEFORE enabling driver
        movlw   b'11111110'     ; GP0 output, everything else input
        tris    GPIO
        movlw   D'100'          ; let the receiver see 100 ms of idle line
        call    delay_ms

send_msg:
        clrf    msg_idx         ; start of string
next_char:
        movf    msg_idx,W
        call    get_msg_char    ; W = character
        iorlw   0               ; set Z if terminator
        btfsc   STATUS,Z
        goto    msg_done
        call    uart_putc       ; send it (W preserved across the IORLW)
        incf    msg_idx,F
        goto    next_char

msg_done:
        movlw   4               ; 4 x 250 ms = 1 s pause between messages
        movwf   rep_cnt
pause_loop:
        movlw   D'250'
        call    delay_ms
        decfsz  rep_cnt,F
        goto    pause_loop
        goto    send_msg

;==========================================================================
; Factory calibration word (as it appears in a read-out of a real chip)
;==========================================================================
        org     0x1FF
        movlw   0x6C            ; OSCCAL value programmed by Microchip

        end
