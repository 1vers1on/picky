; Standalone PICky assembler demo. Also compatible with gpasm.
; Toggle GP0 about every 200 ms, and build two example RETLW tables.
        list    p=12c508a
        #include <p12c508a.inc>
        __config _IntRC_OSC & _WDT_OFF & _CP_OFF & _MCLRE_OFF
        __idlocs 0xA551

        #define PAUSE d'200'
        cblock  0x07
ms_left
inner_count
        endc

; Each invocation gets its own labels. No hardware stack slot is used.
DELAY_MS macro count
        local   outer, inner
        movlw   count
        movwf   ms_left
outer:  movlw   d'249'
        movwf   inner_count
inner:  nop
        decfsz  inner_count,F
        goto    inner
        decfsz  ms_left,F
        goto    outer
        endm

        org     0
        movwf   OSCCAL          ; W holds the device's factory calibration.
        movlw   0xDF
        option
        clrf    GPIO
        movlw   b'00111110'
        tris    GPIO
again:  bsf     GPIO,GP0
        DELAY_MS PAUSE
        bcf     GPIO,GP0
        DELAY_MS PAUSE
        goto    again

        org     0x080
message:
        dt      "PICky ASM",0
        if ($-message) != d'10'
        error   "unexpected message length"
        endif

        org     0x090
bit_masks:
index   set     0
        while index < d'6'
        retlw   1<<index
index   set     index+1
        endw
        end
