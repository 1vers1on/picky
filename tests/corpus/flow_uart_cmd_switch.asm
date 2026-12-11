;==============================================================================
; flow_uart_cmd_switch.asm -- tiny serial command interpreter.
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us / instruction)
;
; Hardware
;   GP3 <- RXD  (TTL serial in, 2400 baud 8N1, idle high; GP3 is input-only)
;   GP2 -> TXD  (TTL serial out, idle high)
;   GP0 -> LED1           GP1 -> LED2
;   GP4 -> relay driver   GP5 -> piezo buzzer
;
; Protocol (one ASCII character per command)
;   prompt '>' is sent, then one character is received and dispatched:
;     '1'      LED1 on                 reply '+'
;     '0'      LED1 off                reply '+'
;     'T','t'  toggle LED2             reply '+'
;     'R'      relay on                reply '+'
;     'r'      relay off               reply '+'
;     'B'      short beep on GP5       reply '+'
;     'S'      report GPIO as 2 hex digits (e.g. "15"), no '+'
;     CR, LF   ignored silently (no prompt re-sent)
;     other    reply '!'
;
; Control-flow features exercised
;   * switch/case written as a CUMULATIVE xorlw chain: after the first
;     "xorlw '1'", each further constant is (previous_case XOR this_case), so
;     the literal in the instruction is NOT the character being tested.
;     (xorlw 0x01 tests '0', xorlw 0x64 tests 'T', xorlw 0x20 tests 't', ...)
;   * a second if/else-if chain that reloads W each time and uses
;     btfss/goto to skip over INLINE case bodies
;   * two case labels ('T' and 't') sharing one handler
;   * delay routine with two entry points (half_bit / bit_delay) that share
;     one tail, and the "goto $+1" two-cycle NOP idiom
;   * RETLW hex-digit table built with DT
;   * results returned in RAM (rxbyte) because RETLW always overwrites W
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

LED1    equ     GP0
LED2    equ     GP1
TXD     equ     GP2
RXD     equ     GP3
RELAY   equ     GP4
BUZ     equ     GP5

        cblock  0x07
          rxbyte                ; 0x07 last received character
          txbyte                ; 0x08 shift register for uart_tx
          bitcnt                ; 0x09 bit counter (tx and rx)
          dcnt                  ; 0x0A delay loop counter
          tmp                   ; 0x0B scratch (status command)
          bcnt                  ; 0x0C beep half-period counter
        endc

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; hex_digit -- W (low nibble) -> ASCII hex character
;------------------------------------------------------------------------------
hex_digit:
        andlw   0x0F
        addwf   PCL,F
        dt      "0123456789ABCDEF"

;------------------------------------------------------------------------------
; Bit timing.  2400 baud = 416.7 us per bit.
;   bit_delay : 409 cycles including CALL and RETLW  (2+1+1+3*134-1+2+2)
;   half_bit  : 207 cycles including CALL and RETLW  (2+1+2+1+3*66-1+2+2)
; half_bit loads its own count then jumps into bit_delay's tail (dly_entry).
;------------------------------------------------------------------------------
half_bit:
        movlw   D'66'
        goto    dly_entry
bit_delay:
        movlw   D'134'
dly_entry:
        movwf   dcnt
bd_loop:
        decfsz  dcnt,F
        goto    bd_loop
        goto    $+1             ; 2-cycle NOP (trim)
        retlw   0

;------------------------------------------------------------------------------
; uart_tx -- send W as 8N1 on GP2, LSB first.  Bit time = 417 cycles.
;   Data-bit loop: rrf(1)+set/clear(4)+bit_delay(409)+decfsz/goto(3) = 417
;------------------------------------------------------------------------------
uart_tx:
        movwf   txbyte
        movlw   8
        movwf   bitcnt
        bcf     GPIO,TXD        ; start bit
        call    bit_delay
        nop                     ; pad start bit (417 cycles)
        nop
tx_loop:
        rrf     txbyte,F        ; next bit -> Carry (LSB first)
        btfsc   STATUS,C
        bsf     GPIO,TXD        ; 1
        btfss   STATUS,C
        bcf     GPIO,TXD        ; 0
        call    bit_delay
        decfsz  bitcnt,F
        goto    tx_loop
        nop                     ; balance last bit (decfsz skip = 2, no goto)
        bsf     GPIO,TXD        ; stop bit (line idle high)
        call    bit_delay
        retlw   0

