# The Legend of Zelda: Breath of the Wild (01007EF00011E000).
# Both rules use structural locators (no whole-function fingerprints or fixed build offsets):
# - VFR frame step: anchored on the unique caller of nn::oe::TryPopNotificationMessage
#   (sead::GameFrameworkNx::procFrame_), locating the framework vtable, interval controller,
#   ksys::VFR::updateInterval, sead::ControllerBase::updateDerivativeParams_, and Havok
#   world/body deactivation pacing sites.
# - render scale: anchored on the uking_dynamic_resolution_ratio shader uniform string.
# The fork's screen shape (DM_SCREEN_ASPECT) is bound to 1.9.0: screen_step, in STUBS, at fixed addresses.
import bisect
import struct
from loader_census import adrp, got_values
from nso_asm import ADDI, ADRP, B, BL, CBNZW, LDRX
from nso_match import Function, MatchError, _pc_relative, _relative, _signed, adrp_add_target


def _fn_of(starts, functions, addr):
    pos = bisect.bisect_right(starts, addr) - 1
    if pos >= 0:
        s = starts[pos]
        if s <= addr < functions[s]:
            return s
    return None


def _clock_branch(module, at, opcode=0x94000000):
    word, = struct.unpack_from('<I', module.image, at)
    if word & 0xfc000000 != opcode:
        raise MatchError(f'BotW: unexpected branch at {at:#x}')
    target = at + 4 * _signed(word & 0x3ffffff, 26)
    if not 0 <= target < module.text_end:
        raise MatchError(f'BotW: branch at {at:#x} leaves the text segment')
    return target


def _overwrites_reg(module, addr, names):
    """True when the instruction at addr writes one of names without reading any of them."""
    ins = list(module.md.disasm(bytes(module.image[addr:addr + 4]), addr))
    if len(ins) != 1:
        return False
    rd, wr = ins[0].regs_access()
    read = {ins[0].reg_name(r) for r in rd}
    written = {ins[0].reg_name(r) for r in wr}
    return bool(written & names) and not (read & names)


def _reg_dead_before_read(fn, start_idx, names):
    """True if every intra-function path from start_idx overwrites one of names before reading any of them."""
    ins = fn._decoded()
    n = len(ins)
    work, seen = [start_idx], set()
    while work:
        i = work.pop()
        while i < n:
            if i in seen:
                break
            seen.add(i)
            op = ins[i]
            rd, wr = op.regs_access()
            read = {op.reg_name(r) for r in rd}
            written = {op.reg_name(r) for r in wr}
            if read & names:
                return False
            if written & names:
                break
            w = fn.words[i]
            if w & 0xfc000000 == 0x94000000:   # direct bl: safe only if callee does not touch names
                tgt = fn.start + 4 * i + 4 * _signed(w & 0x3ffffff, 26)
                if tgt not in fn.module.functions:
                    return False
                base = {('v' + r[1:] if r[0] in 'bhsdqv' and r[1:].isdigit()
                         else 'x' + r[1:] if r[0] == 'w' and r[1:].isdigit() else r) for r in names}
                if Function(fn.module, tgt, []).uses(base):
                    return False
                i += 1
                continue
            if w & 0xfc000000 == 0x14000000:   # unconditional b
                t = i + _signed(w & 0x3ffffff, 26)
                if not 0 <= t < n:
                    return False
                i = t
                continue
            if w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x34000000:   # b.cc / cbz / cbnz
                t = i + _signed((w >> 5) & 0x7ffff, 19)
                if not 0 <= t < n:
                    return False
                work.append(t)
                i += 1
                continue
            if w & 0x7e000000 == 0x36000000:   # tbz / tbnz
                t = i + _signed((w >> 5) & 0x3fff, 14)
                if not 0 <= t < n:
                    return False
                work.append(t)
                i += 1
                continue
            if op.mnemonic in ('br', 'blr', 'ret'):
                return False
            i += 1
        else:
            return False
    return True


def _adrp_mem_target(words, start, idx, low_opcode, scale):
    """Resolve adrp at idx + matching add/ldr/str within the next 8 words -> (target, lo_idx, lo_word) or None."""
    page = adrp(words[idx], start + 4 * idx)
    if page is None:
        return None
    rd, base = page
    for j in range(idx + 1, min(len(words), idx + 9)):
        u = words[j]
        if u & 0xffc00000 == low_opcode and ((u >> 5) & 31) == rd:
            return base + ((u >> 10) & 0xfff) * scale, j, u
        if u & 0x7c000000 == 0x14000000 or u & 0xfe000000 == 0xd6000000:
            break
    return None


