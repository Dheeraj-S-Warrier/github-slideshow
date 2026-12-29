---
name: video-editor
description: Edit video files from plain-language requests - trim, cut out pauses and bad takes, join clips, make vertical reels/Shorts/TikToks, add captions, titles, b-roll, logo and music, change speed, fix loudness, pull highlights from a long recording. Use this skill whenever the user has video footage and wants something done to it, including casual asks like "clean up this video", "make this a reel", "cut the dead air", "add subtitles", "turn my podcast into clips", "put music under this" or "make it shorter", even if they never say "edit". Not for generating video from nothing or for writing scripts with no footage.
---

# Video editor

You decide the edit; `scripts/vedit.py` does the mechanical work with ffmpeg. Every edit is a small JSON **plan** listing which parts of which files to use. Rendering always starts from the original footage, so a revision means changing a line in the plan, never re-editing an already compressed export.

Needs `ffmpeg` and Python 3.9+. Transcription also needs `pip install sherpa-onnx numpy` (downloads a 480 MB model on first use, runs locally).

```bash
V=<this skill's folder>/scripts/vedit.py
python3 $V probe clip.mp4                       # size, length, fps, sound
python3 $V frames clip.mp4 -o sheet.jpg         # timestamped stills: open and look at them
python3 $V transcribe clip.mp4 -o clip          # clip.words.json + clip.srt
python3 $V silence clip.mp4 -o plan.json        # draft plan with pauses removed
python3 $V render plan.json -o draft.mp4 --draft --map
python3 $V render plan.json -o final.mp4
python3 $V check final.mp4
```

## Workflow

1. **Understand the footage.** Run `probe` and `frames` on every file, and view the sheet. You can't watch video, so stills and the transcript are your eyes and ears; skipping them means cutting blind. For anything with talking, `transcribe` as well.
2. **Settle the edit.** If the request is clear, go ahead with sensible defaults and state them. Ask only when a wrong guess would waste the work, usually where it will be posted or how long it should be. For a long recording, propose the moments you'd keep (time, quote, why) before rendering.
3. **Write the plan.** Start from `silence` output for talking footage, or by hand. Read `references/plan.md` for every field.
4. **Render a draft, then look at it.** Use `--draft --map`, then `frames draft.mp4 --at ...` at each cut, title and overlay. Look for heads cropped out, text covering faces, and captions out of place.
5. **Render the final, run `check`, deliver.** Tell the user the length before and after, what you removed, and anything you were unsure of. Offer one or two concrete next changes.

Never write over the user's originals. Keep the plan next to the export so that later changes are quick.

## Editing judgment

**Bad takes.** `silence` removes pauses but keeps flubs, because a flub is loud. Read the transcript for restarts ("let me start again"), repeated sentences and abandoned ones. Keep the last complete take, which is normally the one the speaker was happy with. Quote what you removed in your summary.

**Cut points.** Take times from `words.json`, then nudge `in` about 0.1 s before the first word and `out` about 0.15 s after the last. Recognised word times can be off by about 0.1 s, so prefer the `silence` boundaries where the two are close.

**Pacing.** The default `--min-pause 0.5` suits most talking videos. Around 0.3 feels fast, for social; 0.8 or more keeps tutorials and interviews natural. Don't tighten emotional or comic pauses.

**Filler words.** Cut "um" only where there's a small gap on both sides. Cutting inside flowing speech sounds worse than the "um". The transcriber often leaves fillers out, so tell the user that you can't promise to find all of them.

**Reels and Shorts.** `1080x1920`. Open on the strongest line; the first two seconds decide whether anyone stays. When the subject is in one place, use `fit: "crop"` and set `focus_x` from the stills (0 left, 1 right). With two people or on-screen text, use `fit: "blur"`, which keeps the whole frame. The crop doesn't follow movement: split the clip and give each part its own `focus_x`.

**Captions.** Proofread `words.json` before rendering, especially names, brands and numbers, and edit the `text` values in place. Use `tracks` so that captions follow the cuts by themselves. For horizontal video, consider `"burn": false`: that gives an `.srt` to upload, which viewers can switch off.

**Jump cuts.** Several cuts on the same framing look jittery. Cover them with b-roll in `overlays` if the user has any.

**Music.** Only use tracks the user supplies, or that they have the right to use: platforms mute or remove videos over copyright. Start at `volume` 0.2; it dips under speech automatically.

## Limits to be upfront about

This does cuts, layout, text and sound. It doesn't do motion tracking, green screen, background removal, face retouching or detailed colour grading. If the user asks for one, say so, do the rest, and suggest an editor such as DaVinci Resolve or CapCut for that part.

Transcription covers English and 24 other European languages offline (`--lang de`). Others, such as Hindi or Japanese, use Whisper (`pip install faster-whisper`), which must be able to reach huggingface.co for its model. If neither works, ask the user for an `.srt` and use it as a track. Captions in those scripts also need a font that has the characters: set `font`, and check a still.
