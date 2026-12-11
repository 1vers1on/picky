;==========================================================================
; proto_uart_rx_echo.asm  --  software UART receiver + echo, 9600 8N1
;
; Target : PIC12C508A @ 4 MHz internal RC, MCLR disabled (GP3 = input)
; Pins   : GP3 = RX  (input-only pin, idle high, from MAX232/USB-serial TX)
;          GP0 = TX  (idle high)
;          GP1 = activity LED, toggles on every received character
;          GP2 = "command" LED: '1' turns it on, '0' turns it off
;
; Behaviour:
;   * prints '>' once at power-up
;   * waits for a start bit (falling edge on GP3), re-checks it in the
;     middle of the start bit (glitch filter), then samples the 8 data bits
;     at the centre of each bit cell (104 cycles apart) and checks the
;     stop bit.
;   * lower-case letters 'a'..'z' are converted to upper case, then the
;     byte is echoed on GP0.  A received CR is echoed as CR LF.
;   * framing error (stop bit low): sends '?' and waits for the line to
;     return to idle before listening again.
;   * half duplex: while echoing, the receiver is deaf (characters must be
;     separated by at least one character time).
;
; Stack: main -> uart_getc/uart_putc -> delay_w   (2 levels)
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

TX_PIN  equ     0
ACT_LED equ     1
CMD_LED equ     2
RX_PIN  equ     3

FERR    equ     0               ; flags bit: framing error on last byte

        cblock  0x07
            tx_byte             ; 0x07 uart_putc shift register
            rx_byte             ; 0x08 uart_getc result
            bit_cnt             ; 0x09 bit counter (shared by rx and tx)
            dly_cnt             ; 0x0A delay_w counter
            flags               ; 0x0B bit0 = FERR
        endc

        org     0x000
        movwf   OSCCAL          ; factory calibration from 0x1FF
        goto    main

;--------------------------------------------------------------------------
; delay_w:  "movlw N / call delay_w" = 3*N + 5 cycles  (N = 1..255)
;--------------------------------------------------------------------------
delay_w:
        movwf   dly_cnt
dw_loop:
        decfsz  dly_cnt,F
        goto    dw_loop
        retlw   0

;--------------------------------------------------------------------------
; uart_getc: wait (forever) for a byte on GP3.
;   out: rx_byte = received byte, flags.FERR = 1 if the stop bit was low
;
; T = cycle in which the polling BTFSC sees the line low (0..2 cycles
; after the real falling edge, the poll loop is 3 cycles long).
;   start-bit check  at T+52  (~ middle of start bit)
;   data bit n       at T+52+104*(n+1), n = 0..7
;   stop bit         at T+52+936
;--------------------------------------------------------------------------
uart_getc:
rx_wait:
        btfsc   GPIO,RX_PIN     ; T: wait for line to go low (start bit)
        goto    rx_wait
        movlw   D'15'           ; T+2 : 3*15+5 = 50 cycles
        call    delay_w
        btfsc   GPIO,RX_PIN     ; T+52: still low?  (S = this cycle)
        goto    rx_wait         ; no -> it was a glitch, keep waiting
        movlw   8               ; S+2
        movwf   bit_cnt         ; S+3
        goto    $+1             ; S+4  (2-cycle pad)
rx_bit:                         ; S+6 first pass, period 104
        movlw   D'30'           ; 3*30+5 = 95
        call    delay_w
        goto    $+1             ; +2  -> offset 97
        bcf     STATUS,C        ; offset 97
        btfsc   GPIO,RX_PIN     ; offset 98 = S+104*(n+1): sample data bit
        bsf     STATUS,C
        rrf     rx_byte,F       ; shift in from the top: LSB arrives first
        decfsz  bit_cnt,F
        goto    rx_bit
        ; after the 8th bit: S+837
        movlw   D'31'           ; 3*31+5 = 98 -> S+935
        call    delay_w
        bcf     flags,FERR      ; S+935
        btfss   GPIO,RX_PIN     ; S+936: middle of stop bit, must be high
        bsf     flags,FERR      ; stop bit low -> framing error / break
        retlw   0

;--------------------------------------------------------------------------
; uart_putc: send W on GP0, 8N1 9600 baud, 104 cycles per bit (jitter-free)
;--------------------------------------------------------------------------
uart_putc:
        movwf   tx_byte
        movlw   8
        movwf   bit_cnt
        bcf     GPIO,TX_PIN     ; start bit
        movlw   D'31'           ; 98
        call    delay_w
        nop                     ; 99
tx_loop:
        rrf     tx_byte,F
        btfsc   STATUS,C
        goto    tx_one
        nop
        bcf     GPIO,TX_PIN
        goto    tx_next
tx_one:
        bsf     GPIO,TX_PIN
        goto    tx_next
tx_next:
        movlw   D'29'           ; 92
        call    delay_w
        goto    $+1
        decfsz  bit_cnt,F
        goto    tx_loop
        nop
        goto    $+1
        goto    $+1
        bsf     GPIO,TX_PIN     ; stop bit
        movlw   D'31'
        call    delay_w
        retlw   0

;==========================================================================
main:
        movlw   b'11011111'     ; no wake-up, no pull-ups, T0CS=0 (GP2 = I/O)
        option
        movlw   b'00000001'     ; TX idle high, both LEDs off
        movwf   GPIO
        movlw   b'11111000'     ; GP0,GP1,GP2 outputs; GP3 (and GP4/5) inputs
        tris    GPIO
        clrf    flags
        movlw   '>'             ; prompt
        call    uart_putc

rx_loop:
        call    uart_getc
        btfsc   flags,FERR
        goto    frame_error

        movlw   1<<ACT_LED      ; toggle activity LED
        xorwf   GPIO,F

        ; ---- single character commands ----
        movf    rx_byte,W
        xorlw   '1'
        btfsc   STATUS,Z
        bsf     GPIO,CMD_LED    ; '1' -> LED on
        movf    rx_byte,W
        xorlw   '0'
        btfsc   STATUS,Z
        bcf     GPIO,CMD_LED    ; '0' -> LED off

        ; ---- to upper case: if 'a' <= c <= 'z' then clear bit 5 ----
        movlw   'a'
        subwf   rx_byte,W       ; C = 1 if c >= 'a'
        btfss   STATUS,C
        goto    echo
        movlw   'z'+1
        subwf   rx_byte,W       ; C = 1 if c >= '{'
        btfss   STATUS,C
        bcf     rx_byte,5       ; 'a'..'z' -> 'A'..'Z'
echo:
        movf    rx_byte,W
        call    uart_putc
        movf    rx_byte,W
        xorlw   0x0D            ; carriage return?
        btfss   STATUS,Z
        goto    rx_loop
        movlw   0x0A            ; ... then add a line feed
        call    uart_putc
        goto    rx_loop

frame_error:
        movlw   '?'
        call    uart_putc
wait_idle:
        btfss   GPIO,RX_PIN     ; wait until the line is back to idle (high)
        goto    wait_idle
        goto    rx_loop

        end
