# The Legend of Zelda: Tears of the Kingdom (0100F2C0115B6000): the rewriter's patches of this game's own builds. dm/tools/patch_nso.py loads every profile's patches.py and applies those of a module's NSO build ID;
# CUTS, OBS and FRAME_STEP as described there ("Registered patches"). Patches of Nintendo SDK module builds are in dm/tools/sdk_patches.py
import bisect
import struct
from nso_asm import ADDI, ADRP, B, BL, BLR, CMPR, LDP, LDP_POST, LDRX, MOVX, NOP, STP, STP_PRE, STRX
from nso_match import Function, MatchError, adrp_add_target, locator_searches

# Tears of the Kingdom 1.4.x picks a present interval each frame (1.4.3 main+0x2db174: 2 = 30 fps, 3 under load) and steps its game time by 60 / fps (int fps at timing +0x50,
# read at 1.4.3 main+0x2daa54 and main+0x3e562c). In whole-step mode int fps = 60 / step, and the float fps (timing +0x24, unused, per masagrator's FPSLocker config,
# which found the sites) the same, which the consumers read. Until the host has decided a step (the first frames) the step is the measured frame time (timing frame +0xd8, 19.2 MHz
# ticks), clamped to [1 / cap, 1 / 15 s]; game time that ran ahead after a short frame (the "lead", at most 0.25 s; totk-mobile) is paid back by later frames. Prerendered movies
# hold 30 (the host's movie flag, state +4, hle_movie.c dm_movie_hz), the D-pad menu fade starts at full rate (FPSLocker's fix) and the swapchain argument becomes 1 as in FPSLocker.
#
# All six functions are located without fixed addresses or whole-function fingerprints (anchored on the one caller of nn::oe::TryPopNotificationMessage, read1, which calls step
# directly right before reading timing +0x250), so updates that move code or reallocate registers (such as 1.4.2's D-pad fade using x25/s9 where 1.4.3 uses x24/s10) still match
# with every assumption verified in that build's code, and earlier layouts (1.0.0's interval-based timing object) fail closed cleanly.
# 1.5.0's compiler also inlined the D-pad fade's function into its caller, behind a comparison of the virtual call's target with that function: the screens that do not override it
# run the copy, so every copy gets the stub (FPSLocker's 1.5.0 config changes only the function itself).

_others = ('frame step', 'game step reader 2', 'menu fade', 'swapchain argument', 'view render size')
_anchor = '_ZN2nn2oe25TryPopNotificationMessageEPj'


def _signed(n, bits):
    return n - (1 << bits) if n & (1 << (bits - 1)) else n


def _find_word(img, te, word):
    pat = struct.pack('<I', word)
    out, pos = [], 0
    while True:
        i = img.find(pat, pos, te)
        if i < 0: return out
        if i % 4 == 0: out.append(i)
        pos = i + 4


def _overwrites_reg(module, addr, names):
    """True when the instruction at addr writes one of names without reading any of them."""
    ins = list(module.md.disasm(bytes(module.image[addr:addr + 4]), addr))
    if len(ins) != 1: return False
    rd, wr = ins[0].regs_access()
    read = {ins[0].reg_name(r) for r in rd}
    written = {ins[0].reg_name(r) for r in wr}
    return bool(written & names) and not (read & names)


def _compares_with(fn, target):
    """True when fn forms target's address (adrp xN; add xN,xN,#lo) and then compares with it (cmp xM,xN or cmp xN,xM), as before a copy of target inlined in place of a virtual call."""
    for i, w in enumerate(fn.words[:-1]):
        rd = w & 31
        if rd == 31 or w & 0x9f000000 != 0x90000000 or fn.words[i + 1] & 0xffc003ff != 0x91000000 | rd << 5 | rd: continue
        page = (fn.start + 4 * i & ~0xfff) + (_signed((w >> 5 & 0x7ffff) << 2 | w >> 29 & 3, 21) << 12)
        if page + (fn.words[i + 1] >> 10 & 0xfff) != target: continue
        for u in fn.words[i + 2:i + 6]:
            if u & 0xfffffc1f == 0xeb00001f | rd << 16 or u & 0xffe0ffff == 0xeb00001f | rd << 5: return True
    return False


def _check_reader(fn, site_off):
    """Verify ldr s0,[xR,#0x250] at site_off inside fn converts integer fps to 60.0 / float(fps) * 0.5 with s0 untouched before scvtf s0,s0; returns (site_off, cvt_off, r)."""
    words, i = fn.words, site_off // 4
    w = words[i]
    if w & 0xfffffc1f != 0xbd425000: raise MatchError(f'expected ldr s0,[xR,#0x250] at {fn.start + site_off:#x}')
    r = (w >> 5) & 31
    if r in (16, 17, 31): raise MatchError(f'reader at {fn.start + site_off:#x} uses stub register x{r}')
    cvt_i = next((j for j in range(i + 1, min(len(words), i + 16)) if words[j] == 0x5e21d800), None)
    if cvt_i is None: raise MatchError(f'no scvtf s0,s0 after reader at {fn.start + site_off:#x}')
    win = words[i + 1:min(len(words), cvt_i + 12)]
    has_60 = any(u & 0xffffffe0 == 0x52a84e00 for u in words[max(0, i - 6):min(len(words), cvt_i + 12)])
    if not has_60 or not any(u & 0xfffffc1f == 0x1e201800 for u in win) or 0x1e2c1001 not in win:
        raise MatchError(f'reader at {fn.start + site_off:#x} does not compute 60.0 / fps * 0.5')
    # s0 must stay untouched and control must not branch out or land between the load and scvtf.
    mid_addr = fn.start + site_off + 4
    mid_bytes = bytes(fn.module.image[mid_addr:fn.start + 4 * cvt_i])
    ins = list(fn.module.md.disasm(mid_bytes, mid_addr))
    if len(ins) * 4 != len(mid_bytes): raise MatchError(f'undecodable instructions after reader at {fn.start + site_off:#x}')
    s0_regs = {'s0', 'd0', 'q0', 'v0', 'b0', 'h0'}
    for op in ins:
        if op.mnemonic.startswith(('b', 'cb', 'tb', 'ret')):
            raise MatchError(f'branch {op.mnemonic} between reader and scvtf at {op.address:#x}')
        rd, wr = op.regs_access()
        if {op.reg_name(reg) for reg in (*rd, *wr)} & s0_regs:
            raise MatchError(f's0 touched between reader and scvtf at {op.address:#x}')
    targets = fn.branch_targets()
    if any(fn.start + site_off < t <= fn.start + 4 * cvt_i for t in targets):
        raise MatchError(f'branch target lands between reader and scvtf at {fn.start + site_off:#x}')
    return site_off, 4 * cvt_i, r


def _parse_step(module, start):
    """Verify the frame-step function at start and return (site_off, epilogue_off)."""
    if start not in module.functions:
        raise MatchError(f'frame step target {start:#x} is not a verified unwind function')
    fn = Function(module, start, [])
    words = fn.words
    if len(words) < 16 or words[0] & 0xffc003ff != 0xd10003ff:
        raise MatchError(f'frame step at {start:#x} does not start with sub sp,sp,#frame')
    frame = (words[0] >> 10) & 0xfff
    # Walk the prologue saves (stp/str onto sp and add x29,sp,#fp) to find the first body instruction.
    saves, idx = [], 1
    while idx < min(len(words), 12):
        w = words[idx]
        if w & 0xffc003e0 == 0xa90003e0:   # stp xRt,xRt2,[sp,#imm]
            saves.append(('stp', w & 0x3fffff))
        elif w & 0xffc003e0 == 0xf90003e0:  # str xRt,[sp,#imm]
            saves.append(('str', w & 0x3fffff))
        elif w & 0xffc003ff == 0x910003fd:  # add x29,sp,#fp
            pass
        else:
            break
        idx += 1
    if not saves or words[idx] != 0x39416009:
        raise MatchError(f'frame step at {start:#x} lacks ldrb w9,[x0,#0x58] after prologue')
    site_off = 4 * idx
    head = words[idx + 1:idx + 8]
    fw_reg = next((u & 31 for u in head if u & 0xffffffe0 == 0xaa0103e0), None)
    tm_reg = next((u & 31 for u in head if u & 0xffffffe0 == 0xaa0003e0), None)
    if fw_reg is None or tm_reg is None or 0xf9408c28 not in head:
        raise MatchError(f'frame step at {start:#x} does not match expected x0/x1 timing setup')
    # Confirm timing +0x50 receives 60 / interval and timing +0x24 is never referenced on x0 / x<tm_reg>.
    has_fps_store = any(
        words[k] & 0xffffffe0 == 0x52800780
        and any(u & 0xffe0fc00 == 0x1ac00c00 for u in words[k + 1:k + 8])
        and any(u & 0xffffffe0 == (0xb9005000 | (tm_reg << 5)) for u in words[k + 1:k + 10])
        for k in range(idx, len(words))
    )
    if not has_fps_store:
        raise MatchError(f'frame step at {start:#x} does not store 60 / interval to [x{tm_reg},#0x50]')
    for op in fn._decoded():
        if '#0x24' in op.op_str and any(r in op.op_str for r in ('[x0,', f'[x{tm_reg},')):
            raise MatchError(f'frame step at {start:#x} uses timing +0x24 at {op.address:#x}')
    if fn.uses({'v16', 'v17', 'v18', 'v19'}):
        raise MatchError(f'frame step at {start:#x} uses scratch vector registers')
    rets = [k for k, w in enumerate(words) if w == 0xd65f03c0]
    if len(rets) != 1:
        raise MatchError(f'frame step at {start:#x} has {len(rets)} returns (need one)')
    ret_i, = rets
    if ret_i < len(saves) + 1 or words[ret_i - 1] != (0x910003ff | (frame << 10)):
        raise MatchError(f'frame step at {start:#x} epilogue does not restore sp frame {frame:#x}')
    restores, ep_i = [], ret_i - 2
    while ep_i >= idx:
        w = words[ep_i]
        if w & 0xffc003e0 == 0xa94003e0: restores.append(('stp', w & 0x3fffff))
        elif w & 0xffc003e0 == 0xf94003e0: restores.append(('str', w & 0x3fffff))
        else: break
        ep_i -= 1
    if sorted(restores) != sorted(saves):
        raise MatchError(f'frame step at {start:#x} epilogue restores do not match prologue saves')
    return site_off, 4 * (ep_i + 1)


def find_frame_step(fn):
    """Locate all six Tears of the Kingdom 1.4.x timing and render-scale functions and verify every site's instructions, branches and dead registers; returns (found, others)."""
    module = fn.module
    img, te, text = module.image, module.text_end, fn.text
    starts = sorted(module.functions)

    def fn_of(addr):
        pos = bisect.bisect_right(starts, addr) - 1
        if pos >= 0:
            s = starts[pos]
            if s <= addr < module.functions[s]: return s
        return None

    # 1 & 2. read1 (this anchor, the one caller of nn::oe::TryPopNotificationMessage) and step (its direct bl target).
    r1_hits = []
    for i in range(len(fn.words) - 1):
        w_bl, w_ld = fn.words[i], fn.words[i + 1]
        if w_bl & 0xfc000000 != 0x94000000 or w_ld & 0xfffffc1f != 0xbd425000: continue
        r = (w_ld >> 5) & 31
        pre = fn.words[max(0, i - 4):i]
        if (0x91080000 | (r << 5)) not in pre or (0xaa0003e1 | (r << 16)) not in pre: continue
        step_start = fn.start + 4 * i + _signed(w_bl & 0x3ffffff, 26) * 4
        r1_hits.append((step_start, _check_reader(fn, 4 * (i + 1))))
    if len(r1_hits) != 1:
        raise MatchError(f'{len(r1_hits)} step-call + fps-reader sites in {fn.start:#x} (need one)')
    (step_start, read1_info), = r1_hits
    step_info = _parse_step(module, step_start)

    # 3. read2: the one other ldr s0,[xR,#0x250] + 60.0 / float(fps) * 0.5 site in main.
    r2_hits = []
    for cvt_addr in _find_word(img, te, 0x5e21d800):   # scvtf s0,s0
        s = fn_of(cvt_addr)
        if s is None or s == fn.start: continue
        cvt_i = cvt_addr // 4
        for j in range(max(s // 4, cvt_i - 15), cvt_i):
            if text[j] & 0xfffffc1f != 0xbd425000: continue
            try:
                info = _check_reader(Function(module, s, []), 4 * j - s)
            except MatchError:
                continue
            if info[1] == cvt_addr - s: r2_hits.append((s, info))
    if len(r2_hits) != 1:
        raise MatchError(f'{len(r2_hits)} second fps-reader sites in main (need one)')
    (read2_start, read2_info), = r2_hits

    # 4. D-pad menu fade: unique 5-instruction pattern; base register (x24 on 1.4.3, x25 on 1.4.2) and destination (s10 / s9) are read from the code.
    fade_hits = []
    for and_addr in _find_word(img, te, 0x121c6d08):   # and w8,w8,#0xfffffff0
        i = and_addr // 4 - 3
        if i < 0 or i + 5 > len(text): continue
        if text[i] != 0x1e202008 or text[i + 1] & 0xffffffe0 != 0x1f080400 or text[i + 2] & 0xfffffc1f != 0x79402808: continue
        base, dst = (text[i + 2] >> 5) & 31, text[i + 1] & 31
        if base in (8, 31) or text[i + 4] != (0x79002808 | (base << 5)): continue
        s = fn_of(4 * i)
        if s is None or 4 * (i + 5) > module.functions[s]: continue
        fade_fn = Function(module, s, [])
        rel_i = (4 * i - s) // 4
        if (0xbc5e0001 | (base << 5)) not in fade_fn.words[max(0, rel_i - 8):rel_i]: continue
        if (0xbc1e0000 | (base << 5) | dst) not in fade_fn.words[rel_i + 5:rel_i + 24]: continue
        if 4 * i + 4 in fade_fn.branch_targets(): continue
        fade_hits.append((fade_fn, (4 * i - s, base, dst)))
    # The function itself: the one hit every other hit's function compares a virtual call's target with (1.5.0 inlined it into its caller).
    owners = [hit for hit in fade_hits if all(other is hit or _compares_with(other[0], hit[0].start) for other in fade_hits)]
    if len(owners) != 1:
        raise MatchError(f'{len(fade_hits)} D-pad menu fade sites in main (need one function and its inlined copies)')
    (fade_fn, fade_info), = owners
    fade_start = fade_fn.start
    fade_copies = tuple((copy.start + off - fn.start, base, dst) for copy, (off, base, dst) in fade_hits if copy is not fade_fn)

    # 5. Swapchain argument: unique 20-byte triple-buffer setter (2 vs 3 buffers) and its one direct caller.
    setters = []
    for s, e in module.functions.items():
        if e - s != 20: continue
        i = s // 4
        if text[i] != 0x7200003f or text[i + 1] & 0xffffffe0 != 0x52800040 or text[i + 4] != 0xd65f03c0: continue
        t = text[i + 1] & 31
        if text[i + 2] == (0x1a800400 | (t << 16) | (t << 5) | t) and text[i + 3] & 0xffc003ff == (0x39000000 | t):
            buf_off = (text[i + 3] >> 10) & 0xfff
            if buf_off > 0: setters.append((s, buf_off))
    if len(setters) != 1:
        raise MatchError(f'{len(setters)} triple-buffer setters in main (need one)')
    (setter_start, buf_off), = setters
    swap_hits = []
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if 4 * i + _signed(w & 0x3ffffff, 26) * 4 != setter_start: continue
        s = fn_of(4 * i)
        if s is None or 4 * i - 4 < s: continue
        prev = text[i - 1]
        if prev & 0xfffffc1f != 0x3940a001 or ((prev >> 5) & 31) == 16: continue
        # Confirm setPresentInterval (reading [x0, buf_off - 1]) is called right after.
        iv_ok = False
        for k in range(i + 1, min(module.functions[s] // 4, i + 5)):
            if text[k] & 0xfc000000 != 0x94000000: continue
            t2 = 4 * k + _signed(text[k] & 0x3ffffff, 26) * 4
            if t2 in module.functions and text[t2 // 4] & 0xfffffc00 == (0x39400000 | ((buf_off - 1) << 10)):
                iv_ok = True; break
        if iv_ok: swap_hits.append((s, (4 * i - 4 - s, int(prev))))
    if len(swap_hits) != 1:
        raise MatchError(f'{len(swap_hits)} swapchain argument callers in main (need one)')
    (swap_start, swap_info), = swap_hits

    # 6. View render size + dynamic resolution multiplier inside the same unwind function.
    view_pat = bytes.fromhex('08d0a8524008251e6108241e0401271e0610241e')
    view_hits, pos = [], 0
    while True:
        at = img.find(view_pat, pos, te)
        if at < 0: break
        if at % 4 == 0: view_hits.append(at)
        pos = at + 4
    if len(view_hits) != 1:
        raise MatchError(f'{len(view_hits)} view render size sites in main (need one)')
    view_addr, = view_hits
    view_start = fn_of(view_addr)
    if view_start is None or view_addr + 0x18 > module.functions[view_start]:
        raise MatchError(f'view render size at {view_addr:#x} is not inside a verified unwind function')
    view_fn = Function(module, view_start, [])
    if any(view_addr < t < view_addr + 0x10 for t in view_fn.branch_targets()):
        raise MatchError(f'branch lands inside view render size block at {view_addr:#x}')
    if not _overwrites_reg(module, view_addr + 0x14, {'x8', 'w8'}):
        raise MatchError(f'w8 is not overwritten after view render size at {view_addr:#x}')
    if view_fn.uses({'v7', 'v16'}):
        raise MatchError(f'view render size at {view_start:#x} uses stub registers v7/v16')
    dyn_hits = []
    for j in range(len(view_fn.words) - 3):
        if view_fn.words[j:j + 3] != [0xbd402906, 0x1e2608a5, 0x1e260884]: continue
        wb = view_fn.words[j + 3]
        if wb & 0xfc000000 != 0x14000000: continue
        target = view_start + 4 * (j + 3) + _signed(wb & 0x3ffffff, 26) * 4
        if view_start <= target < view_fn.end and _overwrites_reg(module, target, {'x8', 'w8'}):
            dyn_hits.append(4 * j)
    if len(dyn_hits) != 1:
        raise MatchError(f'{len(dyn_hits)} dynamic-resolution sites in view render size at {view_start:#x} (need one)')
    view_info = (view_addr - view_start, dyn_hits[0])

    found = {'step': step_info, 'read1': read1_info, 'read2': read2_info, 'fade': fade_info, 'swap': swap_info, 'view': view_info}
    if fade_copies:
        found['fade copies'] = fade_copies
    others = {'frame step': step_start, 'game step reader 2': read2_start, 'menu fade': fade_start, 'swapchain argument': swap_start, 'view render size': view_start}
    return found, others


def stub(ctx):
    """Install the frame-step and render-scale stubs."""
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    o, f = ctx.others, ctx.found
    step, read1, read2, fade, swap, view = o['frame step'], ctx.base, o['game step reader 2'], o['menu fade'], o['swapchain argument'], o['view render size']
    step_off, epilogue_off = f['step']
    # frame step (replaces ldrb w9,[x0,#0x58], the first instruction after the prologue)
    fs_site(step + step_off, '09604139')
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xbd400200,   # ldr s0,[x16]           target fps
              0x1e202008,   # fcmp s0,#0.0
              0x54000640,   # b.eq off (+50)        target 0: original path
              0xb9402202,   # ldr w2,[x16,#0x20]     step in vsyncs
              0x340001a2,   # cbz w2,elapsed (+13)   not decided yet: by the measured frame time
              0x1e230041,   # ucvtf s1,w2
              0x1e27d003,   # fmov s3,#30.0
              0x1e211872,   # fdiv s18,s3,s1
              0x1e322a52,   # fadd s18,s18,s18       fps = 60 / step
              0xbd002412,   # str s18,[x0,#0x24]     float fps
              0x52800785,   # mov w5,#60
              0x1ac208a5,   # udiv w5,w5,w2
              0xb9005005,   # str w5,[x0,#0x50]      integer fps
              0xf9401a04,   # ldr x4,[x16,#0x30]
              0x8b224084,   # add x4,x4,w2,uxtw
              0xf9001a04):  # str x4,[x16,#0x30]     vsyncs stepped
        emit(w)
    emit(B(here(), step + epilogue_off))                                # the original epilogue
    for w in (0xf9406c22,   # elapsed: ldr x2,[x1,#0xd8]  last frame time in 19.2 MHz ticks
              0x9e630041,   # ucvtf d1,x2
              0x529f0003,   # mov w3,#0xf800
              0x72a02483,   # movk w3,#0x124,lsl #16 (19,200,000)
              0x1e630062,   # ucvtf d2,w3
              0x1e621821,   # fdiv d1,d1,d2          elapsed seconds
              0xb9400604,   # ldr w4,[x16,#4]        movie flag
              0x1e27d003,   # fmov s3,#30.0
              0x7100009f,   # cmp w4,#0
              0x1e201c60,   # fcsel s0,s3,s0,ne      cap = movie ? 30 : target
              0x1e22c000,   # fcvt d0,s0
              0x1e6e1003,   # fmov d3,#1.0
              0x1e601864,   # fdiv d4,d3,d0          shortest step 1 / cap
              0x1e65d005,   # fmov d5,#15.0
              0x1e651865,   # fdiv d5,d3,d5          longest step 1 / 15
              0xfd400606,   # ldr d6,[x16,#8]        lead
              0x1e663827,   # fsub d7,d1,d6
              0x1e6448e7,   # fmax d7,d7,d4
              0x1e6558e7,   # fmin d7,d7,d5          step = clamp(elapsed - lead)
              0x1e6728c6,   # fadd d6,d6,d7
              0x1e6138c6,   # fsub d6,d6,d1          lead += step - elapsed
              0x2f00e410,   # movi d16,#0
              0x1e7048c6,   # fmax d6,d6,d16
              0x1e6a1011,   # fmov d17,#0.25
              0x1e7158c6,   # fmin d6,d6,d17         lead in [0, 0.25]
              0xfd000606,   # str d6,[x16,#8]
              0x1e671872,   # fdiv d18,d3,d7         fps = 1 / step
              0x1e624252,   # fcvt s18,d18
              0xbd002412,   # str s18,[x0,#0x24]     float fps
              0x1e380245,   # fcvtzs w5,s18
              0xb9005005,   # str w5,[x0,#0x50]      integer fps
              0xfd400e13,   # ldr d19,[x16,#0x18]
              0x1e672a73,   # fadd d19,d19,d7
              0xfd000e13):  # str d19,[x16,#0x18]    game seconds stepped
        emit(w)
    emit(B(here(), step + epilogue_off))                                # the original epilogue
    emit(0x39416009); emit(B(here(), step + step_off + 4))              # off: ldrb w9,[x0,#0x58]; back
    fs_put(step + step_off, [B(step + step_off, start)], 'frame step from the host in whole vsyncs, by elapsed time until it has decided one (state page target fps; 0 = original interval logic)')
    # the two readers of the integer fps: float fps when on; the scvtf a few instructions later moves into the stub (s0 is not touched in between)
    r1_off, r1_cvt, r1 = f['read1']
    r2_off, r2_cvt, r2 = f['read2']
    for site, cvt, r in ((read1 + r1_off, read1 + r1_cvt, r1), (read2 + r2_off, read2 + r2_cvt, r2)):
        fs_site(site, struct.pack('<I', 0xbd425000 | r << 5).hex()); fs_site(cvt, '00d8215e')
        start = here(); emit(STP_PRE(16, 17, 31, -16)); emit(ADRP(16, here(), FS_STATE_OFF))
        for w in (0xb9400211,                # ldr w17,[x16]
                  0x34000071,                # cbz w17,off (+12)
                  0xbd422400 | r << 5,       # ldr s0,[xR,#0x224]  float fps
                  0x14000003,                # b done (+12)
                  0xbd425000 | r << 5,       # off: ldr s0,[xR,#0x250]  integer fps
                  0x5e21d800,                # scvtf s0,s0
                  0xa8c147f0):               # done: ldp x16,x17,[sp],#16
            emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], 'game step reads the float fps (original integer fps and scvtf when off)')
        fs_put(cvt, [NOP], 'scvtf moved into the stub at the load')
    # D-pad menu fade (w8 is overwritten right after the site; base and dst vary by build: x24/s10 on 1.4.3 and 1.5.0, x25/s9 on 1.4.2 and in 1.5.0's inlined copy;
    # uses fadd s<dst>,s0,s1 instead of fmov s8,#1.0 so callee-saved s8 stays untouched in both the function and any inlined caller)
    fade_off, *fade_regs = f['fade']
    for site, fade_base, fade_dst in ((fade + fade_off, *fade_regs), *((read1 + off, *regs) for off, *regs in f.get('fade copies', ()))):
        fmadd = 0x1f080400 | fade_dst
        fs_site(site, '0820201e' + struct.pack('<I', fmadd).hex())
        start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
        for w in (0xb9400108, 0x340001c8,                  # ldr w8,[x8]; cbz w8,off (+56)
                  0x1e202028, 0x54000121,                  # fcmp s1,#0.0; b.ne go (+36)
                  0x785fa008 | fade_base << 5, 0x7100151f, 0x540000c1,   # ldurh w8,[x<base>,#-6]; cmp w8,#5; b.ne go (+24)
                  0x785f8008 | fade_base << 5, 0x7100151f, 0x54000061,   # ldurh w8,[x<base>,#-8]; cmp w8,#5; b.ne go (+12)
                  0x1e212800 | fade_dst, 0x14000002,       # fadd s<dst>,s0,s1 (s0 * 1.0 + s1, s8 untouched); b cmp_s0 (+8)
                  fmadd, 0x1e202008, 0x14000003,           # go: fmadd s<dst>,s0,s8,s1; cmp_s0: fcmp s0,#0.0; b end (+12)
                  0x1e202008, fmadd):                      # off: the original fcmp s0,#0.0; fmadd s<dst>,s0,s8,s1
            emit(w)
        emit(B(here(), site + 8))
        fs_put(site, [B(site, start), NOP], 'D-pad menu fade starts at full rate under fractional steps (FPSLocker)')
    # swapchain argument (x16 is dead before the bl that follows)
    swap_off, swap_word = f['swap']
    fs_site(swap + swap_off, struct.pack('<I', swap_word).hex())
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xb9400210, 0x34000070, 0x52800021, 0x14000002, swap_word):   # ldr w16,[x16]; cbz w16,off; mov w1,#1; b end; off: original ldrb w1,[xR,#0x28]
        emit(w)
    emit(B(here(), swap + swap_off + 4))
    fs_put(swap + swap_off, [B(swap + swap_off, start)], 'swapchain argument 1 when on (FPSLocker)')
    # Render scale (state +0x10, float written by the loader: DM_RENDER_SCALE, 1.0 by default). view sizes each view: screen size x the view's scale (5/6 for the scene: 1600x896
    # docked) x the dynamic-resolution multiplier, clamped to 8..16384 and floored to the view's alignment. The stub multiplies both extents by the factor (s6, w8 and the flags are dead
    # at view_off: s6 is set to 8.0 right after); any factor but 1.0 also replaces the dynamic multiplier (dyn_off) with 1, so the size is fixed. 1.0 = bit-exact original
    view_off, dyn_off = f['view']
    fs_site(view + view_off, '08d0a8524008251e6108241e0401271e'); fs_site(view + dyn_off, '062940bd')
    start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xbd401106,   # ldr s6,[x8,#0x10]   render scale
              0x1e250840,   # fmul s0,s2,s5       (original)
              0x1e240861,   # fmul s1,s3,s4       (original)
              0x1e2020c8,   # fcmp s6,#0.0
              0x5400006d,   # b.le skip (+12)     not set
              0x1e260800,   # fmul s0,s0,s6
              0x1e260821,   # fmul s1,s1,s6
              0x52a8d008,   # skip: mov w8,#0x46800000 (original)
              0x1e270104):  # fmov s4,w8          (original)
        emit(w)
    emit(B(here(), view + view_off + 0x10))
    fs_put(view + view_off, [B(view + view_off, start)], 'view render size x the host render scale (1.0 = original)'); ctx.render_scale = 1
    start = here(); emit(0xbd402906); emit(ADRP(8, here(), FS_STATE_OFF))   # ldr s6,[x8,#0x28] (original: the dynamic multiplier); x8 is dead after it
    for w in (0xbd401107,   # ldr s7,[x8,#0x10]
              0x1e2e1010,   # fmov s16,#1.0
              0x1e3020e0,   # fcmp s7,s16
              0x54000080,   # b.eq done (+16)     scale 1: the game's dynamic resolution
              0x1e2020e8,   # fcmp s7,#0.0
              0x5400004d,   # b.le done (+8)      not set
              0x1e204206):  # fmov s6,s16         a fixed scale: no dynamic multiplier
        emit(w)
    emit(B(here(), view + dyn_off + 4))
    fs_put(view + dyn_off, [B(view + dyn_off, start)], 'dynamic resolution only at render scale 1.0')

