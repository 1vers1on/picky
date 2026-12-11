;==========================================================================
; proto_spi_595.asm  --  8 LED "sparkle / scanner" on a 74HC595, settings
;                        read from 8 DIP switches on a 74HC165, both on
;                        one bit-banged SPI bus (full duplex shift).
;
; Target : PIC12C508A @ 4 MHz internal RC, MCLR off
; Pins   : GP0 = SCK   -> 595 SRCLK and 165 CLK
;          GP1 = MOSI  -> 595 SER
;          GP2 = LATCH -> 595 RCLK and 165 SH//LD  (shared!)
;          GP3 = MISO  <- 165 QH  (GP3 is input-only: perfect for this)
;
; Shared latch line trick:
;   LATCH low  : 165 parallel-loads the switches (SH//LD = 0)
;   LATCH high : rising edge = 595 copies its shift register to the LEDs,
;                and the 165 returns to shift mode with switch H on QH.
;   So one pulse both displays the byte shifted last time and samples the
;   switches for the transfer that follows.
;
; Switch byte (read MSB first, switch H = bit 7):
;   bit 0      : 0 = Knight-Rider scanner, 1 = random sparkle (LFSR)
;   bits 7..4  : speed, frame time = (value + 1) * 10 ms  (10..160 ms)
;
; Random source: 16-bit Galois LFSR, polynomial x^16+x^14+x^13+x^11+1
; (toggle mask 0xB400, period 65535).  LED byte = swap(lo) XOR hi.
;
; Stack depth 1 only (all routines are leaves).
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

SCK     equ     0
MOSI    equ     1
LATCH   equ     2
MISO    equ     3

; flags
DIR_R   equ     0               ; scanner moving right (towards bit 0)
RNDMODE equ     1               ; previous frame was random mode

        cblock  0x07
            spi_dat             ; 0x07 shift register (out -> in)
            spi_cnt             ; 0x08 bit counter
            pattern             ; 0x09 LED byte to display next
            switches            ; 0x0A last DIP switch reading
            speed               ; 0x0B frame delay counter (x10 ms)
            flags               ; 0x0C DIR_R / RNDMODE
            rnd_lo              ; 0x0D LFSR state low
            rnd_hi              ; 0x0E LFSR state high
            ms_cnt              ; 0x0F delay_ms
            ms_inner            ; 0x10 delay_ms
        endc

        org     0x000
        movwf   OSCCAL
        goto    main

;--------------------------------------------------------------------------
; spi_xfer: shift W out MSB first on MOSI while shifting MISO in.
;   Mode 0 style: data set up while SCK low, both chips clock on rising edge.
;   out: spi_dat = byte received (first bit received ends up in bit 7)
;   The RLF moves the outgoing MSB into C and frees bit 0 for the incoming bit.
;--------------------------------------------------------------------------
spi_xfer:
        movwf   spi_dat
        movlw   8
        movwf   spi_cnt
spi_bit:
        rlf     spi_dat,F       ; C = bit to send, bit0 = stale carry
        bcf     GPIO,MOSI
        btfsc   STATUS,C
        bsf     GPIO,MOSI       ; MOSI = C
        bcf     spi_dat,0
        btfsc   GPIO,MISO       ; QH is valid before the clock edge
        bsf     spi_dat,0
        bsf     GPIO,SCK        ; rising edge: 595 shifts SER in, 165 shifts
        bcf     GPIO,SCK
        decfsz  spi_cnt,F
        goto    spi_bit
        retlw   0

;--------------------------------------------------------------------------
; latch_pulse: low pulse on LATCH (2 us low)
;--------------------------------------------------------------------------
latch_pulse:
        bcf     GPIO,LATCH      ; 165: load switches
        nop
        bsf     GPIO,LATCH      ; 595: show shifted byte; 165: shift mode
        retlw   0

;--------------------------------------------------------------------------
; lfsr16: advance the 16-bit Galois LFSR by one step (right shift form)
;--------------------------------------------------------------------------
lfsr16:
        bcf     STATUS,C
        rrf     rnd_hi,F
        rrf     rnd_lo,F        ; C = bit shifted out
        btfss   STATUS,C
        retlw   0               ; output bit 0: no feedback
        movlw   0xB4            ; output bit 1: apply taps 16,14,13,11
        xorwf   rnd_hi,F
        retlw   0

;--------------------------------------------------------------------------
; delay_ms: W = milliseconds; "movlw N / call delay_ms" = 1000*N + 5 cycles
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
main:
        movlw   b'11011111'     ; T0CS = 0 so GP2 can drive LATCH
        option
        movlw   1<<LATCH        ; SCK low, MOSI low, LATCH idle high
        movwf   GPIO
        movlw   b'11111000'     ; GP0..GP2 outputs, GP3 input
        tris    GPIO
        movlw   0xE1            ; non-zero LFSR seed 0xACE1
        movwf   rnd_lo
        movlw   0xAC
        movwf   rnd_hi
        movlw   0x01            ; scanner starts at LED 0, moving left
        movwf   pattern
        clrf    flags

frame:
        call    latch_pulse     ; show previous byte, sample switches
        movf    pattern,W
        call    spi_xfer        ; shift out new byte, read switch byte
        movf    spi_dat,W
        movwf   switches

        ; ---- frame delay = (switches[7:4] + 1) * 10 ms ----
        swapf   switches,W      ; high nibble -> low nibble
        andlw   0x0F
        movwf   speed
        incf    speed,F
frame_wait:
        movlw   D'10'
        call    delay_ms
        decfsz  speed,F
        goto    frame_wait

        btfsc   switches,0      ; mode switch
        goto    mode_random

mode_scan:
        btfss   flags,RNDMODE   ; coming back from random mode?
        goto    scan_step
        bcf     flags,RNDMODE   ; yes: restart scanner at LED 0
        bcf     flags,DIR_R
        movlw   0x01
        movwf   pattern
        goto    frame
scan_step:
        btfsc   flags,DIR_R
        goto    scan_right
scan_left:
        bcf     STATUS,C
        rlf     pattern,F       ; move lit LED one place up
        btfsc   pattern,7
        bsf     flags,DIR_R     ; hit the top end: reverse
        goto    frame
scan_right:
        bcf     STATUS,C
        rrf     pattern,F       ; move lit LED one place down
        btfsc   pattern,0
        bcf     flags,DIR_R     ; hit the bottom end: reverse
        goto    frame

mode_random:
        bsf     flags,RNDMODE
        call    lfsr16
        swapf   rnd_lo,W        ; mix: swap nibbles of low byte ...
        xorwf   rnd_hi,W        ; ... XOR high byte
        movwf   pattern
        goto    frame

        org     0x1FF
        movlw   0x8A            ; factory OSCCAL value

        end
