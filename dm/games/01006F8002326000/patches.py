# Animal Crossing: New Horizons (01006F8002326000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build
# ID (MATCH_FRAME_STEP as described there, "Registered patches"). The game has no frame step stubs: MATCH_FRAME_STEP only gives its main the state page that the screen shape stubs read
# (DM_SCREEN_ASPECT, as for Breath of the Wild); with DM_SCREEN_ASPECT unset the page stays zero and every stub runs the original instructions.
from collections import Counter
import struct

from nso_asm import ADRP, B
from nso_match import MatchError, _signed

# Screen shape (DM_SCREEN_ASPECT, loader.c): a screen taller than 16:9 keeps the picture's width (1920) and takes the height of the screen's ratio (state +0x48, 1344 at 1.43), the
# layout space 1280 x 2/3 of it (+0x4c, 896; +0x50 the same as a float). The game's platform config (on 3.0.3 vtable main+0x47fa0e0, no RTTI) hands its sizes out three ways:
#   main+0x5c9b44 (vtable main+0x47f9c08) fills the graphics create arg: +0x60 the display size (the table main+0x4076728 of 960x540 .. 3840x2160 by the mode at [main+0x512e2e0]
#     when [main+0x5131900] is set, else 1920x1080), +0x20 1280x720
#   main+0x5cdce0 (slot 7) a static display size main+0x4b87524 (the same choice), main+0x5cdd88 (slot 8) a static 1280.0 x 720.0 (main+0x4b87538)
#   main+0x5cdcb8 (slot 3) another arg's +0x14: 1920x1080
# Each stub is one bit of the conversion site mask (+0x54, DM_SCREEN_ASPECT_SITES, all on by default); a height of 0 (16:9) leaves the original value. x16 / x17 are free at every site
# A screen wider than 16:9 (an ultrawide display's 2.37:1; profile screen_aspect wide) is the same the other way round: the height stays and each width becomes the host's
# (state +0x64 u32 output width, 2568 at 2.37; +0x68 u32 layout width, 1712; +0x6c its float; 0 = 16:9), each mode of the display table its height x the output's width / 1080
# (720 → 1712, 1080 → 2568). Each stub below tests the taller screen first (+0x48), then the wider one (its own offset), and runs the site's original instruction last.
_size_sites = [
    # (the locator's site, the original instruction (None: the one found), the taller screen's words after ldr w17, [x16, #0x48], the wider screen's state offset, its words after that load, reason)
    ('ui_base_a', 0x290c2029,   # stp w9, w8, [x1, #0x60]
     [0x1b117d28,    # mul w8, w9, w17        height = width x the output's height / 1920 (each mode of the table: 960 → 672, 1280 → 896, 1920 → 1344)
      0x5280f011,    # mov w17, #1920
      0x1ad10908],   # udiv w8, w8, w17
     0x64,
     [0x1b117d09,    # mul w9, w8, w17        width = height x the output's width / 1080 (720 → 1712, 1080 → 2568)
      0x52808711,    # mov w17, #1080
      0x1ad10929],   # udiv w9, w9, w17
     'graphics create arg +0x60: the display size in the screen\'s shape (bit 0)'),
    ('ui_base_b', 0xf9001028,   # str x8, [x1, #0x20]
     [0xb9404e11,    # ldr w17, [x16, #0x4c]  the layout height
      0xb3607e28],   # bfi x8, x17, #32, #32  1280 x the layout height
     0x68,
     [0xb3407e28],   # bfxil x8, x17, #0, #32 the layout width x 720
     'graphics create arg +0x20: the layout size in the screen\'s shape (bit 1)'),
    ('ui_w_scale', 0x29002149,   # stp w9, w8, [x10]
     [0x1b117d28, 0x5280f011, 0x1ad10908],   # as the first
     0x64,
     [0x1b117d09, 0x52808711, 0x1ad10929],
     'platform config slot 7: the static display size in the screen\'s shape (bit 2)'),
    ('ui_h_scale', None,         # str x9, [x8, #imm]: the build's own (found['ui_h_str'])
     [0xb9405211,    # ldr w17, [x16, #0x50]  the layout height as a float
      0xb3607e29],   # bfi x9, x17, #32, #32  1280.0 x the layout height
     0x6c,
     [0xb3407e29],   # bfxil x9, x17, #0, #32 the layout width as a float x 720.0
     'platform config slot 8: the static layout size in the screen\'s shape (bit 3)'),
    ('ui_set_0', 0xf8014028,   # stur x8, [x1, #0x14]
     [0xb3607e28],   # bfi x8, x17, #32, #32  1920 x the output's height
     0x64,
     [0xb3407e28],   # bfxil x8, x17, #0, #32 the output's width x 1080
     'platform config slot 3: the arg\'s 1920x1080 in the screen\'s shape (bit 4)'),
]

