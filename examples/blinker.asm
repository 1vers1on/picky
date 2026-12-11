;=============================================================================
; Disassembly of build/blinker.hex  --  PICky 1.0.0
; Device : PIC12C508A  (512 words program memory, 25 bytes RAM, 2-level stack)
; Clock  : 4 MHz (1 us per instruction cycle)
; Input  : PICky built-in assembler; 46 programmed words
;
; Configuration word 0xFEA:
;   FOSC   _IntRC_OSC   internal 4 MHz RC oscillator (GP4/GP5 are I/O)
;   WDTE   _WDT_OFF     watchdog timer disabled
;   CP     _CP_OFF      code protection off
;   MCLRE  _MCLRE_OFF   GP3/MCLR is a digital input; MCLR tied to VDD internally
;
; Program overview:
;   7 natural loop(s) verified by dominance in the recovered control-flow graph.
;   1 decoded I/O configuration write(s); GPIO read at 0 site(s), written at 5 site(s).
;   1 straight-line loop(s) have a proved fixed cycle period.
;   Resources: 46/512 program words programmed (9%), 5/25 RAM bytes accessed; deepest call chain 1/2 levels: start -> delay_49988cy_024.
;
; Routines:
;   0x000 start                  main
;   0x017 delay_500019cy_017     software delay; called from 1 site(s)
;   0x024 delay_49988cy_024      software delay; called from 2 site(s)
;
; RAM variables:
;   0x07 counter_07             zero-terminating loop counter
;   0x08 counter_08             zero-terminating loop counter
;   0x09 counter_09             zero-terminating loop counter
;   0x0A gpio_shadow            GPIO output shadow/copy source
;   0x0B counter_0B             zero-terminating loop counter
;=============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF ; 0xFEA

; ---- RAM variables ----------------------------------------------------------
counter_07              equ     0x07    ; zero-terminating loop counter
counter_08              equ     0x08    ; zero-terminating loop counter
counter_09              equ     0x09    ; zero-terminating loop counter
gpio_shadow             equ     0x0A    ; GPIO output shadow/copy source
counter_0B              equ     0x0B    ; zero-terminating loop counter


        org     0x000

;-----------------------------------------------------------------------------
; start  (main)
; calls: delay_500019cy_017, delay_49988cy_024
;-----------------------------------------------------------------------------
start:
        movwf   OSCCAL                  ; 000:025  OSCCAL = W  -> 0x90; load oscillator calibration register; W is the reset-vector calibration value
        clrf    gpio_shadow             ; 001:06A  gpio_shadow = 0
        clrf    GPIO                    ; 002:066  GPIO = 0
        movlw   b'00111100'             ; 003:C3C  W = 0x3C
; TRIS=0x3C: requested outputs GP0, GP1; inputs GP2, GP3, GP4, GP5
; Pin availability also depends on oscillator, MCLR and T0CS settings.
; Effective outputs after TRIS: GP0, GP1. Pin overrides: GP2=t0cki; GP3=input_only.
        tris    GPIO                    ; 004:006  TRISGPIO = W
        movlw   0x02                    ; 005:C02  W = 0x02
        movwf   counter_0B              ; 006:02B  counter_0B = W  -> 0x02
; Counted loop: counter_0B decrements to zero.
; Natural loop: 7 instruction(s), nesting depth 1.
; counter_0B enters as 0x02; at most 2 counted passes before its zero exit (an early exit or stall remains possible).
loop_007:
        movlw   0x03                    ; 007:C03  W = 0x03
        movwf   GPIO                    ; 008:026  GPIO = W  -> 0x03
        call    delay_49988cy_024       ; 009:924  delay 49990 cycles = 49.990 ms (including CALL/RETLW)
        clrf    GPIO                    ; 00A:066  GPIO = 0
        call    delay_49988cy_024       ; 00B:924  delay 49990 cycles = 49.990 ms (including CALL/RETLW)
        decfsz  counter_0B, F           ; 00C:2EB  if (--counter_0B == 0) skip next
        goto    loop_007                ; 00D:A07
        movlw   0x01                    ; 00E:C01  W = 0x01
        movwf   gpio_shadow             ; 00F:02A  gpio_shadow = W  -> 0x01
        movwf   GPIO                    ; 010:026  GPIO = W  -> 0x01