;------------------------------------------------------------------------------
; uart_rx -- wait for and receive one 8N1 byte on GP3.
;   out: rxbyte = received character   (W is clobbered by RETLW 0!)
;   Start bit is re-checked at its middle to reject glitches.
;------------------------------------------------------------------------------
uart_rx:
        btfsc   GPIO,RXD        ; wait for falling edge (start bit)
        goto    uart_rx
        call    half_bit        ; move to the middle of the start bit
        btfsc   GPIO,RXD        ; still low?
        goto    uart_rx         ; no -> it was noise, start over
        movlw   8
        movwf   bitcnt
rx_loop:
        call    bit_delay       ; middle of next data bit (416-cycle loop)
        bcf     STATUS,C
        btfsc   GPIO,RXD
        bsf     STATUS,C        ; C = sampled bit
        rrf     rxbyte,F        ; shift in from the top: LSB arrives first
        decfsz  bitcnt,F
        goto    rx_loop
        call    bit_delay       ; skip into the stop bit
        retlw   0

;------------------------------------------------------------------------------
; beep -- 250 half-periods of ~212 us on GP5 (~2.36 kHz for ~53 ms)
;------------------------------------------------------------------------------
beep:
        movlw   D'250'
        movwf   bcnt
beep_lp:
        movlw   1<<BUZ
        xorwf   GPIO,F          ; toggle buzzer pin
        call    half_bit        ; depth 2 (main -> beep -> half_bit)
        decfsz  bcnt,F
        goto    beep_lp
        bcf     GPIO,BUZ        ; leave the piezo unbiased
        retlw   0

;==============================================================================
init:
        movlw   1<<TXD          ; TX idle high, everything else off
        movwf   GPIO
        movlw   b'10001111'     ; OPTION: /GPWU=1, /GPPU=0 (pull-up on GP3 RX),
        option                  ;  T0CS=0 so GP2 can drive TXD, PSA=1, PS=111
        movlw   b'00001000'     ; TRIS: GP3 input, all others outputs
        tris    GPIO

;==============================================================================
main_loop:
        movlw   '>'             ; prompt
        call    uart_tx
rx_again:
        call    uart_rx
        movf    rxbyte,W

        ; ---- switch (rxbyte) : cumulative XOR chain --------------------------
        xorlw   '1'             ; W = rx ^ '1'
        btfsc   STATUS,Z
        goto    cmd_led1_on
        xorlw   '1'^'0'         ; W = rx ^ '0'
        btfsc   STATUS,Z
        goto    cmd_led1_off
        xorlw   '0'^'T'         ; W = rx ^ 'T'
        btfsc   STATUS,Z
        goto    cmd_toggle
        xorlw   'T'^'t'         ; W = rx ^ 't'
        btfsc   STATUS,Z
        goto    cmd_toggle      ; lower-case alias, same handler
        xorlw   't'^'R'         ; W = rx ^ 'R'
        btfsc   STATUS,Z
        goto    cmd_relay_on
        xorlw   'R'^'r'         ; W = rx ^ 'r'
        btfsc   STATUS,Z
        goto    cmd_relay_off
        xorlw   'r'^0x0D        ; W = rx ^ CR
        btfsc   STATUS,Z
        goto    rx_again        ; ignore CR (no prompt)
        xorlw   0x0D^0x0A       ; W = rx ^ LF
        btfsc   STATUS,Z
        goto    rx_again        ; ignore LF

        ; ---- second group: plain if / else-if with inline bodies -------------
        movf    rxbyte,W
        xorlw   'B'
        btfss   STATUS,Z
        goto    not_beep
        call    beep            ; case 'B'
        goto    ack
not_beep:
        movf    rxbyte,W
        xorlw   'S'
        btfss   STATUS,Z
        goto    nak             ; default case
        ; case 'S': send GPIO as two hex digits
        movf    GPIO,W
        movwf   tmp
        swapf   tmp,W           ; high nibble first
        call    hex_digit
        call    uart_tx
        movf    tmp,W
        call    hex_digit
        call    uart_tx
        goto    main_loop

nak:
        movlw   '!'
        call    uart_tx
        goto    main_loop

;----- case handlers ----------------------------------------------------------
cmd_led1_on:
        bsf     GPIO,LED1
        goto    ack
cmd_led1_off:
        bcf     GPIO,LED1
        goto    ack
cmd_toggle:
        movlw   1<<LED2
        xorwf   GPIO,F
        goto    ack
cmd_relay_on:
        bsf     GPIO,RELAY
        goto    ack
cmd_relay_off:
        bcf     GPIO,RELAY
                                ; falls through into ack
ack:
        movlw   '+'
        call    uart_tx
        goto    main_loop

;==============================================================================
        org     0x1FF
        movlw   0x4C            ; factory OSCCAL value

        end
