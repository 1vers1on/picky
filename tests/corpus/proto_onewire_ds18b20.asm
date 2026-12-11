;==========================================================================
; proto_onewire_ds18b20.asm  --  1-Wire DS18B20 thermostat with CRC-8 check
;
; Target : PIC12C508A @ 4 MHz internal RC, MCLR enabled, WATCHDOG ENABLED
; Pins   : GP0 = DQ, 1-Wire bus (4k7 pull-up). Open drain is emulated:
;                latch = 0, TRIS bit 0 = drive low, TRIS bit 1 = release
;          GP1 = heater relay (active high)
;          GP2 = error LED (sensor missing / CRC error / watchdog reset)
;
; Measurement cycle (~1.76 s = up to 750 ms conversion + 1 s pause):
;   reset+presence, SKIP ROM (0xCC), CONVERT T (0x44)
;   poll read slots until the sensor returns 1s (conversion done, <750 ms)
;     -> no software timeout here: if the sensor hangs the watchdog
;        (~2.3 s with 1:128 postscaler) resets the chip
;   reset, SKIP ROM, READ SCRATCHPAD (0xBE), read 9 bytes into RAM via
;   FSR while running the Dallas/Maxim CRC-8 (x^8+x^5+x^4+1, reflected
;   0x8C); a CRC over all 9 bytes (including the CRC byte) must be 0.
;   temperature (1/16 C, two's complement) -> whole degrees via SWAPF
;   thermostat: heater ON below 20 C, OFF at/above 22 C, hold in between,
;               heater forced OFF on any sensor error (fail safe)
;
; Startup: if STATUS./TO = 0 the last reset was a watchdog time-out ->
;          the error LED is flashed 5 times before normal operation.
;
; 1-Wire timing (1 us / cycle):
;   reset: low 487 us, presence sampled 70 us after release, 413 us wait
;   write slot 71 us: '1' = 3 us low, '0' = 64 us low
;   read slot  72 us: 2 us low, sample at 11 us
;
; Stack: main -> ow_* / delay_ms -> delay_w (2 levels).  crc8 is a leaf
; called directly from main.
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_ON & _CP_OFF & _WDT_ON & _IntRC_OSC

DQ      equ     0
HEATER  equ     1
ERR_LED equ     2

TRIS_DQ_LOW equ b'11111000'     ; DQ, HEATER, ERR_LED outputs
TRIS_DQ_REL equ b'11111001'     ; DQ input (released), others outputs

SKIP_ROM    equ 0xCC
CONVERT_T   equ 0x44
READ_SCR    equ 0xBE

T_ON    equ     D'20'           ; heater on below this (deg C)
T_OFF   equ     D'22'           ; heater off at or above this

NO_DEV  equ     0               ; flags: no presence pulse

        cblock  0x07
            flags               ; 0x07
            ow_dat              ; 0x08 byte being written/read
            ow_cnt              ; 0x09 bit counter
            dly_cnt             ; 0x0A delay_w / delay_ms inner counter
            ms_cnt              ; 0x0B delay_ms outer counter
            crc                 ; 0x0C running CRC-8
            crc_dat             ; 0x0D byte being fed to the CRC
            crc_cnt             ; 0x0E CRC bit counter
            crc_tmp             ; 0x0F CRC scratch
            byte_cnt            ; 0x10 scratchpad byte counter
            temp_c              ; 0x11 temperature, whole degrees C (signed)
            rep                 ; 0x12 generic repeat counter
            scratch:9           ; 0x13..0x1B DS18B20 scratchpad copy
        endc
t_lsb   equ     scratch+0
t_msb   equ     scratch+1

        org     0x000
        movwf   OSCCAL
        goto    start

;--------------------------------------------------------------------------
; delay_w: "movlw N / call delay_w" = 3*N + 5 cycles (us)
;--------------------------------------------------------------------------
delay_w:
        movwf   dly_cnt
dw_loop:
        decfsz  dly_cnt,F
        goto    dw_loop
        retlw   0

;--------------------------------------------------------------------------
; ow_reset: reset pulse + presence detect.  flags.NO_DEV = 1 if nobody answered
;--------------------------------------------------------------------------
ow_reset:
        bcf     GPIO,DQ         ; latch 0 (BSF/BCF on other pins may set it)
        movlw   TRIS_DQ_LOW
        tris    GPIO            ; bus low
        movlw   D'160'          ; 485 us
        call    delay_w
        movlw   TRIS_DQ_REL
        tris    GPIO            ; release after 487 us
        movlw   D'21'           ; 68 us
        call    delay_w
        bsf     flags,NO_DEV
        btfss   GPIO,DQ         ; 70 us after release: presence pulse = low
        bcf     flags,NO_DEV
        movlw   D'136'          ; 413 us: let the presence pulse finish
        call    delay_w
        retlw   0

;--------------------------------------------------------------------------
; ow_write: send W, LSB first
;--------------------------------------------------------------------------
ow_write:
        movwf   ow_dat
        movlw   8
        movwf   ow_cnt
ow_wr_bit:
        rrf     ow_dat,F        ; C = next bit
        bcf     GPIO,DQ
        movlw   TRIS_DQ_LOW
        tris    GPIO            ; t=0 slot starts (bus low)
        movlw   TRIS_DQ_REL
        btfsc   STATUS,C        ; '1': release again at t=3
        tris    GPIO
        movlw   D'18'           ; 59 us
        call    delay_w
        movlw   TRIS_DQ_REL
        tris    GPIO            ; '0': release at t=64
        decfsz  ow_cnt,F
        goto    ow_wr_bit
        retlw   0

;--------------------------------------------------------------------------
; ow_read: read 8 bits, LSB first -> ow_dat
;--------------------------------------------------------------------------
ow_read:
        movlw   8
        movwf   ow_cnt
ow_rd_bit:
        bcf     GPIO,DQ
        movlw   TRIS_DQ_LOW
        tris    GPIO            ; t=0 bus low
        movlw   TRIS_DQ_REL
        tris    GPIO            ; t=2 release, slave now drives a 0 or not
        goto    $+1
        goto    $+1
        goto    $+1
        nop
        bcf     STATUS,C        ; t=10
        btfsc   GPIO,DQ         ; t=11 sample
        bsf     STATUS,C
        rrf     ow_dat,F        ; LSB arrives first
        movlw   D'16'           ; 53 us: finish the slot
        call    delay_w
        decfsz  ow_cnt,F
        goto    ow_rd_bit
        retlw   0

;--------------------------------------------------------------------------
; crc8: crc = CRC8_MAXIM(crc, W)
;   per bit: fb = (crc ^ data) & 1 ; crc >>= 1 ; if fb: crc ^= 0x8C
;   Trick: RRF moves fb in through the carry as bit 7, so only 0x0C still
;   has to be XORed, and bit 7 itself tells whether to do it.
;--------------------------------------------------------------------------
crc8:
        movwf   crc_dat
        movlw   8
        movwf   crc_cnt
crc_loop:
        movf    crc_dat,W
        xorwf   crc,W           ; bit 0 = feedback bit
        movwf   crc_tmp
        rrf     crc_tmp,F       ; C = feedback
        rrf     crc,F           ; crc = (crc >> 1) | fb << 7
        movlw   0x0C
        btfsc   crc,7
        xorwf   crc,F           ; complete the 0x8C XOR
        rrf     crc_dat,F       ; next data bit
        decfsz  crc_cnt,F
        goto    crc_loop
        retlw   0

;--------------------------------------------------------------------------
; delay_ms: W = ms, kicks the watchdog every millisecond
;   "movlw N / call delay_ms" = 1000*N + 5 cycles
;--------------------------------------------------------------------------
delay_ms:
        movwf   ms_cnt
dms_outer:
        movlw   D'249'
        movwf   dly_cnt
dms_inner:
        clrwdt
        decfsz  dly_cnt,F
        goto    dms_inner
        decfsz  ms_cnt,F
        goto    dms_outer
        retlw   0

;==========================================================================
start:
        ; OPTION: /GPWU=1, /GPPU=1, T0CS=0 (GP2 = I/O), T0SE=1,
        ;         PSA=1 (prescaler to WDT), PS=111 -> WDT ~18 ms x 128 = 2.3 s
        movlw   b'11011111'
        option
        clrf    GPIO            ; heater off, LED off, DQ latch 0
        movlw   TRIS_DQ_REL
        tris    GPIO
        clrf    flags

        btfsc   STATUS,NOT_TO   ; /TO = 0 -> we were reset by the watchdog
        goto    main_loop
        movlw   5               ; signal it: 5 quick flashes
        movwf   rep
wdt_flash:
        bsf     GPIO,ERR_LED
        movlw   D'100'
        call    delay_ms
        bcf     GPIO,ERR_LED
        movlw   D'100'
        call    delay_ms
        decfsz  rep,F
        goto    wdt_flash

main_loop:
        clrwdt
        ; ---- start a conversion ----
        call    ow_reset
        btfsc   flags,NO_DEV
        goto    sensor_error
        movlw   SKIP_ROM
        call    ow_write
        movlw   CONVERT_T
        call    ow_write
conv_wait:
        clrwdt                  ; no timeout of our own: WDT is the safety net
        call    ow_read         ; reads 0x00 while converting, 0xFF when done
        movf    ow_dat,F
        btfsc   STATUS,Z
        goto    conv_wait

        ; ---- read the scratchpad ----
        call    ow_reset
        btfsc   flags,NO_DEV
        goto    sensor_error
        movlw   SKIP_ROM
        call    ow_write
        movlw   READ_SCR
        call    ow_write
        movlw   scratch
        movwf   FSR
        clrf    crc
        movlw   9
        movwf   byte_cnt
rd_scratch:
        call    ow_read
        movf    ow_dat,W
        movwf   INDF            ; store byte
        call    crc8            ; W still = byte
        incf    FSR,F
        decfsz  byte_cnt,F
        goto    rd_scratch
        movf    crc,F           ; CRC over data + CRC byte must be 0
        btfss   STATUS,Z
        goto    sensor_error

        ; ---- 12-bit temperature -> whole degrees: (msb << 4) | (lsb >> 4) ----
        swapf   t_lsb,W
        andlw   0x0F
        movwf   temp_c
        swapf   t_msb,W
        andlw   0xF0
        iorwf   temp_c,F

        ; ---- thermostat with hysteresis ----
        btfsc   temp_c,7        ; below 0 C: definitely heat
        goto    heat_on
        movlw   T_ON
        subwf   temp_c,W        ; C = (temp >= 20)
        btfss   STATUS,C
        goto    heat_on
        movlw   T_OFF
        subwf   temp_c,W        ; C = (temp >= 22)
        btfsc   STATUS,C
        goto    heat_off
        goto    thermo_done     ; 20..21 C: keep current state
heat_on:
        bsf     GPIO,HEATER
        goto    thermo_done
heat_off:
        bcf     GPIO,HEATER
thermo_done:
        bcf     GPIO,ERR_LED
        goto    pause

sensor_error:
        bcf     GPIO,HEATER     ; fail safe
        bsf     GPIO,ERR_LED

pause:                          ; ~1 s between measurements (4 x 250 ms)
        movlw   4
        movwf   rep
pause_loop:
        movlw   D'250'
        call    delay_ms
        decfsz  rep,F
        goto    pause_loop
        goto    main_loop

        end
