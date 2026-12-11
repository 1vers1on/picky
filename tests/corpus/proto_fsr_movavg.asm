;==========================================================================
; proto_fsr_movavg.asm  --  RC-timing "ADC", 8-sample moving average,
;                           software PWM dimmer + threshold alarm
;
; Target : PIC12C508A @ 4 MHz internal RC, MCLR off
; Pins   : GP0 = RC sense: 100 nF to GND, 10k..100k pot to VDD.
;                The pin discharges the cap (output low), then becomes an
;                input and the firmware counts until it reads high.
;          GP1 = alarm output, with hysteresis: ON when average >= 160,
;                OFF again when average < 96
;          GP2 = LED, software PWM, brightness = average (0..255 of 256)
;
; Structure:
;   * startup: clear ALL general purpose RAM 0x07..0x1F through FSR/INDF.
;     (The running sum relies on the sample buffer starting at zero.)
;     The FSR on the 12C508A has bits 7:5 reading as 1, so 0x1F reads back
;     as 0xFF and INCFSZ wraps it to 0 -> loop ends exactly after 0x1F.
;   * main loop (~9.3 ms + 5 us per RC count per pass):
;       read_rc  -> sample        (5 us per count, saturates at 255)
;       filter   -> circular buffer of 8 samples (0x18..0x1F) addressed
;                   through FSR, running 16-bit sum, avg = sum / 8
;       alarm hysteresis on GP1
;       4 software-PWM frames of 256 steps (9 cycles each, 2.3 ms/frame)
;
; Stack: main -> read_rc -> delay_w (2 levels)
;==========================================================================
        list    p=12c508a
        #include <p12c508a.inc>
        __config _MCLRE_OFF & _CP_OFF & _WDT_OFF & _IntRC_OSC

RC_PIN  equ     0
ALARM   equ     1
PWM_LED equ     2

TRIS_DISCH  equ b'11111000'     ; GP0 output (discharge), GP1, GP2 outputs
TRIS_MEAS   equ b'11111001'     ; GP0 input (let the cap charge)

THR_ON  equ     D'160'
THR_OFF equ     D'96'

AL_ON   equ     0               ; flags bit: alarm currently on

        cblock  0x07
            flags               ; 0x07 AL_ON
            sample              ; 0x08 latest RC count
            head                ; 0x09 circular buffer write index 0..7
            sum_lo              ; 0x0A running sum of the 8 buffer entries
            sum_hi              ; 0x0B
            avg                 ; 0x0C sum / 8
            tmp_hi              ; 0x0D scratch for the divide
            pwm_step            ; 0x0E PWM phase counter
            frames              ; 0x0F PWM frames per sample
            dly_cnt             ; 0x10 delay_w counter
        endc
buf     equ     0x18            ; 0x18..0x1F: 8-byte sample ring buffer
BUF_LEN equ     8

        org     0x000
        movwf   OSCCAL
        goto    main

;--------------------------------------------------------------------------
; delay_w: "movlw N / call delay_w" = 3*N + 5 cycles
;--------------------------------------------------------------------------
delay_w:
        movwf   dly_cnt
dw_loop:
        decfsz  dly_cnt,F
        goto    dw_loop
        retlw   0

;--------------------------------------------------------------------------
; read_rc: discharge the capacitor 53 us, release, count 5-cycle loops
; until GP0 reads high.  out: sample = 0..255 (255 = saturated)
;--------------------------------------------------------------------------
read_rc:
        bcf     GPIO,RC_PIN     ; latch 0 (PWM BSF/BCF on GPIO may have set it)
        movlw   TRIS_DISCH
        tris    GPIO            ; dump the cap
        movlw   D'16'           ; 3*16+5 = 53 us discharge
        call    delay_w
        clrf    sample
        movlw   TRIS_MEAS
        tris    GPIO            ; start charging
rc_loop:
        btfsc   GPIO,RC_PIN     ; reached logic high?
        goto    rc_done
        incfsz  sample,F        ; 5 cycles per count (btfsc skip 2 + incfsz 1 + goto 2)
        goto    rc_loop
        decf    sample,F        ; wrapped to 0: clamp to 255
rc_done:
        retlw   0

;--------------------------------------------------------------------------
; filter: put 'sample' into the ring buffer, keep a running sum.
;   sum = sum - buf[head] + sample ; buf[head] = sample
;   head = (head + 1) & 7 ; avg = sum >> 3
;--------------------------------------------------------------------------
filter:
        movlw   buf
        addwf   head,W          ; W = &buf[head]   (no ADDLW on this core)
        movwf   FSR
        movf    INDF,W          ; oldest sample
        subwf   sum_lo,F        ; 16-bit subtract
        btfss   STATUS,C
        decf    sum_hi,F        ; borrow
        movf    sample,W
        movwf   INDF            ; overwrite oldest with newest
        addwf   sum_lo,F        ; 16-bit add
        btfsc   STATUS,C
        incf    sum_hi,F        ; carry
        incf    head,W
        andlw   BUF_LEN-1       ; wrap index 0..7
        movwf   head
        ; avg = sum / 8  (three 16-bit right shifts on a copy)
        movf    sum_hi,W
        movwf   tmp_hi
        movf    sum_lo,W
        movwf   avg
        bcf     STATUS,C
        rrf     tmp_hi,F
        rrf     avg,F
        bcf     STATUS,C
        rrf     tmp_hi,F
        rrf     avg,F
        bcf     STATUS,C
        rrf     tmp_hi,F
        rrf     avg,F
        retlw   0

;==========================================================================
main:
        ; ---- clear general purpose RAM 0x07..0x1F ----
        movlw   0x07
        movwf   FSR
clr_ram:
        clrf    INDF
        incfsz  FSR,F           ; 0x1F (reads 0xFF) + 1 = 0 -> done
        goto    clr_ram

        movlw   b'11011111'     ; T0CS=0 so GP2 can be the PWM output
        option
        clrf    GPIO
        movlw   TRIS_MEAS
        tris    GPIO

main_loop:
        call    read_rc
        call    filter

        ; ---- alarm with hysteresis ----
        btfsc   flags,AL_ON
        goto    al_check_off
        movlw   THR_ON
        subwf   avg,W           ; C = (avg >= THR_ON)
        btfss   STATUS,C
        goto    al_done
        bsf     flags,AL_ON
        bsf     GPIO,ALARM
        goto    al_done
al_check_off:
        movlw   THR_OFF
        subwf   avg,W           ; C = 0 when avg < THR_OFF
        btfsc   STATUS,C
        goto    al_done
        bcf     flags,AL_ON
        bcf     GPIO,ALARM
al_done:

        ; ---- 4 PWM frames, LED on while pwm_step < avg ----
        movlw   4
        movwf   frames
pwm_frame:
        clrf    pwm_step
pwm_loop:
        movf    avg,W
        subwf   pwm_step,W      ; C = (pwm_step >= avg) -> LED off
        btfss   STATUS,C
        bsf     GPIO,PWM_LED
        btfsc   STATUS,C
        bcf     GPIO,PWM_LED
        incfsz  pwm_step,F      ; 256 steps x 9 cycles
        goto    pwm_loop
        decfsz  frames,F
        goto    pwm_frame
        goto    main_loop

        org     0x1FF
        movlw   0x54            ; factory OSCCAL

        end
