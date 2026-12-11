;==============================================================================
; edge_02_xt_cp_tacho.asm  --  frequency (RPM) threshold relay, crystal clock
;
; Category : edge  (config group 2: XT oscillator, WDT OFF, CP ON, MCLRE OFF,
;                   config given as a RAW NUMBER, chip-dump OSCCAL word at
;                   0x1FF, code at 0x000 does NOT start with MOVWF OSCCAL)
;
; Hardware : 4.000 MHz crystal on GP4/GP5 (XT mode) -> 1 us per cycle
;            GP0 = relay driver   (output, active high)
;            GP1 = "ON" LED       (output, active high)
;            GP2 = T0CKI pulse input from a hall sensor / tacho
;            GP3 = range jumper   (input; MCLRE is off so GP3 is a plain input,
;                                  weak pull-up enabled: open = high range)
;
; Operation: TMR0 is clocked by GP2/T0CKI (T0CS=1, prescaler on WDT so 1:1).
;   Every gate period the firmware clears TMR0, waits exactly 250 005 cycles
;   (~250 ms), reads TMR0 and compares the pulse count against an ON and an
;   OFF threshold (hysteresis).  The relay/LED follow the result.
;     jumper open  (GP3=1): ON at >= 200 counts (800 Hz), OFF below 180 (720 Hz)
;     jumper fitted(GP3=0): ON at >= 100 counts (400 Hz), OFF below  90 (360 Hz)
;   Limitation: no overflow detection, max 255 counts per gate (1020 Hz).
;
; Tricky points:
;   * Reset vector 0x1FF holds the factory MOVLW (simulated dump), but this
;     crystal design ignores the calibration value: 0x000 starts with CLRF.
;     W arriving at 0x000 is simply overwritten.
;   * __config is written as a raw constant 0xFE1 (decode it from bits!).
;   * TMR0 is an external EVENT COUNTER here, not a timebase.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config 0xFE1          ; FOSC=01 XT, WDTE=0, /CP=0 (protected), MCLRE=0

;------------------------------------------------------------------ RAM
count   equ     0x07            ; pulses counted in the last gate period
on_th   equ     0x08            ; switch-on threshold (counts)
off_th  equ     0x09            ; switch-off threshold (counts)
d1      equ     0x0A            ; gate delay outer counter
d2      equ     0x0B            ; gate delay inner counter
state   equ     0x0C            ; bit0 = relay currently ON

;==============================================================================
        org     0x000
start:                          ; W = factory OSCCAL value here -- unused
        clrf    GPIO            ; relay + LED off before enabling outputs
        movlw   b'10101000'     ; OPTION: /GPWU=1 (no wake-up), /GPPU=0
                                ; (pull-ups on -> GP3 jumper), T0CS=1 (TMR0
                                ; clocked from GP2/T0CKI), T0SE=0 (rising edge),
                                ; PSA=1 (prescaler to WDT -> TMR0 1:1), PS=000
        option
        movlw   b'00111100'     ; TRIS: GP0,GP1 outputs; GP2,GP3 inputs
        tris    GPIO
        clrf    state

        ;---- choose thresholds from the jumper on GP3
        movlw   .200
        movwf   on_th
        movlw   .180
        movwf   off_th
        btfsc   GPIO,GP3        ; jumper fitted (low) -> low range
        goto    main
        movlw   .100
        movwf   on_th
        movlw   .90
        movwf   off_th

;------------------------------------------------------------------------------
; main loop: one measurement per iteration (~250 ms)
;------------------------------------------------------------------------------
main:
        clrf    TMR0            ; open the gate: start counting from 0
        call    gate_250ms      ; exactly 250005 cycles incl. call/return
        movf    TMR0,W          ; close the gate: read the pulse count
        movwf   count

        btfsc   state,0         ; relay currently on?
        goto    is_on

is_off:                         ; relay off: switch on when count >= on_th
        movf    on_th,W
        subwf   count,W         ; W = count - on_th, C = 1 when count >= on_th
        btfss   STATUS,C
        goto    main
        bsf     state,0
        bsf     GPIO,GP0        ; relay on
        bsf     GPIO,GP1        ; LED on
        goto    main

is_on:                          ; relay on: switch off when count < off_th
        movf    off_th,W
        subwf   count,W         ; C = 0 when count < off_th
        btfsc   STATUS,C
        goto    main
        bcf     state,0
        bcf     GPIO,GP0        ; relay off
        bcf     GPIO,GP1        ; LED off
        goto    main

;------------------------------------------------------------------------------
; gate_250ms: busy-wait 250 * 1000 cycles.
;   inner loop: 4*248 + 3 = 995 cycles; outer pass = 2 + 995 + 3 = 1000
;   (last pass 999).  Body = 2 + 249*1000 + 999 + 2(retlw) = 250003,
;   plus CALL = 250005 cycles = 250.005 ms at 4 MHz.
;------------------------------------------------------------------------------
gate_250ms:
        movlw   .250
        movwf   d1
g_out:  movlw   .249
        movwf   d2
g_in:   nop
        decfsz  d2,F
        goto    g_in
        decfsz  d1,F
        goto    g_out
        retlw   0

;------------------------------------------------------------------------------
; Factory calibration word (as read back from a real chip).
;------------------------------------------------------------------------------
        org     0x1FF
        movlw   0x5C            ; OSCCAL value programmed by Microchip

        end