# The HUD at the taller screen's edges: duo_anchor.c, compiled by clang to position-independent code without data (-O2 -ffreestanding -fno-builtin -fno-stack-protector
# -fno-jump-tables -fno-asynchronous-unwind-tables; the words of its __text, duo_calc at _duo_calc). nn::ui2d::Pane::Calculate (vtable slot 19)
# calls CalculateGlobalMatrix when the pane or a parent changed and returns right before the children's Calculate (vtable +0x98): the stub there
# calls duo_calc(pane, state + 0x80, nn::ui2d::Pane::DrawSelf) while the output's height is set (bit 9 of the sites). x0..x18 and x30 are dead there (the function reloads
# x30 from its frame), d8 is callee-saved
_duo_anchor = 'bd4000221e202048540000a1bd4020201e20200854000041d65f03c0f9400c08b4ffffc852800609aa0803eaf9400d4bb400008baa0b03ea7100052954ffff81bd40554052a88f491e2701211e2120001e2e10001e2f10011e20ac20bd4020231e20206854000880bd402422bd4070042d4a40011e2408251e2488211e2020a81e254c26bd4084051e250a071e258a011e2020e81e274c30f94014099100800abd4010211e2108011e2120c0540002abbd407c111e20c23252a8440b1e2701731e3308131e332240540001c5eb0a013f54fffa41f9400008f9405508eb02011f54fff9c0fc4740006e0060006e0404806e1c06204f8290003d801c00d65f03c0eb0a013f54001820f9405809d28bea0af2ad286af2cc6e4af2ecad8aeb0a013f540016e13942e00971017d3f54001681f9400009f9405529eb02013f540016001e240840bd007000fc4740000f829000fc074000bd4080001e2008401e2508412d100400bd4088001e200840bd008800d65f03c0bd4070012d4a10031e2108651e2188611e2020a81e254c23bd4084051e2508811e2588841e2020281e214c84f94014099100800abd4010211e2108011e212060540003cbbd4014261e2608061e2620805400034bbd4018261e2608061e262080540002c8bd407c061e20c0c652a8440b1e2701671e2708071e2720c0540001e5bd408c061e20c0d01e27220054000165eb0a013f54fff081f9400008f9405508eb02011f54fff000bd400420bd4080011e2108001400001ceb0a013f540004c1bd4014261e2608061e2620805400044b52a886891e2701261e260806bd4004271e3010101f0740c61e26208054000345bd408c061e20c0d052a844091e2701311e3108111e31220054000265f9400009f9405529eb02013f540001e0bd4080001e2008e0bd008000bd4004201e2008a0bd008400bd400420bd4088011e210800bd008800bd4004201e2008c0bd008c00d65f03c01e2008421e2c1005aa0003e914000003f9400d29b4000309bd405126bd4071271e2708c61e20c0c61e2120c054ffff2bbd405526bd4085271e2708d01e2788c61e2022081e304cc6bd4014271e2708071e2508f01e3020c01e27a4c054fffda5f940012af940554aeb02015f54fffd2117ffff381e212060540000abbd4014251e2508051e25208054ffe64af9400009f940552952a8500a1e2701451e250805eb02013f540000811e2520601e25548854ffe5045280060914000004aa0a03e87100052954000f20f9400d0ab4000e2abd4071032d4a19041e2308871e2388831e2020e81e274c63bd4085041e2408c71e2488c41e2020e81e274c841e212060540000abbd4014261e2608061e26208054fffd6af9400108f9405508eb02011f54ffe1811e2520601e25548854fffc8417ffff08bd4014221e22080514000026bd4014251e250805529c290972a7ef491e2701311e3108b11e3122001a9fa7e95291eb8a72a7f04a1e2701511e3108b11e3122001a9f95295293334a72a7f32a1e2701511e3108b11e3122005400004a37000229f9400009f9405529eb02013f540001a039416c081e240840bd007000fc4740000f829000fc0740007200051f54ffdc81bd407c001e200840bd007c00d65f03c01e20c0e21e2120c01e25a44854ffdb8af9400009f940552952a8500a1e2701421e2208041e2420c0fa42412054ffda80f9405809d28be98af2aea86af2ce6e4af2ee4deaeb0a013f54ffd9a01e2008625280060914000009f9400108f94055081e242060fa42410054ffd8a1aa0a03e87100052954000680f9400d0ab400058abd405103bd4071061e2608671e2688631e2020e81e274c631e21206054fffdebbd405506bd4085071e2708c61e20c0c61e2520c054fffd2b17ffffed2d460d011e2308631f010c211e2a10031e23202054ffd56cbd407c011e20c02152a879081e2701031e2308031e23202052a870e81e27010152a86cc81e2701031e21ac611e210801bd408c001e20c0031e21206054ffd36b1e2140411e2020081e21cc411e212800bd008c00d65f03c02d460d011e2308631f010c211e2a10031e23202054ffd1ecbd407c011e20c02352a879081e2701041e2408001e20206054ffd10b1e2140401e2020281e20cc401e202820bd007c00d65f03c0'
_duo_calc = 0x0


