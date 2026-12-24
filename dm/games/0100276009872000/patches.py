# ŌKAMI HD (0100276009872000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# FRAME_STEP as described there ("Registered patches"). FRAME_STEP replaces no frame step here (the profile sets no fps_target, so the host paces nothing; upstream's
# MATCH_CUTS below selects the game's own 60 Hz timing): it is used for its state page, from which the screen-shape stubs read the picture's width
from nso_asm import ADRP, B

# Screen shape (DM_SCREEN_ASPECT wider than 16:9; README.md "A screen wider than 16:9"). The state page's +0x64 is the output width the host chose (loader.c; 0 = the game's own
# 1920, and every stub then leaves the game's values). Stub bodies assembled with clang (the comments are their source); x16 / x17 are the scratch registers, s31 in the setters
def screen_shape(ctx):
    here, emit, site, put, STATE = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    LDR_W = 0xb9406610   # ldr w16,[x16,#0x64]    the output width

    def stub(off, orig, words, why, back=4, lead=()):
        """A branch at off to: the lead words (the site's own instructions that go first), adrp x16,state, the words, a branch back to off + back."""
        site(off, orig)
        start = here()
        for w in lead: emit(w)
        emit(ADRP(16, here(), STATE))
        for w in words: emit(w(here()) if callable(w) else w)   # a function gives a word that depends on where it lands (an adrp)
        emit(B(here(), off + back))
        put(off, [B(off, start)], why)

    # The window's textures (main+0x9610 makes them 1920x1080 whatever the render size) and the crop that centres the picture in the window (twice)
    stub(0x969c, 'e80f19b2', [LDR_W,
                              0xd280f008,   # mov x8,#0x780
                              0xf2c0f008,   # movk x8,#0x780,lsl #32   the site's value; the next instruction sets the height
                              0x34000050,   # cbz w16,+2
                              0xb3407e08],  # bfxil x8,x16,#0,#32      the width
         'window textures as wide as the output (state page output width; 0 = 1920)')
    stub(0x9730, 'e80f193229f08052', [LDR_W,
                                      0x5280f008,   # mov w8,#0x780
                                      0x34000050,   # cbz w16,+2
                                      0x2a1003e8,   # mov w8,w16
                                      0x11000509],  # add w9,w8,#1
         'window crop centred in the output width (window set-up)', back=8)
    stub(0xa398, 'e80f1932', [LDR_W,
                              0x5280f008,   # mov w8,#0x780
                              0x34000050,   # cbz w16,+2
                              0x2a1003e8],  # mov w8,w16
         'window crop centred in the output width (resize)')
    stub(0xa3a0, '29f08052', [LDR_W,
                              0x5280f029,   # mov w9,#0x781
                              0x34000050,   # cbz w16,+2
                              0x11000609],  # add w9,w16,#1
         'window crop centred in the output width (resize, the odd case)')

    # The render size: the resolution table's 1920x1080 entry (main+0x79ece0: 720x480, 1280x720, 1920x1080) takes the output width where it is read
    for off, orig, r in ((0x1b560, '14554029', 20), (0x1b238, '01084029', 1), (0x1b6d8, '16554029', 22)):
        stub(off, orig, [LDR_W,
                         0x34000090,            # cbz w16,+4
                         0x511e0011 | r << 5,   # sub w17,wR,#0x780
                         0x35000051,            # cbnz w17,+2
                         0x2a1003e0 | r],       # mov wR,w16
             'render size: the 1920x1080 entry as wide as the output', lead=[int.from_bytes(bytes.fromhex(orig), 'little')])

    # The virtual screen. The game works in the PlayStation 2's 512x448 frame; for 16:9 its screen is 680 units wide (512 for 4:3), from which it derives the half width, the left
    # edge (512 - width) / 2 and that edge in the PlayStation 2's screen coordinates, 2048 - width / 2. The 3D frustum (main+0xab6f4) and the 2D matrix take the width from the
    # screen object (main+0xc28b50, +0x8c), so a wider one shows more of the scene at the sides and keeps the 2D layer's size. Width for an output of w pixels: 680 w / 1920, even
    VSCREEN = lambda r, t: [0x52800220 | t,                  # mov wT,#17
                            0x1b007e00 | t << 16 | r,        # mul wR,w16,wT
                            0x1100c000 | r << 5 | r,         # add wR,wR,#48
                            0x52800c00 | t,                  # mov wT,#96
                            0x1ac00800 | t << 16 | r << 5 | r,   # udiv wR,wR,wT
                            0x531f7800 | r << 5 | r]         # lsl wR,wR,#1
    for off in (0xab3c0, 0xab84c):   # the two screen set-ups: everything follows from w9
        stub(off, '09558052', [LDR_W,
                               0x52805509,   # mov w9,#0x2a8
                               0x340000f0]   # cbz w16,+7
                              + VSCREEN(9, 17),
             'virtual screen as wide as the output (screen set-up)')
    for off, orig in ((0x1b1bc, '74220039'), (0x1b290, '282d00f9')):   # the two setters that store the constants: the fields again after their last store (x9 = the screen object)
        stub(off, orig, [LDR_W,
                         0x34000310]   # cbz w16,+24
                        + VSCREEN(17, 10) +
                        [0xb9008931,   # str w17,[x9,#0x88]     width
                         0x1e22023f,   # scvtf s31,w17
                         0xbd008d3f,   # str s31,[x9,#0x8c]
                         0x53017e2a,   # lsr w10,w17,#1        half
                         0xb900712a,   # str w10,[x9,#0x70]
                         0x1e22015f,   # scvtf s31,w10
                         0xbd00753f,   # str s31,[x9,#0x74]
                         0x5281000b,   # mov w11,#0x800        the left edge in the PlayStation 2's screen coordinates
                         0x4b0a016b,   # sub w11,w11,w10
                         0xb900592b,   # str w11,[x9,#0x58]
                         0x1e22017f,   # scvtf s31,w11
                         0xbd005d3f,   # str s31,[x9,#0x5c]
                         0x5280200b,   # mov w11,#0x100        the left edge in the 512 frame
                         0x4b0a016b,   # sub w11,w11,w10
                         0xb900412b,   # str w11,[x9,#0x40]
                         0x1e22017f,   # scvtf s31,w11
                         0xbd00453f],  # str s31,[x9,#0x44]
             'virtual screen as wide as the output (setter)', lead=[int.from_bytes(bytes.fromhex(orig), 'little')])

    # Full-width bars: the cutscenes' top and bottom borders and the like are drawn from the 16:9 screen's left edge (-84.0) over its width (680.0), two literals read by two
    # functions (main+0x5694b8, main+0x56ce08). They take the screen object's own left edge (+0x44) and width (+0x8c) instead, so the bars reach the sides of a wider screen
    # (their pattern is stretched by the same factor); left alone, the borders ended at the middle 16:9 with the scene showing beside them
    SCREEN_GOT = 0x9ab768   # the pointer to the screen object (main+0xc28b50)
    for off, orig, field in ((0x569708, '0ab144bd', 0x44), (0x569710, '2ea944bd', 0x8c), (0x56cf30, '29a944bd', 0x8c), (0x56cf34, '08b144bd', 0x44)):
        word = int.from_bytes(bytes.fromhex(orig), 'little')
        stub(off, orig, [LDR_W,
                         0x34000090,                                      # cbz w16,+4
                         lambda pc: ADRP(16, pc, SCREEN_GOT),             # adrp x16,<the screen object's pointer>
                         0xf9400210 | (SCREEN_GOT & 0xfff) // 8 << 10,    # ldr x16,[x16,#0x768]
                         0xbd400200 | field // 4 << 10 | word & 31],      # ldr sN,[x16,#field]
             'full-width bars from the screen\'s own left edge over its own width', lead=[word])
    ctx.capabilities.add('SCREEN_ASPECT')   # the launcher's Aspect ratio row (settings.tsv: fixups:SCREEN_ASPECT) shows only for a build whose stubs went in

FRAME_STEP = {'a4fddc7fd35b30cb763bf70c3213dcb7': screen_shape}

# The engine uses one byte to select the frame limiter and animation step together.
# Select its one-vsync, half-step mode at startup and when setting up a scene.
MATCH_CUTS = {'main': [
    {
        'name': 'Ōkami HD native 60 Hz timing',
        'functions': [
            {
                'size': 0xac4,
                'fingerprints': ['17033fc96217adac813ffd2d9ac0b123dd1155a2d68c2974536ffd0f0bda09ee'],
                'cuts': [(0x60c, 'e8031f32', 'e8030032', 'select 60 Hz when setting up a scene')],
            },
            {
                'size': 0x164,
                'fingerprints': ['2b9b6d39c03e279e84a5534a92a057a3ff3a181dbc0d3be32bf0546e3105548f'],
                'cuts': [(0x140, 'e8031f32', 'e8030032', 'select 60 Hz at startup and reset')],
            },
        ],
    },
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md)
BINDING = [
    {'what': 'screen shape: the window, the render size and the virtual screen\'s width (DM_SCREEN_ASPECT, wider than 16:9)', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': 'the output size is the host\'s, but the window\'s fixed size, the resolution table and the 680-unit virtual screen are constants in this build\'s code',
     'kept': 'the base game is the only build (no update exists); 15 sites in 9 functions to fingerprint for a build that may not come'},
    {'what': 'Ōkami HD native 60 Hz timing', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.0.0 startup and scene setup, limiter, animation and frame-counted timing consumers verified by disassembly',
     'why': 'Ōkami sets a game-owned clock and animation step behind its one-refresh NVN window. Both mode selectors must match to carry the default across updates.'},
]