def screen_size(ctx, nnmain):
    """Screen shape (DM_SCREEN_ASPECT wider than 16:9; trial, wip/totk-aspect). nnMain fills sead::GameFrameworkNx's create argument with the display size, 1920x1080 as one
    64-bit word (mov x8,#0x780; movk x8,#0x438,lsl #32), stored at +0x14 (nnMain+0x148); the framework copies it to +0x9c / +0xa0, and the graphics system, the window
    textures, the 3D views (main+0xd5c24 scales them: 5/6 docked) and the projections' ratio follow from it. The stub puts the state page's output width (+0x64, the host's
    choice; 0 = the game's own 1920) into the low half before the store. x16 is dead there (nothing reads it before the next call)"""
    here, emit, site, put = ctx.here, ctx.emit, ctx.site, ctx.put
    off = nnmain + 0x148
    site(off, '884201f8')                               # stur x8,[x20,#0x14]
    start = here(); emit(ADRP(16, here(), ctx.state))
    for w in (0xb9406610,   # ldr w16,[x16,#0x64]   output width
              0x34000050,   # cbz w16,+2
              0xb3407e08):  # bfxil x8,x16,#0,#32   the width, the height kept
        emit(w)
    emit(ADRP(16, here(), ctx.state))
    for w in (0xb9404a10,   # ldr w16,[x16,#0x48]   output height (a screen taller than 16:9)
              0x34000050,   # cbz w16,+2
              0xb3607e08,   # bfi x8,x16,#32,#32    the height, the width kept
              0xf8014288):  # stur x8,[x20,#0x14]   (original)
        emit(w)
    emit(B(here(), off + 4))
    put(off, [B(off, start)], 'display size as wide / as tall as the output (state page output width / height; 0 = 1920x1080)')

def screen_crop(ctx, crop):
    """The window crop (trial): main+0x3dcb44 calls the crop setter (main+0x3de5a8: x, y, w, h into the window, applied at main+0x2dba30 through nvnWindowSetCrop) with the
    size as one word in x3 (w low, h high), from an object's +0x10 that follows the game's own 1920x1080. A width of 1920 becomes the state page's output width (+0x64; 0 =
    the game's own). x16 is dead (nothing reads it before the call)"""
    here, emit, site, put = ctx.here, ctx.emit, ctx.site, ctx.put
    off = crop + 0x180
    site(off, '64fc60d3')                               # lsr x4,x3,#32
    start = here(); emit(ADRP(16, here(), ctx.state))
    for w in (0xb9406610,   # ldr w16,[x16,#0x64]   output width
              0x34000090,   # cbz w16,+4
              0x711e007f,   # cmp w3,#0x780
              0x54000041,   # b.ne +2
              0xb3407e03):  # bfxil x3,x16,#0,#32   the width, the height kept
        emit(w)
    emit(ADRP(16, here(), ctx.state))
    for w in (0xb9404a10,   # ldr w16,[x16,#0x48]   output height (a screen taller than 16:9)
              0x340000b0,   # cbz w16,+5
              0xd360fc64,   # lsr x4,x3,#32         the height (x4 is written by the original next)
              0x7110e09f,   # cmp w4,#0x438
              0x54000041,   # b.ne +2
              0xb3607e03,   # bfi x3,x16,#32,#32    the height, the width kept
              0xd360fc64):  # lsr x4,x3,#32         (original)
        emit(w)
    emit(B(here(), off + 4))
    put(off, [B(off, start)], 'window crop as wide / as tall as the output where the game passes 1920 / 1080 (state page output width / height; 0 = the game\'s own)')

def screen_pair(ctx, off, word, reg, field, why, hfield=None):
    """One more size pair (trial): at off the game stores xREG, a width and height as one word (width low), to a config struct; the stub puts the state page's u32 at field
    (+0x64 output width, +0x68 layout width; 0 = the game's own) into the low half first, and the one at hfield (+0x48 output height, +0x4c layout height, +0x50 the
    float layout height: a screen taller than 16:9; 0 = the game's own) into the high half. x16 is dead at each site (no read of it before the next call or return)"""
    here, emit, site, put = ctx.here, ctx.emit, ctx.site, ctx.put
    site(off, word)
    start = here(); emit(ADRP(16, here(), ctx.state))
    for w in (0xb9400210 | (field // 4) << 10,   # ldr w16,[x16,#field]
              0x34000050,                         # cbz w16,+2
              0xb3407e00 | reg):                  # bfxil xREG,x16,#0,#32   the width, the height kept
        emit(w)
    if hfield is not None:
        emit(ADRP(16, here(), ctx.state))
        for w in (0xb9400210 | (hfield // 4) << 10,   # ldr w16,[x16,#hfield]
                  0x34000050,                          # cbz w16,+2
                  0xb3607e00 | reg):                   # bfi xREG,x16,#32,#32    the height, the width kept
            emit(w)
    for w in (int.from_bytes(bytes.fromhex(word), 'little'),):   # the original store
        emit(w)
    emit(B(here(), off + 4))
    put(off, [B(off, start)], why)

def screen_config(ctx, o):
    """The render configuration's sizes (trial, step 3): three start-up functions fill config structs with the physical screen size 1920x1080 and the virtual (layout)
    size 1280x720 as constant words, independent of the display size; the 3D views come from them (main+0xd5c24: virtual viewport / virtual size × physical rect × 5/6 =
    1600x896, probed at 2.37). Physical width → the output width (+0x64), virtual width → the layout width (+0x68)"""
    if o.get('render config a') is not None:   # main+0xd080c4
        a = o['render config a']
        screen_pair(ctx, a + 0x148, '683201f9', 8, 0x64, 'render config: physical size as the output (state page; 0 = 1920x1080)', 0x48)    # str x8,[x19,#0x260]
        screen_pair(ctx, a + 0x15c, '683601f9', 8, 0x68, 'render config: virtual size as the layout space (state page; 0 = 1280x720)', 0x4c)   # str x8,[x19,#0x268]
    if o.get('render config b') is not None:   # main+0xd3f3d8
        b = o['render config b']
        screen_pair(ctx, b + 0x1110, '6bba05f9', 11, 0x68, 'render config: virtual size as the layout space (state page; 0 = 1280x720)', 0x4c)  # str x11,[x19,#0xb70]
        screen_pair(ctx, b + 0x1128, '69b605f9', 9, 0x64, 'render config: physical size as the output (state page; 0 = 1920x1080)', 0x48)     # str x9,[x19,#0xb68]
    if o.get('render config c') is not None:   # main+0xd40988
        c = o['render config c']
        screen_pair(ctx, c + 0x3cc, '68b605f9', 8, 0x64, 'render config: physical size as the output (state page; 0 = 1920x1080)', 0x48)      # str x8,[x19,#0xb68]
        screen_pair(ctx, c + 0x3d8, '68ba05f9', 8, 0x68, 'render config: virtual size as the layout space (state page; 0 = 1280x720; +0xb78 gets it too)', 0x4c)   # str x8,[x19,#0xb70]

def screen_camera(ctx, params):
    """The camera's aspect (trial, step 4): the camera parameters register "DefaultAspect" (main+0x1aa0750, four parameter sets at start-up) with a pointer to its default,
    16/9 in read-only data (main+0x2d06910; the value 1.2.1's emulator ultrawide mod patches); the 3D projection takes it, not its viewport's ratio. The stub points the
    default at the state page's screen ratio (+0x58, the output's width / height; 0 = the game's own 16/9). x9 (stored before) and x16 are dead up to the call"""
    here, emit, site, put = ctx.here, ctx.emit, ctx.site, ctx.put
    off = params + 0x388
    site(off, 'e81f00f9')                               # str x8,[sp,#0x38]   the default's pointer
    start = here(); emit(ADRP(9, here(), ctx.state))
    for w in (0x91016129,   # add x9,x9,#0x58       the screen ratio
              0xb9400130,   # ldr w16,[x9]
              0x34000050,   # cbz w16,+2
              0xaa0903e8,   # mov x8,x9
              0xf9001fe8):  # str x8,[sp,#0x38]     (original)
        emit(w)
    emit(B(here(), off + 4))
    put(off, [B(off, start)], 'camera DefaultAspect from the screen ratio (state page; 0 = 16/9)')

def layout_size(ctx, off, word):
    """The layouts' screen size (trial, stage 1: the HUD and menus centred at 16:9): the layout library's build (main+0x10c58e0) and the game's own copy of its lyt1
    handler (main+0x32be4) store the layout file's width (lyt1 +0xc) into the layout (+0x28; the height +0x2c), from which the layout's projection is made. A
    screen-sized layout's width becomes the screen's at the same height, so its units sit unscaled in the middle of the wider screen: 1920.0 (TotK's layouts,
    probed: all 24 at start-up) → the output width (state +0x64, an integer; 0 = the game's own), 1280.0 → the float layout width (state +0x6c; 0 = the game's
    own). Other widths (parts) are left alone. x16 / x17 are dead in both functions"""
    here, emit, site, put = ctx.here, ctx.emit, ctx.site, ctx.put
    site(off, word)
    start = here()
    for w in (0x1e260010,    # fmov w16,s0           the file's width
              0x52a89411,    # mov w17,#0x44a00000   1280.0
              0x6b11021f,    # cmp w16,w17
              0x54000120,    # b.eq +9               (to the 1280 case)
              0x52a89e11,    # mov w17,#0x44f00000   1920.0
              0x6b11021f,    # cmp w16,w17
              0x54000141):   # b.ne +10              (to the store)
        emit(w)
    emit(ADRP(16, here(), ctx.state))
    for w in (0xb9406610,    # ldr w16,[x16,#0x64]   output width (integer)
              0x340000f0,    # cbz w16,+7            (to the store)
              0x1e220200,    # scvtf s0,w16
              0x14000005):   # b +5                  (to the store)
        emit(w)
    emit(ADRP(16, here(), ctx.state))
    for w in (0xb9406e10,    # ldr w16,[x16,#0x6c]   float layout width
              0x34000050,    # cbz w16,+2
              0x1e270200,    # fmov s0,w16
              int.from_bytes(bytes.fromhex(word), 'little')):   # the original store
        emit(w)
    emit(B(here(), off + 4))
    put(off, [B(off, start)], 'layout screen size: 1920.0 / 1280.0 wide → the output / layout width (state page; 0 = the game\'s own)')

def layout_height(ctx, off, word):
    """The layouts' screen height (a screen taller than 16:9, 2026-12-09; the HUD and menus stay in the middle 16:9): beside layout_size's width store the same two
    functions store the file's height (lyt1 +0x10) into the layout (+0x2c), x8 already 0x1c past the file's size. A screen-sized layout's height becomes the screen's at
    the same width, so its units sit unscaled in the middle of the taller screen: 1080.0 with a width of 1920.0 → the output height (state +0x48, an integer), 720.0 with
    1280.0 → the float layout height (state +0x50); 0 = the game's own. Other sizes (parts) are left alone. x16 / x17 are dead in both functions"""
    here, emit, site, put = ctx.here, ctx.emit, ctx.site, ctx.put
    site(off, word)
    orig = int.from_bytes(bytes.fromhex(word), 'little')
    start = here()
    for w in (0x1e260010,    # fmov w16,s0           the file's height
              0x52a890f1,    # mov w17,#0x44870000   1080.0
              0x6b11021f,    # cmp w16,w17
              0x540001a0,    # b.eq +13              (to the 1080 case)
              0x52a88691,    # mov w17,#0x44340000   720.0
              0x6b11021f,    # cmp w16,w17
              0x54000241,    # b.ne +18              (to the store)
              0xb85f0110,    # ldur w16,[x8,#-0x10]  the file's width
              0x52a89411,    # mov w17,#0x44a00000   1280.0
              0x6b11021f,    # cmp w16,w17
              0x540001c1):   # b.ne +14              (to the store)
        emit(w)
    emit(ADRP(16, here(), ctx.state))
    for w in (0xb9405210,    # ldr w16,[x16,#0x50]   float layout height
              0x34000170,    # cbz w16,+11           (to the store)
              0x1e270200,    # fmov s0,w16
              0x14000009,    # b +9                  (to the store)
              0xb85f0110,    # ldur w16,[x8,#-0x10]  the file's width
              0x52a89e11,    # mov w17,#0x44f00000   1920.0
              0x6b11021f,    # cmp w16,w17
              0x540000a1):   # b.ne +5               (to the store)
        emit(w)
    emit(ADRP(16, here(), ctx.state))
    for w in (0xb9404a10,    # ldr w16,[x16,#0x48]   output height (integer)
              0x34000050,    # cbz w16,+2            (to the store)
              0x1e220200,    # scvtf s0,w16
              orig):         # the original store
        emit(w)
    emit(B(here(), off + 4))
    put(off, [B(off, start)], 'layout screen size: 1920x1080 / 1280x720 → the output / layout height (state page; 0 = the game\'s own)')

# The field of view on a screen taller than 16:9 (2026-12-09, as Breath of the Wild's patches.py): the camera's projection takes the screen's ratio (screen_camera), so a taller view
# would keep the vertical angle and show less at the sides than at 16:9. sead::PerspectiveProjection (fovy +0xa0, sin / cos / tan of half of it +0xa4 / +0xa8 / +0xac, aspect +0xb0;
# the same layout as Breath of the Wild's) takes a fovy of 2 atan(tan(fovy / 2) x k) for a view of the screen's ratio, k = (16/9) / ratio, so 16:9's sides stay in view with more
# above and below; the widened fovy is stored too (what derives a frustum from it, shadow cascades and culling, sees the view as drawn). Sites, each right before the `bl sinf` of the
# half angle (so the calls to tanf and atanf clobber nothing kept in caller-saved registers): setFovy_ (main+0x27d53d8), set() (main+0xd42730), the constructor (main+0xc025fc),
# and three copies of setFovy_ inlined in the game's camera code (main+0x4e88e4, +0x628460, +0xb432bc: the projection in x24 / x20 / x23, the ratio stored after the sines, so read
# where it comes from). The last 64 fovys produced are kept at state +0x100 (+0xfc the next slot), and a fovy among them is not widened again (a view's fovy copied into another).
# State +0x58 float screen ratio (0 = off), +0x5c float k, +0x60 float tolerance (negative: off, DM_SCREEN_FOV=off); all zero unless the screen is taller than 16:9 (k = 1 wider)
_fov_body = (None, 0xbd405a01, 0x1e202028, 0x540003e0, 'ratio', 0x1e213842, 0x1e20c042, 0xbd406203, 0x1e232040, 0x5400032a,
            'ldr fovy', 0x9104020a, 0x5280080b, 0xb840454c, 0x6b09019f, 0x54000260, 0x7100056b, 0x54ffff81,
            'half_to_s0', 'tanf', None, 0xbd405e01, 0x1e210800, 'atanf', 's0_to_half', 0x1e202800, 'str fovy',
            None, 0xb940fe0b, 0x1200156c, 0x1100056b, 0xb900fe0b, 0x9104020a, 0xbc2c5940, 'half_to_s0')

def fov_stub(ctx, site, base, ratio_word, half_to_s0, s0_to_half, orig, why):
    """One fovy site (_fov_body: the body of Breath of the Wild's stub with the projection in x<base>); ctx.tanf / ctx.atanf the import stubs"""
    here, emit = ctx.here, ctx.emit
    ctx.site(site, orig)
    start = here()
    for w in _fov_body:
        if w is None: emit(ADRP(16, here(), ctx.state))
        elif w == 'tanf': emit(BL(here(), ctx.tanf))
        elif w == 'atanf': emit(BL(here(), ctx.atanf))
        elif w == 'ldr fovy': emit(0xb940a009 | base << 5)   # ldr w9,[x<base>,#0xa0]
        elif w == 'str fovy': emit(0xbd00a000 | base << 5)   # str s0,[x<base>,#0xa0]
        else: emit({'ratio': ratio_word, 'half_to_s0': half_to_s0, 's0_to_half': s0_to_half}.get(w, w))
    emit(B(here(), site + 4))
    ctx.put(site, [B(site, start)], why)

def screen_fov(ctx, o, tanf, atanf):
    """The fovy stubs and the HUD camera's matrix (a screen taller than 16:9); o the offsets of _screen_fns' functions (a missing one is skipped)"""
    ctx.tanf, ctx.atanf = tanf, atanf
    S8, TO_S8 = 0x1e204100, 0x1e204008   # fmov s0,s8; fmov s8,s0
    why = 'sead::PerspectiveProjection fovy widened for a view of the screen\'s ratio (more above and below, 16:9 sides), stored widened'
    for label, at, base, ratio, half, back, orig in (
            ('proj setFovy', 0x20, 19, 0xbd40b262, S8, TO_S8, '0041201e'),               # ldr s2,[x19,#0xb0]; half in s8
            ('proj ctor', 0x98, 19, 0xbd40b262, S8, TO_S8, '0041201e'),                  # the same
            ('proj set', 0x2c, 19, 0x1e204102, 0x1e204120, 0x1e204009, '2041201e'),      # fmov s2,s8 (the ratio, stored after); half in s9
            ('proj inline a', 0xe74, 24, 0xbd40b302, S8, TO_S8, '0041201e'),             # ldr s2,[x24,#0xb0] (unchanged here)
            ('proj inline b', 0x7e8, 20, 0xbd414262, S8, TO_S8, '0041201e'),             # ldr s2,[x19,#0x140] (stored to x20+0xb0 after)
            ('proj inline c', 0x17c, 23, 0xbd406ac2, S8, TO_S8, '0041201e')):            # ldr s2,[x22,#0x68] (stored to x23+0xb0 after)
        if o.get(label) is not None: fov_stub(ctx, o[label] + at, base, ratio, half, back, orig, why)
    # sead::PerspectiveProjection::doUpdateMatrix (main+0x27d5438, a leaf: x9-x12 free): a 16:9 projection with near 1 and far 10000 (a HUD camera's, as Breath of the Wild's)
    # takes the screen's ratio and tan(half angle) x k, unless its fovy is one the stubs widened. State +0x74 float 16/9, +0x78 its tolerance, +0x7c float 10000.0
    if o.get('proj matrix') is not None:
        site = o['proj matrix'] + 0xc; here, emit = ctx.here, ctx.emit
        ctx.site(site, '0188552d')                                           # ldp s1,s2,[x0,#0xac]
        start = here(); emit(0x2d558801); emit(ADRP(16, here(), ctx.state))
        for w in (0xbd405a10, 0x1e202208, 0x54000320, 0xbd407611, 0x1e313851, 0x1e20c231, 0xbd407a12, 0x1e322220, 0x5400026a,   # ratio on; aspect 16:9
                  0x2d534811, 0x1e2e1013, 0x1e332220, 0x540001e1, 0xbd407e13, 0x1e332240, 0x54000181,                          # near 1, far 10000
                  0x1e204202,                                                                                                  # aspect = ratio
                  0xb940a009, 0x9104020a, 0x5280080b, 0xb840454c, 0x6b09019f, 0x540000a0, 0x7100056b, 0x54ffff81,             # fovy widened already: done
                  0xbd405e11, 0x1e310821):                                                                                     # tan x k
            emit(w)
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], 'PerspectiveProjection matrix: a HUD camera (16:9, near 1, far 10000) takes the screen\'s ratio and a widened vertical angle')

