# Licences of the reels' assets

Every audio file and font in the three reels (01-blind-claudes.mp4, 02-one-line.mp4, 03-cant-read.mp4) and their
HyperFrames projects, with its source and licence. Checked on 2026-12-18.

## Music

| Asset | Used in | Source | Licence |
| --- | --- | --- | --- |
| `01-blind-claudes/assets/music/bed.wav` | 01-blind-claudes.mp4 | Composed for this reel by `tools/compose_music.py` | Our own work |
| `02-one-line/assets/music/bed.wav` | 02-one-line.mp4 | Composed for this reel by `tools/compose_music.py` | Our own work |
| `03-cant-read/assets/music/bed.wav` | 03-cant-read.mp4 | Composed for this reel by `tools/compose_music.py` | Our own work |

The three beds are synthesized from scratch with numpy in `tools/compose_music.py`: chords, melody, bass and drums are
written in that file, and every sound in them (pads, electric piano, bass, kick, clap, hats, shaker, reverb) is
generated from sine waves and random noise. No samples, loops, presets or generated-by-a-model audio are used, so no
third-party licence applies. The same seed gives the same file: `python3 tools/compose_music.py <project dir>`.

### Music that was replaced

The first renders used "Happy Beats / Business Moves" vol. 9, 10 and 12 by [ende.app](https://ende.app/en), bundled
with the brag skill. Their licence could not be verified: the brag skill names only the source, and its music README
says "Before publishing or redistributing the skill, verify and document the exact music license terms alongside
these files"; the files carry no licence tags; ende.app refused automated requests (HTTP 403). The media-use skill
lists no licence for them either (its bundled sound effects are Pixabay, which these reels don't use). The tracks
were removed from the projects and none of the current MP4s contain them.

## Sound effects

Mixed into each project's `assets/sfx/sfx-mix.wav` by `tools/mix_sfx.py` from `sfx.json`; the source files are kept
in `assets/sfx/src/`. They came from the brag skill's `assets/sfx` folder.

| Files (in `assets/sfx/src/`) | Used in | Source | Licence |
| --- | --- | --- | --- |
| `impact_impactSoft_medium_000` to `_004`, `impact_impactBell_heavy_000` | all three | [Kenney, Impact Sounds](https://kenney.nl/assets/impact-sounds) | CC0 1.0 |
| `interface_bong_001`, `interface_click_002`, `interface_click_003`, `interface_drop_001`, `interface_drop_002`, `interface_switch_002`, `interface_switch_005`, `interface_switch_007`, `interface_glitch_002`, `interface_select_008` | all three (per `sfx.json`) | [Kenney, Interface Sounds](https://kenney.nl/assets/interface-sounds) | CC0 1.0 |
| `casino_card-slide-1` | 03-cant-read | [Kenney, Casino Audio](https://kenney.nl/assets/casino-audio) | CC0 1.0 |
| `keyboard_keypress-001` to `-032` (the ones listed in each folder) | 01-blind-claudes, 02-one-line | [unicaegames, "Keyboard Soundpack #1 [Typing and Single Keystrokes]", OpenGameArt](https://opengameart.org/content/keyboard-soundpack-1-typing-and-single-keystrokes) | CC0 1.0 |

- Kenney: each pack page says "CC0 licensed", and [kenney.nl/support](https://kenney.nl/support) says the assets are
  public domain (CC0), "free to use them, even in commercial projects", "Attribution is not required".
  Most of the .ogg files carry an `ARTIST=Kenney` tag; the untagged ones (`interface_switch_002/005/007`,
  `interface_select_008`, `casino_card-slide-1`) have the same names as files in those packs, and the brag skill
  credits its whole SFX folder to Kenney.
- Keyboard presses: the .wav files carry `artist=patreon.com/unicaegames` and `date=2021-02-12`, which match the
  OpenGameArt entry (by unicaegames, posted 12 February 2021, 32 single keypress sounds), whose licence field is CC0.
- CC0 1.0 text: https://creativecommons.org/publicdomain/zero/1.0/

## Fonts

| Files (in each project's `assets/fonts/`) | Source | Licence |
| --- | --- | --- |
| `ibm-plex-sans-latin-400/500/600-normal.woff2`, `ibm-plex-mono-latin-400/500-normal.woff2` | IBM Plex, Copyright 2019 IBM Corp. ([github.com/IBM/plex](https://github.com/IBM/plex)) | SIL Open Font License 1.1, full text in `assets/fonts/OFL.txt` |

The OFL allows using the fonts in commercial videos; rendered text in a video carries no obligation.

## Other files in the projects

`assets/js/gsap.min.js` (GSAP 3.15.0) drives the animations while HyperFrames renders the video; it is not part of the
MP4s. Its header says: "Copyright 2026, GreenSock. All rights reserved. Subject to the terms at
https://gsap.com/standard-license."