def _find_interval_gpu(fn):
    """Verify sead::GameFrameworkNx::procFrame_ (anchor) and locate its two GPU-time debug gates."""
    module, words = fn.module, fn.words
    imports = {}
    for i, w in enumerate(words):
        if w & 0xfc000000 == 0x94000000:
            tgt = fn.start + 4 * i + 4 * _signed(w & 0x3ffffff, 26)
            sym = module._plt_import(tgt)
            if sym:
                imports.setdefault(sym, []).append(i)
    for req in ('_ZN2nn2oe16GetOperationModeEv', '_ZN2nn2oe18GetPerformanceModeEv'):
        if req not in imports:
            raise MatchError(f'BotW interval_gpu: missing expected import {req}')
    tick_calls = imports.get('_ZN2nn2os13GetSystemTickEv', [])
    if len(tick_calls) < 3:
        raise MatchError('BotW interval_gpu: expected at least three GetSystemTick calls')

    targets = fn.branch_targets()
    hits = []
    for i in range(1, len(words) - 4):
        w0, w1, w2 = words[i], words[i + 1], words[i + 2]
        if w0 & 0xff00001f != 0xb4000000:   # cbz x0, +skip
            continue
        skip = _signed((w0 >> 5) & 0x7ffff, 19) * 4
        if skip <= 12 or w1 & 0xfc000000 != 0x94000000:   # bl helper
            continue
        if w2 & 0xfff8001f != 0x36000000:   # tbz w0, #0, +(skip - 8)
            continue
        if _signed((w2 >> 5) & 0x3fff, 14) * 4 != skip - 8:
            continue
        # Preceding ldr x0, [xFlag] within 2 words.
        flag_reg = None
        for p in (i - 1, i - 2):
            if p >= 0 and words[p] & 0xfffffc1f == 0xf9400000:
                flag_reg = (words[p] >> 5) & 31
                break
        if flag_reg is None:
            continue
        site = fn.start + 4 * i
        if (site + 4) in targets or (site + 8) in targets:
            continue
        helper = site + 4 + 4 * _signed(w1 & 0x3ffffff, 26)
        hits.append((i, skip, flag_reg, helper, w0))
    if len(hits) != 2:
        raise MatchError(f'BotW interval_gpu: found {len(hits)} GPU-time gates (need 2)')
    if hits[0][2] != hits[1][2] or hits[0][3] != hits[1][3]:
        raise MatchError('BotW interval_gpu: the two GPU-time gates do not share flag and helper')
    # Gate 2 sits after storing GPU ticks to [xSelf, #0x220] and passes xSelf + 0x220 before GetSystemTick.
    i2, skip2 = hits[1][0], hits[1][1]
    pre2 = words[max(0, i2 - 4):i2]
    post2 = words[i2 + 3:i2 + skip2 // 4]
    str_self = next(((u >> 5) & 31 for u in pre2 if u & 0xffc00000 == 0xf9000000 and ((u >> 10) & 0xfff) * 8 == 0x220), None)
    if str_self is None:
        raise MatchError('BotW interval_gpu: gate 2 does not follow GPU tick store at +0x220')
    if (0x91088001 | (str_self << 5)) not in post2 or (i2 + skip2 // 4) not in tick_calls:
        raise MatchError('BotW interval_gpu: gate 2 does not feed max(CPU, GPU) before GetSystemTick')
    return [(4 * i, int(w0), B(0, 0xc)) for i, _, _, _, w0 in hits]


def _find_vtable_and_setter(module, gpu_start, relocated):
    """Locate sead::GameFrameworkNx's vtable from interval_gpu (+0xe8) and verify setter/getter."""
    slots = [s for s, t in relocated.items() if t == gpu_start]
    if len(slots) != 1:
        raise MatchError(f'BotW: expected one framework vtable slot for interval_gpu, found {len(slots)}')
    vtable = slots[0] - 0xe8
    floor = relocated.get(vtable + 0xe0)
    setter = relocated.get(vtable + 0x130)
    getter = relocated.get(vtable + 0x138)
    for label, addr in (('interval_floor', floor), ('setter', setter), ('getter', getter)):
        if addr not in module.functions:
            raise MatchError(f'BotW: framework vtable {label} ({addr!r}) is not a verified function')
    if len({floor, gpu_start, setter, getter}) != 4:
        raise MatchError('BotW: framework vtable entries are not distinct')

    # Verify getter: 8-byte thunk `add x0, x0, #ctrl_off; b <read>` where <read> is `ldr w0, [x0, #iv_off]; ret`.
    if module.functions[getter] != getter + 8:
        raise MatchError('BotW: interval getter is not an 8-byte controller thunk')
    g_w0, = struct.unpack_from('<I', module.image, getter)
    if g_w0 & 0xffc003ff != 0x91000000:
        raise MatchError('BotW: interval getter does not add controller offset to x0')
    ctrl_off = (g_w0 >> 10) & 0xfff
    read = _clock_branch(module, getter + 4, 0x14000000)
    if read not in module.functions or module.functions[read] != read + 8:
        raise MatchError('BotW: interval getter target is not an 8-byte reader')
    r_w0, r_w1 = struct.unpack_from('<2I', module.image, read)
    if r_w0 & 0xffc003ff != 0xb9400000 or r_w1 != 0xd65f03c0:
        raise MatchError('BotW: interval getter target does not read the controller interval')
    iv_off = ((r_w0 >> 10) & 0xfff) * 4

    # Verify setter: pushes frame (rejects 1.0.0's 8-byte tail thunk), adds ctrl_off, calls <write>
    # which accepts interval 1 (cmp w1, #1 + fmov s0, #1.0, rejecting 1.0.0's floor-2 clamp) and stores [x0, #iv_off].
    sfn = Function(module, setter, [])
    s_w0 = sfn.words[0]
    if s_w0 & 0xffc07fff != 0xa9807bfd or not (s_w0 & (1 << 21)):
        raise MatchError('BotW: setter does not open with stp x29, x30, [sp, #-frame]!')
    add_ctrl = 0x91000000 | (ctrl_off << 10)
    bl_idxs = [i for i, w in enumerate(sfn.words) if w & 0xfc000000 == 0x94000000]
    if len(bl_idxs) != 1 or add_ctrl not in sfn.words[:bl_idxs[0]]:
        raise MatchError('BotW: setter does not forward controller +0x228 to interval writer')
    write = _clock_branch(module, setter + 4 * bl_idxs[0])
    if write not in module.functions:
        raise MatchError('BotW: setter interval writer is not a verified function')
    wfn = Function(module, write, [])
    if (len(wfn.words) < 6 or wfn.words[-1] != 0xd65f03c0
            or wfn.words[-2] & 0xffffffe0 != (0xb9000000 | ((iv_off // 4) << 10))):
        raise MatchError('BotW: interval setter and getter do not share the controller interval')
    if 0x7100043f not in wfn.words or 0x1e2e1000 not in wfn.words:
        raise MatchError('BotW: interval writer does not accept interval 1 (e.g. 1.0.0 clamps at 2)')
    return vtable, floor, setter, int(s_w0)


def _find_interval_floor_cuts(module, floor_start, relocated):
    """Verify sead::GameFrameworkNx::runImpl_ and locate its 5 interval-floor cuts structurally."""
    freq_callers = module.callers('_ZN2nn2os22GetSystemTickFrequencyEv')
    if len(freq_callers) != 1:
        raise MatchError(f'BotW: expected one GetSystemTickFrequency caller, found {len(freq_callers)}')
    (writer_start, writer_calls), = freq_callers.items()
    wfn = Function(module, writer_start, writer_calls)
    freq_addr = None
    for i in range(writer_calls[0] // 4 + 1, len(wfn.words)):
        res = _adrp_mem_target(wfn.words, writer_start, i, 0xf9000000, 8)
        if res is not None and (res[2] & 31) == 0:   # str x0, [xR, #lo]
            freq_addr = res[0]
            break
    if freq_addr is None:
        raise MatchError('BotW: cannot locate system tick frequency global stored by initializer')

    fn = Function(module, floor_start, [])
    words = fn.words
    # Verify interval_floor reads tick frequency (direct or via GOT) and 0.9f rounding threshold.
    has_freq = has_09 = False
    for i in range(len(words)):
        res_got = _adrp_mem_target(words, floor_start, i, 0xf9400000, 8)
        if res_got is not None and (res_got[0] == freq_addr or relocated.get(res_got[0]) == freq_addr):
            has_freq = True
        res_f32 = _adrp_mem_target(words, floor_start, i, 0xbd400000, 4)
        if (res_f32 is not None and module.text_end <= res_f32[0] <= len(module.image) - 4
                and module.image[res_f32[0]:res_f32[0] + 4] == struct.pack('<f', 0.9)):
            has_09 = True
    if not has_freq:
        raise MatchError('BotW: interval controller does not read the system tick frequency')
    if not has_09:
        raise MatchError('BotW: interval controller does not read the 0.9f rounding threshold')
    # Verify virtual calls to vtable +0xe8 (procFrame_) and +0x130 (setWaitVsyncInterval).
    if not any(w & 0xfffffc00 == 0xf9407400 for w in words) or not any(w & 0xfffffc00 == 0xf9409800 for w in words):
        raise MatchError('BotW: interval controller missing virtual calls to procFrame_ (+0xe8) or setter (+0x130)')

    ones = [w & 31 for w in words if w & 0xffffffe0 == 0x1e2e1000 and 8 <= (w & 31) <= 15]
    twos = [w & 31 for w in words if w & 0xffffffe0 == 0x1e201000 and 8 <= (w & 31) <= 15]
    if len(ones) != 1 or len(twos) != 1:
        raise MatchError('BotW interval_floor: expected unique callee-saved 1.0f and 2.0f constants')
    s_one, s_two = ones[0], twos[0]

    # Cuts 1 & 2: candidate interval floor `fmov s0, s<two>; cmp w<cand>, #2; b.lt; scvtf s1, w0; scvtf s0, w<cand>; fcmp s0, s1`.
    cand_hits = []
    fmov_two = 0x1e204000 | (s_two << 5)
    fmov_one = 0x1e204000 | (s_one << 5)
    for i in range(len(words) - 5):
        if words[i] != fmov_two:
            continue
        w_cmp = words[i + 1]
        if w_cmp & 0xfffffc1f != 0x7100081f:   # cmp w<cand>, #2
            continue
        cand = (w_cmp >> 5) & 31
        if (words[i + 2] & 0xff00001f == 0x5400000b
                and words[i + 3] == 0x1e220001
                and words[i + 4] == (0x1e220000 | (cand << 5))
                and words[i + 5] == 0x1e212000):
            cand_hits.append((i, cand, w_cmp))
    if len(cand_hits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(cand_hits)} candidate floor clamps (need 1)')
    (i_cand, cand_reg, w_cand_cmp), = cand_hits

    # Cut 4 & Cut 3: step-up target `cmp w<cur>, #3; ... str w<cur>, [xSelf, #0x270]; ... csel w<t>, w<cur>, w<r3>, gt; ... sub w<t>, w<t>, #1; str w<t>, [xSelf, #0x274]`.
    up_hits = []
    for i in range(len(words) - 6):
        w_cmp = words[i]
        if w_cmp & 0xfffffc1f != 0x71000c1f:   # cmp w<cur>, #3
            continue
        cur = (w_cmp >> 5) & 31
        win = words[i + 1:min(len(words), i + 9)]
        str_270 = [u for u in win if u & 0xfffffc1f == (0xb9027000 | cur)]
        csels = [u for u in win if u & 0xffe0ffe0 == (0x1a80c000 | (cur << 5))]
        if len(str_270) != 1 or len(csels) != 1:
            continue
        self_reg = (str_270[0] >> 5) & 31
        csel = csels[0]
        tmp_reg, r3_reg = csel & 31, (csel >> 16) & 31
        if not (19 <= r3_reg <= 28):
            continue
        sub1 = 0x51000400 | (tmp_reg << 5) | tmp_reg
        str_274 = 0xb9027400 | (self_reg << 5) | tmp_reg
        if sub1 in win and str_274 in win:
            up_hits.append((i, cur, r3_reg, self_reg, w_cmp))
    if len(up_hits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(up_hits)} step-up clamps (need 1)')
    (i_up, cur_reg, r3_reg, self_reg, w_up_cmp), = up_hits

    # Cut 3: unique `mov w<r3>, #3` initializing r3_reg (and no other write to r3_reg outside prologue/epilogue).
    mov3 = 0x52800060 | r3_reg
    mov2 = 0x52800040 | r3_reg
    r3_inits = [i for i, w in enumerate(words) if w == mov3]
    if len(r3_inits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(r3_inits)} mov w{r3_reg},#3 initializers (need 1)')
    i_r3 = r3_inits[0]
    r3_names = {f'x{r3_reg}', f'w{r3_reg}'}
    for idx, op in enumerate(fn._decoded()):
        if idx == i_r3 or op.mnemonic in ('stp', 'ldp', 'str', 'ldr'):
            continue
        _, wr = op.regs_access()
        if {op.reg_name(r) for r in wr} & r3_names:
            raise MatchError(f'BotW interval_floor: unexpected write to w{r3_reg} at {op.address:#x}')

    # Cut 5: step-down stop `ldr w<t>, [xSelf, #0x274]; cmp w<t>, #3; str w<t>, [xSelf, #0x270]; b.lt`.
    dn_hits = []
    for i in range(1, len(words) - 2):
        w_ld = words[i - 1]
        if w_ld & 0xffffffe0 != (0xb9427400 | (self_reg << 5)):
            continue
        t = w_ld & 31
        w_cmp = words[i]
        if (w_cmp == (0x71000c1f | (t << 5))
                and words[i + 1] == (0xb9027000 | (self_reg << 5) | t)
                and words[i + 2] & 0xff00001f == 0x5400000b):
            dn_hits.append((i, t, w_cmp))
    if len(dn_hits) != 1:
        raise MatchError(f'BotW interval_floor: found {len(dn_hits)} step-down stops (need 1)')
    (i_dn, dn_reg, w_dn_cmp), = dn_hits

    return [
        (4 * i_cand, fmov_two, fmov_one),
        (4 * (i_cand + 1), int(w_cand_cmp), 0x7100041f | (cand_reg << 5)),
        (4 * i_r3, mov3, mov2),
        (4 * i_up, int(w_up_cmp), 0x7100081f | (cur_reg << 5)),
        (4 * i_dn, int(w_dn_cmp), 0x7100081f | (dn_reg << 5)),
    ]


def _resolve_vfr_in_caller(module, cfn, call_off, relocated):
    """Trace `mov x0, xObj` right before `bl update` back to the VFR singleton BSS slot."""
    words = cfn.words
    call_i = call_off // 4
    obj_reg = None
    for i in range(call_i - 1, max(-1, call_i - 6), -1):
        w = words[i]
        if w & 0xffe0ffff == 0xaa0003e0:   # mov x0, x<obj>
            obj_reg = (w >> 16) & 31
            break
    if obj_reg is None:
        raise MatchError(f'BotW: caller at {cfn.start + call_off:#x} does not pass VFR pointer in x0')
    # Find `ldr x<obj>, [x<slot>]` before mov x0, x<obj>.
    slot_reg, slot_i = None, None
    for j in range(i - 1, max(-1, i - 16), -1):
        w = words[j]
        if w & 0xfffffc1f == (0xf9400000 | obj_reg):   # ldr x<obj>, [x<slot>, #0]
            slot_reg, slot_i = (w >> 5) & 31, j
            break
    if slot_reg is None:
        raise MatchError(f'BotW: cannot trace VFR pointer load in caller {cfn.start:#x}')
    # Trace x<slot> back to `adrp + add` (direct BSS) or `adrp + ldr` (GOT -> relocated).
    for k in range(slot_i - 1, max(-1, slot_i - 40), -1):
        if words[k] & 0x9f00001f != (0x90000000 | slot_reg):
            continue
        res_add = _adrp_mem_target(words, cfn.start, k, 0x91000000, 1)
        if res_add is not None and (res_add[2] & 31) == slot_reg:
            return res_add[0]
        res_got = _adrp_mem_target(words, cfn.start, k, 0xf9400000, 8)
        if res_got is not None and (res_got[2] & 31) == slot_reg and res_got[0] in relocated:
            return relocated[res_got[0]]
    raise MatchError(f'BotW: cannot resolve VFR global address in caller {cfn.start:#x}')


def _find_vfr_update(module, starts, relocated):
    """Locate ksys::VFR::updateInterval via its two virtual-getter callers and verify all callers + BSS singleton."""
    text = module.text
    v138_targets = {}
    for i in range(len(text) - 6):
        w = text[i]
        if w & 0xfffffc00 != 0xf9409c00:   # ldr xR, [xB, #0x138]
            continue
        r = w & 31
        for j in range(i + 1, min(len(text) - 3, i + 4)):
            if text[j] == (0xd63f0000 | (r << 5)):   # blr xR
                for k in range(j + 1, min(len(text), j + 6)):
                    if text[k] & 0xfc000000 == 0x94000000:
                        if 0x2a0003e1 in text[j + 1:k]:   # mov w1, w0
                            tgt = 4 * k + 4 * _signed(text[k] & 0x3ffffff, 26)
                            v138_targets.setdefault(tgt, []).append(4 * k)
                        break
                break
    if len(v138_targets) != 1:
        raise MatchError(f'BotW: found {len(v138_targets)} VFR update candidates via getter vtable +0x138 (need 1)')
    (update, call_sites), = v138_targets.items()
    if update not in module.functions or len(call_sites) != 2:
        raise MatchError(f'BotW: expected VFR update with 2 getter-fed callers, got {len(call_sites)}')

    # Verify no other direct caller, tail branch, or address-taken pointer enters update.
    incoming = [4 * i for i, w in enumerate(text)
                if w & 0x7c000000 == 0x14000000 and (i + _signed(w & 0x3ffffff, 26)) * 4 == update]
    if set(incoming) != set(call_sites) or update in relocated.values():
        raise MatchError('BotW: unexpected callers of the VFR update')

    # Verify update's prologue and VFR override/ratio layout (+0x29 flag, +0x2c interval, +0x30/+0x3c ratio, +0x150 base).
    ufn = Function(module, update, [])
    u_w0 = ufn.words[0]
    if u_w0 & 0xffc07fff != 0xa9807bfd or not (u_w0 & (1 << 21)):
        raise MatchError('BotW: VFR update does not open with stp x29, x30, [sp, #-frame]!')
    has_override = (any(w & 0xffffffe0 == 0x3940a400 for w in ufn.words[:16])     # ldrb w?, [x0, #0x29]
                    and any(w & 0xffffffe0 == 0xb9402c00 for w in ufn.words[:16]) # ldr  w?, [x0, #0x2c]
                    and any(w & 0xffe0ffe0 == 0x1a800020 for w in ufn.words[:24])) # csel w?, w1, w?, eq
    has_ratio = (any(w & 0xfffffc00 == 0xbd415000 for w in ufn.words)             # ldr  s?, [x?, #0x150]
                 and any(w & 0xfffffc00 == 0xbd003000 for w in ufn.words)         # str  s?, [x?, #0x30]
                 and any(w & 0xfffffc00 == 0xbd003c00 for w in ufn.words))        # str  s?, [x?, #0x3c]
    if not (has_override and has_ratio):
        raise MatchError('BotW: VFR update does not match expected override and ratio fields')

    # Resolve the global VFR singleton in every caller and verify they agree inside BSS.
    vfrs = set()
    for c in call_sites:
        cs = _fn_of(starts, module.functions, c)
        if cs is None:
            raise MatchError(f'BotW: VFR caller at {c:#x} is not inside a verified function')
        vfrs.add(_resolve_vfr_in_caller(module, Function(module, cs, []), c - cs, relocated))
    if len(vfrs) != 1:
        raise MatchError('BotW: the two VFR updates do not load the same global instance')
    vfr, = vfrs
    mod0, = struct.unpack_from('<I', module.image, 4)
    bss_lo, bss_hi = struct.unpack_from('<ii', module.image, mod0 + 8)
    if vfr & 7 or not mod0 + bss_lo <= vfr <= mod0 + bss_hi - 8:
        raise MatchError(f'BotW: VFR global {vfr:#x} is outside BSS')
    return update, vfr, int(u_w0)


def _find_menu_repeat(module, relocated):
    """Locate sead::ControllerBase::updateDerivativeParams_ via its fmodf call and 1.0f step load."""
    hits = []
    for start, call_offs in module.callers('fmodf').items():
        fn = Function(module, start, call_offs)
        words = fn.words
        targets = fn.branch_targets()
        for off in call_offs:
            ci = off // 4
            if ci < 12 or ci + 2 >= len(words):
                continue
            # Immediately after bl fmodf: `fcmp s0, s<step>; b.pl`.
            w_cmp, w_br = words[ci + 1], words[ci + 2]
            if w_cmp & 0xffe0ffff != 0x1e202000 or w_br & 0xff00001f != 0x54000005:
                continue
            step_reg = (w_cmp >> 16) & 31
            if not (8 <= step_reg <= 15):
                continue
            # Before bl fmodf: `fsub s0, s<cnt>, s0; fcmp s0, #0.0; ... ucvtf s1, w?`.
            pre = words[ci - 8:ci]
            if 0x1e202008 not in pre or not any(u & 0xfffffc1f == 0x1e230001 for u in pre):
                continue
            # Before the loop: `ldr s<step>, [x<base>]` loading relocated 1.0f.
            for j in range(ci - 1, max(-1, ci - 32), -1):
                w_ld = words[j]
                if w_ld & 0xfffffc1f != (0xbd400000 | step_reg):
                    continue
                base_reg = (w_ld >> 5) & 31
                if base_reg >= 19:
                    continue
                # Trace x<base> back to GOT -> 1.0f literal (or direct rodata 1.0f).
                lit = None
                for k in range(j - 1, max(-1, j - 8), -1):
                    res = _adrp_mem_target(words, start, k, 0xf9400000, 8)
                    if res is not None and (res[2] & 31) == base_reg and res[0] in relocated:
                        lit = relocated[res[0]]
                        break
                if (lit is None or lit < module.text_end or lit + 4 > len(module.image)
                        or module.image[lit:lit + 4] != struct.pack('<f', 1.0)):
                    continue
                site_addr = start + 4 * j
                if site_addr in targets:
                    continue
                if not _overwrites_reg(module, site_addr + 4, {f'x{base_reg}', f'w{base_reg}'}):
                    continue
                if not _reg_dead_before_read(fn, j + 1, {'s0', 'd0', 'q0', 'v0'}):
                    continue
                hits.append((start, 4 * j, int(w_ld), base_reg, step_reg))
                break
    if len(hits) != 1:
        raise MatchError(f'BotW menu: found {len(hits)} held-button repeat sites (need 1)')
    return hits[0]


def _find_havok_worlds(module, starts, relocated):
    """Locate the two Havok hkpWorld deactivation counter blocks (ST and MT)."""
    text = module.text
    hits = []
    for i in range(len(text) - 21):
        w0 = text[i]
        if w0 & 0xfffffc00 != 0x394fbc00:   # ldrb wA, [xW, #0x3ef]
            continue
        wA, xW = w0 & 31, (w0 >> 5) & 31
        if xW != 8 or wA in (8, 9, 31):
            continue
        # add w9, wA, #1; add wA, wA, #5; strb w9, [x8, #0x3ef]
        if (text[i + 1] != (0x11000409 | (wA << 5))
                or text[i + 2] != (0x11001400 | (wA << 5) | wA)
                or text[i + 3] != 0x390fbd09):
            continue
        # Locate `and w9, w9, #0xf; cbnz w9, <skip>` followed by #0x3ee toggle and `strb wzr, [x8, #0x3ef]`.
        win = text[i + 4:i + 22]
        if 0x394fb500 | wA not in win or (0x52000100 | (wA << 5) | wA) not in win or (0x521f0100 | (wA << 5) | wA) not in win:
            continue
        andf = next((k for k, u in enumerate(win) if u == 0x12000d29), None)
        if andf is None or andf + 5 >= len(win):
            continue
        cbnz = win[andf + 1]
        if cbnz & 0xff00001f != 0x35000009:
            continue
        skip_target = 4 * (i + 4 + andf + 1) + 4 * _signed((cbnz >> 5) & 0x7ffff, 19)
        skip_i = skip_target // 4
        if skip_i <= i + 4 + andf + 2 or skip_i > i + 26:
            continue
        if text[skip_i - 1] != 0x390fbd1f:   # strb wzr, [x8, #0x3ef]
            continue
        site = 4 * i
        fn_start = _fn_of(starts, module.functions, site)
        if fn_start is None or skip_target >= module.functions[fn_start]:
            continue
        fn = Function(module, fn_start, [])
        # No branch from outside the counter block may land inside it.
        if any(not (site <= fn.start + 4 * j < skip_target)
               and (br := _relative(u)) is not None
               and site < fn.start + 4 * j + br[1] < skip_target
               for j, u in enumerate(fn.words)):
            continue
        hits.append((fn_start, site - fn_start, int(w0), skip_target - site))
    if len(hits) != 2 or hits[0][0] == hits[1][0]:
        raise MatchError(f'BotW Havok world: found {len(hits)} deactivation counter functions (need 2)')
    rel_targets = set(relocated.values())
    if (hits[0][0] in rel_targets) != (hits[1][0] in rel_targets):
        mt, st = (hits[0], hits[1]) if hits[0][0] in rel_targets else (hits[1], hits[0])
    else:
        st, mt = sorted(hits)
    return {'world_st': st, 'world_mt': mt}


def _find_havok_bodies(module, starts):
    """Locate the two Havok hkpMotion +0xd body deactivation functions (free and constrained)."""
    text = module.text
    hits = []
    for i in range(len(text) - 8):
        w0 = text[i]
        if w0 & 0xfffffc1f != 0x39403408:   # ldrb w8, [xM, #0xd]
            continue
        xm = (w0 >> 5) & 31
        if xm in (8, 9, 10, 11, 31):
            continue
        if (text[i + 1] != 0x11000508
                or text[i + 2] != (0x39003408 | (xm << 5))
                or text[i + 3] != 0x12000509
                or text[i + 4] & 0xff00001f != 0x35000009):
            continue
        site = 4 * i
        skip_target = 4 * (i + 4) + 4 * _signed((text[i + 4] >> 5) & 0x7ffff, 19)
        skip_off = skip_target - site
        if not (0x100 <= skip_off <= 0x300):
            continue
        fn_start = _fn_of(starts, module.functions, site)
        if fn_start is None or skip_target + 8 > module.functions[fn_start]:
            continue
        skip_i = skip_target // 4
        # Confirm body deactivation block tail (0x100 cap, zeroing +0xd) and skip target overwrites w8/w9.
        body = text[i + 5:skip_i]
        if 0x12000d09 not in body or 0x7104011f not in body or (0x3900341f | (xm << 5)) not in body:
            continue
        if not (_overwrites_reg(module, skip_target, {'w8', 'x8'})
                and _overwrites_reg(module, skip_target + 4, {'w9', 'x9'})):
            continue
        # Locate hkpSolverInfo* stack/frame load beside `ldrb wC, [xM, #0xcc]` + `add x?, xS, xC, lsl #5` + `#0x74`.
        load_hits = []
        for k in range(i + 5, skip_i - 4):
            if text[k] & 0xffffffe0 != (0x39433000 | (xm << 5)):   # ldrb wC, [xM, #0xcc]
                continue
            wc = text[k] & 31
            for m in range(k + 1, min(skip_i - 2, k + 5)):
                wm = text[m]
                is_fp = wm & 0xffe00fe0 == 0xf84003a0    # ldur xS, [x29, #simm9]
                is_sp = wm & 0xffc003e0 == 0xf94003e0    # ldr  xS, [sp, #imm]
                if not (is_fp or is_sp):
                    continue
                xs = wm & 31
                after = text[m + 1:min(skip_i, m + 5)]
                has_class = any(u & 0xffffffe0 == (0x8b001400 | (wc << 16) | (xs << 5)) for u in after)
                has_74 = any(u & 0xffc00000 == 0x91000000 and ((u >> 10) & 0xfff) == 0x74 for u in after)
                if has_class and has_74:
                    load_hits.append((m, int(wm), is_fp))
        if len(load_hits) != 1:
            continue
        (load_idx, load_word, is_fp), = load_hits
        # Verify sp/x29 are untouched between site and the stack/frame load.
        fn = Function(module, fn_start, [])
        base_names = {'x29', 'fp'} if is_fp else {'sp'}
        rel_site, rel_load = (site - fn_start) // 4, (4 * load_idx - fn_start) // 4
        if any({op.reg_name(r) for r in op.regs_access()[1]} & base_names for op in fn._decoded()[rel_site:rel_load]):
            continue
        load_x8 = (load_word & ~0x1f) | 8
        hits.append((fn_start, site - fn_start, int(w0), load_x8, skip_off, is_fp))
    if len(hits) != 2 or hits[0][0] == hits[1][0]:
        raise MatchError(f'BotW Havok body: found {len(hits)} deactivation functions (need 2)')
    if hits[0][5] != hits[1][5]:
        bf, bc = (hits[0], hits[1]) if hits[0][5] else (hits[1], hits[0])
    else:
        bf, bc = sorted(hits)
    return {'body_free': bf[:5], 'body_constr': bc[:5]}


def find_clock(fn):
    """Locate all BotW VFR, interval controller, menu repeat, and Havok deactivation sites structurally."""
    from ue_region import plt_stubs
    module = fn.module
    starts = sorted(module.functions)
    try:
        relocated = got_values(module.image)
    except (KeyError, IndexError, ValueError, struct.error) as e:
        raise MatchError(f'BotW: cannot read relocations: {e}') from e

    gpu_cuts = _find_interval_gpu(fn)
    _, floor, setter, setter_w0 = _find_vtable_and_setter(module, fn.start, relocated)
    floor_cuts = _find_interval_floor_cuts(module, floor, relocated)
    update, vfr, update_w0 = _find_vfr_update(module, starts, relocated)
    menu_start, menu_off, menu_orig, menu_base, menu_step = _find_menu_repeat(module, relocated)
    worlds = _find_havok_worlds(module, starts, relocated)
    bodies = _find_havok_bodies(module, starts)

    powf = plt_stubs(module.image, module.text_end, 'powf')
    if len(powf) != 1:
        raise MatchError('BotW: expected one powf import for Havok deactivation scaling')
    powf_plt = powf.pop()

    found = {
        'vfr': vfr - fn.start,
        'powf': powf_plt - fn.start,
        'gpu_cuts': gpu_cuts,
        'floor_cuts': floor_cuts,
        'setter_w0': setter_w0,
        'update_w0': update_w0,
        'menu': (menu_off, menu_orig, menu_base, menu_step),
        'world_st': worlds['world_st'][1:],
        'world_mt': worlds['world_mt'][1:],
        'body_free': bodies['body_free'][1:],
        'body_constr': bodies['body_constr'][1:],
    }
    others = {
        'update': update,
        'interval_floor': floor,
        'setter': setter,
        'menu': menu_start,
        'world_st': worlds['world_st'][0],
        'world_mt': worlds['world_mt'][0],
        'body_free': bodies['body_free'][0],
        'body_constr': bodies['body_constr'][0],
    }
    return found, others


_floor_reasons = (
    'lower bound of the candidate interval (float): 2.0 → 1.0',
    'lower bound of the candidate interval (int): 2 → 1',
    'step-down target recorded when stepping up (init): 3 → 2',
    'step-down target recorded when stepping up (cmp): 3 → 2',
    'stepping down stops at < 3 → at < 2',
)
_gpu_reasons = (
    'interval controller always takes the GPU time path (CPU span timing): cbz x0 → b +0xc',
    'interval controller always takes the GPU time path (takes max(CPU span, GPU time)): cbz x0 → b +0xc',
)


# The setter is called once per frame; deliver the host's whole-vsync interval
# unless the game's VFR override is active.
def clock_step(ctx):
    # Opening the native interval floor also needs the clock and menu to keep
    # normal speed. The finder verifies all owners before the first write.
    here, emit, state = ctx.here, ctx.emit, ctx.state
    owners, f = ctx.others, ctx.found
    vfr = ctx.base + f['vfr']

    def words(site, *values):
        ctx.site(site, struct.pack(f'<{len(values)}I', *values).hex())

    for (off, orig, repl), why in zip(f['floor_cuts'], _floor_reasons):
        site = owners['interval_floor'] + off
        words(site, orig)
        ctx.put(site, [repl], why)
    for (off, orig, repl), why in zip(f['gpu_cuts'], _gpu_reasons):
        site = ctx.base + off
        words(site, orig)
        ctx.put(site, [repl], why)

    def if_zero(reg, to, wide=False):
        # CBNZW and CBZ have the same immediate encoding. sf selects the X register.
        emit((CBNZW(reg, here(), to) ^ (1 << 24)) | (int(wide) << 31))

    # Rejoin the original function with its original arguments when no host step is available.
    def entry(site, w0):
        words(site, w0)
        original = here(); emit(w0); emit(B(here(), site + 4))
        return original

    site = owners['setter']
    original = entry(site, f['setter_w0'])
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)   # target
    if_zero(17, original)
    emit(ADRP(17, here(), vfr)); emit(LDRX(17, 17, (vfr & 0xfff) // 8))
    if_zero(17, original, wide=True)
    emit(0x3940a631); emit(CBNZW(17, here(), original))   # the game fixes its interval
    emit(0xb9402211); if_zero(17, original)               # host step at +0x20
    for w in (0x2a1103e1, 0xf9401a11, 0x8b214231, 0xf9001a11):   # w1 = step; count the whole units at +0x30
        emit(w)
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'setWaitVsyncInterval: deliver the host whole-vsync interval')

    site = owners['update']
    original = entry(site, f['update_w0'])
    fixed = here(); emit(0xb9402c11); emit(0xb9002611); emit(B(here(), original))   # publish VFR +0x2c for the host
    start = here(); emit(ADRP(16, here(), state)); emit(0xb9400211)
    if_zero(17, original)
    emit(0x3940a411); emit(CBNZW(17, here(), fixed))   # override can start before the next setter call
    emit(0xb900261f)                                   # no game-fixed interval
    emit(B(here(), original))
    ctx.put(site, [B(site, start)], 'VFR::updateInterval: publish its own fixed step for the host')

    # The held-button repeat tests fmod(count - delay, pulse) against its running
    # increment. Use the live VFR ratio, retaining the game's 1.0f when unavailable.
    menu_off, menu_orig, menu_base, menu_step = f['menu']
    site = owners['menu'] + menu_off
    words(site, menu_orig)
    start = here(); emit(menu_orig)
    emit(ADRP(menu_base, here(), vfr)); emit(LDRX(menu_base, menu_base, (vfr & 0xfff) // 8))
    for w in (0xb40000a0 | menu_base,          # cbz x<base>,back (+5)
              0xbd403c00 | (menu_base << 5),   # ldr s0,[x<base>,#0x3c]  its ratio
              0x1e202008,                      # fcmp s0,#0.0
              0x5400004d,                      # b.le back (+2)
              0x1e204000 | menu_step):         # fmov s<step>,s0
        emit(w)
    emit(B(here(), site + 4))   # back
    ctx.put(site, [B(site, start)], 'held-button counts step by the VFR ratio (menu repeat in game time at any frame step)')

    # Havok island deactivation and slow-body velocity damping/zeroing run once per
    # rendered frame calibrated for 30 fps. At 60 fps, deactivation counters
    # (hkpWorld +0x3ef, hkpMotion +0xd) halve the sleep window (0.8 s -> 0.4 s),
    # while hkSolveConstraints applies per-step slow-body damping
    # (hkpWorld +0x314 + i*0x20 + 8) twice as often and zeros velocities below the
    # 30 fps cutoff (+0xc). Pace both counters to 30 Hz console steps via a per-world
    # table in the state page (+0x340, 8 x 128-byte slots) and scale each class by
    # powf(mult, r) and sleep * r from the live VFR ratio (<= 30 fps stays bit-exact).
    # Shared helper: input x8 = hkpWorld *; output w9 = tick (0 or 1); preserves all
    # other non-platform GPRs, q0..q31 and NZCV (x18 untouched per Darwin ABI).
    # Assembled and verified with clang -target arm64-apple-macos.
    havok_tick = here()
    for w in (
        0xd10b43ff, 0xa9007bfd, 0x910003fd, 0xa90107e0, 0xa9020fe2, 0xa90317e4, 0xa9041fe6, 0xa9052be8,
        0xa90633eb, 0xa9073bed, 0xa90843ef, 0xa9094ff1, 0xa90a57f4, 0xa90b5ff6, 0xd53b420a, 0xa90c2bf8,
        0xad0687e0, 0xad078fe2, 0xad0897e4, 0xad099fe6, 0xad0aa7e8, 0xad0bafea, 0xad0cb7ec, 0xad0dbfee,
        0xad0ec7f0, 0xad0fcff2, 0xad10d7f4, 0xad11dff6, 0xad12e7f8, 0xad13effa, 0xad14f7fc, 0xad15fffe,
        0xaa0803f4, 0xb4000ab4,
        'adrp_state',
        0x910d0273, 0x52800115, 0xc8dffe6a, 0xeb14015f, 0x540001c0, 0xb500012a, 0xc85ffe6a, 0xb500008a,
        0xc80bfe74, 0x35ffffab, 0x14000008, 0xd5033f5f, 0xeb14015f, 0x540000a0, 0x91020273, 0x710006b5,
        0x54fffe41, 0x14000042, 0x1e2e1008, 0x1e2e1009,
        'adrp_vfr', 'ldr_vfr',
        0xb40000ea, 0xbd403d40, 0x1e202008, 0x5400008d, 0x1e292000, 0x5400004c, 0x1e204008, 0xbd401660,
        0x1e282800, 0x5297ceea, 0x72a7efea, 0x1e270141, 0x1e212000, 0x1a9fb7f6, 0x34000096, 0x1e293800,
        0x2f00e402, 0x1e224800, 0xbd001660, 0x9100426a, 0x889ffd56, 0x910ac28b, 0xf940066c, 0xeb0b019f,
        0x54000060, 0x9100226a, 0xc89ffd4b, 0xbd401a6a, 0x52800015, 0x910c7297, 0x91008278, 0xf94002ea,
        0x1e202148, 0x54000080, 0xf9401b0b, 0xeb0b015f, 0x54000060, 0xf900030a, 0x14000003, 0x1e2a2100,
        0x540001a0, 0x2d402f00, 0x1e292100, 0x54000100, 0x1e28096b, 0x1e292000, 0x540000a0, 0x1e202008,
        0x5400006d, 0x1e204101,
        'bl_powf',
        0x2d002ee0, 0x2d062f00, 0x910082f7, 0x91002318, 0x110006b5, 0x71001abf, 0x54fffccb, 0xbd001a68,
        0x2a1603e9, 0x14000002, 0x52800029, 0xad55fffe, 0xad54f7fc, 0xad53effa, 0xad52e7f8, 0xad51dff6,
        0xad50d7f4, 0xad4fcff2, 0xad4ec7f0, 0xad4dbfee, 0xad4cb7ec, 0xad4bafea, 0xad4aa7e8, 0xad499fe6,
        0xad4897e4, 0xad478fe2, 0xad4687e0, 0xa94c2bf8, 0xd51b420a, 0xa94b5ff6, 0xa94a57f4, 0xa9494ff1,
        0xa94843ef, 0xa9473bed, 0xa94633eb, 0xa9452be8, 0xa9441fe6, 0xa94317e4, 0xa9420fe2, 0xa94107e0,
        0xa9407bfd, 0x910b43ff, 0xd65f03c0,
    ):
        if w == 'adrp_state': emit(ADRP(19, here(), state))
        elif w == 'adrp_vfr': emit(ADRP(10, here(), vfr))
        elif w == 'ldr_vfr': emit(LDRX(10, 10, (vfr & 0xfff) // 8))
        elif w == 'bl_powf': emit(BL(here(), ctx.base + f['powf']))
        else: emit(w)
    for owner, why in (
        ('world_st', 'Havok ST world step: pace deactivation counter at 30 Hz and scale slow-body classes'),
        ('world_mt', 'Havok MT world step: pace deactivation counter at 30 Hz and scale slow-body classes'),
    ):
        off, orig_ldrb, skip_off = f[owner]
        site = owners[owner] + off
        words(site, orig_ldrb)
        start = here()
        emit(0xa9bf7bf0)                  # stp x16, x30, [sp, #-16]!
        emit(BL(here(), havok_tick))      # w9 = tick (0 or 1)
        emit(0xa8c17bf0)                  # ldp x16, x30, [sp], #16
        emit(0x35000049)                  # cbnz w9, .+8
        emit(B(here(), site + skip_off))  # tick == 0 -> skip world deactivation counter
        emit(orig_ldrb)                   # original ldrb w10, [x8, #0x3ef]
        emit(B(here(), site + 4))
        ctx.put(site, [B(site, start)], why)
    for owner, why in (
        ('body_free', 'Havok unconstrained body step: pace deactivation check to world 30 Hz tick'),
        ('body_constr', 'Havok constrained body step: pace deactivation check to world 30 Hz tick'),
    ):
        off, orig_ldrb, load_x8, skip_off = f[owner]
        site = owners[owner] + off
        words(site, orig_ldrb)
        start = here()
        for w in (
            load_x8,                      # ldur/ldr x8, [x29/sp, #...] (hkpSolverInfo *) before sp changes
            0xa9bf2fea,                   # stp x10, x11, [sp, #-16]!
            0xb40001e8,                   # cbz x8, run_check (+15 insns)
            'adrp_state',                 # adrp x9, state
            0x910d0129, 0x5280010b,       # add x9, x9, #0x340; mov w11, #8
            0xf940052a, 0xcb08014a, 0xb40000aa, 0x91020129, 0x5100056b, 0x35ffff6b, 0x14000005,
            0xb940112a, 0x3500006a, 0xa8c12fea, 'b_skip',
            0xa8c12fea, orig_ldrb, 'b_back',
        ):
            if w == 'adrp_state': emit(ADRP(9, here(), state))
            elif w == 'b_skip': emit(B(here(), site + skip_off))
            elif w == 'b_back': emit(B(here(), site + 4))
            else: emit(w)
        ctx.put(site, [B(site, start)], why)


_reviewed_190 = {
    'vfr': 0xd6d0b8,
    'powf': 0x479768,
    'gpu_cuts': [(0x144, 0xb40000c0, 0x14000003), (0x19c, 0xb40000c0, 0x14000003)],
    'floor_cuts': [
        (0x100, 0x1e204160, 0x1e204140),
        (0x104, 0x71000b7f, 0x7100077f),
        (0x050, 0x52800078, 0x52800058),
        (0x13c, 0x71000d1f, 0x7100091f),
        (0x188, 0x71000d3f, 0x7100093f),
    ],
    'setter_w0': 0xa9be7bfd,
    'update_w0': 0xa9be7bfd,
    'menu': (0x98, 0xbd400108, 8, 8),
    'world_st': (0x238, 0x394fbd0a, 0x54),
    'world_mt': (0x410, 0x394fbd0a, 0x54),
    'body_free': (0xb8c, 0x39403688, 0xf85883a8, 0x204),
    'body_constr': (0x74c, 0x39403748, 0xf9401fe8, 0x204),
}

MATCH_FRAME_STEP = {'main': [
    {'name': 'VFR frame step',
     'calls': '_ZN2nn2oe25TryPopNotificationMessageEPj',
     'others': ('update', 'interval_floor', 'setter', 'menu', 'world_st', 'world_mt', 'body_free', 'body_constr'),
     'find': find_clock, 'stub': clock_step, 'reviewed': [_reviewed_190]},   # 1.9.0
]}


def locate_render_scale(module):
    """Locate BotW's dynamic-resolution apply block via the uking_dynamic_resolution_ratio uniform string."""
    img, te, text = module.image, module.text_end, module.text
    needle = b'uking_dynamic_resolution_ratio\x00'
    pos = img.find(needle, te)
    if pos < 0 or img.find(needle, pos + 1) >= 0:
        raise MatchError('BotW render scale: expected unique uking_dynamic_resolution_ratio string')
    starts = sorted(module.functions)
    hits = []
    for i in range(len(text) - 1):
        if text[i] & 0x9f000000 != 0x90000000 or adrp_add_target(img, 4 * i) != pos:
            continue
        fn_start = _fn_of(starts, module.functions, 4 * i)
        if fn_start is None:
            continue
        fn = Function(module, fn_start, [])
        words = fn.words
        ref_i = (4 * i - fn_start) // 4
        # Scan backward inside the apply block for `ldrb wF, [xSelf, #0x280]; tbnz wF, #4, apply; b skip`.
        for k in range(ref_i - 1, max(0, ref_i - 64), -1):
            w_tbnz = words[k]
            if w_tbnz & 0xfff80000 != 0x37200000:   # tbnz wF, #4, apply
                continue
            wf = w_tbnz & 31
            w_ldrb = words[k - 1]
            if w_ldrb & 0xfffffc1f != (0x394a0000 | wf):   # ldrb wF, [xSelf, #0x280]
                continue
            self_reg = (w_ldrb >> 5) & 31
            w_b = words[k + 1]
            if w_b & 0xfc000000 != 0x14000000:   # b skip_target
                continue
            apply_i = k + _signed((w_tbnz >> 5) & 0x3fff, 14)
            skip_i = (k + 1) + _signed(w_b & 0x3ffffff, 26)
            if not (k + 4 <= apply_i < ref_i < skip_i < len(words)):
                continue
            # Forced 0.5 / 0.75 selector between skip_site + 4 and apply_site gives scale_reg.
            forced = words[k + 2:apply_i]
            f05 = next((u & 31 for u in forced if u & 0xffffffe0 == 0x1e2c1000), None)
            f75 = next((u & 31 for u in forced if u & 0xffffffe0 == 0x1e2d1000), None)
            fcsels = [u for u in forced if f05 is not None and f75 is not None
                      and u & 0xffffffe0 == (0x1e200c00 | (f05 << 16) | (f75 << 5))]
            if len(fcsels) != 1:
                continue
            scale_reg = fcsels[0] & 31
            if not (8 <= scale_reg <= 15):
                continue
            # Clear bit 4 of [xSelf, #0x280] right before skip_target.
            tail = words[max(ref_i, skip_i - 4):skip_i]
            if not any(u & 0xffffffe0 == (0xb9028000 | (self_reg << 5)) for u in tail):
                continue
            # Confirm apply_site instruction is non-PC-relative, multiplies by s<scale_reg>, and x8/s0/s1 are dead.
            orig = int(words[apply_i])
            if _pc_relative(orig):
                continue
            if not any(u & 0xffe0fc00 == 0x1e200800 and (((u >> 5) & 31) == scale_reg or ((u >> 16) & 31) == scale_reg)
                       for u in words[apply_i + 1:min(len(words), apply_i + 5)]):
                continue
            apply_addr, skip_addr = fn_start + 4 * apply_i, fn_start + 4 * skip_i
            if not (_overwrites_reg(module, apply_addr, {'x8', 'w8'})
                    and _overwrites_reg(module, skip_addr, {'x8', 'w8'})):
                continue
            if not (_reg_dead_before_read(fn, apply_i + 1, {'s0', 'd0', 'q0', 'v0'})
                    and _reg_dead_before_read(fn, apply_i + 1, {'s1', 'd1', 'q1', 'v1'})):
                continue
            hits.append((fn_start, {
                'apply': 4 * apply_i,
                'skip': 4 * (k + 1),
                'skip_target': 4 * skip_i,
                'orig': orig,
                'scale_reg': scale_reg,
            }))
            break
    if len(hits) != 1:
        raise MatchError(f'BotW render scale: found {len(hits)} dynamic-resolution apply blocks (need 1)')
    return hits[0]


def render_step(ctx):
    if not ctx.state:
        return
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    f = ctx.found
    apply_site = ctx.base + f['apply']
    skip_site = ctx.base + f['skip']
    skip_target = ctx.base + f['skip_target']
    orig, scale_reg = f['orig'], f['scale_reg']
    # Render scale (state +0x10, float written by the loader: DM_RENDER_SCALE, 1.0 by default; independent of the frame step).
    # The dynamic-resolution method keeps its scale in s<scale_reg> (0.8-1.0 rounded to 0.05 steps, or forced 0.75/0.5)
    # and applies it from apply_site to each view's scale and uking_dynamic_resolution_ratio. Setting s<scale_reg> there
    # keeps every consumer consistent; when the host factor != 1.0, skip_site enters the apply block every frame so the
    # factor holds with dynamic resolution off too. Factors above 1.0 are refused by the loader. x8, s0, s1 and flags are dead.
    fs_site(apply_site, struct.pack('<I', orig).hex())
    fs_site(skip_site, struct.pack('<I', B(skip_site, skip_target)).hex())
    apply = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xbd401100,                  # ldr s0,[x8,#0x10]      render scale
              0x1e202008,                  # fcmp s0,#0.0
              0x540000ad,                  # b.le orig (+5)         not set
              0x1e2e1001,                  # fmov s1,#1.0
              0x1e212000,                  # fcmp s0,s1
              0x54000040,                  # b.eq orig (+2)         1.0: the game's own scale
              0x1e204000 | scale_reg,      # fmov s<scale_reg>,s0   the host's scale
              orig):                       # original apply_site instruction
        emit(w)
    emit(B(here(), apply_site + 4))
    fs_put(apply_site, [B(apply_site, apply)], '3D view scale = the host render scale (1.0 = the game\'s dynamic resolution)')
    ctx.render_scale = 1
    start = here(); emit(ADRP(8, here(), FS_STATE_OFF))
    for w in (0xb9401108,   # ldr w8,[x8,#0x10]      render scale (float bits)
              0x34000088,   # cbz w8,skip (+4)       not set
              0x52091908,   # eor w8,w8,#0x3f800000
              0x34000048):  # cbz w8,skip (+2)       1.0
        emit(w)
    emit(B(here(), apply_site)); emit(B(here(), skip_target))   # apply the host's scale; skip: the original branch
    fs_put(skip_site, [B(skip_site, start)], 'scale apply block taken every frame when the host render scale is not 1.0')


_render_190 = (0x12666e4, {'apply': 0x19c, 'skip': 0x188, 'skip_target': 0x26c, 'orig': 0xf940ae88, 'scale_reg': 8})   # the dynamic-resolution method of 1.9.0


def screen_step(ctx):
    """1.9.0's screen shape (the fork's DM_SCREEN_ASPECT) at fixed addresses, after the render scale: a build in STUBS gets no MATCH_STUBS (patch_nso.py), so this places both"""
    if not ctx.state:
        return
    ctx.base, ctx.found = _render_190
    render_step(ctx)
    here, emit, fs_site, fs_put, FS_STATE_OFF = ctx.here, ctx.emit, ctx.site, ctx.put, ctx.state
    # Screen shape: a screen taller than 16:9 (the iPhone Duo's, about 1.43:1) gets a picture of its own shape instead of a stretched
    # or cut one. The game's sizes are constants: the output size static [main+0x1e43dc0] (1920x1080; set in nnMain and by its getter main+0x1261880) that sizes the
    # framework's window textures, the layout size static [main+0x1e43dd0] (1280x720; nnMain, getter main+0x12618dc), and the display mode switch main+0x1266074, which
    # sets the display size and viewport for docked (1920x1080) and handheld (1280x720, and the 720.0 of its scaled case). Each height becomes the host's when it set one
    # (state +0x48 u32 output height, +0x4c u32 layout height, +0x50 float layout height; loader.c from DM_SCREEN_ASPECT; 0 = the game's own). The widths stay, so the
    # 3D views (1600 wide docked, scaled from the output size) grow in height too. x16 is free at every site: nnMain's sites follow a call through the PLT
    # A screen wider than 16:9 (an ultrawide display's 2.37:1) is the same the other way round: the heights stay and each width becomes the host's (state +0x64 u32
    # output width, +0x68 u32 layout width, +0x6c float layout width; 0 = the game's own): 2568x1080 with a 1712x720 layout space at 2.37. Where width and height are
    # one 64-bit pair the same stub sets both halves (wload / wapply); a width in an instruction of its own has its own site (wider)
    def taller(site, orig, load, apply, why, wload=0, wapply=0):
        fs_site(site, orig)
        start = here(); emit(struct.unpack('<I', bytes.fromhex(orig))[0])   # the original instruction
        for l, a in ((load, apply), (wload, wapply)):
            if not l: continue
            emit(ADRP(16, here(), FS_STATE_OFF))
            for w in (l, 0x34000050, a):   # ldr w16,[x16,#off]; cbz w16,+8 (0: the game's size); the host's height (width)
                emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], why)
    def wider(site, orig, load, apply, why): taller(site, orig, load, apply, why)
    OUTW, LAYW, LAYWF, VIEWWF = 0xb9406610, 0xb9406a10, 0xb9406e10, 0xb940e610   # ldr w16,[x16,#0x64] / #0x68 / #0x6c / #0xe4 (the docked 3D view's width, a float)
    LO8, LO9, LO10, W3 = 0xb3407e08, 0xb3407e09, 0xb3407e0a, 0x2a1003e3   # bfxil x8 / x9 / x10,x16,#0,#32 (the pair's width); mov w3,w16
    OUT, LAY, LAYF = 0xb9404a10, 0xb9404e10, 0xb9405210   # ldr w16,[x16,#0x48] / #0x4c / #0x50
    HI9, HI8, W4, W9 = 0xb3607e09, 0xb3607e08, 0x2a1003e4, 0x2a1003e9   # bfi x9 / x8,x16,#32,#32 (the pair's height); mov w4,w16; mov w9,w16
    for site, orig, load, apply, why, wload, wapply in (
            (0xc61ef4, '0987c0f2', OUT, HI9, 'output size static, nnMain: 1920x1080 → the host\'s height or width', OUTW, LO9),
            (0xc61f28, '0987c0f2', OUT, HI9, 'output size static, nnMain (second path)', OUTW, LO9),
            (0x12618c4, '0987c0f2', OUT, HI9, 'output size static, its getter', OUTW, LO9),
            (0xc61f5c, '085ac0f2', LAY, HI8, 'layout size static, nnMain: 1280x720 → the host\'s layout height or width', LAYW, LO8),
            (0x1261920, '095ac0f2', LAY, HI9, 'layout size static, its getter', LAYW, LO9),
            (0x12660d4, '0887c0f2', OUT, HI8, 'docked display size 1920x1080', OUTW, LO8),
            (0x12660f0, '04878052', OUT, W4, 'docked viewport height 1080', 0, 0),
            (0x1266124, '085ac0f2', LAY, HI8, 'handheld display size 1280x720', LAYW, LO8),
            (0x1266188, '045a8052', LAY, W4, 'handheld viewport height 720', 0, 0),
            (0x1266134, '8986a852', LAYF, W9, 'scaled display height 720.0', 0, 0)):
        taller(site, orig, load, apply, why, wload, wapply)
    for site, orig, load, apply, why in (
            (0x1266104, '03f08052', OUTW, W3, 'docked viewport width 1920'),
            (0x1266180, '03a08052', LAYW, W3, 'handheld viewport width 1280'),
            (0x1266140, '0894a852', LAYWF, 0x2a1003e8, 'scaled display width 1280.0'),
            (0x12661cc, '0994a852', LAYWF, 0x2a1003e9, '1280.0 over the 3D view\'s width (0.8 docked): the layout width over the wider view\'s'),
            # the 3D view's width over its full width for the mode (1600.0 docked, 1280.0 handheld; the resolution scale handed on at main+0x1264c3c), twice
            (0x1266208, '0899a852', VIEWWF, 0x2a1003e8, 'the docked 3D view\'s full width 1600.0 (resolution scale)'),
            (0x1266210, '0894a852', LAYWF, 0x2a1003e8, 'the handheld 3D view\'s full width 1280.0 (resolution scale)'),
            (0x1266918, '0899a852', VIEWWF, 0x2a1003e8, 'the docked 3D view\'s full width 1600.0 (resolution scale, second place)'),
            (0x1266920, '0894a852', LAYWF, 0x2a1003e8, 'the handheld 3D view\'s full width 1280.0 (resolution scale, second place)')):
        wider(site, orig, load, apply, why)
    # The display mode switch also keeps the display's width and the 3D view's as floats ([x19+0x1210]: 1920.0 and 1600.0 docked, 1280.0 twice handheld), stored as
    # one 64-bit pair: the host's pair instead when it set one (state +0xe0 docked: the output width and 5/6 of it; +0xe8 handheld: the layout width twice)
    for site, load, why in ((0x12660cc, 0xf9407210, 'docked display width and 3D view width (1920.0, 1600.0)'),      # ldr x16,[x16,#0xe0]
                            (0x126611c, 0xf9407610, 'handheld display width and 3D view width (1280.0 twice)')):    # ldr x16,[x16,#0xe8]
        fs_site(site, '680a09f9')   # str x8,[x19,#0x1210]
        start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
        for w in (load, 0xb4000050, 0xaa1003e8, 0xf9090a68):   # cbz x16,+8; mov x8,x16; the original store
            emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], why)
    # The game's conversions between output pixels and the 1280x720 layout space, and the layout objects built with that size: each takes the layout height too, while
    # its bit of state +0x54 is set (loader.c DM_SCREEN_ASPECT_SITES, all by default), so one build can try them one by one. 720.0 constants: main+0xdf19ac divides the
    # output size by (1280, 720) for the layout scale; the others pair 720.0 with 1280.0 the same way. 1280x720 pairs: layout objects' defaults
    def taller_bit(site, orig, bit, load, apply, why, wload=0, wapply=0):
        fs_site(site, orig)
        start = here(); emit(struct.unpack('<I', bytes.fromhex(orig))[0])
        emit(ADRP(16, here(), FS_STATE_OFF))
        pairs = [(l, a) for l, a in ((load, apply), (wload, wapply)) if l]
        emit(0xb9405610); emit(0x36000000 | bit << 19 | (1 + 4 * len(pairs)) << 5 | 16)   # ldr w16,[x16,#0x54]; tbz w16,#bit,back
        for l, a in pairs:
            emit(ADRP(16, here(), FS_STATE_OFF))
            for w in (l, 0x34000050, a):
                emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], why)
    W8, W23, HI10 = 0x2a1003e8, 0x2a1003f7, 0xb3607e0a   # mov w8,w16; mov w23,w16; bfi x10,x16,#32,#32
    for bit, (site, orig, load, apply, why) in enumerate((
            (0xdf19ac, '8886a852', LAYF, W8, '720.0: output size / layout size (the layout scale)'),
            (0xde85dc, '8986a852', LAYF, W9, '720.0 with 1280.0 (screen position in layout space)'),
            (0xdea070, '8886a852', LAYF, W8, '720.0 with 1280.0 (screen position / layout size)'),
            (0xdea678, '8886a852', LAYF, W8, '720.0 with 1280.0'),
            (0xe27b44, '9786a852', LAYF, W23, '720.0 stored with 1280.0'),
            (0xf6e798, '8986a852', LAYF, W9, '720.0 with 1280.0 (screen position)'),
            (0x100817c, '8886a852', LAYF, W8, '720.0 with 1280.0 passed as a layout size'),
            (0x1544644, '8886a852', LAYF, W8, '720.0 with 1280.0'),
            (0x1059730, '085ac0f2', LAY, HI8, '1280x720 layout size of an object'),
            (0x106bb6c, '085ac0f2', LAY, HI8, '1280x720 default sizes of a layer'),
            (0x13f9704, '085ac0f2', LAY, HI8, '1280x720 passed as a size'),
            (0xef1388, '0a5ac0f2', LAY, HI10, '1280x720 in a descriptor'))):
        taller_bit(site, orig, bit, load, apply, why, *((LAYW, {HI8: LO8, HI10: LO10}[apply]) if load == LAY else ()))
    # The 1280.0 each of those 720.0 is paired with, in an instruction of its own before it (the same bit): the layout width of a wider screen. main+0x1544644's 720.0
    # stands alone (a position from 1000.0 and other constants)
    for bit, site, orig, apply, why in (
            (0, 0xdf19a4, '0894a852', W8, '1280.0: output size / layout size (the layout scale)'),
            (1, 0xde85c0, '0994a852', W9, '1280.0 with 720.0 (screen position in layout space)'),
            (2, 0xdea05c, '0894a852', W8, '1280.0 with 720.0 (screen position / layout size)'),
            (3, 0xdea650, '0894a852', W8, '1280.0 with 720.0'),
            (4, 0xe27b64, '0894a852', W8, '1280.0 stored with 720.0 (a pane\'s width, scaled)'),
            (4, 0xe27ba4, '0894a852', W8, '1280.0 stored with 720.0 (the second pane\'s width)'),
            (5, 0xf6e77c, '0994a852', W9, '1280.0 with 720.0 (screen position)'),
            (6, 0x1008170, '0894a852', W8, '1280.0 with 720.0 passed as a layout size')):
        taller_bit(site, orig, bit, LAYWF, apply, why)
    taller_bit(0xe27b90, '8886e8f2', 4, LAYWF, LO8, '1280.0 x 720.0 float pair stored as a pane\'s size: the layout width')
    # The field of view: the camera's projection takes its view's ratio, so a taller view keeps the vertical angle and shows less at the sides than at 16:9. To keep the 16:9
    # view's sides and show more above and below, sead::PerspectiveProjection (fovy +0xa0, sin / cos / tan of half of it +0xa4 / +0xa8 / +0xac, aspect +0xb0) takes a fovy
    # of 2 atan(tan(fovy / 2) x k) for a view of the screen's ratio, k = (16/9) / ratio, where setFovy_ (main+0xeb4898), the constructor (main+0xeb48f4) and set()
    # (main+0xeb49a4) compute the half angle. The widened fovy is stored too: what derives a frustum from the fovy and the ratio (the shadow cascades, culling) must see the
    # view as it is drawn (Mac, a Master Mode save: with only sin / cos / tan widened, the ground under the grass went black in patches that turned with the camera; with no
    # widening at all they were gone). A fovy read back from a widened view and set again (main+0xeefe68 copies one view's into another) must not widen twice: the last 64
    # fovys the stubs produced are kept at state +0x100 (+0xfc the next slot), and one of those stays as it is. Views of another ratio (cube maps, shadow maps, 16:9 render
    # targets) keep theirs. State +0x58 float screen ratio (0 = off), +0x5c float k, +0x60 float tolerance. Each site is followed by a call to sinf, so the calls to tanf and
    # atanf clobber nothing the function keeps in caller-saved registers; x19 is the projection at all three. The body (clang -c, `nop` where the ADRPs and BLs go):
    #     adrp x16,state; ldr s1,[x16,#0x58]; fcmp s1,#0; b.eq 9f; <s2 = this view's ratio>; fsub s2,s2,s1; fabs s2,s2; ldr s3,[x16,#0x60]; fcmp s2,s3; b.ge 9f
    #     ldr w9,[x19,#0xa0]; add x10,x16,#0x100; mov w11,#64; 1: ldr w12,[x10],#4; cmp w12,w9; b.eq 9f; subs w11,w11,#1; b.ne 1b
    #     fmov s0,<half>; bl tanf; adrp x16,state; ldr s1,[x16,#0x5c]; fmul s0,s0,s1; bl atanf; fmov <half>,s0; fadd s0,s0,s0; str s0,[x19,#0xa0]
    #     adrp x16,state; ldr w11,[x16,#0xfc]; and w12,w11,#63; add w11,w11,#1; str w11,[x16,#0xfc]; add x10,x16,#0x100; str s0,[x10,w12,uxtw #2]; 9: fmov s0,<half>
    TANF, ATANF = 0x159ff60, 0x15a0070
    FOV_BODY = (None, 0xbd405a01, 0x1e202028, 0x540003e0, 'ratio', 0x1e213842, 0x1e20c042, 0xbd406203, 0x1e232040, 0x5400032a,
                0xb940a269, 0x9104020a, 0x5280080b, 0xb840454c, 0x6b09019f, 0x54000260, 0x7100056b, 0x54ffff81,
                'half_to_s0', 'tanf', None, 0xbd405e01, 0x1e210800, 'atanf', 's0_to_half', 0x1e202800, 0xbd00a260,
                None, 0xb940fe0b, 0x1200156c, 0x1100056b, 0xb900fe0b, 0x9104020a, 0xbc2c5940, 'half_to_s0')
    def fov_stub(site, orig, aspect_word, half_to_s0, s0_to_half):
        fs_site(site, orig)
        start = here()
        for w in FOV_BODY:
            if w is None: emit(ADRP(16, here(), FS_STATE_OFF))
            elif w == 'tanf': emit(B(here(), TANF) | 0x80000000)
            elif w == 'atanf': emit(B(here(), ATANF) | 0x80000000)
            else: emit({'ratio': aspect_word, 'half_to_s0': half_to_s0, 's0_to_half': s0_to_half}.get(w, w))
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], 'sead::PerspectiveProjection fovy widened for a view of the screen\'s ratio (more above and below, 16:9 sides), stored widened')
    fov_stub(0xeb48b8, '0041201e', 0xbd40b262, 0x1e204100, 0x1e204008)   # setFovy_: ratio at [x19,#0xb0], half in s8
    fov_stub(0xeb4968, '0041201e', 0xbd40b262, 0x1e204100, 0x1e204008)   # constructor: the same
    fov_stub(0xeb49d0, '2041201e', 0x1e204102, 0x1e204120, 0x1e204009)   # set(): ratio still in s8 (stored after), half in s9
    # The camera's own fovy: the main camera's getter (main+0x10ee074, [camera]+0x74) feeds two horizontal culling tests (main+0x890238, main+0x97cd28: the horizontal angle
    # from the fovy and the viewport's ratio, main+0xd57cc0), and the degrees getter (main+0x10ee0a8) two more; they take the widened fovy too, or what stands at the picture's
    # sides is culled. x16 is free in both (getters with a frame); the degrees one reads its factor through x8 (adrp before the site), made again after the calls
    def cam_fovy(site, orig, x8_page, why):
        fs_site(site, orig)
        back = 17 if x8_page else 16   # the index of the branch back
        start = here(); emit(struct.unpack('<I', bytes.fromhex(orig))[0]); emit(ADRP(16, here(), FS_STATE_OFF))
        for w in (0xbd405a01, 0x1e202028, 0x54000000 | (back - 4) << 5,   # ldr s1,[x16,#0x58]; fcmp s1,#0.0; b.eq back (off)
                  0xbd406201, 0x1e202028, 0x54000004 | (back - 7) << 5,   # ldr s1,[x16,#0x60]; fcmp s1,#0.0; b.mi back (DM_SCREEN_FOV=off: a negative tolerance)
                  0x1e2c1001, 0x1e210800):                                # fmov s1,#0.5; fmul s0,s0,s1
            emit(w)
        emit(B(here(), TANF) | 0x80000000); emit(ADRP(16, here(), FS_STATE_OFF)); emit(0xbd405e01); emit(0x1e210800)   # bl tanf; ldr s1,[x16,#0x5c]; fmul s0,s0,s1
        emit(B(here(), ATANF) | 0x80000000); emit(0x1e202800)                                                         # bl atanf; fadd s0,s0,s0
        if x8_page: emit(ADRP(8, here(), x8_page))
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], why)
    cam_fovy(0x10ee094, '007440bd', 0, 'main camera fovy getter: widened like the projection (culling tests)')
    cam_fovy(0x10ee0cc, '007440bd', 0x16a0000, 'main camera fovy getter in degrees: widened like the projection')
    # The HUD's projection still came out 16:9 (its aspect is stored by other code too), so sead::PerspectiveProjection::doUpdateMatrix (main+0xeb4a44) builds the matrix of
    # a 16:9 projection with near 1 and far 10000, the HUD camera's, with the screen's ratio and tan(half angle) x k: the same widened vertical angle, nothing else changed.
    # State +0x74 float 16/9, +0x78 float its tolerance, +0x7c float 10000.0
    # A projection whose fovy the stubs above already widened (one of the last 64 at state +0x100: a copy of the HUD camera's, read back and set again with its 16:9
    # aspect) has its tan widened already: it takes the screen's ratio only, or its vertical angle came out widened twice (Mac, a Master Mode save: the map's footprint
    # trail drawn 0.8 times as tall as the terrain under it, more off the further from the middle). doUpdateMatrix is a leaf: x9-x12 are free
    fs_site(0xeb4a50, '0188552d')
    start = here(); emit(0x2d558801); emit(ADRP(16, here(), FS_STATE_OFF))   # ldp s1,s2,[x0,#0xac] (tan, aspect)
    for w in (0xbd405a10, 0x1e202208, 0x54000320, 0xbd407611, 0x1e313851, 0x1e20c231, 0xbd407a12, 0x1e322220, 0x5400026a,   # ratio on; aspect 16:9
              0x2d534811, 0x1e2e1013, 0x1e332220, 0x540001e1, 0xbd407e13, 0x1e332240, 0x54000181,                          # near 1, far 10000
              0x1e204202,                                                                                                  # aspect = ratio
              0xb940a009, 0x9104020a, 0x5280080b, 0xb840454c, 0x6b09019f, 0x540000a0, 0x7100056b, 0x54ffff81,             # fovy widened already: done
              0xbd405e11, 0x1e310821):                                                                                     # tan x k
        emit(w)
    emit(B(here(), 0xeb4a54))
    fs_put(0xeb4a50, [B(0xeb4a50, start)], 'PerspectiveProjection matrix: the HUD camera (16:9, near 1, far 10000) takes the screen\'s ratio and a widened vertical angle')
    # The HUD at the taller screen's edges and the full-screen panes (duo_anchor.c, two entry points; the layout library: pane parent +0x18, translation +0x30, size
    # +0x50, global matrix +0x70 (ty +0x8c), name +0xb8): duo_calc runs in Pane::Calculate (main+0x276a0) once a pane's global matrix has been computed and before its
    # children's (main+0x27ae0); it moves a HUD widget at the 720 space's top or bottom edge (or one of the HUD's corner clusters) out by the extra half-height with
    # everything below it, and stretches a full-screen background to the taller screen, both in the global matrix, which every way of drawing follows (text boxes and
    # the game's own picture classes draw from it, not through Pane::LoadMtx). duo_size runs at the entry of the two capture panes' Calculate (main+0xf60cc0,
    # main+0xf59b2c), which draw their children or the screen behind them into a texture of their own size, and makes a full-screen capture of children as tall as the
    # screen. Nothing changes inside a full-screen cut-out: the map's tiles, icons and the bounding pane its tiles are drawn through scroll and zoom (Mac, a Master Mode
    # save: the map's scrolling container, at y 1809, had taken the edge rule and its tiles left their icons behind; zoomed in, the bounding pane became full-screen and
    # its stretch stretched the tiles 1.24 times). The words: `clang -target arm64-apple-macos -O2 -ffreestanding -fno-builtin -fno-stack-protector -fno-jump-tables
    # -fno-asynchronous-unwind-tables -c duo_anchor.c`, its __text as 32-bit words (no relocations: constants are immediates, parameters at state +0x80..+0x9c),
    # duo_calc at +0, duo_size at +0x3c94. A screen wider than 16:9 has its own rules there (wide_calc; parameters at state +0xa0 the shift, +0xa4 the stretch): the
    # layouts stay in the middle 16:9, full-width panes reach the screen's sides, and the HUD's side widgets move out to them
    ANCHOR_WORDS = (
        'bd4020201e2020085400302052800008bd402421f9400009f940140a9100800beb0b015ffa4601241a9f17ea54000200eb02013ffa451124fa431124fa44112454000160'
        'bd4070021e202048540000e03942e0087101511f540066c13942e40871017d1f5400666152800008eb02013f54000621bd405002bd4070031e2308441e2388451e202088'
        '1e244ca4bd4010251e2520805400050bbd405405bd4084061e2608a51e20c0a5bd40142652a895eb1e2701671e2720801e26a4a8540003cb5ea1b8455e21d8a51e253845'
        '52824deb72a7406b1e2701661e2620a0529374cb72a7588b1e2701661e26c4a0540002445288000872a897481e2701011e2120805298000872a897881e2701011e21a482'
        '540111c81e2028001e2140611e2020681e234c211e2118001e202840bd005000d65f03c05280030b52a895ec1e27018252824dec72a7406c1e270183529374cc72a7588c'
        '1e270184aa0003ec140000037100056b540021e0f9400d8cb40021acf940018deb0201bf54ffff41bd405185bd4071861e2608a71e2688a61e2020e81e274cc6bd401027'
        '1e2720c054fffe2bbd405587bd4085901e3008e71e20c0e7bd4014301e2220c01e30a4e854fffd2b5ea1b8a65e21d8c61e2638a51e2320a01e24c4a054fffc645293b8aa'
        '72b0238a3942e00c34000c2c5280326b72a0200b4a0a018a1b0b7d4a3942e40c34000b6c4a0c014a1b0b7d4a3942e80c34000aec4a0c014a1b0b7d4a3942ec0c34000a6c'
        '4a0c014a1b0b7d4a3942f00c340009ec4a0c014a1b0b7d4a3942f40c3400096c4a0c014a1b0b7d4a3942f80c340008ec4a0c014a1b0b7d4a3942fc0c3400086c4a0c014a'
        '1b0b7d4a3943000c340007ec4a0c014a1b0b7d4a3943040c3400076c4a0c014a1b0b7d4a3943080c340006ec4a0c014a1b0b7d4a39430c0c3400066c4a0c014a1b0b7d4a'
        '3943100c340005ec4a0c014a1b0b7d4a3943140c3400056c4a0c014a1b0b7d4a3943180c340004ec4a0c014a1b0b7d4a39431c0c3400046c4a0c014a1b0b7d4a3943200c'
        '340003ec4a0c014a1b0b7d4a3943240c3400036c4a0c014a1b0b7d4a3943280c340002ec4a0c014a1b0b7d4a39432c0c3400026c4a0c014a1b0b7d4a3943300c340001ec'
        '4a0c014a1b0b7d4a3943340c3400016c4a0c014a1b0b7d4a3943380c340000ec4a0c014a1b0b7d4a39433c0c3400006c4a0c014a1b0b7d4abd405003bd4070021e220864'
        '1e2288651e2020881e244ca4529b88cb72b40b0b6b0b015f5285072b72bca34b7a4b11441a8813eb7100057f540001e1bd407c051e20c0a552a8440b1e2701661e2620a0'
        '5288000b72a8974b1e2701651e2544885298000b72a8978b1e2701651e25a48254009269b940b80b528bea0c72ac29ac6b0c017f54000ce1b940bc0b12005d6b5158516b'
        '710dc17f54000c41528d884b72ae4eabb84b900c6b0b019f54000c2072181d9f54000b60b84ba00c6b0b019f54000b8072181d9f54000ac0b84bb00c6b0b019f54000ae0'
        '72181d9f54000a2012101d8c340009ecb84bd00c6b0b019f54000a0072181d9f54000940b84be00c6b0b019f5400096072181d9f540008a0b84bf00c6b0b019f540008c0'
        '72181d9f54000800b940c00c6b0b019f5400082072181d9f54000760b84c100c6b0b019f5400078072181d9f540006c0b84c200c6b0b019f540006e072181d9f54000620'
        'b84c300c6b0b019f5400064072181d9f54000580b940c40c6b0b019f540005a072181d9f540004e0b84c500c6b0b019f5400050072181d9f54000440b84c600c6b0b019f'
        '5400046072181d9f540003a0b84c700c6b0b019f540003c072181d9f54000300b940c80c6b0b019f5400032072181d9f54000260b84c900c6b0b019f5400028072181d9f'
        '540001c0b84ca00c6b0b019f540001e072181d9f54000120b84cb00c6b0b019f5400014072181d9f54000080b940cc0c6b0b019f540000a05291dd0b72b0854b6b0b015f'
        '540085a13500868814000448bd405005bd4070021e2208a31e2288a41e2020681e234c84bd4010231e2320805400166bbd407c061e20c0c752a8440b1e2701701e3020e0'
        '540015a5eb06013f54007100eb02013f540073603400eae8fc4740006e0060006e0404406e1c04c04f8190003d801c00d65f03c0bd4000201e2020085400e9a03942e008'
        '34003e485280326a72a0200a5293b8a972b023894a0901091b0a7d293942e40b34000b6b4a0b01291b0a7d293942e80b34000aeb4a0b01291b0a7d293942ec0b34000a6b'
        '4a0b01291b0a7d293942f00b340009eb4a0b01291b0a7d293942f40b3400096b4a0b01291b0a7d293942f80b340008eb4a0b01291b0a7d293942fc0b3400086b4a0b0129'
        '1b0a7d293943000b340007eb4a0b01291b0a7d293943040b3400076b4a0b01291b0a7d293943080b340006eb4a0b01291b0a7d2939430c0b3400066b4a0b01291b0a7d29'
        '3943100b340005eb4a0b01291b0a7d293943140b3400056b4a0b01291b0a7d293943180b340004eb4a0b01291b0a7d2939431c0b3400046b4a0b01291b0a7d293943200b'
        '340003eb4a0b01291b0a7d293943240b3400036b4a0b01291b0a7d293943280b340002eb4a0b01291b0a7d2939432c0b3400026b4a0b01291b0a7d293943300b340001eb'
        '4a0b01291b0a7d293943340b3400016b4a0b01291b0a7d293943380b340000eb4a0b01291b0a7d2939433c0b3400006b4a0b01291b0a7d29528d5aaa72a0c4ca6b0a013f'
        '54003181bd405002bd4070011e2108421e20c042bd4010231e232040540030abbd408c021e20c0431e2690041e24206054003005bd4084031e20206854002fa0bd405404'
        '52a882c81e2701051e2520805400010b52a883481e2701051e252080540000881e2010051f051004bd00540452a882c81e2701051e2010061f06140552a883481e270107'
        '1f061c061e2520801e26a4825400d8081e3010051f0510001e2018809101d008fd403c040d4091016e18048191022008bd4080046e0c04644d4081044f8090216e1c0444'
        '4f809080ad038001d65f03c01e2020481a9f154937001029f9400c0ab4000fea528000095280000b5280000c5293b8ad72b0238d5280326e72a0200e529d726f72acfc8f'
        '529e32f072a4b3f03942e15134000db14a0d02231b0e7c633942e54434000b644a0400631b0e7c633942e94434000ae44a0400631b0e7c633942ed4434000a644a040063'
        '1b0e7c633942f144340009e44a0400631b0e7c633942f544340009644a0400631b0e7c633942f944340008e44a0400631b0e7c633942fd44340008644a0400631b0e7c63'
        '39430144340007e44a0400631b0e7c6339430544340007644a0400631b0e7c6339430944340006e44a0400631b0e7c6339430d44340006644a0400631b0e7c6339431144'
        '340005e44a0400631b0e7c6339431544340005644a0400631b0e7c6339431944340004e44a0400631b0e7c6339431d44340004644a0400631b0e7c6339432144340003e4'
        '4a0400631b0e7c6339432544340003644a0400631b0e7c6339432944340002e44a0400631b0e7c6339432d44340002644a0400631b0e7c6339433144340001e44a040063'
        '1b0e7c6339433544340001644a0400631b0e7c6339433944340000e44a0400631b0e7c6339433d44340000644a0400631b0e7c636b0f007f540001806b10007f54005200'
        '7101423f540001213942e5517101863f540000c13942e95171017e3f1a9f1529140000025280002b7100199f540000881100058cf9400d4ab5fff1ca1e20208852000108'
        '1a9fc50837003348bd405401bd4084051e2508211e20c02152a882c81e2701051e2520205400324bbd408c011e20c02152a844081e2701051e252020540031853942e008'
        '34000d48528d8a6872ac8d28b940b8096b08013f540030a072181d3f54000c60b84b90096b08013f5400300072181d3f54000bc0b84ba0096b08013f54002f6072181d3f'
        '54000b20b84bb0096b08013f54002ec072181d3f54000a80b940bc096b08013f54002e2072181d3f540009e0b84bd0096b08013f54002d8072181d3f54000940b84be009'
        '6b08013f54002ce072181d3f540008a0b84bf0096b08013f54002c4072181d3f54000800b940c0096b08013f54002ba072181d3f54000760b84c10096b08013f54002b00'
        '72181d3f540006c0b84c20096b08013f54002a6072181d3f54000620b84c30096b08013f540029c072181d3f54000580b940c4096b08013f5400292072181d3f540004e0'
        'b84c50096b08013f5400288072181d3f54000440b84c60096b08013f540027e072181d3f540003a0b84c70096b08013f5400274072181d3f54000300b940c8096b08013f'
        '540026a072181d3f54000260b84c90096b08013f5400260072181d3f540001c0b84ca0096b08013f5400256072181d3f54000120b84cb0096b08013f540024c072181d3f'
        '54000080b940cc096b08013f540024205280030852a895e91e27012152824de972a740691e270125529374c972a758891e270126aa0003e9140000037100050854001ee0'
        'f9400d29b4001ea9f940012aeb02015f54ffff41bd405127bd4071301e3008f11e3088f01e2022281e314e101e23220054fffe4bbd405531bd4085321e320a311e20c231'
        'bd4014321e2122001e32a62854fffd4b5ea1b8f05e21da101e3038e71e2520e01e26c4e054fffc84140000f82957200c12005d0b528d2a8872ad8e886b08019f540000a1'
        '52884ca872a008e86b08017f54000340528bea0872ada9286b08019f540000a1528cec2872a00ca86b08017f54000240528bea0872ac29a86b08019f540000a1528dcd28'
        '72a00ac86b08017f5400014052800028528bea0d72ac284d6b0d019f54ff9621528d6c6c72a008ec6b0c017f54ff95a19101f008fc4740006e0060006e0404404d409100'
        '4f8190003dc020024f819041ad038400d65f03c0f940000aeb02015f54000841bd405003bd4070011e2108621e2188611e2020481e224c24bd4010211e2120805400072b'
        'bd405402bd4084011e2108421e20c045bd40142652a895e91e2701271e2720801e26a4a8540001ab5ea1b8645e21d8841e24386352824de972a740691e2701241e242060'
        '529374c972a758891e2701241e24c46054000465bd407c031e20c06352a844091e2701241e242060540003a5bd408c031e20c0631e2701241e242060540003051e202028'
        '540002c01e2140401e2020481e224c0052a885e81e2701021e2220005290000872a886c81e2701021e22a4025400a408bd40042052a886881e2701021e2208001e214022'
        '1e2020281e214c411e211800bd005400d65f03c0f9400c09eb06015f54005e81bd405001bd4070021e2208211e20c022bd4010211e21204054005dabbd407c021e20c042'
        '52a8440b1e2701631e23204054005ce5bd408c021e20c0421e2701631e23204054005c455280030b52a895ec1e27018352824dec72a7406c1e270184529374cc72a7588c'
        '1e270185aa0003ec140000037100056b54005960f9400d8cb400592cf940018deb0201bf54ffff41bd405186bd4071821e2208c71e2288c21e2020e81e274c471e2120e0'
        '54fffe4bbd405582bd4085901e3008421e20c050bd4014221e2320e01e22a60854fffd4b5ea1b8c75e21d8e71e2738c61e2420c01e25c4c054fffc84b4005729f940012b'
        'eb02017f540056c1bd405123bd4071241e2408651e2488641e2020a81e254c841e212080540055cbbd405525bd4085261e2608a51e20c0a552a895eb1e2701661e262080'
        '1e22a4a8540054ab5ea1b8645e21d8841e24386352824deb72a7406b1e2701641e242060529374cb72a7588b1e2701641e24c460540053245280030b52a895ec1e270183'
        '52824dec72a7406c1e270184529374cc72a7588c1e270185aa0903ec1400026939416c0812000508bd407c016f00e4061e3c10051e2508877100051f1e2c10051e250885'
        '1e251cc67100091f1e260ce61e2628261e2140c71e2020c81e264ce71e2728b01e2538e752a844081e2701111e3120e05290000872a883a81e2701071e27c60852a884a8'
        '1e2701071e27a60254001d892d4608011e2208421f0108211e2a10021e2220205400914df9400c09b4009109528003081e2a100152a895ea1e27014252824dea72a7406a'
        '1e270144529374ca72a7588a1e27014514000004aa0a03e97100050854000440f9400d2ab400040a2d461d261e2708e71f061cc61e2120c054008e6cf940012beb02017f'
        '54fffe81bd405126bd4071271e2708d01e2788c71e2022081e304ce71e2320e054fffd8bbd405530bd4085311e310a101e20c210bd4014311e2220e01e31a60854fffc8b'
        '5ea1b8c75e21d8e71e2738c61e2420c01e25c4c054fffbc414000459bd407c011e2140221e2020281e214c42bd408c031e2140641e2020681e234c8352a872c81e270104'
        '1e242040540089a45293b8a872b023883942e00a3400346a5280326972a020094a0801481b097d083942e40a34000b6a4a0a01081b097d083942e80a34000aea4a0a0108'
        '1b097d083942ec0a34000a6a4a0a01081b097d083942f00a340009ea4a0a01081b097d083942f40a3400096a4a0a01081b097d083942f80a340008ea4a0a01081b097d08'
        '3942fc0a3400086a4a0a01081b097d083943000a340007ea4a0a01081b097d083943040a3400076a4a0a01081b097d083943080a340006ea4a0a01081b097d0839430c0a'
        '3400066a4a0a01081b097d083943100a340005ea4a0a01081b097d083943140a3400056a4a0a01081b097d083943180a340004ea4a0a01081b097d0839431c0a3400046a'
        '4a0a01081b097d083943200a340003ea4a0a01081b097d083943240a3400036a4a0a01081b097d083943280a340002ea4a0a01081b097d0839432c0a3400026a4a0a0108'
        '1b097d083943300a340001ea4a0a01081b097d083943340a3400016a4a0a01081b097d083943380a340000ea4a0a01081b097d0839433c0a3400006a4a0a01081b097d08'
        '528000295280d88a72a00aca6b0a011f540011ad528af54a72aab1ca6b0a011f54001e8d529d09ca72aefbea6b0a011f540022cd529d09ea72aefbea6b0a011f529d3c4a'
        '72af1bea7a4a1104529d6eaa72af3bea140001121e20204854007a205ea1b8a15e21d8211e2138a152824de872a740681e2701031e232020529374c872a758881e270103'
        '1e23c420540078a41e2028001e2140411e2020481e224c211e2118001e2028a014000045bd405400bd4084031e2308001e20c000bd40142352a895e81e2701061e262080'
        '1e23a4085400042a1e2020485288000872a894281e2701001e201482540005c9140003ad3400076bbd407c011e20c02552a882c91e2701261e2620a054ffaf4b140000f9'
        '1e2428001e2418001e2140a31e2020c81e25cc631e2328c31e200842bd007002fc4740020f809042fc0740021e2e10021e2038401e2138621f020400bd007c00d65f03c0'
        '5288000872a894281e2701001e202080540071e81e202048540071a05ea1b8a05e21d8001e2038a052824de872a740681e2701031e232000529374c872a758881e270103'
        '1e23c4005400702552a894081e2701001e2008201e2140411e2020481e224c211e2118001e2c10011e2128001e25c00052a750081e2701011e212800bd005000d65f03c0'
        '7100013f520001091a9f05293707a849bd408c051e2140a61e2020a81e254cc552a870e91e2701261e2620a0540000ebbd407c061e20c0c752a869091e2701301e3020e0'
        '54ff814a52a870e91e2701211e2120a054ffa605bd407c011e20c02552a8818917ffffb0529802aa72b866ca6b0a011f54000e4c5283e84a72b3886a6b0a011f54000fcc'
        '529769ca72b0032a6b0a011f529716ca72b2df4a140000891e2010011f0110001e2418001e200841bd007001fc4740010f809020fc074000d65f03c05286e04b72b3788b'
        '6b0b015f529feb6b72acf98b7a4b11441a8813e8360002c8bd407c051e20c0a552a844081e2701061e2620a0540002055298000872a893c81e2701051e25208052880008'
        '72a894281e2701051e25a482540000e81e220820bd007000fc4740000f819000fc074000d65f03c05284f96872a8b5486b08015f540001cc5293342872b721a86b08015f'
        '54000520529dd22872bc55a86b08015f540004a0528f8aa872a144286b08015f54000420140003135284f98872a8b5486b08015f54001580528ac30872aa91c86b08015f'
        '54000300528cf2e872ab51e86b08015f540060e11e202048540060a05288000872a897481e2701011e2120805298000872a897881e2701011e21a48254005f881e202800'
        '1e2140411e2020481e224c211e2118001e202860bd005000d65f03c0bd407c011e20c02252a87f481e2701031e23204054005dcb14000041529ea18a72a2b0ca6b0a011f'
        '5400022c5280d8aa72a00aca6b0a011f529b93aa72a0c94a140000225297032a72bc2c6a6b0a011f5400026c529802ca72b866ca6b0a011f5294654a72ba16ea14000018'
        '529ea1aa72a2b0ca6b0a011f528a714a72a8096a140000125283e86a72b3886a6b0a011f529b354a72b4788a1400000c5297034a72bc2c6a6b0a011f529fab6a72bd768a'
        '14000006528af56a72aab1ca6b0a011f529cd78a72aedbea7a4a1104540003417100013f1a9f17ea52a862cb1e2701641e24206052a8790b1e2701631e23a4481a9fb7eb'
        '529504ec72bd0f4c6b0c011f5294d28c72bcef4c7a4c11041a9f17e86a0a017f1a891108340055a81e2140021e2020281e22cc001e202820bd007c00d65f03c052a87549'
        '1e2701241e24204052a870491e2701241e24a4685400014a52a87f491e2701241e24204052a866891e2701241e24a4685400006a5280000917ffffd852800029529f81ea'
        '72a674aa6b0a011f5400020d5285c4ea72aaef4a6b0a011f540003cd5285c50a72aaef4a6b0a011f54fff9605282510a72ae47aa6b0a011f54fff8e0528add2a72affcaa'
        '1400001952811b8a72bcc94a6b0a011f5400010c528fbe0a72b5042a6b0a011f54fff780528ff06a72b5242a1400000e52811baa72bcc94a6b0a011f54fff6a05291e34a'
        '72a08eaa14000007529f820a72a674aa6b0a011f54fff5c0529e56aa72aac18a6b0a011f54fff5405281584972b113e96b09011f1a9f17e917ffffa5eb06013f54004c41'
        '1e20204854004c005288000872a897481e2701011e21208054004b6b5ea1b8615e21d8211e21386152824de872a740681e2701041e242020540000cd529374c872a75888'
        '1e2701041e242020540049c41e2028001e2140411e2020481e224c211e2118001e20286017fffece7100056b54000380f9400d8cb400034cf940018deb0201bf54ffff41'
        'bd405186bd4071871e2708d01e2788c71e2022081e304ce71e2120e054fffe4bbd405590bd4085911e310a101e20c2101e2320e01e22a60854fffd6b5ea1b8c75e21d8e7'
        '1e2738c61e2420c01e25c4c054fffca41400000bbd405401bd4084021e2208231e2288241e2020681e234c8352a880eb1e2701641e242060540016eabd405402bd408401'
        '1e2108461e2188421e2020c81e264c42eb06015ff940140b9100800cfa431144fa4c1160fa440144fa421144fa4511441a9f17ed1e2020281a9f15ad3600064dbd405004'
        'bd4070031e2308871e2388841e2020e81e274c90bd4010251e2522005400024bbd407c041e20c08452a8440e1e2701d11e31208054000185bd408c041e20c0911e2701d2'
        '1e32222052a880ee1e2701d11e3144485400008bbd4018311e31204054000b0937003d8d1e252200540037a5bd408c041e20c0911e2690121e32222052a882ca1e270151'
        '1e3144485290000a72a886ca1e2701511e31a4425400362834002008528d8a6a72ac8d2ab940b80b6b0a017f540012c152800a68140001a92957200f12005d0e528d2a88'
        '72ad8e886b0801ff540000a152884ca872a008e86b0801df54000340528bea0872ada9286b0801ff540000a1528cec2872a00ca86b0801df54000240528bea0872ac29a8'
        '6b0801ff540000a1528dcd2872a00ac86b0801df5400014012001de8528bea1072ac28506b1001ff54fff621528d6c6f72a008ef6b0f01df54fff5a1bd4004202d4e0c02'
        '1e220800bd007000bd4004201e230800bd007400bd4004202d4f0c021e220800bd007800bd4004201e230800bd007c00bd400420bd4080021e220800bd008000bd400420'
        '1e210800bd008400bd4004202d5108011e210800bd008800bd4004201e220800bd008c00d65f03c0eb05015f54003360eb02015f54003320eb04015f540032e0eb03015f'
        '540032a0eb0c017f540032615280030852a895e91e27012352824de972a740691e270126529374c972a758891e270127aa0003e9140000037100050854001be0f9400d29'
        'b4001ba9f940012aeb02015f54ffff41bd405130bd4071311e310a121e318a111e2022481e324e311e25222054fffe4bbd405532bd4085331e330a521e20c252bd401433'
        '1e2322201e33a64854fffd4b5ea1ba115e21da311e313a101e2622001e27c60054fffc841400016abd4014241e2010051f0510041e2020481e24146054002c855ea1b823'
        '5e21d8631e23382352824de872a740681e2701041e242060529374c872a758881e2701041e24c46054002b041e2028001e2140431e2020481e224c621e2218001e202820'
        '1e2c10011e2128001e25c00052a750081e2701011e212800bd005400d65f03c012001d6872181d7f54000c60b84b900b6b0a017f5400220072181d7f54000bc0b84ba00b'
        '6b0a017f5400216072181d7f54000b20b84bb00b6b0a017f540020c072181d7f54000a80b940bc0b6b0a017f5400202072181d7f540009e0b84bd00b6b0a017f54001f80'
        '72181d7f54000940b84be00b6b0a017f54001ee072181d7f540008a0b84bf00b6b0a017f54001e4072181d7f54000800b940c00b6b0a017f54001da072181d7f54000760'
        'b84c100b6b0a017f54001d0072181d7f540006c0b84c200b6b0a017f54001c6072181d7f54000620b84c300b6b0a017f54001bc072181d7f54000580b940c40b6b0a017f'
        '54001b2072181d7f540004e0b84c500b6b0a017f54001a8072181d7f54000440b84c600b6b0a017f540019e072181d7f540003a0b84c700b6b0a017f5400194072181d7f'
        '54000300b940c80b6b0a017f540018a072181d7f54000260b84c900b6b0a017f5400180072181d7f540001c0b84ca00b6b0a017f5400176072181d7f54000120b84cb00b'
        '6b0a017f540016c072181d7f54000080b940cc0b6b0a017f540016205280030a52a895eb1e27017152824deb72a7406b1e270172529374cb72a7588b1e270173aa0003eb'
        '140000037100054a540003a0f9400d6bb400036bf940016ceb02019f54ffff41bd405174bd4071751e350a961e358a951e2022c81e364eb51e2522a054fffe4bbd405576'
        'bd4085771e370ad61e20c2d6bd4014371e3122a01e37a6c854fffd4b5ea1ba955e21dab51e353a941e3222801e33c68054fffc8414000088bd407c111e2142321e202228'
        '1e314e521e2c10131e330a131e322a725290000a72a883aa1e2701531e33224054000f0b34004808528848ca72ac298ab940b80b6b0a017f540001a1528008c814000070'
        '52a886881e2701031e232040540000a51e2010031f0308001e221800140002b3bd400420140002b112001d6872181d7f54004580b84b900b6b0a017f54000c0072181d7f'
        '540044e0b84ba00b6b0a017f54000b6072181d7f54004440b84bb00b6b0a017f54000ac072181d7f540043a0b940bc0b6b0a017f54000a2072181d7f54004300b84bd00b'
        '6b0a017f5400098072181d7f54004260b84be00b6b0a017f540008e072181d7f540041c0b84bf00b6b0a017f5400084072181d7f54004120b940c00b6b0a017f540007a0'
        '72181d7f54004080b84c100b6b0a017f5400070072181d7f54003fe0b84c200b6b0a017f5400066072181d7f54003f40b84c300b6b0a017f540005c072181d7f54003ea0'
        'b940c40b6b0a017f5400052072181d7f54003e00b84c500b6b0a017f5400048072181d7f54003d60b84c600b6b0a017f540003e072181d7f54003cc0b84c700b6b0a017f'
        '5400034072181d7f54003c20b940c80b6b0a017f540002a072181d7f54003b80b84c900b6b0a017f5400020072181d7f54003ae0b84ca00b6b0a017f5400016072181d7f'
        '54003a40b84cb00b6b0a017f540000c072181d7f540039a0b940cc0b6b0a017f5400394152a885ea1e2701521e3220405400372a1e2522005400058bbd407c031e20c063'
        '52a8440a1e2701441e2420601e2701431e23444452a880ea1e2701431e23c4405400042539416c0a53020d4abd408c036f00e4101e2c10041e2408447100055f1e3c1011'
        '1e3108511e311e107100095f1e300c901e3028701e2142111e2022081e304e311e31289152a872ca1e2701521e32222052a8774a1e2701521e32a622540001281e20c071'
        'bd4008321e32222054002aa452a8590a1e2701511e31204054002a2c2d4608011e2208421f0108221e2a10011e212040fa40c92454000041d65f03c01e20c0e21e20c0c3'
        '52a8590a1e2701441e2420601e2594481a9fb7ea5280030b52a895ec1e270182529374cc72a7588c1e27018352824dec72a7406c1e27018414000004aa0c03e97100056b'
        '54000480f9400d2cb400044c2d461d261e2708e71f061cc61e2120c054fffcacf940012deb0201bf54fffe81bd405126bd4071271e2708d01e2788c71e2022081e304ce7'
        '1e2520e054fffd8bbd405530bd4085311e310a101e20c210bd4014311e2220e01e31a60854fffc8b5ea1b8c75e21d8e71e2738c61e2320c01e2444c41a9fd7e92a0a0129'
        '3707fb8917ffffc9bd408c011e2140221e2020281e214c42bd4008231e2320405400aaaabd400c231e2320407a40a904540010613942e00834fff788bd407c0252803269'
        '72a020095293b8aa72b0238a4a0a01081b097d083942e40a34000b6a4a0a01081b097d083942e80a34000aea4a0a01081b097d083942ec0a34000a6a4a0a01081b097d08'
        '3942f00a340009ea4a0a01081b097d083942f40a3400096a4a0a01081b097d083942f80a340008ea4a0a01081b097d083942fc0a3400086a4a0a01081b097d083943000a'
        '340007ea4a0a01081b097d083943040a3400076a4a0a01081b097d083943080a340006ea4a0a01081b097d0839430c0a3400066a4a0a01081b097d083943100a340005ea'
        '4a0a01081b097d083943140a3400056a4a0a01081b097d083943180a340004ea4a0a01081b097d0839431c0a3400046a4a0a01081b097d083943200a340003ea4a0a0108'
        '1b097d083943240a3400036a4a0a01081b097d083943280a340002ea4a0a01081b097d0839432c0a3400026a4a0a01081b097d083943300a340001ea4a0a01081b097d08'
        '3943340a3400016a4a0a01081b097d083943380a340000ea4a0a01081b097d0839433c0a3400006a4a0a01081b097d085280d88972a00ac96b09011f5400164c5280dda9'
        '72b811a96b09011f54002eec5293fe4972b558c96b09011f5400380c529781a972b2b2c96b09011f5400436c529948a972b156e96b09011f540058ac5298e40972b116e9'
        '6b09011f540086a052897d2972b139c96b09011f54004360140004d55280326972a020095293b8aa72b0238a4a0a01081b097d083942e40a34000b6a4a0a01081b097d08'
        '3942e80a34000aea4a0a01081b097d083942ec0a34000a6a4a0a01081b097d083942f00a340009ea4a0a01081b097d083942f40a3400096a4a0a01081b097d083942f80a'
        '340008ea4a0a01081b097d083942fc0a3400086a4a0a01081b097d083943000a340007ea4a0a01081b097d083943040a3400076a4a0a01081b097d083943080a340006ea'
        '4a0a01081b097d0839430c0a3400066a4a0a01081b097d083943100a340005ea4a0a01081b097d083943140a3400056a4a0a01081b097d083943180a340004ea4a0a0108'
        '1b097d0839431c0a3400046a4a0a01081b097d083943200a340003ea4a0a01081b097d083943240a3400036a4a0a01081b097d083943280a340002ea4a0a01081b097d08'
        '39432c0a3400026a4a0a01081b097d083943300a340001ea4a0a01081b097d083943340a3400016a4a0a01081b097d083943380a340000ea4a0a01081b097d0839433c0a'
        '3400006a4a0a01081b097d08529fab4972bd76896b09011f5400020d528af54972aab1c96b09011f54000b0c529f81e972a674a96b09011f5400262c529fab6972bd7689'
        '6b09011f54008ba05280d8a972a00ac914000137529802a972b866c96b09011f54001bcd5294d26972bcef496b09011f5400236c529802c972b866c96b09011f540089c0'
        '5297034972bc2c69140001281e2228001e2218001e2140821e2022081e24cc421e222a02bd4080041e240804bd0080041e210801bd008401bd4088011e210801bd008801'
        '1e2e10011e2038201e2338411f010c00bd008c00d65f03c05286666972a762496b09011f54001cec5288320972a322a96b09011f5400242c528fee6972a1daa96b09011f'
        '540032ac52887e2972a10ae96b09011f5400456c5280d8a972a00ac96b09011f540070c05291e34972a08ea96b09011f540084a152b870081e2701031e2328231e20c063'
        '1e2110041e24206054ffd0a55298000872b880281e2701031e23204054ffd00d5288000872b880081400031a528000091400000d529d09c972aefbe96b09011f54001c2c'
        '528af56972aab1c96b09011f540080c0529cd78972aedbe9140000e05280002952a8868a1e2701451e252040540000a51e2010051f0508001e22180014000002bd400420'
        '37000d6934000ee8528d892872aead88b940b8096b08013f54000ca072181d3f54000e00b84b90096b08013f54000c0072181d3f54000d60b84ba0096b08013f54000b60'
        '72181d3f54000cc0b84bb0096b08013f54000ac072181d3f54000c20b940bc096b08013f54000a2072181d3f54000b80b84bd0096b08013f5400098072181d3f54000ae0'
        'b84be0096b08013f540008e072181d3f54000a40b84bf0096b08013f5400084072181d3f540009a0b940c0096b08013f540007a072181d3f54000900b84c10096b08013f'
        '5400070072181d3f54000860b84c20096b08013f5400066072181d3f540007c0b84c30096b08013f540005c072181d3f54000720b940c4096b08013f5400052072181d3f'
        '54000680b84c50096b08013f5400048072181d3f540005e0b84c60096b08013f540003e072181d3f54000540b84c70096b08013f5400034072181d3f540004a0b940c809'
        '6b08013f540002a072181d3f54000400b84c90096b08013f5400020072181d3f54000360b84ca0096b08013f5400016072181d3f540002c0b84cb0096b08013f540000c0'
        '72181d3f54000220b940cc096b08013f540001c1fc4740026e0260026e0404626e1c062291022008bd4080036e0c04234d4081034f8090416e1c04834f809060ad038001'
        'd65f03c091022008bd4080026e0c04224d4081026e1c04824f8090403d802000d65f03c0529716c972b2df496b09011f54006ea05283e86972b388696b09011f54006e20'
        '5280ddc972b811a91400004b5282970972baeb096b09011f54000f6c5281ffe972ba8b096b09011f54001d6c528b546972b898e96b09011f54002e0c5280ddc972b811a9'
        '6b09011f540058605281102972b831a96b09011f54006c0152a870481e2701031e2328231e20c0631e2110041e24206054ffb80552a878a81e2701031e23204054ffb78d'
        '52a8790814000257529d344972aa47696b09011f54000eec5291624972a821496b09011f54001c6c5286fd8972a7c2496b09011f54002c8c5286668972a762496b09011f'
        '54005220528d194972a7c2296b09011f54002c801400033e5294d28972bcef496b09011f54006680529504e972bd0f491400000e529f820972a674a96b09011f540065a0'
        '52910ec972a7428914000007529d09e972aefbe96b09011f540064c0529d6ea972af3be96b09011f5400644017fffdd1529e914972b63e096b09011f5400190c52941fe9'
        '72b5f3096b09011f54002a6c5293fe6972b558c96b09011f540053205285450972b596a96b09011f540062e152a870481400024d529e9e4972a5bbc96b09011f54001a0c'
        '5289148972a4d0c96b09011f5400294c5288322972a322a96b09011f54005280529c4e4972a3cf696b09011f540060a152a86fc81e2701031e2328231e20c0631e211004'
        '1e24206054ffaca55290000872a873481e2701031e23204054ffac0d5290000872a873a8140001fa52866f4972bd93496b09011f540017ec5283f3c972bc10696b09011f'
        '5400282c5282972972baeb096b09011f540050005282fbe972bb2b096b09011f54005cc152a86fe81e2701031e2328231e20c0631e2110041e24206054ffa8c552a84c88'
        '1e2701031e23204054ffa84d52a84f88140001dd52934e0972ab87e96b09011f540015ec5284c32972aa68c96b09011f5400276c529d346972aa47696b09011f54003a60'
        '528490e972aa48c96b09011f54004000140002c85294dae972b516696b09011f5400288c529781c972b2b2c96b09011f54003ca05282a98972b4cb696b09011f54005781'
        '52b86e081e2701031e2328231e20c0641e2110031e232080540001655290000872a87b081e2701041e242040540000cd5290000872a87b681e2701041e242040540054a4'
        '52b86f481e2701041e2428241e20c0841e23208054ffa1855290000872a879e81e2701031e23204054ffa0ed5290000872a87a48140001a15290532972a21aa96b09011f'
        '5400260c528fee8972a1daa96b09011f540045a0529020e972a1faa96b09011f5400522152a86d681e2701031e2328231e20c0631e2110041e24206054ff9e2552900008'
        '72a871881e2701031e23204054ff9d8d5290000872a871e814000186528264a972bacb096b09011f5400258c5282000972ba8b096b09011f540043e05282326972baab09'
        '6b09011f54004ec152a86fe81e2701031e2328231e20c0631e2110041e24206054ff9ac552b84f881e2701031e23204054ff9a4d52b84c881400016d5298f52972a92869'
        '6b09011f5400254c5291626972a821496b09011f54003460529a644972a852a96b09011f540017001400025c5282c6e972b737c96b09011f540028ec529e916972b63e09'
        '6b09011f540040805293342972b721a96b09011f54004a0152a86f681e2701031e2328231e20c0631e2110041e24206054ff960552a880881e2701031e23204054ff958d'
        '5290000872a880a81400014652883b2972a699c96b09011f540028cc529e9e6972a5bbc96b09011f54002f80529f820972a674a96b09011f540046c11e3610031400016d'
        '529eb74972bdd2696b09011f5400298c52866f6972bd93496b09011f54002780529e850972bdb2696b09011f54002be014000227529bbf2972ad3b496b09011f54002a4c'
        '52934e2972ab87e96b09011f540024a0528680e972ac22096b09011f540022401400021a529948c972b156e96b09011f54003a4052997b2972b176e96b09011f54004241'
        '52b86e281e2701031e2328231e20c0631e2110041e24206054ff8e455288000872a882081e2701031e23204054ff8dad5298000872a882281400010752887e4972a10ae9'
        '6b09011f54002480528f8aa972a144296b09011f54003f6152a86f681400006c528b548972b898e96b09011f5400234052956d4972b922296b09011f54003e2152a86f68'
        '1e2701031e2328231e20c0631e2110041e24206054ff8a2552b849881e2701031e23204054ff89ad52b84688140000e85286fda972a7c2496b09011f540025c0528d4ba9'
        '72a7e2296b09011f54003b8152a86d681e2701031e2328231e20c0631e2110041e24206054ff87855290000872b871881e2701031e23204054ff86ed5290000872b87128'
        '140000d15294200972b5f3096b09011f540021605294526972b613096b09011f54001780140001c4528914a972a4d0c96b09011f54001ca05282a86972a506496b09011f'
        '540037816f00e4031e2328231e2140641e2020281e234c831e2110041e2420605290000872a87b481e2701031e2344445290000872a87ba8140001a55283f3e972bc1069'
        '6b09011f54002e60529d644972bcbca96b09011f540034c152a86f481e2701031e2328231e20c0631e2110041e24206054ff80c55290000872a87dc81e2701031e232040'
        '54ff802d5290000872a87e281400009b5284c34972aa68c96b09011f54001700528ac30972aa91c96b09011f540031e152a86b081e2701031e2328231e20c0631e211004'
        '1e24206054ff7de552b883281e2701031e23204054ff7d6d5290000872b882e8140000855294db0972b516696b09011f540014405293cc0972b538c96b09011f54002f21'
        '52a86d681e2701031e2328231e20c0631e2110041e24206054ff7b255290000872a871281e2701031e23204054ff7a8d5290000872a871881400006e5290534972a21aa9'
        '6b09011f54002740529085a972a23aa96b09011f54002c4152a86d681e2701031e2328231e20c0631e2110041e24206054ff78455290000872b871e81e2701031e232040'
        '54ff77ad5290000872b8718814000057528264c972bacb096b09011f54002600528bfa0972bade296b09011f5400296152a86a881e2701031e2328231e20c0631e211004'
        '1e24206054ff75655290000872a87aa81e2701031e23204054ff74cd5290000872a87b08140000405298f54972a928696b09011f5400246052845e8972aa28c96b09011f'
        '5400268152a870481e2701031e2328231e20c0651e20c0431e2110041e2420a0540000651e2420605400248452a865c81e2701051e2528251e20c0a51e2420a054000125'
        '52b864081e2701041e242040540000ad52b863481e2701041e242040540022c452b86f281e2701021e2228221e20c0441e2110021e22208054ff6f851e222060540021a4'
        '17fffb795282c70972b737c96b09011f540002805282c04972b757a96b09011f5400214152b86f681e2701031e2328231e20c0631e2110041e24206054ff6d4552900008'
        '72b880a81e2701031e23204054ff6cad52b880881e2701031400003a1e3610031400002052883b4972a699c96b09011f540003405284cd0972a6c7e96b09011f54001e21'
        '6f00e4031e2328231e2140641e2020281e234c831e2110041e24206052b850c81e2701031e23444452b84e88140000dc529eb76972bdd2696b09011f540000c0529ee9c9'
        '72bdf2696b09011f54000280140000dc52a86d681e2701031e2328231e20c0631e20c0421e2110041e2420601e24444054ff6745140000cc529bbf4972ad3b496b09011f'
        '54000200529abc8972ae76e96b09011f5400194152a86d681e2701031e2328231e20c0641e2110031e23208054ff65451e20c0421e2320405400174417fffb2652b86f68'
        '1e2701031e2328231e20c0631e2110041e2420605290000872b880a81e2701031e23444452b88088140000aa52b86cc81e2701031e2328231e20c0631e2110041e242060'
        '5290000872a87ce81e2701031e2344445290000872a87d481400009d52b86ac81400006152b86b8817ffffc852a871081e2701031e2328231e20c0641e2110031e232080'
        '52b870a81e2701041e24444452b870481e2701041e24c440540011e452a86d881e2701041e2428241e20c0841e232080540001655290000872b870681e2701031e232040'
        '540000cd5290000872b870081e2701031e23204054000fe452a86b8817ffffbb52a86d681e2701031e2328231e20c0631e2110041e2420605290000872a871281e270103'
        '1e2344445290000872a871881400006d52a86f681e2701031e2328231e20c0631e2110041e24206052a867c81e2701031e23444452a868881400006252a86fe817ffff8f'
        '52a86d681e2701031e2328231e20c0631e2110041e2420605290000872b871e81e2701031e2344445290000872b871881400005352a86fe81e2701031e2328231e20c063'
        '1e2110041e24206052b840881e2701031e2344441e3770031400004952a86f681e2701031e2328231e20c0631e2110041e24206052a880881e2701031e23444452900008'
        '72a880a81400003c52b870c81e2701031e2328231e20c0631e2110041e2420605288000872a882081e2701031e2344445298000872a882281400002f52a86f681e270103'
        '1e2328231e20c0631e2110041e24206052b868881e2701031e23444452b867c81400002452a86d681e2701031e2328231e20c0631e2110041e2420605290000872a87188'
        '1e2701031e2344445290000872a871e81400001752a86fe81e2701031e2328231e20c0631e2110041e2420601e2770031e23444452a840881400000d52b86ba81e270103'
        '1e2328231e20c0631e2110041e2420605290000872a879081e2701031e2344445290000872a879681e2701031e23c44054ff4dc51e2140021e2020281e22cc001e202820'
        'bd008c00d65f03c0528c226972bef4496b09011f540002cd528b8d0972a830096b09011f5400072d529aeec972ae96e96b09011f54000f6d529b812972afc2496b09011f'
        '5400126c529aeee972ae96e96b09011f54ff9ae05290dfa972af54a96b09011f54ff9a6017fffa4f529336c972b714896b09011f5400024c529022a972b544296b09011f'
        '5400062c5293042972b00d496b09011f54ffe260528fbe0972b504296b09011f54ffe1e0528ff06972b524296b09011f54ffe16017fffa3a529237a972b7eb896b09011f'
        '5400076c529336e972b714896b09011f540010605289460972b714e96b09011f54000e40528299a972b749696b09011f54ff454152a86ca817fffef95294866972a1acc9'
        '6b09011f540006cc528c228972bef4496b09011f54000980529fc50972a03c296b09011f54ffdd80529776e972a069e96b09011f54ffd50017fffa17529022c972b54429'
        '6b09011f540001205290878972b584296b09011f540000a05290b9e972b5a4296b09011f54ff416152a86b881e2701031e2328231e20c0631e2110041e24206054ff4085'
        '5290000872b87ba81e2701031e23204054ff3fed5290000872b87b4817fffe99529237c972b7eb896b09011f540004805291656972ba9e296b09011f54ff8ee0529c6ca9'
        '72be1c296b09011f54ffd80017fff9ef5294868972a1acc96b09011f540002e05291c60972a42fa96b09011f54000560528a2c8972a750096b09011f54ff8cc017fff9e2'
        '528b8d2972a830096b09011f54ff8c205284f98972a8b5496b09011f54ffcd405297402972a9d2296b09011f54ff8b2017fff9d552a86b881e2701031e2328231e20c063'
        '1e2110041e24206054ff39c55288000872b882a81e2701031e23204054ff392d5298000872b8826817fffe63529b814972afc2496b09011f540000c05292d1c972afed49'
        '6b09011f54ffd1c017fff9bd52a865c81e2701031e2328231e20c0631e2110041e24206054ff36c552b86f681e2701031e23204054ff364d52b86ea817fffe4d52b86ea8'
        '17fffe7fbd4020211e202028540017c0bd4024205280030852a895e91e27012352824de972a740691e270124529374c972a758891e270125aa0003e91400000371000508'
        '54001400f9400d29b40013c9f940012aeb02015f54ffff41bd405126bd4071221e2208c71e2288c21e2020e81e274c47bd4010221e2220e054fffe2bbd405530bd408531'
        '1e310a101e20c210bd4014311e2320e01e31a60854fffd2b5ea1b8c75e21d8e71e2738c61e2420c01e25c4c054fffc643942e008340012a85280326972a020095293b8aa'
        '72b0238a4a0a01081b097d083942e40a34000b6a4a0a01081b097d083942e80a34000aea4a0a01081b097d083942ec0a34000a6a4a0a01081b097d083942f00a340009ea'
        '4a0a01081b097d083942f40a3400096a4a0a01081b097d083942f80a340008ea4a0a01081b097d083942fc0a3400086a4a0a01081b097d083943000a340007ea4a0a0108'
        '1b097d083943040a3400076a4a0a01081b097d083943080a340006ea4a0a01081b097d0839430c0a3400066a4a0a01081b097d083943100a340005ea4a0a01081b097d08'
        '3943140a3400056a4a0a01081b097d083943180a340004ea4a0a01081b097d0839431c0a3400046a4a0a01081b097d083943200a340003ea4a0a01081b097d083943240a'
        '3400036a4a0a01081b097d083943280a340002ea4a0a01081b097d0839432c0a3400026a4a0a01081b097d083943300a340001ea4a0a01081b097d083943340a3400016a'
        '4a0a01081b097d083943380a340000ea4a0a01081b097d0839433c0a3400006a4a0a01081b097d085280b6c972bc89496b09011f54000e4d5280b6e972bc89496b09011f'
        '54000ec05280e94972bca9496b09011f54000e4052811ba972bcc9496b09011f54000461bd4050005288000872a897481e2701021e222000540003ab5298000872a89788'
        '1e2701021e222000540003081e2010021f020020bd005000d65f03c0bd405001bd4010221e3e10031f000c431e2220201e23a420540001a5bd4030021e20c04252a84408'
        '1e2701031e232040540000e51e210800bd005000d65f03c0bd4000201e20200854000041d65f03c0bd405001bd4010201e20202054ffff84bd400421bd405402bd401423'
        '1e3e10041f0110641e2320401e24544054fffe8abd4030041e20c08452a844081e2701051e25208054fffdcabd4034041e20c0841e2701051e25208054fffd2a52800308'
        '52a895e91e27012452824de972a740691e270125529374c972a758891e270126aa0003e9140000037100050854000380f9400d29b4000349f940012aeb02015f54ffff41'
        'bd405127bd4071301e3008f11e3088f01e2022281e314e101e20220054fffe4bbd405531bd4085321e320a311e20c2311e2422001e23a62854fffd6b5ea1b8f05e21da10'
        '1e3038e71e2520e01e26c4e054fffca417ffffc11e220820bd005400d65f03c05280522972bc49496b09011f540000a05280848972bc69496b09011f54fff6c1bd405001'
        '1e22202054fff66b1e3e10031f000c421e22202054fff52417ffffae'
    )
    DUO_SIZE = 0x3c94   # duo_size's offset in ANCHOR_WORDS
    anchor_code = here(); hx = ''.join(ANCHOR_WORDS)
    for i in range(0, len(hx), 8):
        emit(int(hx[i:i + 8], 16))
    def vt(r, off): emit(ADRP(r, here(), off)); emit(ADDI(r, r, off & 0xfff))   # x<r> = main + off (a vtable)
    # x0-x17 and the caller-saved vector registers are free at main+0x27ae0 (the flags are loaded next; x19 = the pane, x20 / x21 the arguments; x30 saved at entry)
    fs_site(0x27ae0, '68624139')
    start = here(); emit(0xaa1303e0); emit(ADRP(1, here(), FS_STATE_OFF)); emit(0x91020021)   # mov x0,x19; x1 = state + 0x80
    vt(2, 0x1d0e788); vt(3, 0x1d0d7a8); vt(4, 0x1d0cec8); vt(5, 0x1d0de38); vt(6, 0x1d0ea58)   # the cut-out pane's, the capture panes', the bounding pane's and the window's vtables
    emit(B(here(), anchor_code) | 0x80000000); emit(0x39416268); emit(B(here(), 0x27ae4))   # bl duo_calc; ldrb w8,[x19,#0x58]; back
    fs_put(0x27ae0, [B(0x27ae0, start)], 'Pane::Calculate: a HUD widget at the edge moved to the taller screen\'s edge with its children, full-screen backgrounds stretched (duo_anchor.c)')
    # The two capture panes size their texture as their size x the framebuffer / the layout's own size (main+0xf5a0dc), and a capture of the screen behind it copies
    # the rect centred at half the layout's height (main+0xf5a4b8): both read the layout file's 1280x720, so on the taller screen a 720-unit capture copied its middle
    # band into a texture of the whole screen's rows, and one made as tall as the screen copied a rect 88 units too high (Mac, a Master Mode save: the inventory's title
    # bar brighter on the right, its bottom bar black, the weapon wheel's screenshot over the live HUD). Both take the screen's layout height (state +0x50) instead of a
    # shorter one while the screen ratio is on (+0x58). x16 is free at both; s16 / s17 and s20 / s21 are unused there. The other capture class's copy of the same code
    # (main+0xf66118 the texture, main+0xf66334 the copied rect; x16, s20 and s21 unused in it) is the dialog box's blurred backing: with 720 its rect stood 88 below
    # the box, so the copy's lower quarter read past the screen's bottom edge, black through the clamp-to-border sampler (an iPhone Duo: a dark band across an NPC's
    # dialog box from the 720 space's bottom edge down; on the Mac the copy's centre moved from v 0.9587 to 0.8605, the box's own, and the band went)
    # On a wider screen the same holds for the width (state +0x6c, the float layout width; 0 on a taller screen, so nothing changes there): the four words after each
    # height part take the layout width instead of the file's narrower 1280 (ldr s',[x16,#0x6c]; fcmp width,s'; b.ge back; fmov width,s'), and the second class's
    # texture width, loaded on its own (main+0xf660fc), has its own site. With the file's 1280 a capture of the screen behind a menu copied a rect centred 216 units
    # left of the wider screen's centre (Mac, 2.37: the inventory's blurred background ended at the 16:9 middle's edges and its side panel showed a strip of the scene)
    for site, orig, words in ((0xf5a0dc, '2211452d', (0xbd405a10, 0x1e202208, 0x540000a0, 0xbd405211, 0x1e312080, 0x5400004a, 0x1e204224,     # s4 = the height
                                                      0xbd406e11, 0x1e312040, 0x5400004a, 0x1e204222)),                                    # s2 = the width
                              (0xf5a4b8, '6006452d', (0xbd405a14, 0x1e202288, 0x540000a0, 0xbd405215, 0x1e352020, 0x5400004a, 0x1e2042a1,     # s1 = the height
                                                      0xbd406e15, 0x1e352000, 0x5400004a, 0x1e2042a0)),                                    # s0 = the width
                              (0xf66118, '812f40bd', (0xbd405a14, 0x1e202288, 0x540000a0, 0xbd405215, 0x1e352020, 0x5400004a, 0x1e2042a1)),    # s1 = the height
                              (0xf660fc, '812b40bd', (0xbd406e14, 0x1e342020, 0x5400004a, 0x1e204281)),                                    # s1 = the width
                              (0xf66334, '8007452d', (0xbd405a14, 0x1e202288, 0x540000a0, 0xbd405215, 0x1e352020, 0x5400004a, 0x1e2042a1,     # s1 = the height
                                                      0xbd406e15, 0x1e352000, 0x5400004a, 0x1e2042a0))):                                   # s0 = the width
        fs_site(site, orig)
        start = here()
        emit(struct.unpack('<I', bytes.fromhex(orig))[0]); emit(ADRP(16, here(), FS_STATE_OFF))
        for w in words:   # ldr s,[x16,#0x58]; fcmp s,#0.0; b.eq back; ldr s',[x16,#0x50]; fcmp height,s'; b.ge back; fmov height,s'
            emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], 'capture: the screen\'s layout height instead of the layout file\'s 720 (texture size, copied rect)')
    # the capture panes' Calculate, at entry (x0 = the pane, x1-x3 the arguments, kept on the stack around the call)
    for site, orig, cls in ((0xf60cc0, '08604139', 0), (0xf59b2c, '086c4339', 1)):
        fs_site(site, orig)
        start = here()
        for w in (0xa9bd7bfd, 0xa90107e0, 0xa9020fe2, 0x52800003 | cls << 5):   # stp x29,x30,[sp,#-0x30]!; stp x0,x1,[sp,#0x10]; stp x2,x3,[sp,#0x20]; mov w3,#cls
            emit(w)
        emit(ADRP(1, here(), FS_STATE_OFF)); emit(0x91020021); vt(2, 0x1d0e788); emit(B(here(), anchor_code + DUO_SIZE) | 0x80000000)   # bl duo_size
        for w in (0xa9420fe2, 0xa94107e0, 0xa8c37bfd, struct.unpack('<I', bytes.fromhex(orig))[0]):   # ldp x2,x3; ldp x0,x1; ldp x29,x30,[sp],#0x30; the original instruction
            emit(w)
        emit(B(here(), site + 4))
        fs_put(site, [B(site, start)], 'capture pane Calculate: a full-screen capture made as tall as the screen (duo_anchor.c)')
    # The map's footprint trail is drawn into a 2400x1140 target through an orthographic projection of the HUD's frame (main+0x127a2c8 copies the frame's rect to the
    # trail's viewport, +0xb0, and sets the projection, +0xd0, from it), and that target is shown on a 1280x720 pane over the terrain. The frame is the taller screen's
    # 1280x896 now, so the trail came out 720 / 896 = 0.8 times as tall as the terrain under it, more off the further from the middle and shifting as the map zoomed
    # (Mac, a Master Mode save: the viewport and projection held 448 / -448 against 360 / -360 at 16:9). The half-height is kept at the pane's 360 at most: s1 = half the
    # height, w9 and s6 are unused there (nothing changes at 16:9)
    fs_site(0x127a2f8, '2108221e')
    start = here()
    for w in (0x1e220821, 0x52a87689, 0x1e270126, 0x1e265821):   # fmul s1,s1,s2 (the original); mov w9,#0x43b40000 (360.0); fmov s6,w9; fmin s1,s1,s6
        emit(w)
    emit(B(here(), 0x127a2fc))
    fs_put(0x127a2f8, [B(0x127a2f8, start)], 'map footprint trail: its viewport and projection at the 720 pane\'s half-height, not the taller frame\'s')
    # A picture whose texture is projected from the screen fitted to the layout's size (the layout library's projection texture coordinates, main+0x2deb0: the size
    # from the layout, +0x28, main+0x2df28; x22 = the pane's global matrix, x3 = its size) maps the layout file's 1280x720 onto the texture: the menus' blurred
    # background (a 320x180 copy of the whole screen) on a full-screen pane stretched to the taller screen read rows -0.12..1.12 of it, and its top and bottom 88
    # units were the edge rows drawn on (Mac, a Master Mode save: the inventory's guide bar over vertical streaks). A pane as tall as the taller screen on it (720 x
    # the stretch, or a capture made 896 tall) takes the screen's layout height (state +0x50); a 720 one keeps the file's (the map's captures in its cut-out). s16-s18
    # and x16 are unused there (loaded after)
    fs_site(0x2df28, '0305452d')
    start = here(); emit(0x2d450503); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xbd405a10, 0x1e202208, 0x540001a0, 0xbd405210, 0x1e302020, 0x5400014a,   # ratio on (+0x58); s16 = the layout height (+0x50); the file's shorter
              0xbd400471, 0xbd4016d2, 0x1e320a31, 0x1e20c231, 0x1e201012, 0x1e322a31,   # s17 = |size.h x global sy| + 2
              0x1e302220, 0x5400004b, 0x1e204201,                                       # as tall as the screen: s1 = the layout height
              # a wider screen (the layout width, state +0x6c; 0 otherwise): a pane as wide as the wider screen maps its whole width
              0xbd406e10, 0x1e302060, 0x5400014a,                                       # s16 = the layout width; the file's narrower (else back)
              0xbd400071, 0xbd4002d2, 0x1e320a31, 0x1e20c231, 0x1e201012, 0x1e322a31,   # s17 = |size.w x global sx| + 2
              0x1e302220, 0x5400004b, 0x1e204203):                                      # as wide as the screen: s3 = the layout width
        emit(w)
    emit(B(here(), 0x2df2c))
    fs_put(0x2df28, [B(0x2df28, start)], 'projected texture fitted to the layout: a pane as tall as the taller screen maps its whole height')
    # The camera rune's photo, and any other copy of the screen into a 16:9 picture (main+0xf759c4, its copy at main+0xf75ba4 through main+0xed81f4: x2 the
    # picture's viewport, sead::Viewport min +8 / max +0x10; x3 the texture coordinates' scale, uv = 0.5 + (corner / 2 + offset) x scale, the copy shader's
    # constants +0x60 / +0x58), copies the whole screen: on the taller screen 1.24 times as many rows went into the same 854 x 480 photo and it came out squashed
    # to 0.8 of its height (Mac, a Master Mode save: the photo matched the same photo at 16:9 only stretched by 1.24). When the picture is about 16:9 (state +0x74)
    # the vertical scale is divided by k, so it takes the screen's middle 16:9 band, which the widened view makes the same picture as at 16:9 (matched at 1.0
    # after). x16 and s16-s20 are free at the call
    fs_site(0xf75ba4, '9489fd97')
    start = here(); emit(ADRP(16, here(), FS_STATE_OFF))
    for w in (0xbd405a10, 0x1e202208, 0x54000280,                         # ldr s16,[x16,#0x58] (ratio); fcmp s16,#0; b.eq the call (off)
              0x2d414851, 0x2d425053, 0x1e313a73, 0x1e323a94, 0x1e341a73, # s19 = the picture's width / height
              0xbd407614, 0x1e343a73, 0x1e20c273, 0x1e281014, 0x1e342260, 0x5400012a,   # not 16:9 (|s19 - 16/9 (+0x74)| >= 0.125; 854 / 480 is 0.0014 off): the call
              0xbd400471, 0xbd405e12, 0x1e321a31, 0xbd000471,             # scale y /= k (+0x5c)
              0xbd400071, 0xbd40f212, 0x1e320a31, 0xbd000071):            # scale x *= (16/9) / ratio on a wider screen (+0xf0; 1 on a taller one): its middle 16:9 band
        emit(w)
    emit(B(here(), 0xed81f4))
    fs_put(0xf75ba4, [B(0xf75ba4, start) | 0x80000000], 'screen copy into a 16:9 picture (camera photo): the screen\'s middle 16:9 band, not the whole taller screen squashed into it')
    ctx.capabilities.add('SCREEN_ASPECT')