# Wide layouts (trial, 2026-12-02): full-width panes reach the wider screen's sides and side widgets move to its edges. Two hooks, the words assembled with clang
# from the listings in the comments (scratchpad pw/pb.s, pw/an_*.s); the nop in each is the state page's adrp (x16)
_pane_build_words = [0xb9414027, None, 0xb9406611, 0x34001791, 0xb940560f, 0x1e220230, 0xbd402811, 0x1e302220, 0x54000081, 0x52a89e11, 0x1e270232,
                     0x14000006, 0xbd406e10, 0x1e302220, 0x54001621, 0x52a89411, 0x1e270232, 0x1e323a13, 0x36c8064f, 0xbd402c71, 0x1e20c230, 0x1e25c214,
                     0x1e343a14, 0x52a75011, 0x1e270235, 0x1e353a94, 0x1e20c294, 0x52a74011, 0x1e270236, 0x1e362280, 0x540004cb, 0x9100306a, 0x5293b8ab,
                     0x72b0238b, 0x5280326c, 0x72a0200c, 0xd280030d, 0x3840154e, 0x340000ae, 0x4a0e016b, 0x1b0c7d6b, 0xf10005ad, 0x54ffff61, 0x100012aa,
                     0xd280012d, 0xb840454e, 0x6b0b01df, 0x54000100, 0xf10005ad, 0x54ffff81, 0x1e2ad014, 0x1e340a54, 0x1e342200, 0x540001eb, 0x14000005,
                     0x52a87911, 0x1e270234, 0x1e342200, 0x5400014b, 0x1e2c1014, 0x1e340a74, 0x1e264210, 0x1e342a10, 0x1e352a10, 0x1e202228, 0x5400004a,
                     0x1e214210, 0xbd002c70, 0x36c00f6f, 0xb9400071, 0x528e4e10, 0x72a62e90, 0x6b10023f, 0x54000ec0, 0xf840c071, 0xd28dea50, 0xf2ae8df0,
                     0xf2cc2a10, 0xf2ecadd0, 0xeb10023f, 0x54000061, 0x39405071, 0x34000db1, 0x9100306a, 0x5293b8ab, 0x72b0238b, 0x5280326c, 0x72a0200c,
                     0xd280030d, 0x3840154e, 0x340000ae, 0x4a0e016b, 0x1b0c7d6b, 0xf10005ad, 0x54ffff61, 0x1000170a, 0xd280008d, 0xb840454e, 0x6b0b01df,
                     0x54000960, 0xf10005ad, 0x54ffff81, 0x100016aa, 0xd280008d, 0xb840454e, 0x6b0b01df, 0x54000960, 0xf10005ad, 0x54ffff81, 0x79401871,
                     0x528be870, 0x6b10023f, 0x540009e0, 0xbd404c71, 0xb9400471, 0x8b11006a, 0xb940014b, 0x528e6eac, 0x72a62c8c, 0x6b0c017f, 0x540002c1,
                     0xb940054d, 0x8b0d014d, 0xd10011ad, 0x9100214a, 0x528f288c, 0x72ac2dcc, 0x528ea9b0, 0x72ae8d90, 0xeb0d015f, 0x54000182, 0xb940014b,
                     0x9100054a, 0x6b0c017f, 0x54000060, 0x6b10017f, 0x54ffff21, 0x52900010, 0x72a8a130, 0x1e270214, 0x1e342220, 0x5400064b, 0x1e322220,
                     0x5400060b, 0x1e2e9014, 0x1e340a54, 0x1e342220, 0x5400058c, 0x9100306a, 0x5293b8ab, 0x72b0238b, 0x5280326c, 0x72a0200c, 0xd280030d,
                     0x3840154e, 0x340000ae, 0x4a0e016b, 0x1b0c7d6b, 0xf10005ad, 0x54ffff61, 0x37e000cf, 0x53104dec, 0x53145ded, 0x0a0c016e, 0x6b0d01df,
                     0x54000341, 0x1000046a, 0xd28009cd, 0xb840454e, 0x6b0b01df, 0x54000260, 0xf10005ad, 0x54ffff81, 0x14000012, 0xbd404c71, 0x1e322220,
                     0x540001eb, 0x1e2e9014, 0x1e340a54, 0x1e342220, 0x5400016c, 0xbd404c71, 0x1e2d1014, 0x1e340a54, 0x1e342220, 0x540000cb, 0x1e322220,
                     0x5400008a, 0x14000001, 0x1e332a31, 0xbd004c71, 'BACK', 0x3d0097bd, 0x7749fdcb, 0x560cf2b5, 0xa8ac3bd1, 0xa7ac3a3e, 0xd5c68e19,
                     0xf874cfc5, 0x5c9fc6bc, 0xd5a3b23c, 0xe87aa827, 0xe77aa694, 0xea7aab4d, 0xe97aa9ba, 0xe64a08dd, 0xa058dc46, 0xe51a2839, 0x852a907b,
                     0x842a8ee8, 0x872a93a1, 0xd8f279bc, 0x5a8f6797, 0x45aa27cc, 0xce85f843, 0x7ca89446, 0x7da895d9, 0x7aa89120, 0x7ba892b3, 0x6cf2c477,
                     0x7bee9201, 0xf297d3ae, 0x39accd4a, 0xa63712e0, 0xcb8215bd, 0xb37aa21c, 0x9a3c8f62, 0x072a5c83, 0x401b0824, 0x67c2c55d, 0x0c777eb4,
                     0x4727c5ea, 0x6e857657, 0xda8c195c, 0x6d8574c4, 0xe3d4ace9, 0x0123492a, 0x02234abd, 0xff234604, 0xa61da039, 0xa51d9ea6, 0x712210f4,
                     0x19abc795, 0xabcba0c5, 0xdb2477bc, 0x3fe4c535, 0xea1a5ec3, 0xd5751979, 0xd47517e6, 0xd3751653, 0xacd92a78, 0xadd92c0b, 0x8b42a275,
                     0x7f8a6c94, 0xa41d9d13, 0xa31d9b80, 0x72221287, 0x18abc602, 0xaed92d9e, 0xafd92f31, 0x8a42a0e2, 0x808a6e27, 0xd12e5112, 0xd22e52a5,
                     0xdad76117, 0xd9d75f84, 0xb781804e, 0xee9644d9, 0x27de202d, 0x8ee1cc2f, 0xdd975428, 0xb053d13b, 0x3b012479, 0x60103274, 0x61103407,
                     0x2a8f2cd5, 0x4178e53e, 0xe93ec8d3, 0x5bf29569, 0xa8b18635, 0xa3c8ec34, 0xc272b6cc, 0x24796a20, 0x721c0980, 0x731c0b13, 0x5a432c81,
                     0x59432aee]
# pb.s: ldr w7,[x1,#0x140] (the original); adrp x16,state; w17 = output width (+0x64), 0 → out; w15 = the sites mask (+0x54, DM_SCREEN_ASPECT_SITES): bit 24 the
# widths, bit 25 the moves (an_*.s: bit 26 animated widths, bit 27 animated x), all on by default; bit 28 clear (a trial's bisect): only widths whose name's FNV-1a & bits 16-19 equals bits 20-23 grow; s16 = it, s17 = the layout's width ([x0,#0x28], layout_size made it the
# output's or the layout space's): equal → base s18 = 1920.0; else s16 = the float layout width (+0x6c), equal → base 1280.0; else out. s19 = s16 - s18, the extra width.
# Position: s17 = the pane's x (+0x2c), s16 = |x|; marked (|x| mod 1 within 1/2048 of 1/1024: moved before) → width; |x| < 0.34375 * base (660 / 440: the map's tab row at ±600 stays together) → width;
# the HUD's side anchors by name (FNV-1a of the name, +0xc, up to 24 bytes, against the table after the code): PlayerStatus_00 N_HeartGaugeTargetLT_00 and
# N_DevilDemoTargetLT_00 (-576, the hearts; PlayerStatus3D_00's at -643), HeartGaugeDemo_00 N_Pos_00 (-651), EnvironmentInfo_00 N_Sensor_00 / _01, N_Noise_00,
# N_Temp_00 (588), N_Time_00, N_IsTimeOn_01 (513): moved when |x| >= 400 (the same names elsewhere lie at 0-75); others from 0.34375 * base. Moved:
# |x| = round(|x|) + s19 / 2 + 1/1024, the sign kept, stored. Width: a part (prt1) and a root pane (RootPane: a part's root widened crashed the inventory, main+0x1c2f20, 2026-12-02) and a capture pane (C_..., and any pane whose user data, the usd1 section after it, holds DynamicCapture... or MultiFilter...: each allocates a capture texture of its size, and widened they exhausted a fixed budget: the inventory crashed at
# 2.37, main+0x1c2f20 after a failed allocation, not at 2.0; the inventory still crashed with only the names excluded, a hash bisect found no single pane: the sum; only the map's main
# capture, 2250 wide, still grows) keep their size; a width from base to 1.25 * base grows by s19
_anim_words = {'w12': [0x7100219f, 0x54000040, 0x3500042c, None, 0xb9406611, 0x340003d1, 0xb9405610, 0x3500006c, 0x36d80370, 0x14000002, 0x36d00330, 0x1e220231, 0x52a89e10,
                 0x1e270210, 0x1e303a31, 0x350001ac, 0x1e20c012, 0x1e2ad013, 0x1e330a13, 0x1e332240, 0x540001eb, 0x1e2c1013, 0x1e330a33, 0x1e202008, 0x5400004a,
                 0x1e214273, 0x1e332800, 0x14000008, 0x1e302000, 0x540000cb, 0x1e2e9012, 0x1e320a12, 0x1e322000, 0x5400004c, 0x1e312800, 0xbc2c7940],
               'w8': [0x7100211f, 0x54000040, 0x35000428, None, 0xb9406611, 0x340003d1, 0xb9405610, 0x35000068, 0x36d80370, 0x14000002, 0x36d00330, 0x1e220231,
                       0x52a89e10, 0x1e270210, 0x1e303a31, 0x350001a8, 0x1e20c012, 0x1e2ad013, 0x1e330a13, 0x1e332240, 0x540001eb, 0x1e2c1013, 0x1e330a33,
                       0x1e202008, 0x5400004a, 0x1e214273, 0x1e332800, 0x14000008, 0x1e302000, 0x540000cb, 0x1e2e9012, 0x1e320a12, 0x1e322000, 0x5400004c,
                       0x1e312800, 0xbc287b20]}
# Widths only for the panes in the second table after the code (FNV-1a of the name), the map's: AppMap_00 N_Cut_00-03, N_Capture_00, Black8_01,
# P_MapCapture_00, P_VisitMark_00-02, P_VisitMarkGlow_00, N_IconArea_00, W_Shadow_00, S_Sunaarashi_00, P_MapCaptureBlur_00-03; PaMap_00 B_MapCapture_00,
# P_BlackBG_00, P_CaptureBg_00, P_SkyCloudMaskUse_00, P_MapTexDungeon_00; AppMenuOverlay_00's top and bottom bars (the 42 pictures up to 224 tall:
# P_FrameL*, P_Wall*, P_Shadow*, P_Image*, P_Moya*, P_Deco*; hstriepe: the map's frame to meet the side columns); the menu backdrops' pictures P_CaptureBG_00,
# P_CaptureClearBG_00, P_Grad_00 (ShortCutBG_00, the D-Pad quick menu; also the shop, horse list and Autobuild menus; hstriepe: black borders on D-Pad left / right),
# and their captures, a third table after the code, checked before the capture and user-data rules: C_CaptureBG_00 (ShortCutBG_00, AutoBuilder_00), C_CaptureClearBG_00
# (ShortCutBG_00), N_CaptureBG_00 (ShopMenu_00, OwnedHorseList_00, ShopMenuParasailBG_00): with the pictures wider and the captures 16:9, the backdrop was the scene's
# middle 16:9 stretched (hstriepe, 2026-12-02; measured: the quick menu's backdrop matched the middle stretched, 0.93, against 0.84 the scene); a capture as wide as
# its picture copies the whole wide scene;
# the pause menu and inventory (hstriepe, 2026-12-03: the items menu at 21:9): PauseMenuBG_00's P_Capture_00, P_ColorCollection_00 and capture C_Capture_00, PauseMenuOverlay_00's
# footer P_FooterBase_00, S_DecoScissor_00 (by name: also the title menu's, message log's and recipe list's full-width capture and picture, the system menus' footers;
# the album's and camera's P_Capture_00, a photo, may stretch); the event fades EventFade_00 P_Pict_00 and EventFadeWipe_00 P_Fade_00 (2026-12-10, hstriepe: the cut scenes' fades left the edges lit); the loading screen's LoadingFade_00 P_BG_00, P_BG_01, P_Grid_00, P_Bar_00 (hstriepe: black at its left, its
# side decoration moved to the right edge; by name also the Purah Pad menu's, game over's and recipe list's full-screen backgrounds); and a fourth table after the code, checked
# after the capture table: the loading screen's map, its captures C_CaptureMap_00 / _01 and pictures P_CaptureMap_00 / _01 (1470 wide, at x -302 while shown: the map
# with a tip, in game, left a black strip at the left; hstriepe, 2026-12-03), grown by the extra width when 0.75 to 1 times the base wide (ChallengeLog_00's 720-wide
# C_CaptureMap_00 stays) (2026-12-02: every full-width pane widened, 64 at start-up, crashed the inventory
# at 2.36 and wider in an allocator, main+0x1c2f20, not at 2.3; no single pane did it, not the captures and filters alone: a budget, so an allow-list)
# an_*.s: only targets 0 (x) and 8 (width); adrp x16,state; w17 = output width, 0 → store; s17 = it - 1920.0 (s16), the extra width. x: |v| >= 660 → v += sign(v) * s17 / 2
# (the curve gives v afresh each frame, so no mark); width: 1920-2400 → v += s17. Then the original store

