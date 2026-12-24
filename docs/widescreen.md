# Wider and taller screens

This branch, `widescreen` of [hstriepe/nxnative](https://github.com/hstriepe/nxnative), is [seedds/nxnative](https://github.com/seedds/nxnative) `main` plus one feature: games that draw a picture of your screen's own shape instead of 16:9. Upstream had an earlier form of it and [decided not to keep it](https://github.com/seedds/nxnative/issues/3887), because patches per game have to be kept working through every game update and engine change. It lives here instead.

Nothing is stretched and nothing is cropped: the game itself renders more of the scene.

## Games

| Game | Version | Wider (21:9) | Taller (16:10) |
|---|---|---|---|
| The Legend of Zelda: Breath of the Wild | 1.9.0 | yes | yes |
| The Legend of Zelda: Tears of the Kingdom | 1.4.3 | yes | yes |
| Animal Crossing: New Horizons | 3.0.3 | yes | yes |
| ŌKAMI HD | 1.0.0 | yes | no |
| The Legend of Zelda: Ocarina of Time (Switch 2) | 1.1.1, 1.1.3 | no | from upstream's earlier work, not tested here |

**Only these versions.** The patches are made for one build of a game. Another version is packed without them and stays 16:9.

## Use

1. Get this branch:

   ```bash
   git clone -b widescreen https://github.com/hstriepe/nxnative.git && cd nxnative
   ```

2. Pack your game as a Mac app, as the [README](../README.md#how-to-play) describes (`--platform mac-app`). An app packed from upstream has to be packed again.
3. In the settings window that opens before the game, choose **Aspect ratio**:
   - **Match screen**: your main screen's shape
   - **16:10 (MacBook)**
   - **Ultrawide 21:9**: 2568x1080
   - **16:9 (Switch)**: the original picture, the default

The same choice as a switch is `DM_SCREEN_ASPECT` (`2.37`, `1.6`, `auto`) in the app's `env.txt`; see [env_switches.tsv](env_switches.tsv).

**Cutscenes in Tears of the Kingdom:** **Window › 16:9 with Side Bars** (⌃⌘B) shows the middle 16:9 with bars at the sides. In-engine cutscenes do not switch to it by themselves; pre-rendered movies are shown at 16:9 anyway.

## Limits

- The widest picture is 2.4:1. A wider screen, such as 32:9, shows that with bars at its sides: Breath of the Wild's graphics memory has no room for more.
- A wider or taller picture has up to a third more pixels, so it costs some frame rate.
- Tears of the Kingdom: some menu backgrounds stay 16:9, with black at the sides. Handheld mode is not checked.
- Animal Crossing: on a taller screen a character's dialog box stays at its 16:9 place.
- ŌKAMI HD: a fade or background made to cover the 16:9 screen may cover only the middle.
- Played on Macs only. iPhone and iPad are not tested with this branch.

What each game needed is in its game note under `dm/games/<title ID>/README.md`.

## Support

This is a hobby branch, shared as it is, with no promise of support or of updates for new game versions. Report problems with wider or taller pictures in [this fork's issues](https://github.com/hstriepe/nxnative/issues), not upstream: name the game and its version, your Mac, the screen's size and the **Aspect ratio** you chose, and say whether it also happens at 16:9. A problem that also happens with upstream's `main` belongs [there](https://github.com/seedds/nxnative/issues). The license is upstream's [MIT license](../LICENSE).

As with upstream, nothing from any game is in this repository. You need your own game files and keys.