; Fixed loop period: 500027 cycles = 500.027 ms per pass (assuming no reset).
; Natural loop: 6 instruction(s), nesting depth 1.
loop_011:
        call    delay_500019cy_017      ; 011:917  delay 500021 cycles = 500.021 ms (including CALL/RETLW)
        movlw   0x03                    ; 012:C03  W = 0x03
        xorwf   gpio_shadow, F          ; 013:1AA  gpio_shadow ^= W
        movf    gpio_shadow, W          ; 014:20A  W = gpio_shadow
        movwf   GPIO                    ; 015:026  GPIO = W
        goto    loop_011                ; 016:A11

;-----------------------------------------------------------------------------
; delay_500019cy_017  (software delay)
; Exact delay: 500019 cycles (500.019 ms); includes RETLW, excludes caller's 2-cycle CALL. Assumes no reset.
; May write RAM (including calls): counter_07, counter_08, counter_09
; May change: W
; Literals at recovered RETLW exits: W = 0x00
; called from: 0x011
;-----------------------------------------------------------------------------
delay_500019cy_017:
        movlw   0x04                    ; 017:C04  W = 0x04
        movwf   counter_09              ; 018:029  counter_09 = W  -> 0x04
; Counted loop: counter_09 decrements to zero.
; Natural loop: 10 instruction(s), nesting depth 1.
; counter_09 enters as 0x04; at most 4 counted passes before its zero exit (an early exit or stall remains possible).
loop_019:
        movlw   0xC8                    ; 019:CC8  W = 0xC8
        movwf   counter_08              ; 01A:028  counter_08 = W  -> 0xC8
; Counted loop: counter_08 decrements to zero.
; Natural loop: 6 instruction(s), nesting depth 2, outer header 0x019.
; counter_08 enters as 0xC8; at most 200 counted passes before its zero exit (an early exit or stall remains possible).
loop_01B:
        movlw   0xCF                    ; 01B:CCF  W = 0xCF
        movwf   counter_07              ; 01C:027  counter_07 = W  -> 0xCF
; Counted loop: counter_07 decrements to zero.
; Natural loop: 2 instruction(s), nesting depth 3, outer header 0x01B.
; counter_07 enters as 0xCF; at most 207 counted passes before its zero exit (an early exit or stall remains possible).
loop_01D:
        decfsz  counter_07, F           ; 01D:2E7  if (--counter_07 == 0) skip next
        goto    loop_01D                ; 01E:A1D
        decfsz  counter_08, F           ; 01F:2E8  if (--counter_08 == 0) skip next
        goto    loop_01B                ; 020:A1B
        decfsz  counter_09, F           ; 021:2E9  if (--counter_09 == 0) skip next
        goto    loop_019                ; 022:A19
        retlw   0x00                    ; 023:800  return 0x00 (in W)

;-----------------------------------------------------------------------------
; delay_49988cy_024  (software delay)
; Exact delay: 49988 cycles (49.988 ms); includes RETLW, excludes caller's 2-cycle CALL. Assumes no reset.
; May write RAM (including calls): counter_07, counter_08
; May change: W
; Literals at recovered RETLW exits: W = 0x00
; called from: 0x009, 0x00B
;-----------------------------------------------------------------------------
delay_49988cy_024:
        movlw   0x41                    ; 024:C41  W = 0x41
        movwf   counter_08              ; 025:028  counter_08 = W  -> 0x41
; Counted loop: counter_08 decrements to zero.
; Natural loop: 6 instruction(s), nesting depth 1.
; counter_08 enters as 0x41; at most 65 counted passes before its zero exit (an early exit or stall remains possible).
loop_026:
        movlw   0xFF                    ; 026:CFF  W = 0xFF
        movwf   counter_07              ; 027:027  counter_07 = W  -> 0xFF
; Counted loop: counter_07 decrements to zero.
; Natural loop: 2 instruction(s), nesting depth 2, outer header 0x026.
; counter_07 enters as 0xFF; at most 255 counted passes before its zero exit (an early exit or stall remains possible).
loop_028:
        decfsz  counter_07, F           ; 028:2E7  if (--counter_07 == 0) skip next
        goto    loop_028                ; 029:A28
        decfsz  counter_08, F           ; 02A:2E8  if (--counter_08 == 0) skip next
        goto    loop_026                ; 02B:A26
        retlw   0x00                    ; 02C:800  return 0x00 (in W)

        org     0x1FF
reset_vector:
        movlw   0x90                    ; 1FF:C90  W = 0x90

        end
