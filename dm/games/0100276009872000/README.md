# ŌKAMI HD (`0100276009872000`)

Base game 1.0.0 (v0), SDK 4.5.0, NVN (126 shaders, BNSH files). Modules `main`, `subsdk0` (the SDK's movie library) and `sdk`. Capcom's 2017 remaster of the PS2 game, with CRIWARE sound (ADX2 `.acf` / `.afs2`) and CRI USM movies. The game uses the standard host and shaders, with a rewriter patch to select its [60 Hz mode](#frame-rate) and the optional wider picture's stubs ([A screen wider than 16:9](#a-screen-wider-than-169-dm_screen_aspect-179-to-24-current)). Only the base game is registered.

On the Mac (2026-11-06, M4 Pro): the logos, the Joy-Con notice, the intro movie, the attract demo, the title, save creation, New Game, the whole prologue scroll and its in-engine cutscenes (Kamiki, Nagi and Orochi, Sakuya and Issun), then first control of Amaterasu at the Konohana shrine, with movement, the camera and sound. It ran at the game's own 30 fps (frame time p50 33.33 ms, GPU p50 7 ms at 1080p) with no `[RED]` line, no missing shader and a footprint of about 1.7 GB. A 10-minute and a 21-minute run ended at their time limit or when the window closed, with no crash. The IPA is not built.

## What it needs

| Setting | Where | Why |
|---|---|---|
| 3.25 GB layout: `mem_reserve 0x100000000`, `mem_alias 0x10000000`, `mem_stack 0x10000000`, `app_pool 0xCD500000` | [`game.tsv`](game.tsv) | the provisional layout, which holds: `main` sets a heap of at most the pool − 64 MB (the game asks for 2 GB) |
| `sys_resource 0x0` | `game.tsv` | the NPDM declares 0 MB of system resource: `IsVirtualAddressMemoryEnabled` is false, as on Horizon |
| `modules main subsdk0 sdk` | `game.tsv` | `subsdk0` is the SDK's movie library: the USM movies' H.264 goes through `movie::Decoder` (1920x1088), which the host decodes |
| `shader_groups /data/=data /shader/=shader` | `game.tsv` | 35 shaders are `.bnsh` files in RomFS, 91 are in `main` |
| `pad_layout full` | `game.tsv` | a third-person 3D game: the right stick turns the camera |
| `screen_aspect wider` and [`patches.py`](patches.py) | `game.tsv` | optional: the Mac's *Aspect ratio* › *Ultrawide 21:9* or *Match screen* ([A screen wider than 16:9](#a-screen-wider-than-169-dm_screen_aspect-179-to-24-current)); 16:9 runs as before |

## Frame rate

- **Current:** [`patches.py`](patches.py) selects the game's native 60 Hz mode at startup/reset and during scene setup. The NVN window already asks to present once per refresh. The game's limiter (`main+0x15a390`) waits for 60 Hz divided by the mode byte, and the frame loop (`main+0x15acfc`) selects a half animation step for mode 1. Frame-counted durations also use the mode, including the getters at `main+0x3adb28` and `main+0x3adb54`, which double their counts at 60 Hz.
- The startup and scene setup functions both wrote 2 (`main+0x15bc10` and `main+0x139d30` in v0). Changing the startup selector alone fell back to 30 fps after the first scene loaded. The rewriter changes both to 1 as a single rule, using their complete function fingerprints. This is a game binding and can carry to an update that retains both implementations.
- **Check (2026-12-03):** Apple M6, macOS 27.2.1, 1920×1080 game output and a 60 Hz display link. Stable startup and title frames went from 30.0 fps to 60.0 fps (frame interval p99 33.34 to 16.67 ms). The run reached first control of Amaterasu at the Konohana shrine through the save dialog, story scroll and in-engine cutscenes, with 60.0 fps in steady sections and no `[RED]` lines. The packed Mac app also reached its frame loop.

## Files and shaders

- RomFS: 5,744 files, 9.17 GB, under `data/` (`.dat`, `.bin`, `.dds`, `.idd`, CRIWARE `.afs2` / `.acf` / `.adx`) and 25 CRI USM movies (2.44 GB).
- **Current:** 126 shaders (compute 8, geometry 2, pixel 88, vertex 28), one BNSH per file, all translated for the Mac. The game sets near = 0 depth and an upper-left window origin.
- **Open:** the prewarm list (`pso_manifest.tsv`) is empty: the first title-screen frames spent about 200 ms making pipelines on the submit thread (one 99 ms frame).

## Input

- **Open:** in the prologue scroll the `+ skip` prompt blinks, but Plus (pressed, held for 2 s, or pressed while the text types) does not skip it; Minus does nothing either. Plus works on the title ("Begin Story"), so the button reaches the game; whether the skip needs something the host does not report is not known. A advances the text: about 13 minutes of A at three presses a second from New Game to first control.

## On the Mac

- After the NSP script's `--platform mac` build, its printed command runs the game; with `DM_FOCUS_KEEP=1 DM_WINDOW_TOP=1` a host started from a background shell keeps presenting.
- From a fresh save: the logos and the intro movie start by themselves; Plus every 3 s from about 20 s skips to the title and starts the story; A answers the save question (Yes) and picks New Game; then A through the prologue.
- The save is in `OKAMI_HD_NX/` at the save root.

## A screen wider than 16:9 (`DM_SCREEN_ASPECT` 1.79 to 2.4, current)

An ultrawide display gets a picture of its own shape: `DM_SCREEN_ASPECT=2.37` (the Mac settings window's *Aspect ratio* › *Ultrawide 21:9*, or *Match screen* on such a display) gives the game a 2568x1080 output (`loader.c`, as for [Breath of the Wild](../01007EF00011E000/README.md#a-screen-wider-than-169-dm_screen_aspect-179-to-24-current)). The scene shows more at its sides at the same height; the 2D layer (HUD, dialogue, menus, notices, the prologue's scroll pictures) keeps its 16:9 size in the middle; the cutscenes' patterned borders run across the whole width. A taller screen is not followed (`screen_aspect wider`: the settings offer no taller shape, and a taller `DM_SCREEN_ASPECT` keeps 16:9). The movies stay 16:9 in the middle, fitted by their own code.

How the engine draws, and what the stubs ([`patches.py`](patches.py), 15 sites through the frame-step state page's output width; 0 = 16:9 and every stub leaves the game's values) change:

- The game still works in the PlayStation 2's 512x448 frame and stretches it over its render target. Its own resolution table (`main+0x79ece0`: 720x480, 1280x720, 1920x1080; it uses the last) and the window's textures (`main+0x969c`, a fixed 1920x1080) and crop (`main+0x9730`, `main+0xa398`, `main+0xa3a0`) take the output width. With only these, the whole picture is stretched (the scene's shapes at 1.34 times their 16:9 positions).
- **The virtual screen:** 680 units wide for 16:9 (512 for its own 4:3 option), in the screen object (`main+0xc28b50`: width at +0x88 / +0x8c, half width +0x70, left edge +0x40 and, in the PlayStation 2's screen coordinates, +0x58). Two setters store it as constants (`main+0x1b1bc`, `main+0x1b290`), two set-ups derive it from one (`main+0xab3c0`, `main+0xab84c`). The stubs make it 680 × width / 1920 (912 at 2568). The 3D frustum (`main+0xab6f4`) and the 2D orthographic matrix both read the width there, so the 3D view widens and the 2D layer keeps its size.
- **Full-width bars:** two functions (`main+0x5694b8`, `main+0x56ce08`) draw the cutscenes' borders from the literals -84 over 680; four stubs read the screen object's own left edge and width instead.

Checked (2026-11-12/13, headless on the M4 Pro, a new game from the logos to first control with the same input at 16:9 and at 21:9, a shot every 25 s, judged by pixel measures and text recognition): every still screen's middle 1920 columns match the 16:9 shot (mean difference 0–5, against 25–50 for the 16:9 shot stretched); the notice and save screens' text is as wide as at 16:9 and centred; the HUD's "00000 Yen" stands where 16:9 has it (the HUD keeps its 16:9 place: it does not move to the screen's sides); the prologue's scroll pictures run on into the sides; the cutscene borders are the same across the whole width (sides 151–152 against the middle's 152; without the bar stubs 122: the scene showed beside them); no `[RED]` line, no crash. The 16:9 picture with the stubs in place is the same as before.

- **Open:** a 2D picture made to cover the whole 16:9 screen (a fade, a full-screen background) covers only the middle; none was seen in the prologue. The Celestial Brush canvas, the pause menu and the map at 21:9 have not been looked at. The HUD stays in the middle 16:9.

## Found on this game

It runs on mechanisms found on other games, SDK 4.5.0's NVN, movie library and services included ([DARK SOULS: REMASTERED](../01004AB00A260000/README.md) and [SteamWorld Heist: Ultimate Edition](../010016100A186000/README.md) share the SDK).

- **Pipeline archive keys name a library by its bytes** (resolved): which vertex library its prewarm took varied between starts, so 2 to 8 bases were compiled again at some starts; `a7537d4f1786cfda` and `b555f7058434e1fa` are one library: [rendering.md](../../../docs/reference/rendering.md#bases-of-byte-identical-libraries-compiled-again-at-every-start).

## Open

- iPhone: no IPA built yet.
- The prologue skip ([Input](#input)).
- The empty prewarm list ([Files and shaders](#files-and-shaders)).
- Combat, the Celestial Brush (touch and motion controls), later areas and the other languages are untested.

## iPad community report

[Discussion #4230](https://github.com/seedds/nxnative/discussions/4230) reports a short check of build 1.0.0 on an 11-inch M4 iPad Pro (`iPad16,3`, 8 GB, iPadOS 27.2.1) from Dec 12–18 `main`: **60 fps** in the first field. Longer play remains untested.
