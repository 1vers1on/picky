;==============================================================================
; edge_04_ascii_reserved.asm  --  one-button LED dimmer with embedded data
;                                 blocks full of reserved / invalid opcodes
;
; Category : edge  (config group 4: internal RC, WDT OFF, CP OFF, MCLRE ON,
;                   __idlocs present, chip-dump OSCCAL word at 0x1FF)
;
; Hardware : internal 4 MHz RC -> 1 us per cycle
;            GP0 = LED (software PWM, active high)
;            GP1 = push button to GND (weak pull-up)
;            GP3 = /MCLR
;
; Operation: 8-bit software PWM on GP0 (one PWM period = 255 steps of 11
;   cycles + 1 wrap step + button check = 2825 cycles ~ 2.83 ms, ~354 Hz).
;   Once per PWM period the button is sampled; each new press steps through
;   8 brightness levels via a gamma table.
;
; Data that is NEVER executed (a disassembler must not decode it as code):
;   1. 0x002..: copyright banner stored as raw 8-bit ASCII words (DW).  It is
;      not even readable by the firmware (the 12-bit core can only read
;      program memory through RETLW).  Uppercase letters 0x41..0x5A decode as
;      the reserved CLRW-variant range 0x041..0x05F, lowercase letters as
;      CLRF, digits/space/punctuation as MOVWF to low registers.
;   2. Inside init: a GOTO jumps over a 6-word "board options" block
;      containing reserved encodings 0x001, 0x005 (TRIS 5), 0x007 (TRIS 7),
;      0x008, 0x00F and 0x01F.
;   3. 0x1F0..0x1FE: production metadata (serial number / checksum) written
;      by the factory programmer: 0x010, 0x041, 0x05F, ... plus blank 0xFFF.
;   4. A junk padding word after a RETLW.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_ON  ; = 0xFFA
        __idlocs 0x4D2A

;------------------------------------------------------------------ RAM
phase   equ     0x07            ; free-running PWM phase 0..255
duty    equ     0x08            ; current PWM duty (0 = off, 255 = ~full)
level   equ     0x09            ; brightness level 0..7
flags   equ     0x0A            ; bit0 = button was already down
F_HELD  equ     0

;==============================================================================
        org     0x000
        movwf   OSCCAL          ; load factory calibration
        goto    init            ; jump over the banner

;---- 1. Copyright banner: raw ASCII, never executed, never read ------------
banner:
        dw      '(','C',')','2','0','2','6',' '
        dw      'P','I','C','k','y',' ','D','I','M',' ','v','1','.','2'
        dw      0x000           ; NUL terminator (also a NOP encoding)

;------------------------------------------------------------------------------
; gamma: W = level (0..7) -> W = perceptual PWM duty
;------------------------------------------------------------------------------
gamma:
        andlw   0x07
        addwf   PCL,F
        retlw   .0
        retlw   .2
        retlw   .6
        retlw   .14
        retlw   .30
        retlw   .62
        retlw   .126
        retlw   .255
        dw      0x05A           ; 4. padding junk word (reserved encoding), never reached

;------------------------------------------------------------------------------
; check_button: called once per PWM period.  Edge-detects a press on GP1 and
; steps the brightness level.  Returns W=1 if the level changed, else W=0.
; Stack depth 2 (calls gamma).
;------------------------------------------------------------------------------
check_button:
        btfsc   GPIO,GP1        ; pressed (low)?
        goto    cb_released
        btfsc   flags,F_HELD    ; still the same press -> nothing to do
        retlw   0
        bsf     flags,F_HELD
        incf    level,W
        andlw   0x07            ; 0..7, wraps back to off
        movwf   level
        call    gamma
        movwf   duty
        retlw   1
cb_released:
        bcf     flags,F_HELD
        retlw   0

;------------------------------------------------------------------------------
; init
;------------------------------------------------------------------------------
init:
        movlw   b'10011111'     ; OPTION: /GPWU=1, /GPPU=0 (pull-up GP1), T0CS=0,
        option                  ; T0SE=1, PSA=1 (to WDT), PS=111
        clrf    GPIO
        movlw   b'00111110'     ; GP0 output, rest inputs
        tris    GPIO
        goto    init2           ; ---- skip the board-options block ----
;---- 2. "board options" block for the production tester: DATA, not code -----
board_opts:
        dw      0x001           ; reserved opcode
        dw      0x005           ; would be TRIS 5 -- not a valid port on 12C508A
        dw      0x007           ; would be TRIS 7 -- not a valid port on 12C508A
        dw      0x008           ; reserved
        dw      0x00F           ; reserved
        dw      0x01F           ; reserved
init2:
        clrf    phase
        clrf    flags
        movlw   4               ; start at mid brightness (level 4)
        movwf   level
        call    gamma
        movwf   duty

;------------------------------------------------------------------------------
; main: software PWM.  11 cycles per step when phase != 0.
;------------------------------------------------------------------------------
pwm_loop:
        incf    phase,F         ; next PWM step
        movf    duty,W
        subwf   phase,W         ; phase - duty -> C = 1 if phase >= duty
        btfss   STATUS,C
        bsf     GPIO,GP0        ; phase <  duty : LED on
        btfsc   STATUS,C
        bcf     GPIO,GP0        ; phase >= duty : LED off
        movf    phase,F         ; once per period (phase wrapped to 0) ...
        btfss   STATUS,Z
        goto    pwm_loop
        call    check_button    ; ... sample the button
        goto    pwm_loop

;---- 3. Production metadata block (written by the programmer, not code) -----
        org     0x1F0
prod_meta:
        dw      0x010           ; serial number word 0 (reserved encoding)
        dw      0x041           ; serial number word 1 (reserved CLRW variant)
        dw      0x05F           ; serial number word 2 (reserved CLRW variant)
        dw      0x003           ; lot code (decodes as SLEEP!)
        dw      0x004           ; date code (decodes as CLRWDT)
        dw      0xA00           ; checksum lo (decodes as GOTO 0x000)
        dw      0x9FF           ; checksum hi (decodes as CALL 0x0FF)
        dw      0xFFF           ; blank (unprogrammed) word
        dw      0xFFF
        dw      0xFFF
        dw      0xFFF
        dw      0xFFF
        dw      0xFFF
        dw      0xFFF
        dw      0xFFF           ; 0x1FE

        org     0x1FF
        movlw   0x48            ; factory OSCCAL value (chip dump)

        end
