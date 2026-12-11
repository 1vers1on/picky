;==============================================================================
; edge_08_fullmem.asm  --  "breathing" LED that occupies ALL 512 program words
;
; Category : edge  (config group 8: internal RC, WDT ON, CP ON, MCLRE ON,
;                   __idlocs present, chip-dump OSCCAL word at 0x1FF)
;
; Hardware : internal 4 MHz RC -> 1 us per cycle
;            GP0 = LED driven by 8-bit software PWM (active high)
;            GP1 = unused output (driven low)
;            GP2 = heartbeat LED, toggles once per breath
;            GP3 = /MCLR
;
; Operation: a 128-entry sin^2 brightness table (0..255) is stepped through;
;   each table value is shown for 4 PWM frames (one frame = 256 PWM steps,
;   2309 cycles incl. call -> ~433 Hz PWM).  One full breath = 128 entries
;   ~ 1.19 s.  The watchdog (1:64 -> ~1.15 s nominal) is cleared every entry.
;
; Memory map (every word is programmed):
;   0x000-0x001  reset: MOVWF OSCCAL / GOTO init
;   0x002-0x00C  pwm_frame subroutine
;   0x00D-0x07D  defensive fill: "GOTO trap" (0xBFB) in all 113 unused words
;   0x07E-0x07F  sine_lookup: ANDLW 0x7F / ADDWF PCL,F
;   0x080-0x0FF  128-entry RETLW table (the computed jump reaches 0x080+W)
;   0x100-0x117  init + main loop (upper half: reachable by GOTO only)
;   0x118-0x1FA  NOP sled (227 x FILL 0x000) that slides into trap
;   0x1FB-0x1FE  trap: outputs off, all pins input, spin until the WDT resets
;   0x1FF        factory OSCCAL MOVLW
;
; Tricky points: the disassembler sees no unprogrammed (0xFFF) words at all;
;   it must classify 113 identical GOTOs and 227 NOPs as filler, find the
;   exact 128-entry table bounds (0x080..0x0FF, ends at the half boundary),
;   and notice that the main code in 0x100+ can only be reached by GOTO.
;==============================================================================
        list    p=12c508a
        #include <p12c508a.inc>

        __config _IntRC_OSC & _WDT_ON & _CP_ON & _MCLRE_ON    ; = 0xFF6
        __idlocs 0x2601

;------------------------------------------------------------------ RAM
idx     equ     0x07            ; position in the sine table (0..127)
duty    equ     0x08            ; current PWM duty
phase   equ     0x09            ; PWM phase counter
rep     equ     0x0A            ; frames left for the current table entry

;==============================================================================
        org     0x000
        movwf   OSCCAL
        goto    init

;------------------------------------------------------------------------------
; pwm_frame: W = duty (0..255).  Runs one full 256-step PWM period on GP0.
;   9 cycles per step, 8 for the last; incl. CALL/RETLW: 2309 cycles.
;------------------------------------------------------------------------------
pwm_frame:
        movwf   duty
        clrf    phase
pf_lp:  movf    duty,W
        subwf   phase,W         ; C = 1 when phase >= duty
        btfss   STATUS,C
        bsf     GPIO,GP0        ; phase <  duty : on
        btfsc   STATUS,C
        bcf     GPIO,GP0        ; phase >= duty : off
        incfsz  phase,F         ; 256 steps
        goto    pf_lp
        retlw   0

;---- defensive fill: any stray jump into unused low memory goes to trap ------
        fill    (goto trap), 0x07E-$

;------------------------------------------------------------------------------
; sine_lookup: W = index -> W = round(255 * sin^2(pi * index / 128))
; ADDWF PCL,F sits at 0x07F, so the table is 0x080..0x0FF (128 entries).
;------------------------------------------------------------------------------
sine_lookup:
        andlw   0x7F
        addwf   PCL,F
sine_tbl:
        dt      .0,.0,.1,.1,.2,.4,.5,.7   ; [0..7]
        dt      .10,.12,.15,.18,.21,.25,.29,.33   ; [8..15]
        dt      .37,.42,.47,.52,.57,.62,.67,.73   ; [16..23]
        dt      .79,.85,.90,.97,.103,.109,.115,.121   ; [24..31]
        dt      .127,.134,.140,.146,.152,.158,.165,.170   ; [32..39]
        dt      .176,.182,.188,.193,.198,.203,.208,.213   ; [40..47]
        dt      .218,.222,.226,.230,.234,.237,.240,.243   ; [48..55]
        dt      .245,.248,.250,.251,.253,.254,.254,.255   ; [56..63]
        dt      .255,.255,.254,.254,.253,.251,.250,.248   ; [64..71]
        dt      .245,.243,.240,.237,.234,.230,.226,.222   ; [72..79]
        dt      .218,.213,.208,.203,.198,.193,.188,.182   ; [80..87]
        dt      .176,.170,.165,.158,.152,.146,.140,.134   ; [88..95]
        dt      .128,.121,.115,.109,.103,.97,.90,.85   ; [96..103]
        dt      .79,.73,.67,.62,.57,.52,.47,.42   ; [104..111]
        dt      .37,.33,.29,.25,.21,.18,.15,.12   ; [112..119]
        dt      .10,.7,.5,.4,.2,.1,.1,.0   ; [120..127]

;==============================================================================
; init / main  (upper half)
;==============================================================================
        org     0x100
init:
        movlw   b'10001110'     ; OPTION: /GPWU=1, /GPPU=0, T0CS=0 (GP2 = I/O),
        option                  ; PSA=1 (prescaler -> WDT), PS=110 (1:64)
        clrf    GPIO
        movlw   b'00111000'     ; GP0,GP1,GP2 outputs
        tris    GPIO
        clrf    idx

main:
        clrwdt
        movf    idx,W
        call    sine_lookup     ; W = brightness for this step
        movwf   duty
        movlw   4               ; show it for 4 PWM frames
        movwf   rep
rep_lp: movf    duty,W
        call    pwm_frame
        decfsz  rep,F
        goto    rep_lp
        incf    idx,W           ; next table entry, wrap at 128
        andlw   0x7F
        movwf   idx
        btfss   STATUS,Z        ; completed a breath?
        goto    main
        movlw   1<<GP2
        xorwf   GPIO,F          ; toggle heartbeat LED
        goto    main

;---- NOP sled: anything landing here slides down into trap -------------------
        fill    0x000, 0x1FB-$

;------------------------------------------------------------------------------
; trap: safe state, then wait for the watchdog to reset the chip
;------------------------------------------------------------------------------
trap:
        clrf    GPIO
        movlw   0x3F
        tris    GPIO            ; all pins input
        goto    $               ; no CLRWDT here: WDT reset in ~1.15 s

        org     0x1FF
        movlw   0x26            ; factory OSCCAL value (chip dump)

        end