def _bl(frm, to): return 0x94000000 | (((to - frm) >> 2) & 0x3FFFFFF)
def _tbz17(bit, n): return 0x36000011 | (bit << 19) | ((n & 0x3FFF) << 5)   # tbz w17, #bit, +n words
def _cbz17(n): return 0x34000011 | ((n & 0x7FFFF) << 5)                    # cbz w17, +n words
def _cbnz17(n): return 0x35000011 | ((n & 0x7FFFF) << 5)                   # cbnz w17, +n words
def _ldr17(off): return 0xB9400211 | ((off // 4) << 10)                     # ldr w17, [x16, #off]


def _shaped(bit, tall, woff, wide):
    """The words after ADRP x16 (state) of a stub that follows both shapes: sites bit off or 16:9: on to the end; the output's height set (+0x48, in w17): the taller
    screen's words; else the wider screen's state word at woff loaded into w17 and, when set, its words. The caller emits what follows the end"""
    nt, nw = len(tall), len(wide)
    end = 7 + nt + nw
    return [0xB9405611, _tbz17(bit, end - 1),          # ldr w17, [x16, #0x54] (the sites); tbz w17, #bit, end
            0xB9404A11, _cbz17(nt + 2),                # ldr w17, [x16, #0x48] (the output's height); cbz w17, wide (word 5 + nt)
            *tall, 0x14000000 | (end - (4 + nt)),      # the taller screen's words; b end
            _ldr17(woff), _cbz17(end - (6 + nt)),      # wide: ldr w17, [x16, #woff]; cbz w17, end
            *wide]


def _find_unique_text(module, hex_pat, label):
    pat = bytes.fromhex(hex_pat)
    limit = min(module.text_end, len(module.image)) - len(pat)
    hits = []
    pos = 0
    while pos <= limit:
        idx = module.image.find(pat, pos, module.text_end)
        if idx < 0:
            break
        if idx % 4 == 0:
            hits.append(idx)
        pos = idx + 4
    if len(hits) != 1:
        raise MatchError(f'expected 1 {label} site in .text, found {len(hits)}')
    return hits[0]


def _find_plt(module, sym):
    hits = []
    limit = min(module.text_end, len(module.image)) - 16
    for off in range(0, limit, 4):
        if module._plt_import(off) == sym:
            hits.append(off)
    if len(hits) != 1:
        raise MatchError(f'expected 1 {sym} PLT stub, found {len(hits)}')
    return hits[0]


def _fde_of(module, off, label):
    matches = [s for s, e in module.functions.items() if s <= off < e]
    if len(matches) != 1:
        raise MatchError(f'{label} at {off:#x} has no unique FDE')
    return matches[0]

def _locate_screen_shape(module):
    """Locate SetProjectionMtx and all 18 DM_SCREEN_ASPECT screen-shape sites + PLTs structurally."""
    spm_hit = _find_unique_text(
        module, '280040f9290840f9091000f9080800f9281040f9291840f9092000f9081800f9c0035fd6', 'SetProjectionMtx')
    base = _fde_of(module, spm_hit, 'SetProjectionMtx')
    spm_ret = spm_hit + 0x20

    calc_hit = _find_unique_text(module, '09011c126910492a', 'Pane::Calculate')
    calc_fn = _fde_of(module, calc_hit, 'Pane::Calculate')
    calc_site = calc_hit + 0x20
    if (struct.unpack_from('<I', module.image, calc_site - 4)[0] & 0xfc000000) != 0x94000000:
        raise MatchError('Pane::Calculate call to CalculateGlobalMatrix missing')
    if struct.unpack_from('<I', module.image, calc_site)[0] != 0x39416268:
        raise MatchError('Pane::Calculate ldrb w8, [x19, #0x58] mismatch')

    # nn::ui2d::Pane::DrawSelf sits 2 vtable slots (+16 bytes) after Pane::Calculate and is `ret` (`0xd65f03c0`).
    draw_self_counts = Counter()
    for pos in range(module.text_end, len(module.image) - 24, 8):
        if struct.unpack_from('<Q', module.image, pos)[0] == calc_fn:
            cand = struct.unpack_from('<Q', module.image, pos + 16)[0]
            if 0 <= cand < module.text_end - 4 and struct.unpack_from('<I', module.image, cand)[0] == 0xd65f03c0:
                draw_self_counts[cand] += 1
    if not draw_self_counts:
        raise MatchError('failed to find nn::ui2d::Pane::DrawSelf in Pane vtables')
    top = draw_self_counts.most_common(2)
    if len(top) > 1 and top[0][1] == top[1][1]:
        raise MatchError(f'ambiguous Pane::DrawSelf candidates: {top}')
    draw_self = top[0][0]

    ui_base_hit = _find_unique_text(module, '0887805209f0805229200c2908a080d20910a052085ac0f2', 'graphics create arg')
    ui_base_a = ui_base_hit + 8
    ui_base_b = ui_base_hit + 0x1c
    if struct.unpack_from('<I', module.image, ui_base_a)[0] != 0x290c2029 or struct.unpack_from('<I', module.image, ui_base_b)[0] != 0xf9001028:
        raise MatchError('graphics create arg store mismatch')

    ui_set_0_hit = _find_unique_text(module, '48008052280000b908f080d20887c0f2284001f8', 'platform config slot 3')
    ui_set_0 = ui_set_0_hit + 0x10

    w_scale_hit = _find_unique_text(module, '0987805208f08052', 'platform config slot 7')
    w_fn = _fde_of(module, w_scale_hit, 'platform config slot 7')
    w_end = module.functions[w_fn]
    ui_w_scale = None
    for off in range(w_scale_hit, w_end - 16, 4):
        if struct.unpack_from('<I', module.image, off)[0] == 0x29002149:  # stp w9, w8, [x10]
            bl_w = struct.unpack_from('<I', module.image, off + 12)[0]
            if (bl_w & 0xfc000000) == 0x94000000:
                tgt = off + 12 + _signed(bl_w & 0x3ffffff, 26) * 4
                if module._plt_import(tgt) == '__cxa_guard_release':
                    ui_w_scale = off
                    break
    if ui_w_scale is None:
        raise MatchError('platform config slot 7 stp w9, w8, [x10] before __cxa_guard_release not found')

    h_hits = []
    for h_fn, offs in module.callers('__cxa_guard_release').items():
        h_end = module.functions[h_fn]
        for rel in offs:
            bl_off = h_fn + rel
            if bl_off < h_fn + 24 or bl_off + 4 > h_end:
                continue
            movk_w = struct.unpack_from('<I', module.image, bl_off - 8)[0]
            str_w = struct.unpack_from('<I', module.image, bl_off - 4)[0]
            if movk_w != 0xf2e88689 or (str_w & 0xffc003ff) != 0xf9000109:
                continue
            if any(struct.unpack_from('<I', module.image, p)[0] == 0xd2a89409 for p in range(h_fn, bl_off - 8, 4)):
                h_hits.append((bl_off - 4, str_w))
    if len(h_hits) != 1:
        raise MatchError(f'expected 1 platform config slot 8 site, found {len(h_hits)}')
    ui_h_scale, ui_h_str = h_hits[0]

    res_tab_a = _find_unique_text(module, '0005402d48e582b9', 'resolution table')
    res_tab_b = res_tab_a + 0x2c
    if struct.unpack_from('<I', module.image, res_tab_b)[0] != 0x2d400d02:
        raise MatchError('resolution table second load mismatch')

    drawinfo_w = _find_unique_text(module, '189ea8d2e0030091f890e8f2', 'DrawInfo float height') + 8
    drawinfo_h = _find_unique_text(module, '08f080d20887c0f2ca2213a9', 'DrawInfo int height') + 4

    tanf_plt = _find_plt(module, 'tanf')
    atanf_plt = _find_plt(module, 'atanf')

    field_cam_a = _find_unique_text(module, '80ce42bd01102c1e0808211ea0a200bd', 'field camera fovy')
    field_cam_b = field_cam_a + 0x4c
    tan_bl = struct.unpack_from('<I', module.image, field_cam_a + 0x2c)[0]
    if (tan_bl & 0xfc000000) != 0x94000000 or field_cam_a + 0x2c + _signed(tan_bl & 0x3ffffff, 26) * 4 != tanf_plt:
        raise MatchError('field camera tanf call mismatch')
    if struct.unpack_from('<I', module.image, field_cam_b)[0] != 0xbd42ce80:
        raise MatchError('field camera second fovy load mismatch')

    game_cam = _find_unique_text(module, 'a8469f52c891a77277fe40f90101271ee0f240bd0008211e0808291e', 'game camera fovy') + 0x18

    # A wider screen's scissors and captures (bit 12): nn::ui2d::Scissor::Draw's scvtf s7, w8 of the layout width, the game ScissorPane's frame buffer loads (ldp s4, s7, [x8, #8]!,
    # then the first ldr x8, [x8] after it in the same function), the game CapturePane's scale to the render target (fdiv s3, s0, s2)
    scissor_draw = _find_unique_text(module, '0701221e2801082a', 'Scissor::Draw layout width')
    sp_clamp = _find_unique_text(module, '041dc12d', 'ScissorPane frame buffer size')
    sp_fn = _fde_of(module, sp_clamp, 'ScissorPane frame buffer size')
    sp_copy = next((o for o in range(sp_clamp + 4, module.functions[sp_fn] - 4, 4) if struct.unpack_from('<I', module.image, o)[0] == 0xf9400108), None)
    if sp_copy is None:
        raise MatchError('ScissorPane frame buffer copy (ldr x8, [x8]) not found')
    capture = _find_unique_text(module, '0318221e2218241e', 'CapturePane render target scale')

    return base, {
        'spm_delta': spm_ret - base,
        'calc_delta': calc_site - base,
        'draw_self_delta': draw_self - base,
        'tanf_delta': tanf_plt - base,
        'atanf_delta': atanf_plt - base,
        'ui_base_a_delta': ui_base_a - base,
        'ui_base_b_delta': ui_base_b - base,
        'ui_w_scale_delta': ui_w_scale - base,
        'ui_h_scale_delta': ui_h_scale - base,
        'ui_h_str': ui_h_str,
        'ui_set_0_delta': ui_set_0 - base,
        'res_tab_a_delta': res_tab_a - base,
        'res_tab_b_delta': res_tab_b - base,
        'drawinfo_w_delta': drawinfo_w - base,
        'drawinfo_h_delta': drawinfo_h - base,
        'field_cam_a_delta': field_cam_a - base,
        'field_cam_b_delta': field_cam_b - base,
        'game_cam_delta': game_cam - base,
        'scissor_draw_delta': scissor_draw - base,
        'sp_clamp_delta': sp_clamp - base,
        'sp_copy_delta': sp_copy - base,
        'capture_delta': capture - base,
    }


def screen_shape(ctx):
    here, emit, site, put, STATE = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    base, f = ctx.base, ctx.found
    at_ = lambda key: base + f[f'{key}_delta']
    _pane_draw_self, _tanf_plt, _atanf_plt = at_('draw_self'), at_('tanf'), at_('atanf')
    for bit, (key, orig, tall, woff, wide, why) in enumerate(_size_sites):   # bits 0 to 4, in the table's order
        at, orig = at_(key), f['ui_h_str'] if orig is None else orig
        site(at, struct.pack('<I', orig).hex())
        start = here(); emit(ADRP(16, here(), STATE))
        for w in _shaped(bit, tall, woff, wide): emit(w)
        emit(orig); emit(B(here(), at + 4))
        put(at, [B(at, start)], why)
    # Every frame main+0x1527ebc picks the resolution table's mode (3, 1920x1080, in the console mode; 1, 1280x720, handheld) into [main+0x512e2e0] / +0x2e4, divides the
    # entry by the framebuffer's size ([main+0x59ea928] +0x3a8 / +0x3ac) into the 3D views' render scale (+0x4c8 / +0x4cc), and sets the display buffer's crop
    # ([main+0x59e77d8] +0x50, +0x4c..+0x58) to the entry: the presented picture was cropped back to the top 1920x1080 of the 1920x1344 window. The two loads of the
    # entry (main+0x1527f00, main+0x1527f2c) take the height of the screen's shape, the width x the output's height / 1920 in integers (1920 → 1344 exactly; a float
    # product truncated to 1343). Bit 7 of the sites. s4.. and x16 / x17 are free there
    # A wider screen: the width x the output's width / 1080 from the height in the same way (1080 → 2568)
    # On a wider screen only the crop takes the wider entry (bit 11): with the render scale's load widened too (bit 7), the 3D views drew 2568 wide and the game
    # crashed at the first character's setup (Mac, a new game at 2.37, 200 s in: CRASH pc=main+0x38497e0, a null at [x22+0xa0]; every run, and with bit 7 alone).
    # Left at 1920, the views render at 0.75 of the width and are stretched to it (a little softer). Open: what holds 1920 there
    for bit, key, orig, tall, wide in ((7, 'res_tab_a', 0x2d400500, (0x1e380010, 0x1e220201), ()),                         # ldp s0, s1, [x8]; fcvtzs w16, s0; scvtf s1, w16 (taller only)
                                       (11, 'res_tab_b', 0x2d400d02, (0x1e380050, 0x1e220203), (0x1e380070, 0x1e220202))):   # ldp s2, s3, [x8]; fcvtzs w16, s2 | s3; scvtf s3 | s2, w16 (the crop: bit 11)
        at = at_(key)
        site(at, struct.pack('<I', orig).hex())
        start = here(); emit(orig)   # the original load
        emit(ADRP(16, here(), STATE))
        for w in _shaped(bit, [tall[0],      # fcvtzs w16, <width>
                             0x1b117e10,     # mul w16, w16, w17
                             0x5280f011,     # mov w17, #1920
                             0x1ad10a10,     # udiv w16, w16, w17
                             tall[1]],       # scvtf <height>, w16
                         0x64,
                            [wide[0],        # fcvtzs w16, <height>
                             0x1b117e10,     # mul w16, w16, w17
                             0x52808711,     # mov w17, #1080
                             0x1ad10a10,     # udiv w16, w16, w17
                             wide[1]] if wide else []):   # scvtf <width>, w16
            emit(w)
        emit(B(here(), at + 4))
        put(at, [B(at, start)], ('resolution table entry of the frame, the render scale: the taller screen\'s height (bit 7)' if bit == 7 else 'resolution table entry of the frame, the crop: in the screen\'s shape (bit 11)'))
    # The layouts' DrawInfo ([+0x60] of the renderer at main+0x31cee50) takes the framebuffer's size twice, 1920.0 x 1080.0 at +0x108 (main+0x31cee58..60) and 1920 x 1080
    # at +0x138 (main+0x31cee98..9c), which nn::ui2d's scissors and captures map the screen with: both take the output's height. Each stub runs the site's original movk
    # first. v16 is dead there (a call follows with x0 only), x16 / x17 free. Bit 8 of the sites
    # A wider screen: the output's width (+0x64) in the low halves instead
    for key, orig, tall, wide in (('drawinfo_w', 0xf2e890f8, (0x1e230230, 0x1e260211, 0xb3607e38), (0x1e230230, 0x1e260211, 0xb3407e38)),   # movk x24, #0x4487, lsl #48; ucvtf s16, w17; fmov w17, s16; bfi x24, x17, #32, #32 | bfxil x24, x17, #0, #32
                                  ('drawinfo_h', 0xf2c08708, (0xb3607e28,), (0xb3407e28,))):                                                   # movk x8, #0x438, lsl #32; bfi x8, x17, #32, #32 | bfxil x8, x17, #0, #32
        at = at_(key)
        site(at, struct.pack('<I', orig).hex())
        start = here(); emit(orig)
        emit(ADRP(16, here(), STATE))
        for w in _shaped(8, tall, 0x64, wide): emit(w)
        emit(B(here(), at + 4))
        put(at, [B(at, start)], 'layouts\' DrawInfo: the framebuffer\'s size in the screen\'s shape (bit 8)')
    # The scene camera's vertical angle: the field camera (main+0x7a8xxx) keeps it in radians at +0x2cc (0.384, 22 degrees, on the island) and reads it twice, for its
    # sead::PerspectiveProjection ([+0x80] of the view, main+0x7a895c: fovy +0xa0 and the half angle's sin / cos / tan) and for main+0x151424c (main+0x7a89a8), the views
    # that follow it. Their aspect already follows the taller viewport (1.43), so the picture kept the vertical angle and lost a fifth of each side (Mac, an island
    # save: the tent 1.23 times as wide as at 16:9). Both loads widen it to 2 atan(tan(fovy / 2) k), k = (16/9) / the screen's ratio (state +0x5c), so the sides are
    # 16:9's and the taller screen shows more above and below; every view and its culling take the wider angle from there, and the camera writes +0x2cc afresh, so it
    # never widens twice. The second site's x0 is main+0x151424c's argument: saved around the calls. Bit 5 of the sites
    for at in (at_('field_cam_a'), at_('field_cam_b')):
        site(at, '80ce42bd')
        start = here(); emit(0xbd42ce80)   # orig: ldr s0, [x20, #0x2cc]
        emit(ADRP(16, here(), STATE))
        emit(0xb9405611)   # ldr w17, [x16, #0x54]   sites
        emit(0x362801b1)   # tbz w17, #5, back (+13)
        emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
        emit(0x34000171)   # cbz w17, back (+11)
        emit(0xf81f0fe0)   # str x0, [sp, #-16]!
        emit(0x1e2c1001)   # fmov s1, #0.5
        emit(0x1e210800)   # fmul s0, s0, s1
        emit(_bl(here(), _tanf_plt))
        emit(ADRP(16, here(), STATE))
        emit(0xbd405e01)   # ldr s1, [x16, #0x5c]   k
        emit(0x1e210800)   # fmul s0, s0, s1
        emit(_bl(here(), _atanf_plt))
        emit(0x1e202800)   # fadd s0, s0, s0        the widened angle
        emit(0xf84107e0)   # ldr x0, [sp], #16
        emit(B(here(), at + 4))
        put(at, [B(at, start)], 'field camera: its vertical angle widened so the taller screen keeps 16:9\'s sides (bit 5)')
    code = here()
    for i in range(0, len(_duo_anchor), 8): emit(int(_duo_anchor[i:i + 8], 16))
    calc_at = at_('calc')
    site(calc_at, '68624139')
    start = here(); emit(ADRP(16, here(), STATE))
    emit(0xb9405611)   # ldr w17, [x16, #0x54]   sites
    emit(0x36480151)   # tbz w17, #9, orig (+10)
    emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
    emit(_cbnz17(3))   # cbnz w17, call
    emit(_ldr17(0x64)) # ldr w17, [x16, #0x64]   the output's width (0 = 16:9)
    emit(_cbz17(6))    # cbz w17, orig
    emit(0xaa1303e0)   # call: mov x0, x19       the pane
    emit(0x91020201)   # add x1, x16, #0x80      the parameters
    emit(ADRP(2, here(), _pane_draw_self)); emit(0x91000042 | ((_pane_draw_self & 0xFFF) << 10))   # add x2, x2, #lo12: nn::ui2d::Pane::DrawSelf
    emit(_bl(here(), code + _duo_calc))
    emit(0x39416268)   # orig: ldrb w8, [x19, #0x58]
    emit(B(here(), calc_at + 4))
    put(calc_at, [B(calc_at, start)], 'nn::ui2d::Pane::Calculate after the global matrix: duo_calc (the HUD at the taller screen\'s edges, full-screen backgrounds stretched)')
    # The field of view: the game camera (main+0x386a6a0, the scene camera's update) copies its sead::PerspectiveProjection ([camera +0x80]: near +0x98, far +0x9c,
    # fovy +0xa0, its half angle's sin / cos / tan +0xa4..+0xac, aspect +0xb0) into its parameters ([camera +0x1f8] + 0x108), sets near, far and the vertical angle
    # there from the parameters (+0xe8, +0xec, +0xf0 in degrees x pi/180) and copies them back. A taller picture of the same vertical angle shows less at the sides:
    # the angle is widened where it is computed (main+0x386a7a0: fmul s8, s0, s9, the half angle; s9 = 0.5) to 2 atan(tan(fovy / 2) k), k = (16/9) / the screen's
    # ratio (state +0x5c), so the sides stay those of 16:9 and the taller screen shows more above and below. The degrees come from the parameters every time, so it
    # never widens twice, and everything after it (sin / cos / tan, the copy back, the matrix, culling) takes the wider angle. Bit 5 of the sites. Caller-saved
    # registers are dead there but s0 (the game calls sinf right after)
    game_cam_at = at_('game_cam')
    site(game_cam_at, '0808291e')
    start = here(); emit(ADRP(16, here(), STATE))
    emit(0xb9404a11)   # ldr w17, [x16, #0x48]   the output's height (0 = 16:9)
    emit(0x34000171)   # cbz w17, orig (+11)
    emit(0xb9405611)   # ldr w17, [x16, #0x54]   sites
    emit(0x36280131)   # tbz w17, #5, orig (+9)
    emit(0x1e2c1002)   # fmov s2, #0.5
    emit(0x1e220800)   # fmul s0, s0, s2
    emit(_bl(here(), _tanf_plt))
    emit(ADRP(16, here(), STATE))
    emit(0xbd405e01)   # ldr s1, [x16, #0x5c]   k
    emit(0x1e210800)   # fmul s0, s0, s1
    emit(_bl(here(), _atanf_plt))
    emit(0x1e202800)   # fadd s0, s0, s0        the widened angle
    emit(0x1e290808)   # orig: fmul s8, s0, s9
    emit(B(here(), game_cam_at + 4))
    put(game_cam_at, [B(game_cam_at, start)], 'game camera: the vertical angle widened so the taller screen keeps 16:9\'s sides (bit 5)')
    # The layouts' projection: nn::ui2d::DrawInfo::SetProjectionMtx (main+0x265100, 13 callers) copies the game's projection of a layout's rectangle (1920x1080 or
    # 1280x720) into DrawInfo +0x10 (4x4). On the taller screen it would stretch every layout to it; its y row is divided by the vertical stretch (layout height / 720,
    # state +0x84) before the return, so layouts keep their shape, centred, with room above and below (the edges and backgrounds: duo_calc). Indices 1, 4, 5, 6, 7, 9
    # and 13 are the y row in either storage order (row-major 4..7, column-major 1, 5, 9, 13); the others of the union are zero in any projection without rotation.
    # Only a 16:9 projection is divided (|m5| / |m0| within 5 % of 16/9: the layouts' perspective camera, m0 1.545, m5 2.747, fovy 40 degrees): the game copies a
    # DrawInfo's projection into another, and the title's layouts came out divided twice (0.65 of their height); another shape (a square render target) is left
    # alone. Bit 6 of the sites. At the return s0..s4 are free
    spm_at = at_('spm')
    site(spm_at, 'c0035fd6')
    start = here(); emit(ADRP(16, here(), STATE))
    words = [0xb9405611,       # ldr w17, [x16, #0x54]
             _tbz17(6, 44),    # tbz w17, #6, ret (word 45)
             0xb9404a11,       # ldr w17, [x16, #0x48]   the output's height
             _cbnz17(3),       # cbnz w17, check
             _ldr17(0x64),     # ldr w17, [x16, #0x64]   the output's width (a wider screen)
             _cbz17(40),       # cbz w17, ret
             0xbd401001,       # check: ldr s1, [x0, #0x10]
             0x1e20c021,       # fabs s1, s1
             0xbd402402,       # ldr s2, [x0, #0x24]
             0x1e20c042,       # fabs s2, s2
             0x5291c731,       # mov w17, #0x8e39
             0x72a7fc71,       # movk w17, #0x3fe3, lsl #16
             0x1e270223,       # fmov s3, w17
             0x1e230823,       # fmul s3, s1, s3
             0x7ea3d443,       # fabd s3, s2, s3
             0x529999b1,       # mov w17, #0xcccd
             0x72a7a991,       # movk w17, #0x3d4c, lsl #16
             0x1e270224,       # fmov s4, w17
             0x1e240824,       # fmul s4, s1, s4
             0x1e242060,       # fcmp s3, s4
             0x5400032c,       # b.gt ret (+25)   not 16:9: as it is
             0xb9404a11,       # ldr w17, [x16, #0x48]
             _cbz17(24),       # cbz w17, wide (word 46)
             0xbd408600]       # ldr s0, [x16, #0x84]   the vertical stretch
    for i in (1, 4, 5, 6, 7, 9, 13):   # the y row
        o = (0x10 + 4 * i) // 4
        words += [0xbd400001 | (o << 10), 0x1e201821, 0xbd000001 | (o << 10)]   # ldr s1, [x0, #0x10 + 4 i]; fdiv s1, s1, s0; str s1, [x0, #0x10 + 4 i]
    words += [0xd65f03c0,      # ret (word 45)
              0xbd40a600]      # wide: ldr s0, [x16, #0xa4]   the horizontal stretch
    for i in (0, 1, 2, 3, 4, 8, 12):   # the x row in either storage order (row-major 0..3, column-major 0, 4, 8, 12); 1 and 4 are zero without rotation
        o = (0x10 + 4 * i) // 4
        words += [0xbd400001 | (o << 10), 0x1e201821, 0xbd000001 | (o << 10)]
    words += [0xd65f03c0]      # ret
    assert len(words) == 69 and words[45] == words[68] == 0xd65f03c0 and words[46] == 0xbd40a600, 'the branch offsets above'
    for w in words: emit(w)
    put(spm_at, [B(spm_at, start)], 'nn::ui2d::DrawInfo::SetProjectionMtx: the y row divided by the vertical stretch, layouts in their own shape (bit 6)')
    # nn::ui2d::Scissor's Draw (vtable main+0x474d640 slot 20, main+0x2856e0) maps its pane's rectangle to the viewport (DrawInfo +0x100..+0x10c) through a layout width
    # of its own, the integer at DrawInfo +0xe0 (the viewport's when it and +0xe4 are 0): (x + L / 2) x vw / L + vx. With the projection's x row divided by the
    # horizontal stretch (bit 6) the panes stand at x + vw / 2, and a scissor as wide as the 16:9 layout covered the whole wider screen: the workbench's recipe cards
    # (LWorkBenchBtnList › N_Scissor_00, 1920 wide) showed a card parked left of the grid that 16:9 clips (hstriepe, 2026-12-06: "an extra one on the left that cannot be
    # reached with the cursor"). L x the stretch (state +0xa4). The site's scvtf s7, w8 runs first; s19 is dead there (written at main+0x2857cc before its next read)
    site(at_('scissor_draw'), '0701221e')
    start = here(); emit(0x1e220107)   # scvtf s7, w8   the layout width
    emit(ADRP(16, here(), STATE))
    for w in _shaped(12, [], 0x64, [0xbd40a613,     # ldr s19, [x16, #0xa4]   the horizontal stretch
                                    0x1e3308e7]):   # fmul s7, s7, s19
        emit(w)
    emit(B(here(), at_('scissor_draw') + 4))
    put(at_('scissor_draw'), [B(at_('scissor_draw'), start)], 'nn::ui2d::Scissor::Draw: the layout width x the horizontal stretch on a wider screen, the scissor where the projection puts its pane (bit 12)')
    # The HUD's minimap is clipped by the game's ScissorPane (the library's capture area, main+0x26f164, which reads the layout width at DrawInfo +0xe0 too, is left
    # as it is: nothing seen uses it): the game replaces its N_Scissor* null panes with a class of its own (ScissorPane, made at main+0x3257a90, vtable main+0x4a1b898,
    # DrawSelf main+0x31d409c), which hands its child's rectangle in layout units to main+0x31d44b0. That reads the frame buffer's virtual size W x H ([+0x680] of the
    # game's graphics object, +8: 1920.0 x 1080.0), shifts the rectangle by W / 2, clamps it to [0, W] and passes it with a copy of that frame buffer (W, H at
    # x29 - 0x38), whose physical size (2568) over W scales it to pixels. The minimap, 893..1247 from the middle at 2.37, was clamped at 1920 - 960 = 960: its last 67
    # units, scaled by 1.3375, x 2478..2568, the strip hstriepe saw. W x the horizontal stretch in both: the shift and clamp (main+0x31d44fc, ldp s4, s7, [x8, #8]!) and
    # the copy (main+0x31d4564, ldr x8, [x8]: W in the low half), so the scale is 1 and the rectangle stands where the projection draws the pane. s16 / s17, x16 / x17 are
    # unused by the function
    site(at_('sp_clamp'), struct.pack('<I', 0x2dc11d04).hex())
    start = here(); emit(0x2dc11d04)   # ldp s4, s7, [x8, #8]!   the frame buffer's virtual size
    emit(ADRP(16, here(), STATE))
    for w in _shaped(12, [], 0x64, [0xbd40a610,     # ldr s16, [x16, #0xa4]   the horizontal stretch
                                    0x1e300884]):   # fmul s4, s4, s16
        emit(w)
    emit(B(here(), at_('sp_clamp') + 4))
    put(at_('sp_clamp'), [B(at_('sp_clamp'), start)], 'game ScissorPane (main+0x31d44b0): the frame buffer\'s virtual width x the horizontal stretch for the shift and clamp (bit 12)')
    site(at_('sp_copy'), struct.pack('<I', 0xf9400108).hex())
    start = here(); emit(0xf9400108)   # ldr x8, [x8]   virtual width, height for the copy
    emit(ADRP(16, here(), STATE))
    for w in _shaped(12, [], 0x64, [0xbd40a610,     # ldr s16, [x16, #0xa4]
                                    0x1e270111,     # fmov s17, w8
                                    0x1e300a31,     # fmul s17, s17, s16
                                    0x1e260231,     # fmov w17, s17
                                    0xb3407e28]):   # bfxil x8, x17, #0, #32
        emit(w)
    emit(B(here(), at_('sp_copy') + 4))
    put(at_('sp_copy'), [B(at_('sp_copy'), start)], 'game ScissorPane (main+0x31d44b0): the copied frame buffer\'s virtual width x the horizontal stretch, a scale of 1 to pixels (bit 12)')
    # What cut the minimap's land: the game's CapturePane (vtable main+0x4a85ca0, Draw main+0x3b949bc → main+0x3a30844; the minimap's N_Capture_00 holds P_Map_00, the
    # island, and P_Capture_00 draws what it captured) captures its area of the render target ([DrawInfo +0x1a0]: W x H at [+0] +8) at x x s + W / 2, s = W / the
    # layout's width ([DrawInfo +0xc0] +0x28) = 1.3375 at 2.37, while the projection draws the pane at x + W / 2 (x divided by the stretch, bit 6): the area stood
    # further out, clamped at the screen's edge, and the minimap showed the sea with its icons (drawn outside the capture) and only its last strip of land. s divided by
    # the horizontal stretch (main+0x3a308e8, fdiv s3, s0, s2); s16 is written before its first read there
    site(at_('capture'), struct.pack('<I', 0x1e221803).hex())
    start = here(); emit(0x1e221803)   # fdiv s3, s0, s2   the render target's width / the layout's
    emit(ADRP(16, here(), STATE))
    for w in _shaped(12, [], 0x64, [0xbd40a610,     # ldr s16, [x16, #0xa4]   the horizontal stretch
                                    0x1e301863]):   # fdiv s3, s3, s16
        emit(w)
    emit(B(here(), at_('capture') + 4))
    put(at_('capture'), [B(at_('capture'), start)], 'game CapturePane (main+0x3a30844): the scale to the render target divided by the horizontal stretch, the capture where the pane is drawn (bit 12)')
    ctx.capabilities.add('SCREEN_ASPECT')


MATCH_FRAME_STEP = {
    'main': [
        {
            'name': "screen shape: the sizes, the view, the layouts' projection and their edge widgets (DM_SCREEN_ASPECT)",
            'locate': _locate_screen_shape,
            'anchor': 'nn::ui2d::DrawInfo::SetProjectionMtx, Pane::Calculate/DrawSelf, resolution table, cameras, UI size sites, Scissor::Draw, the game ScissorPane and CapturePane',
            'stub': screen_shape,
            'reviewed': [{
                'spm_delta': 0x265140 - 0x265100,
                'calc_delta': 0x27d570 - 0x265100,
                'draw_self_delta': 0x27e2c8 - 0x265100,
                'tanf_delta': 0x3f03330 - 0x265100,
                'atanf_delta': 0x3f03360 - 0x265100,
                'ui_base_a_delta': 0x5c9b80 - 0x265100,
                'ui_base_b_delta': 0x5c9b94 - 0x265100,
                'ui_w_scale_delta': 0x5cdd74 - 0x265100,
                'ui_h_scale_delta': 0x5cddd4 - 0x265100,
                'ui_h_str': 0xf9029d09,
                'ui_set_0_delta': 0x5cdcc8 - 0x265100,
                'res_tab_a_delta': 0x1527f00 - 0x265100,
                'res_tab_b_delta': 0x1527f2c - 0x265100,
                'drawinfo_w_delta': 0x31cee60 - 0x265100,
                'drawinfo_h_delta': 0x31cee9c - 0x265100,
                'field_cam_a_delta': 0x7a895c - 0x265100,
                'field_cam_b_delta': 0x7a89a8 - 0x265100,
                'game_cam_delta': 0x386a7a0 - 0x265100,
                'scissor_draw_delta': 0x2857ac - 0x265100,
                'sp_clamp_delta': 0x31d44fc - 0x265100,
                'sp_copy_delta': 0x31d4564 - 0x265100,
                'capture_delta': 0x3a308e8 - 0x265100,
            }],
        },
    ],
}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open
BINDING = [
    {'what': "screen shape: the sizes, the view, the layouts' projection and their edge widgets (DM_SCREEN_ASPECT)", 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': 'located structurally across SetProjectionMtx, Pane::Calculate/DrawSelf, UI size tables, DrawInfo, cameras, and (a wider screen) the scissors and captures',
     'checked': 'exact stub parity verified on 3.0.3 (ff1d1c05670db602); 1.0.0 (7fc1baff976aeca4) predates the Switch 2 / 3.0 display table layout'},
]
