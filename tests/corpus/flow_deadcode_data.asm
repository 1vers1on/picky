;==============================================================================
; flow_deadcode_data.asm -- staircase-light timer, shipped with leftovers:
;                           dead subroutines, an unused table, unreachable
;                           code, "goto $" halt loops and an embedded block
;                           of data words (version + serial number) that is
;                           never executed.
;
; Target : PIC12C508A @ 4 MHz internal RC (1 us / instruction)
;          Code protection is ON in the config word.
;
; Hardware
;   GP2 -> lamp relay driver          GP0 -> "lights going off" warning LED
;   GP1 -> FAULT LED                  GP3 <- push button(s) to GND (pull-up)
;
; Behaviour
;   * Power-up self test: if the button input is already LOW at reset the
;     switch is assumed stuck/shorted -> FAULT LED on and halt ("goto $").
;   * Idle: lamp off, wait for a press.
;   * Press -> lamp on for 60 s (240 ticks of 250 ms).  Pressing again while
;     the lamp is on restarts the 60 s.  During the last 5 s (ticks < 20)
;     the warning LED toggles every tick (2 Hz blink).  Then back to idle.
;
; Leftovers (intentionally present, never executed)
;   * old_flash   : debug routine from v1.0, never called
;   * old_delay   : only called from old_flash and from unreachable code
;   * dim_table   : RETLW table that nothing calls
;   * the 3 instructions after "goto idle" in the on-loop (unreachable)
;   * version/serial data words placed between two "goto $" loops: they are
;     not code, but several decode as valid instructions
;     ('1' = 0x031 = movwf 0x11, 0x0A55 = goto 0x055, 0x0FFF = xorlw 0xFF)
;   * a second "goto $" runaway trap after the data block (unreachable)
;==============================================================================

        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_ON & _WDT_OFF & _IntRC_OSC

WARN    equ     GP0
FAULT   equ     GP1
LAMP    equ     GP2
BTN     equ     GP3

ON_TICKS   equ  D'240'          ; 240 * 250 ms = 60 s
WARN_TICKS equ  D'20'           ; last 20 ticks = 5 s warning

        cblock  0x07
          ticks                 ; 0x07 remaining 250 ms ticks of lamp-on time
          d_outer               ; 0x08 delay outer counter
          d_inner               ; 0x09 delay inner counter
          old_cnt               ; 0x0A only used by the dead v1.0 code
        endc

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; delay_250ms -- 250003 cycles excluding CALL (250 * 1000 + 3), 250005 with it
;------------------------------------------------------------------------------
delay_250ms:
        movlw   D'250'
        movwf   d_outer
d250_outer:
        movlw   D'249'
        movwf   d_inner
d250_inner:
        nop
        decfsz  d_inner,F
        goto    d250_inner
        decfsz  d_outer,F
        goto    d250_outer
        retlw   0

;------------------------------------------------------------------------------
; DEAD: old_flash -- v1.0 power-on "hello" flash of the lamp.  Never called.
;------------------------------------------------------------------------------
old_flash:
        movlw   3
        movwf   old_cnt
of_loop:
        bsf     GPIO,LAMP
        call    old_delay
        bcf     GPIO,LAMP
        call    old_delay
        decfsz  old_cnt,F
        goto    of_loop
        retlw   0

;------------------------------------------------------------------------------
; DEAD: old_delay -- ~200 ms, only referenced by dead code
;------------------------------------------------------------------------------
old_delay:
        movlw   D'200'
        movwf   d_outer
od_outer:
        clrf    d_inner
od_inner:
        decfsz  d_inner,F
        goto    od_inner
        decfsz  d_outer,F
        goto    od_outer
        retlw   0

;------------------------------------------------------------------------------
; DEAD: dim_table -- planned PWM dimming levels, feature never finished
;------------------------------------------------------------------------------
dim_table:
        andlw   0x03
        addwf   PCL,F
        retlw   D'0'
        retlw   D'64'
        retlw   D'160'
        retlw   D'255'

;==============================================================================
init:
        clrf    GPIO
        movlw   b'10001111'     ; OPTION: no wake-up, pull-ups ON (GP3),
        option                  ;  T0CS=0 (GP2 drives the relay), PSA=1
        movlw   b'00001000'     ; TRIS: GP3 input, all others outputs
        tris    GPIO
        btfss   GPIO,BTN        ; self test: button must be released at reset
        goto    fault

idle:
        bcf     GPIO,LAMP       ; lamp off
        bcf     GPIO,WARN
wait_btn:
        btfsc   GPIO,BTN        ; wait for a press (GP3 low)
        goto    wait_btn
retrigger:
        movlw   ON_TICKS        ; (re)start the 60 s on-time
        movwf   ticks
        bsf     GPIO,LAMP       ; lamp on
on_loop:
        call    delay_250ms
        btfss   GPIO,BTN        ; pressed again?  -> restart 60 s
        goto    retrigger
        movlw   WARN_TICKS
        subwf   ticks,W         ; C = 0 when ticks < 20  (warning phase)
        btfsc   STATUS,C
        goto    no_warn
        movlw   1<<WARN
        xorwf   GPIO,F          ; blink the warning LED (2 Hz)
no_warn:
        decfsz  ticks,F
        goto    on_loop
        goto    idle            ; time's up

        ; ---- UNREACHABLE: v1.0 leftover after an unconditional goto ----
        bsf     GPIO,LAMP
        call    old_delay
        goto    idle

;------------------------------------------------------------------------------
; fault -- stuck button at power-up: FAULT LED on and halt
;------------------------------------------------------------------------------
fault:
        bsf     GPIO,FAULT
        goto    $               ; halt forever (until reset)

;------------------------------------------------------------------------------
; DATA, never executed: firmware version "V1.2" and 12-bit serial number.
; Kept in ROM so the version can be read back from a (non-protected) dump.
;------------------------------------------------------------------------------
version:
        dw      'V', '1', '.', '2'
serial:
        dw      0x0A55          ; serial #2645 -- looks like "goto 0x055"
        dw      0x0000          ; padding (looks like "nop")
        dw      0x0FFF          ; padding (looks like "xorlw 0xFF")

runaway_trap:
        goto    $               ; unreachable safety trap

;==============================================================================
        org     0x1FF
        movlw   0x3A            ; factory OSCCAL value

        end
