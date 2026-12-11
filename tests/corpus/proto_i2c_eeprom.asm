;==========================================================================
; proto_i2c_eeprom.asm  --  boot counter kept in a 24LC01B I2C EEPROM
;
; Target : PIC12C508A, 4 MHz crystal (XT oscillator on GP4/GP5),
;          MCLR enabled on GP3.  NOTE: with an external crystal the
;          program does NOT write OSCCAL at address 0.
; Pins   : GP0 = SDA  (open drain emulated: latch held 0, TRIS bit toggles)
;          GP1 = SCL  (open drain emulated the same way, 4k7 pull-ups)
;          GP2 = status LED (active high)
;
; Behaviour (runs once per power-up / reset):
;   1. random-read EEPROM address 0x00 (the boot counter)
;   2. increment it and write it back (byte write)
;   3. ACK-poll the EEPROM until its internal write cycle has finished
;   4. blink the LED ((count AND 7) + 1) times, 200 ms on / 200 ms off
;   5. SLEEP forever (no wake-up source enabled: only MCLR/power cycle
;      restarts the program)
;   If the EEPROM does not ACK its address -> LED on solid, hang.
;
; Open-drain emulation:  TRIS is write-only on the baseline core, so a
; shadow copy (tris_shadow) is kept in RAM.  Releasing a line = set its
; TRIS bit (pull-up makes it high).  Driving low = clear its latch bit and
; then its TRIS bit.  The latch is re-cleared every time because any
; BSF/BCF on GPIO (e.g. the LED) is read-modify-write and copies the
; *pin* level (1 when released) back into the latch.
;
; Call structure (2-level stack!):
;   main -> i2c_start/i2c_stop/i2c_tx/i2c_rx  -> sda_lo/sda_hi/scl_lo/scl_hi
;   main -> delay_ms
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_ON & _CP_OFF & _WDT_OFF & _XT_OSC
        __idlocs 0x0C01

SDA     equ     0
SCL     equ     1
LED     equ     2

EE_WR   equ     0xA0            ; 24LC01 control byte, write (A2..A0 = 0)
EE_RD   equ     0xA1            ; ... read
CNT_ADR equ     0x00            ; EEPROM cell holding the boot counter

; flags bits
NACK    equ     0               ; set by i2c_tx when slave did not ACK
DO_ACK  equ     1               ; i2c_rx: 1 = send ACK after byte, 0 = NACK

        cblock  0x07
            tris_shadow         ; 0x07 copy of the TRIS register
            flags               ; 0x08 NACK / DO_ACK
            i2c_dat             ; 0x09 byte shifted in/out
            i2c_cnt             ; 0x0A bit counter
            boot_cnt            ; 0x0B boot counter value
            blink_cnt           ; 0x0C LED blink counter
            ms_cnt              ; 0x0D delay_ms
            ms_inner            ; 0x0E delay_ms
        endc

        org     0x000
        goto    main            ; XT oscillator: no OSCCAL write

;==========================================================================
; Bit-level bus primitives (leaf routines, stack level 2)
;==========================================================================
sda_hi:                         ; release SDA (pulled high)
        bsf     tris_shadow,SDA
        goto    set_tris
sda_lo:                         ; drive SDA low
        bcf     GPIO,SDA        ; make sure latch is 0 (RMW may have set it)
        bcf     tris_shadow,SDA
        goto    set_tris
scl_lo:                         ; drive SCL low
        bcf     GPIO,SCL
        bcf     tris_shadow,SCL
set_tris:
        movf    tris_shadow,W
        tris    GPIO
        retlw   0
scl_hi:                         ; release SCL and wait while a slave
        bsf     tris_shadow,SCL ; stretches the clock
        movf    tris_shadow,W
        tris    GPIO
scl_wait:
        btfss   GPIO,SCL
        goto    scl_wait
        retlw   0

;==========================================================================
; Byte-level I2C routines (stack level 1)
;==========================================================================
; i2c_start: START, also usable as repeated START (SCL may be low on entry)
i2c_start:
        call    sda_hi
        call    scl_hi
        call    sda_lo          ; SDA falls while SCL high = START
        call    scl_lo
        retlw   0