STUBS = {'cd57b23fa4bbad65803d9788c01821ee': screen_step}


MATCH_STUBS = {'main': [
    {'name': 'render scale',
     'locate': locate_render_scale,
     'anchor': 'references uking_dynamic_resolution_ratio',
     'stub': render_step,
     'reviewed': [{'apply': 0x19c, 'skip': 0x188, 'skip_target': 0x26c, 'orig': 0xf940ae88, 'scale_reg': 8}]},   # 1.9.0
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md): what, its binding now, the loosest it could have (goal),
# purpose, why; blocked or kept: why the gap stays open (cannot close yet, or left open on purpose); checked: what was checked on game files (else a judgement)
BINDING = [
    {'what': 'native interval controller and whole-vsync frame step', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the native interval floor, ksys::VFR, menu repeat, and Havok deactivation pacing belong to this game\'s 60 fps frame step (no other supported 30->60 fps title on the drive shares Havok 2014\'s hkpWorld). The host supplies whole-vsync steps through the shared state page',
     'checked': '1.9.0 matches all 14 timing edits structurally (bit-exact with prior fingerprints); 1.0.0 fails closed; 0 false positives across 32 other local Switch mains'},
    {'what': 'render scale', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "these stubs hook the game's dynamic-resolution apply block, anchored structurally on uking_dynamic_resolution_ratio",
     'checked': '1.9.0 matches both render-scale sites structurally (bit-exact with prior 1.9.0 fixed stubs); 1.0.0 fails closed; 0 false positives across 31 non-BotW local Switch mains (also matches BotW Switch 2 Edition)'},
    {'what': 'screen aspect, HUD and captures', 'now': 'build', 'goal': 'game', 'purpose': 'rendering',
     'why': "these stubs use the game's render passes, layout methods and vtables",
     'checked': '40 graphics sites in the 1.9.0 executable',
     'kept': 'the render sites and vtables have only been verified at their 1.9.0 addresses'},
]