# Taller layouts (2026-12-09, hstriepe: the hearts and the minimap nearer the top and bottom, the menus' backdrops and the map's bottom bar to the edges, the top bar as it is):
# two more prefixes, run before the wide ones above, assembled with clang from the listings in the comments (scratchpad vt/pv.s, vt/av.s); the nop is the state page's adrp.
# pv.s (pane build): w17 = output height (+0x48), 0 → out (16:9 and wider); mask (+0x54) bit 29 clear → out; s16 = it, the layout's height ([x0,#0x2c], layout_height made it
# the output's) equal, else out; s19 = s16 - 1080.0, the extra height. FNV-1a of the name (+0xc, up to 24 bytes) against the table after the code (hash, class):
# class 1, toward the nearer edge, when |x| >= 400 and |y| >= 195: PlayerStatus_00 N_HeartGaugeTargetLT_00 / N_DevilDemoTargetLT_00 (y 465, the hearts), Pa_BonusStatus_00,
# N_MiasmaGuardTargetLT_00, Pa_ShortCutGuide_00, PlayerStatus3D_00 N_DevilDemoTargetLT_00, N_ExtraStaminaTarget_01, N_EnergyGaugeTargetL_00, HeartGaugeDemo_00 N_Pos_00
# (MessageDemo_00's N_Pos_00 lies at x 0), EnvironmentInfo_00 N_Sensor_00 / _01, N_Noise_00, N_Temp_00, N_Time_00, N_IsTimeOn_01 (y -273 to -418, above the minimap);
# class 2, down only, when y <= -400: AppMenuOverlay_00's bottom bar (the map's and the Purah Pad menus' frame: N_CaptureBGD_00, P_ImageD_00, P_MoyaD_00, P_ShadowD_00,
# P_FrameLLightD_00, P_WallD_*, P_FrameLLineD_00-03, P_FrameLEdgeFast(Glow)D_00 / _01, P_DecoD_00 / _01, its guide row A_Align_00 and Pa_GuideLeft_00 at -505; CtrlGuide_00's
# A_Align_00 at -477 too) and PauseMenuOverlay_00's footer N_Footer_00 (-540; the item menus); the top bar's U pictures are not listed (hstriepe: the top stays, the notch);
# moved: |y| = round(|y|) + extra / 2 + 1/1024, the sign kept, marked as the wide moves are (|y| mod 1 within 1/2048 of 1/1024: moved before);
# class 3, a height from 1080 to 1344 grows by the extra height (marked the same way): the backdrops and captures of the width lists above (PauseMenuBG_00's
# P_Capture_00, C_Capture_00, P_ColorCollection_00; ShortCutBG_00's and the shops' P_CaptureBG_00, P_CaptureClearBG_00, P_Grad_00, C_CaptureBG_00, C_CaptureClearBG_00,
# N_CaptureBG_00; the map's N_Cut_00, N_Capture_00-04, P_MapCapture_00, Black8_01, P_VisitMark*, W_Shadow_00, S_Sunaarashi_00, P_MapCaptureBlur_00-03, PaMap_00's
# B_MapCapture_00, P_BlackBG_00, P_CaptureBg_00, P_SkyCloudMaskUse_00, P_MapTexDungeon_00; LoadingFade_00's P_BG_00 / _01, P_Grid_00, P_Bar_00; the event fades EventFade_00 P_Pict_00 and EventFadeWipe_00 P_Fade_00, 2026-12-10:
# the short cut scenes' fades to black left the top and bottom lit). All 334 layouts are 1920x1080.
# The names are in the comments above; their hashes are the table's (scratchpad vt/gen.py)
_tall_pane_words = [None, 0xb9404a11, 0x34000b31, 0xb940560f, 0x36e80aef, 0x1e220230, 0xbd402c11, 0x1e312200, 0x54000a61, 0x52a890f1, 0x1e270232,
                    0x1e323a13, 0x9100306a, 0x5293b8ab, 0x72b0238b, 0x5280326c, 0x72a0200c, 0xd280030d, 0x3840154e, 0x340000ae, 0x4a0e016b, 0x1b0c7d6b,
                    0xf10005ad, 0x54ffff61, 0x100008aa, 0x1800086d, 0xb840854e, 0x6b0b01df, 0x54000080, 0x710005ad, 0x54ffff81, 0x1400003c, 0xb85fc14e,
                    0x52a75011, 0x1e270231, 0x52a74011, 0x1e270232, 0x71000ddf, 0x54000460, 0xbd403074, 0x1e20c295, 0x1e2442b0, 0x1e303ab0, 0x1e313a10,
                    0x1e20c210, 0x1e322200, 0x540005a4, 0x710009df, 0x54000180, 0xbd402c70, 0x1e20c210, 0x52a87911, 0x1e270232, 0x1e322200, 0x540004a4,
                    0x52a86871, 0x1e270232, 0x1e3222a0, 0x54000424, 0x14000005, 0x52b87911, 0x1e270232, 0x1e322280, 0x5400038c, 0x1e2442b0, 0x1e2c1012,
                    0x1f124270, 0x1e312a10, 0x1e214212, 0x1e202288, 0x1e304e50, 0xbd003070, 0x14000013, 0xbd405074, 0x52a890f1, 0x1e270235, 0x1e352280,
                    0x540001c4, 0x52a89511, 0x1e270235, 0x1e352280, 0x5400014a, 0x1e244290, 0x1e303a95, 0x1e313ab5, 0x1e20c2b5, 0x1e3222a0, 0x54000084,
                    0x1e332a10, 0x1e312a10, 0xbd005070, 0x14000098, 0x0000004b, 0x3d0097bd, 0x00000001, 0x7749fdcb, 0x00000001, 0x5d43a6f1, 0x00000001,
                    0x8c725a0f, 0x00000001, 0x99adfdd4, 0x00000001, 0x97f8d892, 0x00000001, 0xc82bb11d, 0x00000001, 0x560cf2b5, 0x00000001, 0xa8ac3bd1,
                    0x00000001, 0xa7ac3a3e, 0x00000001, 0xd5c68e19, 0x00000001, 0xf874cfc5, 0x00000001, 0x5c9fc6bc, 0x00000001, 0xd5a3b23c, 0x00000001,
                    0xa1722d06, 0x00000002, 0xb37aa21c, 0x00000002, 0x072a5c83, 0x00000002, 0xabcba0c5, 0x00000002, 0xdb2477bc, 0x00000002, 0x3fe4c535,
                    0x00000002, 0xea1a5ec3, 0x00000002, 0xd5751979, 0x00000002, 0xd47517e6, 0x00000002, 0xd3751653, 0x00000002, 0xacd92a78, 0x00000002,
                    0xadd92c0b, 0x00000002, 0xaed92d9e, 0x00000002, 0xafd92f31, 0x00000002, 0x8b42a275, 0x00000002, 0x8a42a0e2, 0x00000002, 0x7f8a6c94,
                    0x00000002, 0x808a6e27, 0x00000002, 0xd9d75f84, 0x00000002, 0xdad76117, 0x00000002, 0xbd6f88bf, 0x00000002, 0xf89ad1bd, 0x00000002,
                    0xe52447f6, 0x00000002, 0x8ee1cc2f, 0x00000003, 0x24796a20, 0x00000003, 0xdd975428, 0x00000003, 0xb781804e, 0x00000003, 0xee9644d9,
                    0x00000003, 0x27de202d, 0x00000003, 0xa8b18635, 0x00000003, 0xa3c8ec34, 0x00000003, 0xc272b6cc, 0x00000003, 0xe87aa827, 0x00000003,
                    0xe64a08dd, 0x00000003, 0xe51a2839, 0x00000003, 0xa058dc46, 0x00000003, 0x852a907b, 0x00000003, 0x842a8ee8, 0x00000003, 0x872a93a1,
                    0x00000003, 0xd8f279bc, 0x00000003, 0x45aa27cc, 0x00000003, 0xce85f843, 0x00000003, 0x7ca89446, 0x00000003, 0x7da895d9, 0x00000003,
                    0x7aa89120, 0x00000003, 0x7ba892b3, 0x00000003, 0xe54a074a, 0x00000003, 0xe44a05b7, 0x00000003, 0xe34a0424, 0x00000003, 0xe24a0291,
                    0x00000003, 0x6cf2c477, 0x00000003, 0x7bee9201, 0x00000003, 0xf297d3ae, 0x00000003, 0x39accd4a, 0x00000003, 0xa63712e0, 0x00000003,
                    0x60103274, 0x00000003, 0x61103407, 0x00000003, 0x2a8f2cd5, 0x00000003, 0x5bf29569, 0x00000003, 0xe93ec8d3, 0x00000003, 0x4178e53e,
                    0x00000003]
# av_*.s (animated panes): w17 = output height, 0 → out; s16 = it - 1080.0; mask bit 29 clear → out; target 1 (y) within 1/2 of -360 (AppMap_00_MiniMap's N_Cut_00-03:
# the minimap) or -540 (PauseMenuOverlay_00's N_Footer_00) → s0 -= s16 / 2; target 9 (height) from 1080 to 1344 → s0 += s16 (the map's captures, keyed 1080 high when
# it opens; AppMenuOverlay_00's P_ScanningLine_00). Then the wide prefix (targets 0 and 8) and the store
_tall_anim_words = {'w12': [None, 0xb9404a11, 0x34000491, 0x1e220230, 0x52a890f1, 0x1e270231, 0x1e313a10, 0xb9405611, 0x36e803d1, 0x7100259f, 0x54000260, 0x7100059f,
                            0x54000341, 0x52a87691, 0x1e270231, 0x1e312811, 0x1e20c231, 0x1e2c1012, 0x1e322220, 0x540000e4, 0x52a880f1, 0x1e270231, 0x1e312811, 0x1e20c231,
                            0x1e322220, 0x540001a5, 0x1e2c1011, 0x1f118200, 0x1400000a, 0x52a890f1, 0x1e270231, 0x1e312000, 0x540000c4, 0x52a89511, 0x1e270231, 0x1e312000,
                            0x5400004a, 0x1e302800],
                    'w8': [None, 0xb9404a11, 0x34000491, 0x1e220230, 0x52a890f1, 0x1e270231, 0x1e313a10, 0xb9405611, 0x36e803d1, 0x7100251f, 0x54000260, 0x7100051f,
                            0x54000341, 0x52a87691, 0x1e270231, 0x1e312811, 0x1e20c231, 0x1e2c1012, 0x1e322220, 0x540000e4, 0x52a880f1, 0x1e270231, 0x1e312811, 0x1e20c231,
                            0x1e322220, 0x540001a5, 0x1e2c1011, 0x1f118200, 0x1400000a, 0x52a890f1, 0x1e270231, 0x1e312000, 0x540000c4, 0x52a89511, 0x1e270231, 0x1e312000,
                            0x5400004a, 0x1e302800]}

def _emit_words(ctx, words, back=None):
    for w in words:
        if w is None: ctx.emit(ADRP(16, ctx.here(), ctx.state))
        elif w == 'BACK': ctx.emit(B(ctx.here(), back))   # out: back to the instruction after the site; a table may follow
        else: ctx.emit(w)

def pane_wide(ctx, off):
    """Panes of a screen-wide layout, before the build (trial): the game's pane build (main+0x32ab8) passes each pane's resource (x3, from build state +0x130) and
    the layout (x0) to the layout's BuildPaneObj. The layouts are as wide as the screen (layout_size), but their panes keep the file's sizes and places, so the map,
    clipped by 2250-wide panes and masked by 1920-wide ones, stopped short of the edges and was dimmed beyond 16:9, and the HUD and the map's side columns stayed in
    the middle 16:9 (2026-12-02). Written into the resource (the loaded archive in the heap) before the pane is built, in a layout as wide as the output (1920 in the
    file) or as the layout space (1280): a pane at least 0.34375 of the 16:9 width from the middle (660 / 440) moves out by half the extra width (hstriepe: the HUD
    to the edges too), marked with 1/1024 so a resource built again is not moved again; a pane (not a part) as wide as the 16:9 width up to 1.25 times it grows
    by the extra width (a widened width lies above the range). At 16:9 (+0x64 = 0) nothing changes. x16, x17 and s16-s22 are dead here (a call follows).
    A taller screen (+0x48) runs _tall_pane_words first: named HUD widgets to the nearer edge, the menus' bottom bars down, backdrops as tall as the screen"""
    ctx.site(off, '274041b9')   # ldr w7,[x1,#0x140]
    start = ctx.here()
    _emit_words(ctx, _tall_pane_words)   # its last branch goes past its table, to the wide words
    _emit_words(ctx, _pane_build_words, off + 4)
    ctx.put(off, [B(off, start)], 'screen-shaped layouts: side panes moved out by half the extra width, full-width panes grown by it; taller: the HUD\'s corner widgets and the menus\' bottom bars moved to the top / bottom by half the extra height, backdrops grown by it (state page; 0 = the file\'s own)')

def anim_wide(ctx, off, orig, reg):
    """Animated panes (trial): a layout animation's pane curves (FLPA) are applied by a store str s0,[<pane+0x30>,<target>,lsl#2] (translate, rotate, scale, size
    as floats; target 0 = x, 8 = the width): main+0x10c24f4 (x25, w8; the one the game runs, probed) and main+0x10ddcd0 (x10, w12; the library's other path, not
    seen running). The map's AppMap_00_MiniMap animation keys N_Cut_00, N_Capture_00, P_MapCapture_00 and Black8_01 to 2250 wide (the blur captures to 1920) when
    the map opens, undoing pane_wide; slide-ins key x. The same rules for an animated x (|x| >= 660 moves out by half the extra width) and width (1920-2400 grows
    by it); TotK's layouts are all 1920 wide. x16 / x17 and s16-s19 are dead at both sites (no value lives in them across the loop's calls)"""
    ctx.site(off, orig)
    start = ctx.here()
    _emit_words(ctx, _tall_anim_words[reg])
    _emit_words(ctx, _anim_words[reg])
    ctx.emit(B(ctx.here(), off + 4))
    ctx.put(off, [B(off, start)], 'animated panes: x beyond 660 moved out by half the extra width, a width 1920-2400 grown by it; taller: the minimap and the pause menu\'s footer down by half the extra height, a height 1080-1344 grown by it (state page; 0 = the curve\'s own)')

# The screen-shape functions, located by whole-function fingerprint (so only in 1.4.3, the build they were found in) next to the anchored frame-step rule rather than as its
# others: that rule's others are all or nothing, and a screen function missing in another build must leave the 60 fps stubs in. find_frame_step_and_shape locates them once
# the frame step is found (each one missing is left out, with a line in the rewriter's log) and stub_and_shape writes their stubs after the frame step's, with its state page
_screen_fns = {
    'nnMain': {'size': 1000, 'fingerprints': ['007877f263879acf6e83e3dcd7fbf3506ce867834cf9c08e6a6ba0d36a1acba3']},   # main+0xbdb440 (screen shape, trial)
    'window crop': {'size': 992, 'fingerprints': ['79985a077b5ba88c85e3ef3ae92a0a017b7ed3f876c552554dbe88de2de0acd5']},   # main+0x3dc9a8 (screen shape, trial)
    'render config a': {'size': 408, 'fingerprints': ['dbbd95f0e08f8a20a941ad0d960b1fcd80a863cb1c1c27403063bf7a7d318f3a']},   # main+0xd080c4 (screen shape, trial)
    'render config b': {'size': 4616, 'fingerprints': ['041959b3a568228fbb70d67eb6bf98a8ecc57260f30870250012fb282bf0f138']},   # main+0xd3f3d8 (screen shape, trial)
    'render config c': {'size': 1032, 'fingerprints': ['e191cd1c95f4a862af2c3787f544ff819cda04594cd268c80865388d700f5fa5']},   # main+0xd40988 (screen shape, trial)
    'camera params': {'size': 1636, 'fingerprints': ['a35f0fae1cab74ca5e948cb24c4302896915b1361dc94b2046ff17fe00d35471']},   # main+0x1aa0750 (screen shape, trial)
    'layout build': {'size': 1716, 'fingerprints': ['f7adfdb9796f4124ea1f62d77bb7ad9e481c9302138cf62efcabc09a298b1928']},   # main+0x10c58e0 (screen shape, trial)
    'layout lyt1': {'size': 40, 'fingerprints': ['df6c14701a3314b78f799a23f9e3eedc4e208a41013959c0c948bbb959180d23']},   # main+0x32be4 (screen shape, trial)
    'pane build': {'size': 80, 'fingerprints': ['d495add8fc6fa99ed8d18692e3407ba80aed3e9f9a9827d95c8d9d327d209663']},   # main+0x32ab8 (screen shape, trial)
    'pane anim': {'size': 1424, 'fingerprints': ['b7d2562f6167f8fcd8b47d4b6f614890522cde9a1ba8e02b44341b369038bbfc']},   # main+0x10dd860 (screen shape, trial)
    'pane anim game': {'size': 2580, 'fingerprints': ['5b454be61ae62423bfad672d8550cb310569687c697ecaaaf94dfa174ee208ca']},   # main+0x10c22c0 (screen shape, trial)
    'proj setFovy': {'size': 92, 'fingerprints': ['86c0cfda28a66c7e8550503c618b9a0152b41447d7f4a67af6b47a5140604132']},   # main+0x27d53d8 (taller screen)
    'proj set': {'size': 108, 'fingerprints': ['1f550a7a3faf9372392a623e14c2d7411617a206a4ddae99e4d433d9f4208564']},   # main+0xd42730 (taller screen)
    'proj ctor': {'size': 212, 'fingerprints': ['c699c155a0b6d17089998405418e6e52758db75c38ce029966c476da8ccdd21a']},   # main+0xc025fc (taller screen)
    'proj matrix': {'size': 204, 'fingerprints': ['b62810dc70747e6eaeeab5e652c724d93ed0672a034b91540b7415f3c51fb310']},   # main+0x27d5438 (taller screen)
    'proj inline a': {'size': 14980, 'fingerprints': ['39745e6467e235f21a99829395465f948cf11098bd2a43546c1fe6261aac2a02']},   # main+0x4e88e4 (taller screen)
    'proj inline b': {'size': 4912, 'fingerprints': ['a1862dfd622fed28fe6722291472bf34c1609280ff045c9a55bee967b5c20564']},   # main+0x628460 (taller screen)
    'proj inline c': {'size': 1440, 'fingerprints': ['7566e0a0d469c452d46e5eac921a1a9e6ebde7e937517ef45d92a85a7cfed225']},   # main+0xb432bc (taller screen)
}