; i2c_stop: STOP (SCL low on entry)
i2c_stop:
        call    sda_lo
        call    scl_hi
        call    sda_hi          ; SDA rises while SCL high = STOP
        retlw   0

; i2c_tx: send W, MSB first.  Out: flags.NACK = 1 if no acknowledge.
i2c_tx:
        movwf   i2c_dat
        movlw   8
        movwf   i2c_cnt
tx_bit:
        rlf     i2c_dat,F       ; C = MSB
        btfss   STATUS,C        ; the leaf routines do not touch C
        call    sda_lo
        btfsc   STATUS,C
        call    sda_hi
        call    scl_hi          ; clock the bit
        call    scl_lo
        decfsz  i2c_cnt,F
        goto    tx_bit
        call    sda_hi          ; release SDA for the 9th (ACK) clock
        call    scl_hi
        bcf     flags,NACK
        btfsc   GPIO,SDA        ; slave pulls SDA low = ACK
        bsf     flags,NACK
        call    scl_lo
        retlw   0

; i2c_rx: read a byte into i2c_dat, MSB first.
;   In: flags.DO_ACK = 1 -> answer ACK (more bytes follow), 0 -> NACK (last)
i2c_rx:
        movlw   8
        movwf   i2c_cnt
        call    sda_hi          ; let the slave drive SDA
rx_bit:
        call    scl_hi
        bcf     STATUS,C
        btfsc   GPIO,SDA
        bsf     STATUS,C
        rlf     i2c_dat,F       ; shift sampled bit in at the bottom
        call    scl_lo
        decfsz  i2c_cnt,F
        goto    rx_bit
        btfsc   flags,DO_ACK    ; ACK = SDA low during 9th clock
        call    sda_lo
        call    scl_hi
        call    scl_lo
        call    sda_hi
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
        movlw   b'11011111'     ; wake-up off, pull-ups off, T0CS=0 -> GP2 is I/O
        option
        clrf    GPIO            ; all latches 0 (SDA/SCL latches must be 0)
        movlw   b'11111011'     ; SDA, SCL released (inputs), LED output
        movwf   tris_shadow
        tris    GPIO
        clrf    flags

        ; ---- random read of the counter cell ----
        call    i2c_start
        movlw   EE_WR           ; dummy write to set the address pointer
        call    i2c_tx
        btfsc   flags,NACK
        goto    no_eeprom
        movlw   CNT_ADR
        call    i2c_tx
        call    i2c_start       ; repeated START
        movlw   EE_RD
        call    i2c_tx
        bcf     flags,DO_ACK    ; single byte -> NACK it
        call    i2c_rx
        call    i2c_stop
        movf    i2c_dat,W
        movwf   boot_cnt
        incf    boot_cnt,F      ; one more boot

        ; ---- byte write of the new value ----
        call    i2c_start
        movlw   EE_WR
        call    i2c_tx
        movlw   CNT_ADR
        call    i2c_tx
        movf    boot_cnt,W
        call    i2c_tx
        call    i2c_stop        ; STOP starts the internal write cycle (~5 ms)

        ; ---- acknowledge polling ----
ack_poll:
        call    i2c_start
        movlw   EE_WR
        call    i2c_tx
        btfsc   flags,NACK      ; busy EEPROM does not ACK
        goto    ack_poll
        call    i2c_stop

        ; ---- show (count mod 8) + 1 blinks ----
        movf    boot_cnt,W
        andlw   0x07
        movwf   blink_cnt
        incf    blink_cnt,F
blink:
        bsf     GPIO,LED
        movlw   D'200'
        call    delay_ms
        bcf     GPIO,LED
        movlw   D'200'
        call    delay_ms
        decfsz  blink_cnt,F
        goto    blink
done:
        sleep                   ; nothing left to do; only MCLR wakes us
        goto    done

no_eeprom:
        call    i2c_stop
        bsf     GPIO,LED        ; error: LED on permanently
hang:
        goto    hang

        end
