# Plan format

JSON. Only `clips` is required. Paths are relative to the plan file. Unknown keys are rejected, so typos surface straight away.

```json
{
  "output": {"size": "1080x1920", "fit": "crop"},
  "clips": [
    {"src": "talk.mp4", "in": 15.1, "out": 21.4, "focus_x": 0.4, "note": "hook"},
    {"src": "talk.mp4", "in": 2.0, "out": 9.3, "focus_x": 0.4}
  ],
  "captions": {"tracks": [{"src": "talk.mp4", "file": "talk.words.json"}], "highlight": "#FFD400"},
  "titles": [{"text": "3 mistakes to avoid", "start": 0, "end": 2.5, "position": "top"}],
  "overlays": [
    {"src": "closeup.mp4", "in": 4, "start": 5, "end": 7},
    {"src": "logo.png", "start": 0, "end": 13, "mode": "pip", "position": "top-right", "width": 0.15}
  ],
  "music": {"src": "track.mp3", "volume": 0.2},
  "fade_out": 0.5
}
```

**Two clocks.** `in`/`out` are times in the source file. `start`/`end` (titles, overlays, `captions.file`) are times in the finished edit. `render --map` prints where each clip lands, for converting between them. After changing cuts, recheck every `start`/`end`.

## output
| key | default | |
|---|---|---|
| `size` | first clip's size | `1080x1920` vertical, `1920x1080`, `1080x1080`, `1080x1350` |
| `fps` | first video's | |
| `fit` | `crop` | how other shapes fill the frame: `crop`, `blur` (blurred copy behind), `pad` (black bars) |
| `loudness` | -14 | LUFS; -14 suits social and YouTube, -16 podcasts; `null` leaves the level alone |
| `crf` | 19 | lower is better quality and a bigger file (17 to 24) |

## clips (played in order)
`src`; `in`, `out` in seconds (default: whole file; images last 3 s, or `out`); `speed` 0.1 to 20, pitch kept; `volume` (0 mutes, and turns off that clip's captions); `fit`, `focus_x`, `focus_y` 0 to 1; `note`, for you, shown by `--map`.

Phone rotation, mixed frame rates, HDR and missing audio are handled automatically.

## Top level
`crossfade`: seconds, between all clips (leave out for hard cuts; not for jump-cut talking video). `fade_in`, `fade_out`: seconds, picture and sound.

## captions
| key | default | |
|---|---|---|
| `tracks` | | `[{src, file}]`; file is `.words.json` or `.srt` in **source** time; follows cuts, reordering and speed |
| `file` | | one `.srt` or `.words.json` already in **edit** time |
| `highlight` | none | colour of the word being spoken; needs `.words.json` |
| `position` | `bottom` | `bottom`, `center`, `top` |
| `margin` | 0.22 vertical, 0.07 horizontal | distance from the bottom, as a share of height; vertical stays clear of app buttons |
| `size` | 0.078 vertical, 0.055 horizontal | share of the shorter side |
| `font`, `color`, `uppercase`, `box` | Inter, white, no, no | `box` puts a dark panel behind; use on busy footage |
| `max_chars`, `lines` | 18 vertical, 38 horizontal; 2 | about how much is on screen at once; `lines: 1` for punchy captions |
| `burn` | true | `false` writes only the `.srt` |

The `.srt` is always written beside the export. A font that isn't installed is replaced silently; check with `fc-list`.

## titles
`text`, `start`, `end`, `position` (`top`, `center`, `bottom`), `size` (default 0.1), `color`, `font`. Use `\n` for a line break.

## overlays (picture only; the main sound continues)
`src` (video or image), `start`, `end`, `in` (where to begin in the overlay's file), `mode`: `full` for b-roll, `pip` for a logo or inset. For `pip`: `position` (`top-left`, `top-right`, `bottom-left`, `bottom-right`, `center`), `width` (share of the frame, default 0.3), `opacity`.

## music
`src`, `volume` (default 0.2), `duck` (default true, dips under speech), `in` (start point). Loops to fit and fades out at the end.