def screen_shape(ctx, o):
    """The screen-shape trial's sites, o the offsets of _screen_fns' functions (a missing one is skipped)"""
    if o.get('nnMain') is not None:
        screen_size(ctx, o['nnMain'])
        # The framework's virtual frame buffer (trial, stage 1): nnMain passes 1280.0x720.0 as one word (sp+0x18, nnMain+0x264) to the graphics system's
        # initialisation (main+0xbe02a8, nvnDeviceInitialize); its width becomes the float layout width (state +0x6c; 0 = the game's own)
        screen_pair(ctx, o['nnMain'] + 0x264, 'e80f00f9', 8, 0x6c, 'virtual frame buffer as large as the layout space (state page float layout width / height; 0 = 1280.0x720.0)', 0x50)
    if o.get('window crop') is not None: screen_crop(ctx, o['window crop'])
    screen_config(ctx, o)
    if o.get('camera params') is not None: screen_camera(ctx, o['camera params'])
    if o.get('layout build') is not None: layout_size(ctx, o['layout build'] + 0x3f8, '602a00bd')   # str s0,[x19,#0x28]
    if o.get('layout lyt1') is not None: layout_size(ctx, o['layout lyt1'] + 0x8, '002800bd')       # str s0,[x0,#0x28]
    if o.get('layout build') is not None: layout_height(ctx, o['layout build'] + 0x408, '602e00bd')   # str s0,[x19,#0x2c]
    if o.get('layout lyt1') is not None: layout_height(ctx, o['layout lyt1'] + 0x18, '002c00bd')      # str s0,[x0,#0x2c]
    if o.get('tanf') and o.get('atanf'): screen_fov(ctx, o, o['tanf'], o['atanf'])
    if o.get('pane build') is not None: pane_wide(ctx, o['pane build'] + 0x14)   # ldr w7,[x1,#0x140]
    if o.get('pane anim') is not None: anim_wide(ctx, o['pane anim'] + 0x470, '40792cbc', 'w12')   # str s0,[x10,x12,lsl#2]; cmp w12,#8
    if o.get('pane anim game') is not None: anim_wide(ctx, o['pane anim game'] + 0x234, '207b28bc', 'w8')   # str s0,[x25,x8,lsl#2]; cmp w8,#8
    if o.get('nnMain') is not None and o.get('camera params') is not None:
        ctx.capabilities.add('SCREEN_ASPECT')   # the launcher's Aspect ratio row (settings.tsv: fixups:SCREEN_ASPECT): the display size and the camera's ratio went in

_shape = {}   # the screen-shape functions find_frame_step_and_shape located in the module being rewritten (one module a run)

def find_frame_step_and_shape(fn):
    """find_frame_step, then the screen-shape functions by fingerprint in the same module (a missing one is left out)"""
    res = find_frame_step(fn)
    _shape.clear(); missing = []
    for label, f in _screen_fns.items():
        try: _shape[label] = fn.module.locate(f['size'], f['fingerprints'])
        except MatchError: missing.append(label)
    for name in ('tanf', 'atanf'):   # the import stubs the fovy stubs call: the target of a direct call to each
        calls = fn.module.callers(name)
        start = next(iter(calls), None)
        if start is None: missing.append(name); continue
        w = struct.unpack_from('<I', fn.module.image, start + calls[start][0])[0]
        _shape[name] = start + calls[start][0] + _signed(w & 0x3ffffff, 26) * 4
    print('screen shape: ' + (f'left out {", ".join(missing)} (not exactly one matching function)' if missing else 'all functions found'))
    return res

def stub_and_shape(ctx):
    """The frame step's stubs, then the screen shape's (state page +0x58..+0x6c, loader.c; all zero at 16:9, so every screen stub runs the game's own instructions)"""
    stub(ctx)
    screen_shape(ctx, _shape)


# Anchored on the one caller of nn::oe::TryPopNotificationMessage (read1, which calls step directly), locating all six functions and verifying every site's instructions, branches and
# dead registers in each build's code: survives updates that move code or change register allocation (1.4.3 checked byte-identical; 1.4.2's x25/s9 menu fade variant covered) or inline
# the menu fade's function into its caller (1.5.0).
MATCH_FRAME_STEP = {'main': [
    {'name': '60 fps frame step and render scale', 'calls': _anchor, 'others': _others, 'find': find_frame_step_and_shape, 'stub': stub_and_shape,
     'reviewed': [
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 24, 10), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},   # 1.4.3
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x130, 25, 9), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},    # 1.4.2 fade registers (x25/s9)
         {'step': (0x18, 0x110), 'read1': (0x34, 0x4c, 19), 'read2': (0x4c, 0x58, 22), 'fade': (0x128, 24, 10), 'fade copies': ((0x15b110, 25, 9),), 'swap': (0x1a4, 0x3940a261), 'view': (0x9c, 0x15c)},   # 1.5.0
     ]},
]}


# Ultrahand / Recall screen-pick use-after-free (issues #2155, #4232):
# Model(Analyze/Opa) writes each pickable actor's 8-byte GameModelController->0x20 pointer (holding Actor*) — or for LOD PreActors, &PreActorModelWrapper->0x40 (holding PreActor*|1) —
# into the transient "ptr" target, ScreenPicker::draw writes it to a circular-ring CPU-visible slot via a graphics-stage SSBO draw, ScreenPicker::update (running before draw in each
# frame) reads it back during render on frame F+2 into [Player+0x6b0] (leaving the slot non-zero), and BaseProcExecutor dereferences *[Player+0x6b0] on frame F+3 after
# BaseProcMgr::updateDeleteList has already run tryFinalize and enqueued the actor to BaseProcCreateAndDeleteThread (freeing both the 8-byte slot and the Actor on the same frame).
# Seven bugs compound: ModelComponent::tryFinalize, ModelUnit::isRenderFinished and GameModelController's bit-8 instanced-model check only wait 1 frame (last_drawn_frame < current_frame);
# ScreenPicker::read never zeroes [slot+0x10] after reading; ScreenPicker::registerCallback initializes cb->skip_frames = 2 instead of 3 and reuses unzeroed circular-ring slots
# (ScreenPicker #0 has 8 slots = 4 callback pairs), so calc(F0) decrements 2->1, draw(F0) writes only slot[1-p], calc(F1) decrements 1->0, and update(F1) reads the never-written
# slot[p] holding a freed pointer left behind by an earlier cancelled callback; GameModelController::tryFinalize only guards Camera/Compendium ([SceneRenderer+0xb70]), not
# ScreenPicker #0's active callbacks or readback_buf[]; and PreActorModelHandle::freeWrapper frees PreActorModelWrapper (0x50 bytes, +0x40) on map-cell teardown without scrubbing
# ScreenPicker #0.
# Root-cause fix across all seven sites (located structurally):
# 1-3. Require 3 extra frames (last_drawn_frame + 3 < current_frame when != 0, matching gsys's own 3-frame GPU drain) in ModelComponent::tryFinalize, ModelUnit::isRenderFinished,
#      and InstancedModel::isRenderFinished (GameModelController bit-8 path) so an actor and its 8-byte slot live through frame F+3 until frame F+3's ScreenPicker::update overwrites [Player+0x6b0].
# 4.   Consume-once ScreenPicker::read: zero [slot+0x10] right after reading it so skipped Analyze passes or late GPU writes never replay a stale, already-freed pointer.
# 5.   ScreenPicker::registerCallback: initialize cb->skip_frames to 3 instead of 2 so both ping-pong slots are drawn and GPU-completed 2 frames earlier before update() reads either.
# 6-7. Shared ScreenPicker #0 scrub helper called from GameModelController::tryFinalize (with this->0x20) and PreActorModelHandle::freeWrapper (with wrapper+0x40): zero *P and, under
#      ScreenPicker #0's mutex, clear any active ScreenPickCallback whose getPtr() equals P and zero any readback_buf[0..slot_count-1] entry whose [slot+0x10] equals P.
_pick_others = (
    'model unit render finished',
    'instanced model render finished',
    'screen picker read',
    'screen picker register callback',
    'game model controller try finalize',
    'pre actor model free wrapper',
)


def _reg_num(name):
    if name in ('fp', 'x29', 'w29'): return 29
    if name in ('lr', 'x30', 'w30'): return 30
    if len(name) >= 2 and name[0] in ('x', 'w') and name[1:].isdigit():
        n = int(name[1:])
        if 0 <= n <= 30: return n
    return None


def _fn_written_regs(module, start, end):
    """Return (words, written_sets) for [start:end], treating bl/blr as clobbering x0..x18 and x30."""
    code = bytes(module.image[start:end])
    words = list(struct.unpack('<' + 'I' * (len(code) // 4), code))
    insns = list(module.md.disasm(code, start))
    if len(insns) * 4 != len(code):
        raise MatchError(f'undecodable instruction in function at {start:#x}')
    written = []
    for ins in insns:
        out = set()
        if ins.mnemonic in ('bl', 'blr'):
            out.update(range(19))
            out.add(30)
        _, ws = ins.regs_access()
        for r in ws:
            n = _reg_num(ins.reg_name(r))
            if n is not None: out.add(n)
        written.append(out)
    return words, written


def _dec_ldr_x_imm(w):
    if w & 0xffc00000 == 0xf9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 8
    return None


def _dec_ldr_w_imm(w):
    if w & 0xffc00000 == 0xb9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldrsw_imm(w):
    if w & 0xffc00000 == 0xb9800000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldr_x_pre(w):
    if w & 0xffe00c00 == 0xf8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_ldr_w_pre(w):
    if w & 0xffe00c00 == 0xb8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_add_x_imm(w):
    if w & 0xff800000 == 0x91000000:
        imm = (w >> 10) & 0xfff
        if w & (1 << 22): imm <<= 12
        return w & 31, (w >> 5) & 31, imm
    return None


def _dec_mov_x(w):
    if w & 0xffe0ffe0 == 0xaa0003e0: return w & 31, (w >> 16) & 31
    return None


def _dec_mov_w(w):
    if w & 0xffe0ffe0 == 0x2a0003e0: return w & 31, (w >> 16) & 31
    return None


def _dec_movz_w(w):
    if w & 0xffe00000 == 0x52800000: return w & 31, (w >> 5) & 0xffff
    return None


def _dec_smaddl(w):
    if w & 0xffe08000 == 0x9b200000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _dec_umaddl(w):
    if w & 0xffe08000 == 0x9ba00000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _is_branch_or_call(w):
    return (w & 0x7c000000 == 0x14000000           # b / bl
            or w & 0xff000010 == 0x54000000        # b.cond
            or w & 0x7e000000 == 0x34000000        # cbz / cbnz
            or w & 0x7e000000 == 0x36000000        # tbz / tbnz
            or w & 0xfffffc1f == 0xd63f0000        # blr
            or w & 0xfffffc1f == 0xd61f0000        # br
            or w == 0xd65f03c0)                    # ret


def _verify_screen_picker_read(module, spr_start, spr_end, cb_abs_i, s_reg, c_reg):
    """Verify ScreenPicker::read's connected view/readback_buf/stride/align/member-table chain feeding [xS, #0x10]."""
    words, written = _fn_written_regs(module, spr_start, spr_end)
    n = len(words)
    cb_rel = cb_abs_i - spr_start // 4

    def preserved(lo, hi, reg):
        return all(reg not in written[k] for k in range(lo, hi))

    def last_write(before_i, reg, stop_branch=False):
        for k in range(before_i - 1, -1, -1):
            if reg in written[k]: return k
            if stop_branch and _is_branch_or_call(words[k]): return None
        return None

    def match_vcall(blr_i, obj_reg):
        w = words[blr_i]
        if w & 0xfffffc1f != 0xd63f0000: return None
        v_reg = (w >> 5) & 31
        # Verify mov x0, xObj (or xObj already x0) preserved into blr.
        has_this = False
        if obj_reg == 0 and preserved(max(0, blr_i - 8), blr_i, 0):
            has_this = True
        else:
            for k in range(blr_i - 1, max(-1, blr_i - 9), -1):
                mv = _dec_mov_x(words[k])
                if mv == (0, obj_reg) and preserved(k + 1, blr_i, 0) and preserved(k + 1, blr_i, obj_reg):
                    has_this = True
                    break
                if _is_branch_or_call(words[k]): break
        if not has_this: return None
        # Verify ldr xVt, [xObj, #0]; ldr xV, [xVt, #vt_off]; blr xV.
        vslot_i = last_write(blr_i, v_reg, stop_branch=True)
        if vslot_i is None or blr_i - vslot_i > 4: return None
        dec_slot = _dec_ldr_x_imm(words[vslot_i])
        if dec_slot is None or dec_slot[0] != v_reg: return None
        _, vt_reg, vt_off = dec_slot
        if vt_reg == 31 or not (0 < vt_off < 0x1000 and vt_off % 8 == 0): return None
        vt_i = last_write(vslot_i, vt_reg, stop_branch=True)
        if vt_i is None or vslot_i - vt_i > 4: return None
        dec_vt = _dec_ldr_x_imm(words[vt_i])
        if dec_vt != (vt_reg, obj_reg, 0): return None
        return vt_off

    def find_align_def(use_i, reg, obj_reg):
        cur_i, cur_reg = use_i, reg
        for _ in range(2):
            def_i = last_write(cur_i, cur_reg, stop_branch=False)
            if def_i is None: return None
            if words[def_i] & 0xfffffc1f == 0xd63f0000 and cur_reg == 0:
                vt_off = match_vcall(def_i, obj_reg)
                if vt_off is not None and preserved(def_i + 1, cur_i, 0):
                    return def_i, vt_off
                return None
            mv = _dec_mov_w(words[def_i])
            if mv is not None and mv[0] == cur_reg and mv[1] != 31 and preserved(def_i + 1, cur_i, cur_reg):
                cur_i, cur_reg = def_i, mv[1]
                continue
            return None
        return None

    # 1. Unique `ldrb wF, [xC, #8]; tbnz wF, #1, cb_rel` branching to the pointer-callback dispatch.
    tbnz_hits = []
    for k in range(1, n):
        wk = words[k]
        if wk & 0xfff80000 != 0x37080000: continue                         # tbnz wF, #1, target
        if k + _signed((wk >> 5) & 0x3fff, 14) != cb_rel: continue
        f_reg = wk & 31
        if words[k - 1] == (0x39402000 | (c_reg << 5) | f_reg):            # ldrb wF, [xC, #8]
            tbnz_hits.append(k)
    if len(tbnz_hits) != 1:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: expected 1 flag branch to pointer callback, got {len(tbnz_hits)}')
    tbnz_i, = tbnz_hits

    # 2. Connected member-table chain immediately before `ldrb wF, [xC, #8]` feeding xS (`spr_s`):
    #    ldr xT1, [xUb, #tbl_off] -> ldr xT2, [xT1] -> ldr wT3, [xT2, #field0_off] -> add xS, xT3, xRb
    add_i = last_write(tbnz_i - 1, s_reg, stop_branch=True)
    if add_i is None or tbnz_i - 1 - add_i > 4 or words[add_i] & 0xffe0fc00 != 0x8b000000 or (words[add_i] & 31) != s_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing add xS, xField0, xRb feeding pointer callback')
    a_rn, a_rm = (words[add_i] >> 5) & 31, (words[add_i] >> 16) & 31
    if a_rn == 31 or a_rm == 31 or a_rn == a_rm:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid slot-address add operands')

    f0_match = None
    for cand_t3, cand_rb in ((a_rn, a_rm), (a_rm, a_rn)):
        fi = last_write(add_i, cand_t3, stop_branch=True)
        if fi is None or add_i - fi > 6: continue
        dec_f0 = _dec_ldr_w_imm(words[fi])
        if dec_f0 is None or dec_f0[0] != cand_t3: continue
        if not preserved(fi, add_i, cand_rb): continue
        if f0_match is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous field0 offset load')
        f0_match = (fi, cand_t3, cand_rb, dec_f0[1], dec_f0[2])
    if f0_match is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing field0 offset load before slot add')
    f0_i, _, rb_reg, t2_reg, field0_off = f0_match
    if t2_reg == 31 or not (0 <= field0_off < 0x1000 and field0_off % 4 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid field0 offset {field0_off:#x}')

    deref_i = last_write(f0_i, t2_reg, stop_branch=True)
    if deref_i is None or f0_i - deref_i > 6:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing member-table entry load')
    dec_deref = _dec_ldr_x_imm(words[deref_i])
    if dec_deref is None or dec_deref[0] != t2_reg or dec_deref[2] != 0 or dec_deref[1] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected member-table entry load')
    t1_reg = dec_deref[1]

    tbl_i = last_write(deref_i, t1_reg, stop_branch=True)
    if tbl_i is None or deref_i - tbl_i > 6 or tbl_i >= cb_rel:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing member-table pointer load')
    dec_tbl = _dec_ldr_x_imm(words[tbl_i])
    if dec_tbl is None or dec_tbl[0] != t1_reg or dec_tbl[1] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected member-table pointer load')
    _, ub_reg, tbl_off = dec_tbl
    if not (0 < tbl_off < 0x1000 and tbl_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid member-table offset {tbl_off:#x}')

    # 3. Connected stride-alignment and readback_buf indexing chain feeding xRb (`umaddl`):
    #    aligned_stride = (stride + align - 1) & -align; xRb = readback_buf + slot_idx * aligned_stride
    um_i = last_write(add_i, rb_reg, stop_branch=False)
    if um_i is None or not preserved(um_i + 1, add_i, rb_reg):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing umaddl feeding readback slot')
    # If an optional hook detour branches out between um_i and tbl_i and jumps back before add_i, ensure it preserves rb_reg and ub_reg.
    for bi in range(um_i + 1, tbl_i + 1):
        wb = words[bi]
        if wb & 0xff000010 == 0x54000000:
            tgt = bi + _signed((wb >> 5) & 0x7ffff, 19)
            if 0 <= tgt < n:
                for dk in range(tgt, min(n, tgt + 16)):
                    if rb_reg in written[dk] or ub_reg in written[dk]:
                        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: detour clobbers readback or ub register')
                    if words[dk] & 0xfc000000 == 0x14000000: break
    dec_um = _dec_umaddl(words[um_i])
    if dec_um is None or dec_um[0] != rb_reg or dec_um[3] == 31:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback slot is not computed by umaddl')
    _, um_rn, um_rm, rb_base_reg = dec_um

    and_match = None
    for cand_al in (um_rn, um_rm):
        ai = last_write(um_i, cand_al, stop_branch=True)
        if ai is None or um_i - ai > 6 or words[ai] & 0xffe0fc00 != 0x0a000000 or (words[ai] & 31) != cand_al:
            continue
        if and_match is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous aligned-stride and')
        and_match = (ai, (words[ai] >> 5) & 31, (words[ai] >> 16) & 31)
    if and_match is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing aligned-stride mask (and)')
    and_i, and_rn, and_rm = and_match

    align_pair = None
    for cand_neg, cand_sub in ((and_rn, and_rm), (and_rm, and_rn)):
        ni = last_write(and_i, cand_neg, stop_branch=True)
        if ni is None or and_i - ni > 6: continue
        if words[ni] & 0xffe0ffe0 != 0x4b0003e0 or (words[ni] & 31) != cand_neg: continue  # neg wNeg, wAlign2
        align2_reg = (words[ni] >> 16) & 31
        si = last_write(and_i, cand_sub, stop_branch=False)
        if si is None or and_i - si > 14 or not preserved(si + 1, and_i, cand_sub): continue
        if words[si] & 0xffc00000 != 0x51000000 or (words[si] & 31) != cand_sub: continue  # sub wSub, wSum, #1
        if ((words[si] >> 10) & 0xfff) != 1: continue
        sum_reg = (words[si] >> 5) & 31
        if align_pair is not None:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous stride alignment operands')
        align_pair = (ni, align2_reg, si, sum_reg)
    if align_pair is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing (stride + align - 1) & -align sequence')
    neg_i, align2_reg, sub_i, sum_reg = align_pair

    sum_i = last_write(sub_i, sum_reg, stop_branch=True)
    if sum_i is None or sub_i - sum_i > 6 or words[sum_i] & 0xffe0fc00 != 0x0b000000 or (words[sum_i] & 31) != sum_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: missing stride + align add')
    sum_rn, sum_rm = (words[sum_i] >> 5) & 31, (words[sum_i] >> 16) & 31

    align2 = find_align_def(neg_i, align2_reg, ub_reg)
    if align2 is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: align for neg does not come from ub vtable call')
    _, align_vt_off = align2

    stride_reg = None
    for cand_al, cand_st in ((sum_rn, sum_rm), (sum_rm, sum_rn)):
        a1 = find_align_def(sum_i, cand_al, ub_reg)
        if a1 is not None and a1[1] == align_vt_off:
            if stride_reg is not None:
                raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ambiguous stride/align add operands')
            stride_reg = cand_st
    if stride_reg is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: align for add does not match ub vtable+{align_vt_off:#x}')

    # 4. Trace xUb, xView, readback_buf, and stride back to ScreenPicker* (`x0`) and view_stride.
    def trace_smaddl(view_reg, before_i):
        si = last_write(before_i, view_reg, stop_branch=False)
        if si is None or not preserved(si + 1, before_i, view_reg): return None
        dec = _dec_smaddl(words[si])
        if dec is None or dec[0] != view_reg: return None
        _, sm_rn, sm_rm, views_reg = dec
        vs = None
        for cand_vs in (sm_rn, sm_rm):
            mi = last_write(si, cand_vs, stop_branch=True)
            if mi is None or si - mi > 8: continue
            mz = _dec_movz_w(words[mi])
            if mz is not None and mz[0] == cand_vs and 0 < mz[1] < 0x1000:
                if vs is not None: return None
                vs = mz[1]
        if vs is None: return None
        return si, vs, views_reg

    # Trace xUb -> xView + ub_off.
    ub_i = last_write(tbl_i, ub_reg, stop_branch=False)
    if ub_i is None or not preserved(ub_i + 1, tbl_i, ub_reg):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: cannot trace ub base register')
    dec_ub_pre = _dec_ldr_x_pre(words[ub_i])
    dec_ub_add = _dec_add_x_imm(words[ub_i])
    if dec_ub_pre is not None and dec_ub_pre[1] == ub_reg:
        ub_off = dec_ub_pre[2]
        mv_i = last_write(ub_i, ub_reg, stop_branch=True)
        mv = _dec_mov_x(words[mv_i]) if mv_i is not None else None
        if mv is None or mv[0] != ub_reg or mv[1] == 31:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: ub pre-index not initialized from view')
        view_reg, view_use_i = mv[1], mv_i
    elif dec_ub_add is not None and dec_ub_add[0] == ub_reg and dec_ub_add[1] != 31:
        view_reg, ub_off, view_use_i = dec_ub_add[1], dec_ub_add[2], ub_i
    else:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected ub base setup')
    if not (0 < ub_off < 0x1000 and ub_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid ub offset {ub_off:#x}')

    entry_sm = trace_smaddl(view_reg, view_use_i)
    if entry_sm is None:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: view pointer not computed by smaddl')
    view_sm_i, view_stride, views_reg = entry_sm

    # Verify views_reg and view_count come from x0 (ScreenPicker*) at entry.
    sp_regs = {0}
    for k in range(view_sm_i):
        mv = _dec_mov_x(words[k])
        if mv is not None and mv[1] in sp_regs: sp_regs.add(mv[0])
        else: sp_regs -= written[k]
    views_i = last_write(view_sm_i, views_reg, stop_branch=True)
    dec_views = _dec_ldr_x_imm(words[views_i]) if views_i is not None else None
    if dec_views is None or dec_views[0] != views_reg or dec_views[1] not in sp_regs:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: views array not loaded from ScreenPicker*')
    views_off = dec_views[2]
    if not (0 < views_off < 0x1000 and views_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid views offset {views_off:#x}')

    cnt_offs = set()
    sp_now = {0}
    for k in range(view_sm_i):
        dec_cnt = _dec_ldr_w_imm(words[k])
        if dec_cnt is not None and dec_cnt[1] in sp_now and 0 < dec_cnt[2] < 0x1000 and dec_cnt[2] != views_off:
            cnt_offs.add(dec_cnt[2])
        mv = _dec_mov_x(words[k])
        if mv is not None and mv[1] in sp_now: sp_now.add(mv[0])
        else: sp_now -= written[k]
    if len(cnt_offs) != 1:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: expected 1 view_count load from ScreenPicker*, got {len(cnt_offs)}')
    view_cnt_off, = cnt_offs

    # Trace readback_buf load from view.
    rbbuf_i = last_write(um_i, rb_base_reg, stop_branch=False)
    dec_rb = _dec_ldr_x_imm(words[rbbuf_i]) if rbbuf_i is not None and preserved(rbbuf_i + 1, um_i, rb_base_reg) else None
    if dec_rb is None or dec_rb[0] != rb_base_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback_buf not loaded by ldr x')
    _, rb_view_reg, rbbuf_off = dec_rb
    if not (0 < rbbuf_off < 0x1000 and rbbuf_off % 8 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid readback_buf offset {rbbuf_off:#x}')
    view2_sm_i = None
    if rb_view_reg == view_reg and preserved(view_sm_i + 1, rbbuf_i, view_reg):
        pass
    else:
        sm2 = trace_smaddl(rb_view_reg, rbbuf_i)
        if sm2 is None or sm2[1] != view_stride:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: readback_buf base is not a view pointer')
        view2_sm_i = sm2[0]

    # Trace stride load from view (either via pre-indexed/add stride_ptr or direct [view, #stride_off]).
    st_ld_i = last_write(sum_i, stride_reg, stop_branch=False)
    dec_st = _dec_ldr_w_imm(words[st_ld_i]) if st_ld_i is not None and preserved(st_ld_i + 1, sum_i, stride_reg) else None
    if dec_st is None or dec_st[0] != stride_reg:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride not loaded by ldr w')
    _, st_base_reg, st_imm = dec_st
    if st_imm == 0:
        st_def_i = last_write(st_ld_i, st_base_reg, stop_branch=False)
        if st_def_i is None or not preserved(st_def_i + 1, st_ld_i, st_base_reg):
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: cannot trace stride base register')
        dec_sp_pre = _dec_ldr_w_pre(words[st_def_i])
        dec_sp_add = _dec_add_x_imm(words[st_def_i])
        if dec_sp_pre is not None and dec_sp_pre[1] == st_base_reg:
            stride_off = dec_sp_pre[2]
            mv_i = last_write(st_def_i, st_base_reg, stop_branch=True)
            mv = _dec_mov_x(words[mv_i]) if mv_i is not None else None
            if mv is None or mv[0] != st_base_reg or mv[1] != view_reg or not preserved(view_sm_i + 1, mv_i, view_reg):
                raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride pre-index not initialized from view')
        elif dec_sp_add is not None and dec_sp_add[0] == st_base_reg and dec_sp_add[1] == view_reg and preserved(view_sm_i + 1, st_def_i, view_reg):
            stride_off = dec_sp_add[2]
        else:
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: unexpected stride base setup')
    else:
        same_v1 = st_base_reg == view_reg and preserved(view_sm_i + 1, st_ld_i, view_reg)
        same_v2 = view2_sm_i is not None and st_base_reg == rb_view_reg and st_ld_i > view2_sm_i and preserved(view2_sm_i + 1, st_ld_i, rb_view_reg)
        if not (same_v1 or same_v2):
            raise MatchError(f'ScreenPicker::read at {spr_start:#x}: stride base is not a view pointer')
        stride_off = st_imm
    if not (0 < stride_off < 0x1000 and stride_off % 4 == 0):
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: invalid stride offset {stride_off:#x}')

    member_tbl_off = ub_off + tbl_off
    if member_tbl_off >= 0x1000 or len({ub_off, member_tbl_off, rbbuf_off, stride_off}) != 4:
        raise MatchError(f'ScreenPicker::read at {spr_start:#x}: conflicting view offsets ({ub_off:#x}, {member_tbl_off:#x}, {rbbuf_off:#x}, {stride_off:#x})')

    return view_stride, view_cnt_off, views_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, 0x10


def _verify_screen_picker_update(module, spu_start, spu_end):
    """Verify ScreenPicker::update's connected mutex, view-array, and intrusive-list layout."""
    words, written = _fn_written_regs(module, spu_start, spu_end)
    n = len(words)

    def preserved(lo, hi, reg):
        return all(reg not in written[k] for k in range(lo, hi))

    def last_write(before_i, reg, stop_branch=False):
        for k in range(before_i - 1, -1, -1):
            if reg in written[k]: return k
            if stop_branch and _is_branch_or_call(words[k]): return None
        return None

    # 1. Mutex add xM, x0, #mutex_off feeding bl lock_fn and tail-call b unlock_fn.
    lock_fn = unlock_fn = mutex_off = mutex_reg = lock_i = None
    sp_reg = None
    for k, w in enumerate(words):
        if lock_fn is None and w & 0xfc000000 == 0x94000000:
            # Find add xM, x0, #mutex_off before bl lock_fn feeding x0.
            arg0_i = last_write(k, 0, stop_branch=True)
            cand_m = None
            if arg0_i is not None:
                mv = _dec_mov_x(words[arg0_i])
                add0 = _dec_add_x_imm(words[arg0_i])
                if mv is not None and mv[0] == 0 and mv[1] != 31:
                    m_def = last_write(arg0_i, mv[1], stop_branch=True)
                    addm = _dec_add_x_imm(words[m_def]) if m_def is not None else None
                    if addm is not None and addm[0] == mv[1] and addm[1] == 0 and 0 < addm[2] < 0x1000:
                        cand_m = (mv[1], addm[2], m_def)
                elif add0 is not None and add0[0] == 0 and add0[1] == 0 and 0 < add0[2] < 0x1000:
                    cand_m = (0, add0[2], arg0_i)
            if cand_m is not None:
                mutex_reg, mutex_off, _ = cand_m
                lock_fn = spu_start + k * 4 + _signed(w & 0x3ffffff, 26) * 4
                lock_i = k
                # Locate saved sp_reg (mov xSp, x0 before x0 is overwritten).
                for j in range(k):
                    mv = _dec_mov_x(words[j])
                    if mv is not None and mv[1] == 0 and mv[0] not in (0, 31):
                        if preserved(0, j, 0): sp_reg = mv[0]
        elif lock_fn is not None and unlock_fn is None and w & 0xfc000000 == 0x14000000:
            tgt = spu_start + k * 4 + _signed(w & 0x3ffffff, 26) * 4
            if not spu_start <= tgt < spu_end:
                # Verify tail call passes mutex_reg (or add x0, xSp, #mutex_off) in x0.
                u0_i = last_write(k, 0, stop_branch=True)
                ok_unlock = False
                if u0_i is not None:
                    mv = _dec_mov_x(words[u0_i])
                    addu = _dec_add_x_imm(words[u0_i])
                    if mv == (0, mutex_reg) and mutex_reg != 0 and preserved(lock_i + 1, u0_i, mutex_reg):
                        ok_unlock = True
                    elif addu is not None and addu[0] == 0 and sp_reg is not None and addu[1] == sp_reg and addu[2] == mutex_off:
                        ok_unlock = True
                if ok_unlock:
                    unlock_fn = tgt
    if not (lock_fn and unlock_fn and mutex_off and sp_reg is not None):
        raise MatchError(f'ScreenPicker::update at {spu_start:#x}: missing mutex lock/unlock chain')

    # 2. Connected view lookup on sp_reg -> smaddl xView -> intrusive list (list_off, head_off, noff_off, node->next).
    sm_hits = []
    for k in range(lock_i + 1, n):
        dec = _dec_smaddl(words[k])
        if dec is None: continue
        v_reg, sm_rn, sm_rm, views_reg = dec
        views_i = last_write(k, views_reg, stop_branch=True)
        dec_views = _dec_ldr_x_imm(words[views_i]) if views_i is not None else None
        if dec_views is None or dec_views[0] != views_reg or dec_views[1] != sp_reg: continue
        views_off = dec_views[2]
        if not (0 < views_off < 0x1000 and views_off % 8 == 0): continue
        vs = None
        for cand_vs in (sm_rn, sm_rm):
            mi = last_write(k, cand_vs, stop_branch=True)
            if mi is None or k - mi > 8: continue
            mz = _dec_movz_w(words[mi])
            if mz is not None and mz[0] == cand_vs and 0 < mz[1] < 0x1000:
                if vs is not None: vs = None; break
                vs = mz[1]
        if vs is None: continue
        # Find view_count load from sp_reg before smaddl.
        cnt_offs = set()
        for j in range(lock_i + 1, k):
            dc = _dec_ldr_w_imm(words[j])
            if dc is not None and dc[1] == sp_reg and 0 < dc[2] < 0x1000 and dc[2] != views_off:
                cnt_offs.add(dc[2])
        if len(cnt_offs) != 1: continue
        view_cnt_off, = cnt_offs
        # Verify head = [xView, #head_off], sentinel = xView + list_off (either order), cmp xHead, xSent, and noff = [xView, #noff_off].
        heads, sents, noff_match = [], [], None
        for j in range(k + 1, min(n, k + 28)):
            if v_reg in written[j]: break
            dh = _dec_ldr_x_imm(words[j])
            if dh is not None and dh[1] == v_reg and 0 < dh[2] < 0x1000 and dh[2] % 8 == 0:
                heads.append((j, dh[0], dh[2]))
            ds = _dec_add_x_imm(words[j])
            if ds is not None and ds[1] == v_reg and 0 < ds[2] < 0x1000 and ds[2] % 8 == 0:
                sents.append((j, ds[0], ds[2]))
            dn = _dec_ldrsw_imm(words[j])
            if dn is not None and dn[1] == v_reg and 0 < dn[2] < 0x1000 and dn[2] % 4 == 0:
                if noff_match is None: noff_match = (j, dn[0], dn[2])
        if noff_match is None: continue
        n_i, noff_reg, noff_off = noff_match
        list_pairs = []
        for h_i, head_reg, head_off in heads:
            for s_i, sent_reg, list_off in sents:
                if list_off + 8 != head_off or noff_off <= head_off: continue
                cmp_lo = max(h_i, s_i) + 1
                if any(words[j] & 0xffe0fc1f == 0xeb00001f and {(words[j] >> 5) & 31, (words[j] >> 16) & 31} == {head_reg, sent_reg}
                       for j in range(cmp_lo, min(n, cmp_lo + 4))):
                    list_pairs.append((head_reg, head_off, list_off))
        if len(list_pairs) != 1: continue
        head_reg, head_off, list_off = list_pairs[0]
        # Verify sub xCb, xHead, xNoff and node->next load at +8.
        sub_i = None
        for j in range(n_i + 1, min(n, n_i + 10)):
            wj = words[j]
            if wj & 0xffe0fc00 == 0xcb000000 and ((wj >> 5) & 31) == head_reg and ((wj >> 16) & 31) == noff_reg:
                sub_i = (j, wj & 31)
                break
        if sub_i is None: continue
        cb_sub_i, cb_reg = sub_i
        node_regs = {head_reg}
        has_next = False
        for j in range(cb_sub_i + 1, min(n, cb_sub_i + 10)):
            wj = words[j]
            if wj & 0xffe0fc00 == 0x8b000000 and {(wj >> 5) & 31, (wj >> 16) & 31} == {cb_reg, noff_reg}:
                node_regs.add(wj & 31)
            dl = _dec_ldr_x_imm(wj)
            if dl is not None and dl[1] in node_regs and dl[2] == 8:
                has_next = True
                break
        if not has_next: continue
        sm_hits.append((vs, view_cnt_off, views_off, list_off, head_off, noff_off))
    if len(sm_hits) != 1:
        raise MatchError(f'ScreenPicker::update at {spu_start:#x}: expected 1 intrusive-list view chain, got {len(sm_hits)}')
    view_stride, view_cnt_off, views_off, list_off, head_off, noff_off = sm_hits[0]
    return lock_fn, unlock_fn, mutex_off, view_stride, view_cnt_off, views_off, list_off, head_off, noff_off


def _adrp_global_target(img, text, idx, end_i):
    """Decode `adrp xF, page` at idx followed within 3 insns by `add xF, xF, #imm` or GOT `ldr xF, [xF, #imm]`, returning (f_reg, global_addr, next_i) or None."""
    w0 = text[idx]
    if w0 & 0x9f000000 != 0x90000000: return None
    f = w0 & 31
    if f == 31: return None
    imm = (((w0 >> 5) & 0x7ffff) << 2) | ((w0 >> 29) & 3)
    page = ((idx * 4) & ~0xfff) + (_signed(imm, 21) << 12)
    for j in range(idx + 1, min(end_i, idx + 4)):
        w1 = text[j]
        if w1 & 0xff8003ff == (0x91000000 | (f << 5) | f):   # add xF, xF, #imm
            off = (w1 >> 10) & 0xfff
            if w1 & (1 << 22): off <<= 12
            return f, page + off, j + 1
        if w1 & 0xffc003ff == (0xf9400000 | (f << 5) | f):   # ldr xF, [xF, #imm] (GOT slot)
            got = page + (((w1 >> 10) & 0xfff) << 3)
            if 0 <= got <= len(img) - 8:
                return f, struct.unpack_from('<Q', img, got)[0], j + 1
    return None


def _locate_screen_pick_finalization(module):
    """Locate all seven screen-pick finalization sites structurally across ModelComponent, ModelUnit, InstancedModel, ScreenPicker, GameModelController and PreActorModelHandle."""
    img, te, text = module.image, module.text_end, module.text
    fn_of, scan_words = locator_searches(module)

    mc_hits, mu_hits = [], []
    # The 6-instruction max(model->last_drawn_frame) loop, as (first word, word it leaves to): closed by b.ne -24, or on 1.5.0 by b.eq out; b -28.
    loops = [(at // 4 - 6, at // 4 + 1) for at in scan_words((0x54ffff41,))]
    for at in scan_words((0x17fffff9,)):
        j = at // 4 - 1
        if j >= 0 and text[j] & 0xff00001f == 0x54000000: loops.append((j - 6, j + _signed((text[j] >> 5) & 0x7ffff, 19)))
    for i, k in loops:
        if i < 0: continue
        w0, w1, w2, w3, w4, w5 = text[i], text[i + 1], text[i + 2], text[i + 3], text[i + 4], text[i + 5]
        if w0 & 0xfffffc00 != 0xf8408400: continue                        # ldr xA, [xB], #8
        a = w0 & 31
        if a == 31: continue
        if w1 != (0xf9400000 | (a << 5) | a): continue                    # ldr xA, [xA]
        if w2 != (0xb9401800 | (a << 5) | a): continue                    # ldr wA, [xA, #0x18] (last_drawn_frame)
        if w3 & 0xfffffc1f != (0x6b00001f | (a << 16)): continue          # cmp wM, wA
        m = (w3 >> 5) & 31
        if m in (31, a) or w4 != (0x1a808000 | (a << 16) | (m << 5) | m): continue   # csel wM, wM, wA, hi
        if w5 & 0xfffffc00 != 0xf1002000 or ((w5 >> 5) & 31) != (w5 & 31): continue  # subs xC, xC, #8
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, fn_end = bounds
        # Advance to the frame-counter load where the loop leaves to (following one optional internal `b`).
        if not fn_start <= k * 4 < fn_end: continue
        if text[k] & 0xfc000000 == 0x14000000:
            tgt = k * 4 + _signed(text[k] & 0x3ffffff, 26) * 4
            if not fn_start <= tgt < fn_end: continue
            k = tgt // 4
        if (k + 7) * 4 > fn_end: continue
        g_addr = adrp_add_target(img, k * 4)
        if g_addr is None: continue
        f = text[k] & 31
        if f in (31, m): continue
        if text[k + 2] != (0xf9400000 | (f << 5) | f): continue           # ldr xF, [xF]
        if text[k + 3] != (0xb9400c00 | (f << 5) | f): continue           # ldr wF, [xF, #0xc] (current_frame)
        w_cmp = text[k + 4]
        if w_cmp != (0x6b00001f | (f << 16) | (m << 5)): continue         # cmp wM, wF
        w_next, w_after = text[k + 5], text[k + 6]
        targets = Function(module, fn_start, []).branch_targets()
        if w_next & 0xff00001f == 0x54000002 and w_after == 0x52800020:   # b.hs wait_bb; mov w0, #1
            wait_bb = (k + 5) * 4 + _signed((w_next >> 5) & 0x7ffff, 19) * 4
            if not fn_start <= wait_bb < fn_end: continue
            if text[wait_bb // 4] not in (0x2a1f03e0, 0x52800000): continue   # mov w0, wzr
            if (k + 5) * 4 in targets: continue
            mc_hits.append((fn_start, g_addr, ((k + 4) * 4 - fn_start, wait_bb - fn_start, m, f, int(w_cmp), int(w_next))))
        elif w_next == 0x1a9f27e0 and w_after == 0xd65f03c0:              # cset w0, lo; ret
            if (k + 5) * 4 in targets or (k + 6) * 4 in targets: continue
            mu_hits.append((fn_start, g_addr, ((k + 4) * 4 - fn_start, m, f, int(w_cmp), int(w_next))))

    if len(mc_hits) != 1:
        raise MatchError(f'{len(mc_hits)} ModelComponent::tryFinalize sites in main (need one)')
    if len(mu_hits) != 1:
        raise MatchError(f'{len(mu_hits)} ModelUnit::isRenderFinished sites in main (need one)')
    (mc_start, mc_global, mc_info), = mc_hits
    (mu_start, mu_global, mu_info), = mu_hits
    if mc_global != mu_global:
        raise MatchError(f'gsys frame counter global mismatch ({mc_global:#x} vs {mu_global:#x})')

    # Locate GameModelController::tryFinalize via its unique Camera/Compendium picker guard:
    #   ldr xA,[xG,#8]; cbz xA,skip; ldr xA,[xA]; tst xA,#1; ldr xB,[xS,#0x18]; csel xA,xA,xzr,eq; cmp xB,xA; b.ne skip; mov w0,wzr; strb wzr,[xG]
    gmc_hits, pos = [], 0
    while True:
        at = img.find(b'\x9f\x9a', pos, te)   # upper halfword of `csel xA, xA, xzr, eq` (0x9a9f0000)
        if at < 0: break
        pos = at + 1
        if at < 2 or (at - 2) % 4 != 0: continue
        i = (at - 2) // 4
        if i < 5 or i + 5 >= len(text): continue
        w_csel = text[i]
        a = w_csel & 31
        if a == 31 or w_csel != (0x9a9f0000 | (a << 5) | a): continue     # csel xA, xA, xzr, eq
        if text[i - 2] != (0xf240001f | (a << 5)): continue               # tst xA, #1
        if text[i - 3] != (0xf9400000 | (a << 5) | a): continue           # ldr xA, [xA]
        w_cbz, w_ldptr, w_ldact = text[i - 4], text[i - 5], text[i - 1]
        if w_cbz & 0xff00001f != (0xb4000000 | a): continue               # cbz xA, skip
        if w_ldptr & 0xfffffc1f != (0xf9400400 | a): continue             # ldr xA, [xG, #8]
        g = (w_ldptr >> 5) & 31
        if g in (31, a): continue
        if w_ldact & 0xfffffc00 != 0xf9400c00: continue                   # ldr xB, [xS, #0x18]
        s, b = (w_ldact >> 5) & 31, w_ldact & 31
        if s in (11, 12, 30, 31) or b in (31, a): continue
        w_cmp, w_bne = text[i + 1], text[i + 2]
        if w_cmp not in (0xeb00001f | (a << 16) | (b << 5), 0xeb00001f | (b << 16) | (a << 5)): continue
        if w_bne & 0xff00001f != 0x54000001: continue                     # b.ne skip
        skip_cbz = (i - 4) * 4 + _signed((w_cbz >> 5) & 0x7ffff, 19) * 4
        skip_bne = (i + 2) * 4 + _signed((w_bne >> 5) & 0x7ffff, 19) * 4
        if skip_cbz != skip_bne: continue
        if text[i + 3] not in (0x2a1f03e0, 0x52800000): continue          # mov w0, wzr
        if text[i + 4] != (0x3900001f | (g << 5)): continue               # strb wzr, [xG]
        bounds = fn_of(i * 4)
        if bounds is None: continue
        gmc_start, gmc_end = bounds
        if not gmc_start + 20 <= skip_bne < gmc_end - 4: continue
        si = skip_bne // 4
        w_site = text[si]
        if w_site & 0xffffffe0 != (0xf9400c00 | (s << 5)): continue       # ldr xD, [xS, #0x18]
        d = w_site & 31
        if d in (31, s): continue
        # Verify the Camera/Compendium dispatch right before skip_bne to extract SceneMgr reg and SceneRenderer offset:
        #   ldr xG, [xMgr]; ldr xG, [xG, #ren_off]; cbz xG, skip_bne; ldr xG, [xG, #cam_off]; cbnz xG, cam_guard
        w_m, w_ren, w_cz, w_cam, w_cnz = text[si - 5], text[si - 4], text[si - 3], text[si - 2], text[si - 1]
        if w_m & 0xfffffc00 != 0xf9400000 or (w_m & 31) != g: continue
        mgr_reg = (w_m >> 5) & 31
        if mgr_reg in (11, 12, 30, 31, s): continue
        if w_ren & 0xffc003ff != (0xf9400000 | (g << 5) | g): continue
        ren_off = ((w_ren >> 10) & 0xfff) << 3
        if ren_off == 0: continue
        if w_cz & 0xff00001f != (0xb4000000 | g): continue
        if (si - 3) * 4 + _signed((w_cz >> 5) & 0x7ffff, 19) * 4 != skip_bne: continue
        if w_cam & 0xffc003ff != (0xf9400000 | (g << 5) | g): continue
        if w_cnz & 0xff00001f != (0xb5000000 | g): continue
        guard_tgt = (si - 1) * 4 + _signed((w_cnz >> 5) & 0x7ffff, 19) * 4
        if not (i - 7) * 4 <= guard_tgt <= (i - 5) * 4: continue
        # Locate the SceneMgr global/GOT address loaded into mgr_reg earlier in GameModelController::tryFinalize so the shared scrub helper can address SceneMgr from any caller.
        mgr_addr = mgr_is_got = None
        for k in range(si - 6, gmc_start // 4 - 1, -1):
            wk = text[k]
            if wk & 0x9f00001f != (0x90000000 | mgr_reg): continue        # adrp xMgr, page
            imm = (((wk >> 5) & 0x7ffff) << 2) | ((wk >> 29) & 3)
            page = ((k * 4) & ~0xfff) + (_signed(imm, 21) << 12)
            for j in range(k + 1, min(si - 5, k + 4)):
                wj = text[j]
                if wj & 0xffc003ff == (0xf9400000 | (mgr_reg << 5) | mgr_reg):   # ldr xMgr, [xMgr, #got_off]
                    mgr_addr, mgr_is_got = page + (((wj >> 10) & 0xfff) << 3), True
                    break
                if wj & 0xff8003ff == (0x91000000 | (mgr_reg << 5) | mgr_reg):   # add xMgr, xMgr, #imm
                    off = (wj >> 10) & 0xfff
                    if wj & (1 << 22): off <<= 12
                    mgr_addr, mgr_is_got = page + off, False
                    break
            if mgr_addr is not None: break
        if mgr_addr is None: continue
        gmc_hits.append((gmc_start, gmc_end, (skip_bne - gmc_start, s, d, mgr_addr, mgr_is_got, ren_off, int(w_site))))

    if len(gmc_hits) != 1:
        raise MatchError(f'{len(gmc_hits)} GameModelController::tryFinalize sites in main (need one)')
    (gmc_start, gmc_end, gmc_raw), = gmc_hits

    # Locate InstancedModel::isRenderFinished (GameModelController bit-8 direct callee) checking last_drawn_frame < current_frame against mc_global.
    im_hits = []
    seen_callees = set()
    for ci in range(gmc_start // 4, gmc_end // 4):
        w = text[ci]
        if w & 0xfc000000 != 0x94000000: continue
        callee = ci * 4 + _signed(w & 0x3ffffff, 26) * 4
        if callee in seen_callees or callee not in module.functions: continue
        seen_callees.add(callee)
        ce = module.functions[callee]
        c_targets = None
        for k in range(callee // 4, ce // 4 - 5):
            dec = _adrp_global_target(img, text, k, ce // 4)
            if dec is None: continue
            f, g_addr, nxt = dec
            if g_addr != mc_global or nxt + 3 >= ce // 4: continue
            if text[nxt] != (0xf9400000 | (f << 5) | f): continue         # ldr xF, [xF]
            if text[nxt + 1] != (0xb9400c00 | (f << 5) | f): continue     # ldr wF, [xF, #0xc]
            w_cmp, w_cset = text[nxt + 2], text[nxt + 3]
            if w_cmp & 0xfffffc1f != (0x6b00001f | (f << 16)): continue   # cmp wM, wF
            m = (w_cmp >> 5) & 31
            if m in (31, f): continue
            if w_cset & 0xffffffe0 != 0x1a9f27e0: continue                # cset wR, lo
            r = w_cset & 31
            if r == 31: continue
            if c_targets is None: c_targets = Function(module, callee, []).branch_targets()
            if (nxt + 3) * 4 in c_targets: continue
            im_hits.append((callee, ((nxt + 2) * 4 - callee, m, f, r, int(w_cmp), int(w_cset))))
    if len(im_hits) != 1:
        raise MatchError(f'{len(im_hits)} InstancedModel::isRenderFinished sites called from GameModelController::tryFinalize (need one)')
    (im_start, im_info), = im_hits

    # Locate ScreenPicker::read's unique pointer-callback dispatch:
    #   ldr xA, [xC]; mov x0, xC; ldr x1, [xS, #0x10]; ldr xA, [xA, #0x18]; blr xA; ldrb wB, [xC, #8]; b ...
    spr_hits = []
    for i in range(2, len(text) - 5):
        w2 = text[i]
        if w2 & 0xfffffc1f != 0xf9400801: continue                        # ldr x1, [xS, #0x10]
        s = (w2 >> 5) & 31
        if s in (0, 1, 31): continue
        w0, w1, w3, w4, w5, w6 = text[i - 2], text[i - 1], text[i + 1], text[i + 2], text[i + 3], text[i + 4]
        if w1 & 0xffe0ffff != 0xaa0003e0: continue                        # mov x0, xC
        c = (w1 >> 16) & 31
        if c in (0, 1, 31, s): continue
        if w0 & 0xffffffe0 != (0xf9400000 | (c << 5)): continue           # ldr xA, [xC]
        a = w0 & 31
        if a in (0, 1, 31, c, s): continue
        if w3 != (0xf9400c00 | (a << 5) | a): continue                    # ldr xA, [xA, #0x18]
        if w4 != (0xd63f0000 | (a << 5)): continue                        # blr xA
        if w5 & 0xffffffe0 != (0x39402000 | (c << 5)): continue           # ldrb wB, [xC, #8]
        if w6 & 0xfc000000 != 0x14000000: continue                        # b ...
        bounds = fn_of(i * 4)
        if bounds is None: continue
        spr_hits.append((bounds[0], (i * 4 - bounds[0], s, int(w2)), i - 2, c))
    if len(spr_hits) != 1:
        raise MatchError(f'{len(spr_hits)} ScreenPicker::read pointer-callback sites in main (need one)')
    (spr_start, spr_info, spr_cb_i, spr_c), = spr_hits
    spr_end = module.functions[spr_start]
    spr_layout = _verify_screen_picker_read(module, spr_start, spr_end, spr_cb_i, spr_info[1], spr_c)
    spr_view_stride, spr_vcnt_off, spr_views_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off = spr_layout

    # Locate ScreenPicker::registerCallback's `mov wR, #2; strb wR, [xC, #0x37]` (cb->skip_frames) right after storing slot[0] ([xC, #0x35]) and slot[1] ([xC, #0x36]) modulo [x0, #slot_cap_off].
    reg_hits = []
    for i in range(16, len(text) - 1):
        w = text[i]
        if w & 0xffffffe0 != 0x52800040: continue                          # mov wR, #2
        r = w & 31
        if r == 31: continue
        w1 = text[i + 1]
        if w1 & 0xfffffc1f != (0x3900dc00 | r): continue                   # strb wR, [xC, #0x37]
        c = (w1 >> 5) & 31
        if c == 31: continue
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, fn_end = bounds
        win_lo = max(fn_start // 4, i - 18)
        win = text[win_lo:i]
        has_s0 = any(u & 0xffffffe0 == (0x3900d400 | (c << 5)) for u in win)    # strb w?, [xC, #0x35]
        s1_pos = [k for k, u in enumerate(win) if u & 0xffffffe0 == (0x3900d800 | (c << 5))]
        if not (has_s0 and s1_pos): continue
        # Verify slot[1] comes from `ldr wCap, [xSp, #slot_cap_off]; udiv wQ, wN, wCap; msub wS1, wQ, wCap, wN; strb wS1, [xC, #0x36]`.
        reg_words, reg_written = _fn_written_regs(module, fn_start, fn_end)
        sp_regs = {0}
        for k in range(i - fn_start // 4):
            mv = _dec_mov_x(reg_words[k])
            if mv is not None and mv[1] in sp_regs: sp_regs.add(mv[0])
            else: sp_regs -= reg_written[k]
        s1_idx = win_lo - fn_start // 4 + s1_pos[-1]
        s1_reg = reg_words[s1_idx] & 31
        slot_cap_off = None
        for mi in range(s1_idx - 1, max(-1, s1_idx - 6), -1):
            wm = reg_words[mi]
            if wm & 0xffe08000 != 0x1b008000 or (wm & 31) != s1_reg: continue   # msub wS1, wQ, wCap, wN
            if any(s1_reg in reg_written[k] for k in range(mi + 1, s1_idx)): continue
            q_reg, cap_reg, n_reg = (wm >> 5) & 31, (wm >> 16) & 31, (wm >> 10) & 31
            for ui in range(mi - 1, max(-1, mi - 4), -1):
                wu = reg_words[ui]
                if wu & 0xffe0fc00 != 0x1ac00800: continue                      # udiv wQ, wN, wCap
                if (wu & 31) != q_reg or ((wu >> 5) & 31) != n_reg or ((wu >> 16) & 31) != cap_reg: continue
                if any(reg_written[k] & {q_reg, cap_reg, n_reg} for k in range(ui + 1, mi)): continue
                for ci in range(ui - 1, max(-1, ui - 6), -1):
                    dc = _dec_ldr_w_imm(reg_words[ci])
                    if dc is not None and dc[0] == cap_reg and dc[1] in sp_regs and 0 < dc[2] < 0x1000:
                        if not any(cap_reg in reg_written[k] for k in range(ci + 1, ui)):
                            slot_cap_off = dc[2]
                            break
                if slot_cap_off is not None: break
            if slot_cap_off is not None: break
        if slot_cap_off is None: continue
        reg_hits.append((fn_start, (i * 4 - fn_start, r, int(w)), slot_cap_off))
    if len(reg_hits) != 1:
        raise MatchError(f'{len(reg_hits)} ScreenPicker::registerCallback skip_frames sites in main (need one)')
    (reg_start, reg_info, slot_cap_off), = reg_hits

    # Locate PreActorModelHandle::freeWrapper's `mov x0, xW; bl free; str xzr, [xH, #8]` right after destroying wrapper->0x30 and wrapper->8.
    fw_hits = []
    for i in range(10, len(text)):
        w = text[i]
        if w & 0xfffffc1f != 0xf900041f: continue                          # str xzr, [xH, #8]
        h = (w >> 5) & 31
        if h == 31: continue
        if text[i - 1] & 0xfc000000 != 0x94000000: continue                # bl free
        w_mov = text[i - 2]
        if w_mov & 0xffe0ffff != 0xaa0003e0: continue                      # mov x0, xW
        wr = (w_mov >> 16) & 31
        if wr in (0, 30, 31, h): continue
        if text[i - 3] & 0xfc000000 != 0x94000000: continue                # bl dtor_8
        if text[i - 4] != (0x91002000 | (wr << 5)): continue               # add x0, xW, #8
        if text[i - 5] & 0xfc000000 != 0x94000000: continue                # bl dtor_30
        if text[i - 6] != 0xaa1f03e1: continue                             # mov x1, xzr
        if text[i - 7] != (0x9100c000 | (wr << 5)): continue               # add x0, xW, #0x30
        if not any(text[k] == (0xf9400400 | (h << 5) | wr) for k in range(i - 10, i - 7)): continue   # ldr xW, [xH, #8]
        bounds = fn_of(i * 4)
        if bounds is None: continue
        fn_start, _ = bounds
        if (i - 2) * 4 in Function(module, fn_start, []).branch_targets(): continue
        fw_hits.append((fn_start, ((i - 2) * 4 - fn_start, wr, int(w_mov))))
    if len(fw_hits) != 1:
        raise MatchError(f'{len(fw_hits)} PreActorModelHandle::freeWrapper sites in main (need one)')
    (fw_start, fw_info), = fw_hits

    # Locate ScreenPicker::update (unique direct caller of ScreenPicker::read) to verify ScreenPicker layout and extract LockMutex / UnlockMutex and ScreenPickerMgr offset.
    spu_callers = []
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spr_start: continue
        bounds = fn_of(i * 4)
        if bounds is not None and bounds[0] not in [b[0] for b in spu_callers]:
            spu_callers.append(bounds)
    if len(spu_callers) != 1:
        raise MatchError(f'{len(spu_callers)} ScreenPicker::update callers of ScreenPicker::read (need one)')
    (spu_start, spu_end), = spu_callers
    lock_fn, unlock_fn, mutex_off, spu_view_stride, spu_vcnt_off, spu_views_off, list_off, head_off, noff_off = _verify_screen_picker_update(module, spu_start, spu_end)
    if (spr_view_stride, spr_vcnt_off, spr_views_off) != (spu_view_stride, spu_vcnt_off, spu_views_off):
        raise MatchError(f'ScreenPicker::read/update view layout mismatch ({spr_view_stride:#x}/{spr_vcnt_off:#x}/{spr_views_off:#x} vs {spu_view_stride:#x}/{spu_vcnt_off:#x}/{spu_views_off:#x})')
    if len({spr_vcnt_off, spr_views_off, slot_cap_off, mutex_off}) != 4:
        raise MatchError(f'ScreenPicker field offset collision ({spr_vcnt_off:#x}, {spr_views_off:#x}, {slot_cap_off:#x}, {mutex_off:#x})')
    if len({ub_off, ub_off + tbl_off, rbbuf_off, stride_off, list_off, head_off, noff_off}) != 7:
        raise MatchError('ScreenPicker::View field offset collision')

    # Find ScreenPickerMgr::update (caller of ScreenPicker::update passing [x0, #8] for picker #0) and its caller loading [SceneRenderer, #spm_off].
    spm_updaters = set()
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spu_start: continue
        if i >= 2 and any(u & 0xfffffc1f == 0xf9400400 for u in text[i - 2:i]):   # ldr x0, [x?, #8]
            bounds = fn_of(i * 4)
            if bounds is not None: spm_updaters.add(bounds[0])
    if len(spm_updaters) != 1:
        raise MatchError(f'{len(spm_updaters)} ScreenPickerMgr::update callers of ScreenPicker::update (need one)')
    spm_upd, = spm_updaters
    spm_offs = set()
    for i, w in enumerate(text):
        if w & 0xfc000000 != 0x94000000: continue
        if i * 4 + _signed(w & 0x3ffffff, 26) * 4 != spm_upd: continue
        for u in text[max(0, i - 3):i]:
            if u & 0xffc0001f == 0xf9400000:                              # ldr x0, [xR, #spm_off]
                off = ((u >> 10) & 0xfff) << 3
                if off > 0: spm_offs.add(off)
    if len(spm_offs) != 1:
        raise MatchError(f'{len(spm_offs)} ScreenPickerMgr offsets on SceneRenderer (need one)')
    spm_off, = spm_offs

    gmc_info = gmc_raw + (spm_off, lock_fn, unlock_fn)
    layout = (spr_view_stride, mutex_off, spr_vcnt_off, spr_views_off, list_off, head_off, noff_off,
              slot_cap_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off)
    found = {'mc': mc_info, 'mu': mu_info, 'im': im_info, 'spr': spr_info, 'reg': reg_info, 'gmc': gmc_info, 'fw': fw_info, 'layout': layout}
    others = {
        'model unit render finished': mu_start,
        'instanced model render finished': im_start,
        'screen picker read': spr_start,
        'screen picker register callback': reg_start,
        'game model controller try finalize': gmc_start,
        'pre actor model free wrapper': fw_start,
    }
    return mc_start, found, others


def stub_screen_pick_finalization(ctx):
    """Hold model finalization 3 extra frames, consume-once ScreenPicker::read, bump skip_frames 2->3, and scrub ScreenPicker #0 callbacks and readback_buf on GameModelController and PreActorModelWrapper teardown."""
    here, emit, st_site, st_put = ctx.here, ctx.emit, ctx.site, ctx.put
    mc_off, wait_off, mc_m, mc_f, mc_cmp_w, mc_bhs_w = ctx.found['mc']
    mu_off, mu_m, mu_f, mu_cmp_w, mu_cset_w = ctx.found['mu']
    im_off, im_m, im_f, im_r, im_cmp_w, im_cset_w = ctx.found['im']
    spr_off, spr_s, spr_site_w = ctx.found['spr']
    reg_off, reg_r, reg_site_w = ctx.found['reg']
    gmc_off, gmc_s, gmc_d, mgr_addr, mgr_is_got, ren_off, gmc_site_w, spm_off, lock_fn, unlock_fn = ctx.found['gmc']
    fw_off, fw_w, fw_site_w = ctx.found['fw']
    (view_stride, mutex_off, vcnt_off, views_off, list_off, head_off, noff_off,
     slot_cap_off, rbbuf_off, ub_off, stride_off, align_vt_off, tbl_off, field0_off, ptr_off) = ctx.found['layout']

    # 1. ModelComponent::tryFinalize: require max_drawn_frame + 3 < current_frame when max_drawn_frame != 0.
    mc_at, mc_wait, mc_allow = ctx.base + mc_off, ctx.base + wait_off, ctx.base + mc_off + 8
    st_site(mc_at, struct.pack('<II', mc_cmp_w, mc_bhs_w).hex())
    start = here()
    for w in (0x34000060 | mc_m,                                # cbz wM, +12 (never drawn: compare 0 vs wF)
              0x31000c00 | (mc_m << 5) | mc_m,                  # adds wM, wM, #3
              0x54000062,                                       # b.hs +12 (carry / overflow -> wait)
              0x6b00001f | (mc_f << 16) | (mc_m << 5),          # cmp wM, wF
              0x54000043):                                      # b.lo +8 (< current_frame -> allow)
        emit(w)
    emit(B(here(), mc_wait))
    emit(B(here(), mc_allow))
    st_put(mc_at, [B(mc_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback before freeing model/actor')

    # 2. ModelUnit::isRenderFinished: same 3-frame margin for CrowdModel / ReplaceModel / SpecialFigure / Terrain.
    mu_base = ctx.others['model unit render finished']
    mu_at = mu_base + mu_off
    st_site(mu_at, struct.pack('<II', mu_cmp_w, mu_cset_w).hex())
    start = here()
    for w in (0x340000a0 | mu_m,                                # cbz wM, +20 (never drawn: compare 0 vs wF)
              0x31000c00 | (mu_m << 5) | mu_m,                  # adds wM, wM, #3
              0x54000063,                                       # b.lo +12 (no carry -> compare)
              0x2a1f03e0,                                       # mov w0, wzr
              0xd65f03c0,                                       # ret
              0x6b00001f | (mu_f << 16) | (mu_m << 5),          # cmp wM, wF
              0x1a9f27e0,                                       # cset w0, lo
              0xd65f03c0):                                      # ret
        emit(w)
    st_put(mu_at, [B(mu_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback in ModelUnit::isRenderFinished')

    # 3. InstancedModel::isRenderFinished (GameModelController bit-8 path): same 3-frame margin.
    im_base = ctx.others['instanced model render finished']
    im_at = im_base + im_off
    st_site(im_at, struct.pack('<II', im_cmp_w, im_cset_w).hex())
    start = here()
    for w in (0x340000a0 | im_m,                                # cbz wM, +20
              0x31000c00 | (im_m << 5) | im_m,                  # adds wM, wM, #3
              0x54000063,                                       # b.lo +12
              0x2a1f03e0 | im_r):                               # mov wR, wzr
        emit(w)
    emit(B(here(), im_at + 8))
    emit(0x6b00001f | (im_f << 16) | (im_m << 5))               # cmp wM, wF
    emit(0x1a9f27e0 | im_r)                                     # cset wR, lo
    emit(B(here(), im_at + 8))
    st_put(im_at, [B(im_at, start), NOP], 'wait 3 extra frames for ScreenPicker readback in InstancedModel::isRenderFinished')

    # 4. ScreenPicker::read: zero [slot+0x10] right after loading ptr so skipped Analyze passes or late GPU writes never replay a stale pointer.
    spr_base = ctx.others['screen picker read']
    spr_at = spr_base + spr_off
    st_site(spr_at, struct.pack('<I', spr_site_w).hex())
    start = here()
    emit(LDRX(1, spr_s, 2))                                     # ldr x1, [xS, #0x10] (original)
    emit(STRX(31, spr_s, 2))                                    # str xzr, [xS, #0x10] (consume once)
    emit(B(here(), spr_at + 4))
    st_put(spr_at, [B(spr_at, start)], 'zero ScreenPicker readback pointer slot after reading so stale pointers cannot replay')

    # 5. ScreenPicker::registerCallback: initialize cb->skip_frames to 3 (not 2) so update(F1) does not read the unwritten circular-ring slot[p] before draw(F1) writes it.
    reg_base = ctx.others['screen picker register callback']
    reg_at = reg_base + reg_off
    st_site(reg_at, struct.pack('<I', reg_site_w).hex())
    st_put(reg_at, [0x52800060 | reg_r], 'initialize ScreenPicker callback skip_frames to 3 so unwritten ping-pong slot is not read on frame F1')

    # Shared AAPCS64 helper scrub_sp0(x0 = P): zero *P and, under ScreenPicker #0's mutex, clear any active callback holding P and any readback_buf slot holding P.
    scrub_sp0 = here()
    ops = [
        ('cbz64', 0, 'ret_early'),                              # cbz x0, ret_early
        STRX(31, 0, 0),                                         # str xzr, [x0] (*P = 0)
        ('adrp', 12, mgr_addr),                                 # adrp x12, page(mgr_addr)
        (LDRX(12, 12, (mgr_addr & 0xfff) // 8) if mgr_is_got else ADDI(12, 12, mgr_addr & 0xfff)),
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, 0),                                        # ldr x12, [x12] (SceneMgr)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, ren_off // 8),                             # ldr x12, [x12, #ren_off] (SceneRenderer)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, spm_off // 8),                             # ldr x12, [x12, #spm_off] (ScreenPickerMgr)
        ('cbz64', 12, 'ret_early'),
        LDRX(12, 12, 1),                                        # ldr x12, [x12, #8] (ScreenPicker #0)
        ('cbz64', 12, 'ret_early'),
        STP_PRE(27, 30, 31, -80),
        STP(19, 20, 31, 16),
        STP(21, 22, 31, 32),
        STP(23, 24, 31, 48),
        STP(25, 26, 31, 64),
        MOVX(20, 0),                                            # x20 = P
        MOVX(21, 12),                                           # x21 = ScreenPicker #0
        ADDI(0, 21, mutex_off),                                 # &sp->mutex
        ('bl', lock_fn),
        0xb9400000 | ((vcnt_off // 4) << 10) | (21 << 5) | 27,  # ldr w27, [x21, #vcnt_off] (view_count)
        0x7100001f | (27 << 5),                                 # cmp w27, #0
        ('bcond', 0xd, 'unlock'),                               # b.le unlock
        LDRX(26, 21, views_off // 8),                           # ldr x26, [x21, #views_off] (views array)
        ('cbz64', 26, 'unlock'),
        ('label', 'view_loop'),
        # Scrub active ScreenPickCallbacks in view->list:
        ADDI(22, 26, list_off),                                 # sentinel = &view->list
        LDRX(23, 26, head_off // 8),                            # node = view->list.head
        ('cbz64', 23, 'scrub_rb'),
        CMPR(23, 22),
        ('bcond', 0x0, 'scrub_rb'),                             # b.eq scrub_rb
        0xb9800000 | ((noff_off // 4) << 10) | (26 << 5) | 24,  # ldrsw x24, [x26, #noff_off] (node_off)
        ('label', 'cb_loop'),
        0xcb000000 | (24 << 16) | (23 << 5) | 25,               # sub x25, x23, x24 (cb = node - node_off)
        LDRX(23, 23, 1),                                        # next = node->next
        0x39402000 | (25 << 5) | 8,                             # ldrb w8, [x25, #8] (cb->flags)
        ('tbz', 8, 1, 'next_cb'),                               # tbz w8, #1, next_cb
        MOVX(0, 25),
        LDRX(8, 25, 0),
        LDRX(8, 8, 2),                                          # cb->getPtr() (vtable + 0x10)
        BLR(8),
        CMPR(0, 20),                                            # getPtr() == P?
        ('bcond', 0x1, 'next_cb'),                              # b.ne next_cb
        MOVX(0, 25),
        MOVX(1, 31),                                            # NULL
        LDRX(8, 25, 0),
        LDRX(8, 8, 3),                                          # cb->setPtr(NULL) (vtable + 0x18)
        BLR(8),
        ('label', 'next_cb'),
        ('cbz64', 23, 'scrub_rb'),
        CMPR(23, 22),
        ('bcond', 0x1, 'cb_loop'),                              # b.ne cb_loop
        # Scrub all readback_buf[0..slot_count-1] slots in this view using the verified ub vtable getAlign() and member-table chain:
        ('label', 'scrub_rb'),
        0xb9400000 | ((slot_cap_off // 4) << 10) | (21 << 5) | 22,  # ldr w22, [x21, #slot_cap_off] (slot_count)
        0x7100001f | (22 << 5),                                 # cmp w22, #0
        ('bcond', 0xd, 'next_view'),                            # b.le next_view
        LDRX(23, 26, rbbuf_off // 8),                           # ldr x23, [x26, #rbbuf_off] (view->readback_buf)
        ('cbz64', 23, 'next_view'),
        0xb9400000 | ((stride_off // 4) << 10) | (26 << 5) | 24,  # ldr w24, [x26, #stride_off] (stride)
        ADDI(25, 26, ub_off),                                   # x25 = &view->ub
        LDRX(8, 25, 0),                                         # ub->vtable
        ('cbz64', 8, 'next_view'),
        LDRX(8, 8, align_vt_off // 8),                          # ub->vtable[+align_vt_off] (getAlign)
        ('cbz64', 8, 'next_view'),
        MOVX(0, 25),                                            # this = &view->ub
        BLR(8),                                                 # w0 = align
        ('cbz32', 0, 'next_view'),
        0x0b000000 | (0 << 16) | (24 << 5) | 10,                # add w10, w24, w0
        0x51000400 | (10 << 5) | 10,                            # sub w10, w10, #1
        0x4b0003e0 | (0 << 16) | 11,                            # neg w11, w0
        0x0a000000 | (11 << 16) | (10 << 5) | 10,               # and w10, w10, w11 (aligned_stride, zero-extended in x10)
        ('cbz32', 10, 'next_view'),
        LDRX(11, 25, tbl_off // 8),                             # ldr x11, [x25, #tbl_off] (member offset table)
        ('cbz64', 11, 'next_view'),
        LDRX(11, 11, 0),
        ('cbz64', 11, 'next_view'),
        0xb9400000 | ((field0_off // 4) << 10) | (11 << 5) | 11,  # ldr w11, [x11, #field0_off] (field0 offset)
        0x8b000000 | (11 << 16) | (23 << 5) | 23,               # add x23, x23, x11
        ('label', 'rb_loop'),
        LDRX(12, 23, ptr_off // 8),                             # ldr x12, [x23, #ptr_off] (slot->ptr)
        CMPR(12, 20),                                           # == P?
        ('bcond', 0x1, 'rb_next'),                              # b.ne rb_next
        STRX(31, 23, ptr_off // 8),                             # str xzr, [x23, #ptr_off]
        ('label', 'rb_next'),
        0x8b000000 | (10 << 16) | (23 << 5) | 23,               # add x23, x23, x10
        0x71000400 | (22 << 5) | 22,                            # subs w22, w22, #1
        ('bcond', 0x1, 'rb_loop'),                              # b.ne rb_loop
        ('label', 'next_view'),
        ADDI(26, 26, view_stride),                              # view += view_stride
        0x71000400 | (27 << 5) | 27,                            # subs w27, w27, #1
        ('bcond', 0x1, 'view_loop'),                            # b.ne view_loop
        ('label', 'unlock'),
        ADDI(0, 21, mutex_off),
        ('bl', unlock_fn),
        LDP(25, 26, 31, 64),
        LDP(23, 24, 31, 48),
        LDP(21, 22, 31, 32),
        LDP(19, 20, 31, 16),
        LDP_POST(27, 30, 31, 80),
        ('label', 'ret_early'),
        0xd65f03c0,                                             # ret
    ]
    labels, pc = {}, scrub_sp0
    for op in ops:
        if isinstance(op, tuple) and op[0] == 'label': labels[op[1]] = pc
        else: pc += 4
    for op in ops:
        if isinstance(op, tuple):
            kind = op[0]
            if kind == 'label': continue
            cur = here()
            if kind == 'cbz64':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0xb4000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'cbz32':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0x34000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'bcond':
                off = labels[op[2]] - cur; assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
                emit(0x54000000 | (((off >> 2) & 0x7ffff) << 5) | op[1])
            elif kind == 'tbz':
                off = labels[op[3]] - cur; assert -(1 << 15) <= off < (1 << 15) and off % 4 == 0
                emit(0x36000000 | ((op[2] & 0x1f) << 19) | (((off >> 2) & 0x3fff) << 5) | op[1])
            elif kind == 'adrp':
                emit(ADRP(op[1], cur, op[2]))
            elif kind == 'bl':
                emit(BL(cur, op[1]))
            elif kind == 'b':
                emit(B(cur, op[1]))
        else:
            emit(op)

    # 6. GameModelController::tryFinalize: scrub this->0x20 from ScreenPicker #0 callbacks and readback_buf.
    gmc_base = ctx.others['game model controller try finalize']
    gmc_at = gmc_base + gmc_off
    st_site(gmc_at, struct.pack('<I', gmc_site_w).hex())
    start = here()
    emit(LDRX(11, gmc_s, 4))                                    # ldr x11, [xS, #0x20]
    emit(0xb40000a0 | 11)                                       # cbz x11, +20 (skip call)
    emit(STP_PRE(gmc_s, 30, 31, -16))                           # stp xS, x30, [sp, #-16]!
    emit(MOVX(0, 11))                                           # mov x0, x11
    emit(BL(here(), scrub_sp0))                                 # bl scrub_sp0
    emit(LDP_POST(gmc_s, 30, 31, 16))                           # ldp xS, x30, [sp], #16
    emit(LDRX(gmc_d, gmc_s, 3))                                 # ldr xD, [xS, #0x18] (original)
    emit(B(here(), gmc_at + 4))
    st_put(gmc_at, [B(gmc_at, start)], 'clear *GameModelController->0x20 and scrub ScreenPicker #0 callbacks and readback_buf on tryFinalize')

    # 7. PreActorModelHandle::freeWrapper: scrub &wrapper->0x40 before freeing PreActorModelWrapper.
    fw_base = ctx.others['pre actor model free wrapper']
    fw_at = fw_base + fw_off
    st_site(fw_at, struct.pack('<I', fw_site_w).hex())
    start = here()
    emit(STP_PRE(fw_w, 30, 31, -16))                            # stp xW, x30, [sp, #-16]!
    emit(ADDI(0, fw_w, 0x40))                                   # add x0, xW, #0x40 (&wrapper->0x40)
    emit(BL(here(), scrub_sp0))                                 # bl scrub_sp0
    emit(LDP_POST(fw_w, 30, 31, 16))                            # ldp xW, x30, [sp], #16
    emit(MOVX(0, fw_w))                                         # mov x0, xW (original)
    emit(B(here(), fw_at + 4))
    st_put(fw_at, [B(fw_at, start)], 'clear wrapper->0x40 and scrub ScreenPicker #0 callbacks and readback_buf before freeing PreActorModelWrapper')


MATCH_STUBS = {'main': [
    {'name': 'screen-pick model finalization lifetime',
     'anchor': 'ModelComponent::tryFinalize max(last_drawn_frame) vs gsys frame counter',
     'others': _pick_others, 'locate': _locate_screen_pick_finalization, 'stub': stub_screen_pick_finalization,
     'reviewed': [
         {'mc': (0x84, 0x18c, 9, 8, 0x6b08013f, 0x54000822),
          'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
          'im': (0xdc, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
          'spr': (0x1e8, 21, 0xf9400aa1),
          'reg': (0xe4, 8, 0x52800048),
          'gmc': (0x40, 0, 8, 0x395dc78, True, 0x128, 0xf9400c08, 0xb00, 0x2bb7a60, 0x2bb7a70),
          'fw': (0x40, 20, 0xaa1403e0),
          'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # 1.4.3
         {'mc': (0x8c, 0x194, 9, 8, 0x6b08013f, 0x54000822),
          'mu': (0x48, 8, 9, 0x6b09011f, 0x1a9f27e0),
          'im': (0xdc, 8, 9, 21, 0x6b09011f, 0x1a9f27f5),
          'spr': (0x1e8, 21, 0xf9400aa1),
          'reg': (0xe4, 8, 0x52800048),
          'gmc': (0x40, 0, 8, 0x3ac0c58, True, 0x128, 0xf9400c08, 0xb00, 0x2cce540, 0x2cce550),
          'fw': (0x40, 20, 0xaa1403e0),
          'layout': (0x158, 0x28, 0x8, 0x10, 0x120, 0x128, 0x134, 0x24, 0x98, 0x80, 0xc0, 0x28, 0x10, 0x4, 0x10)},   # 1.5.0
     ]},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': '60 fps frame step and render scale', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': "the game's own 1.4.x timing object, anchored on the one caller of nn::oe::TryPopNotificationMessage (which calls the frame step directly) and locating all six functions "
            'and their registers structurally with full code checks, so updates that move code or reallocate registers (such as 1.4.2\'s D-pad fade using x25/s9 vs 1.4.3\'s x24/s10) match '
            'without per-build addresses or whole-function fingerprints; no engine sibling shares the code (BotW, SMO, MK8D, ACNH, Splatoon 2 / 3, Kirby, Mario Party, Ocarina, Smash, '
            'Metroid Dread, Origami King: no exact match, 2026-11-09)',
     'checked': '1.4.3 main: all six functions located uniquely and rewritten byte-identical to the former fingerprinted rule; 1.0.0 main (different interval-based timing object): '
                'fails closed cleanly with no state page; 1.4.2\'s nine sites and x25/s9 fade registers verified against PR #793 disassembly and synthetic image tests; '
                '1.5.0 main: all six functions, five of them at the addresses of FPSLocker\'s config, plus the inlined copy of the menu fade, every rewritten site emulated'},
    {'what': 'screen-pick model finalization lifetime', 'now': 'game', 'goal': 'game', 'purpose': 'race',
     'why': "fixes a guest use-after-free in TotK's Ultrahand/Recall ScreenPicker (issues #2155, #4232): ModelComponent::tryFinalize, ModelUnit::isRenderFinished and "
            'InstancedModel::isRenderFinished (GameModelController bit-8 path) only wait 1 frame while ScreenPicker reads GameModelController->0x20 back during frame F+2 render '
            '(consumed by BaseProcExecutor on frame F+3, and leaving the readback slot non-zero); ScreenPicker::registerCallback sets skip_frames=2 instead of 3 on unzeroed '
            'circular-ring slots so update(F1) reads the unwritten ping-pong slot; and neither GameModelController::tryFinalize nor PreActorModelHandle::freeWrapper scrubs '
            'ScreenPicker #0 callbacks and readback_buf[]; located structurally across all seven functions without fixed addresses or whole-function fingerprints; Ultrahand/Recall '
            'Analyze pick path is specific to TotK',
     'checked': '1.4.3 main: all seven functions (ModelComponent::tryFinalize, ModelUnit::isRenderFinished, InstancedModel::isRenderFinished, ScreenPicker::read, '
                'ScreenPicker::registerCallback, GameModelController::tryFinalize, PreActorModelHandle::freeWrapper) located uniquely and verified by full patch_nso.py rewrite, '
                "stub disassembly, and synthetic image tests; 1.5.0 main: the same seven, ModelComponent::tryFinalize's loop closed by b.eq out; b loop instead of b.ne loop, "
                'the other six at the same offsets in their functions and the same ScreenPicker layout, every rewritten site emulated'},
]
