#!/usr/bin/env python3
"""Plan-based video editing on top of ffmpeg.

  probe FILE...                      facts about each file (JSON)
  frames FILE -o sheet.jpg           timestamped contact sheet, to look at the footage
  silence FILE... -o plan.json       draft plan with the pauses removed
  transcribe FILE -o base            base.words.json + base.srt
  render plan.json -o out.mp4        render a plan (--draft for a quick preview)
  check out.mp4                      decode and sanity-check a finished file

Plan format: references/plan.md
"""
import argparse, concurrent.futures as cf, json, math, os, re, shutil, subprocess, sys, tempfile
from fractions import Fraction
from pathlib import Path

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
RATES = [Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30),
         Fraction(50), Fraction(60000, 1001), Fraction(60)]
SR = 48000


def die(msg):
    sys.exit(f"error: {msg}")


def run(cmd):
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, errors="replace")
    if p.returncode:
        die(f"{Path(str(cmd[0])).name} failed\n  {' '.join(map(str, cmd))}\n{p.stderr[-2500:]}")
    return p


def ff(*args):
    return run(["ffmpeg", "-hide_banner", "-nostdin", "-y", *args])


def is_image(p):
    return Path(p).suffix.lower() in IMAGES


def even(x):
    return max(2, int(round(x / 2)) * 2)


def probe(path):
    if not Path(path).is_file():
        die(f"no such file: {path}")
    d = json.loads(run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", path]).stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), None)
    info = {"file": str(path), "duration": round(float(d["format"].get("duration", 0)), 3),
            "size_mb": round(int(d["format"].get("size", 0)) / 1e6, 2), "video": None, "audio": None}
    if v:
        rot = next((int(float(s["rotation"])) for s in v.get("side_data_list", []) if "rotation" in s), 0)
        w, h = v["width"], v["height"]
        sar = v.get("sample_aspect_ratio", "1:1").split(":")
        if len(sar) == 2 and all(int(x) for x in sar):
            w = round(w * int(sar[0]) / int(sar[1]))
        if abs(rot) % 180 == 90:
            w, h = h, w
        def rate(k):
            n, _, q = v.get(k, "0/1").partition("/")
            return Fraction(int(n), int(q or 1)) if int(q or 1) else Fraction(0)
        avg, base = rate("avg_frame_rate"), rate("r_frame_rate")
        info["video"] = {"codec": v["codec_name"], "width": w, "height": h, "rotation": rot,
                         "fps": round(float(avg or base), 3),
                         "variable_fps": bool(avg and base and abs(avg - base) / base > 0.01),
                         "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"),
                         "pix_fmt": v.get("pix_fmt"), "frames": int(v.get("nb_frames", 0))}
    if a:
        info["audio"] = {"codec": a["codec_name"], "channels": a.get("channels"),
                         "sample_rate": int(a.get("sample_rate", 0)),
                         "duration": round(float(a.get("duration", info["duration"])), 3)}
    return info


def cmd_probe(a):
    print(json.dumps([probe(f) for f in a.files], indent=2))


# ---------------------------------------------------------------- looking

def cmd_frames(a):
    info = probe(a.file)
    if not info["video"]:
        die("no video stream")
    start, end = a.start, a.end if a.end is not None else info["duration"]
    if a.at:
        times = [float(x) for x in a.at.split(",")]
    else:
        times = [start + (end - start) * (i + 0.5) / a.count for i in range(a.count)]
    cols = min(a.cols, len(times))
    with tempfile.TemporaryDirectory() as t:
        def grab(i):
            s = times[i]
            stamp = f"{int(s // 60)}\\:{s % 60:05.2f}"
            ff("-ss", f"{s:.3f}", "-i", a.file, "-frames:v", 1, "-vf",
               f"scale={a.width}:-2,setsar=1,format=yuvj420p,drawtext=text='{stamp}':x=8:y=8:fontsize=20:"
               "fontcolor=white:box=1:boxcolor=black@0.7:boxborderw=5", f"{t}/{i:04d}.jpg")
            return Path(f"{t}/{i:04d}.jpg").exists()
        with cf.ThreadPoolExecutor(4) as ex:
            ok = list(ex.map(grab, range(len(times))))
        good = [i for i, x in enumerate(ok) if x]
        if not good:
            die("no frames at those times (past the end?)")
        for n, i in enumerate(good):
            os.rename(f"{t}/{i:04d}.jpg", f"{t}/s{n:04d}.jpg")
        ff("-i", f"{t}/s%04d.jpg", "-frames:v", 1, "-vf",
           f"tile={cols}x{math.ceil(len(good) / cols)}:padding=6:margin=6", "-q:v", 3, a.output)
    print(a.output)


# ---------------------------------------------------------------- silence

def cmd_silence(a):
    clips, before, after = [], 0, 0
    for f in a.files:
        info = probe(f)
        if not info["audio"]:
            die(f"{f} has no audio, so pauses cannot be detected")
        thr = a.threshold
        if thr is None:
            m = re.search(r"mean_volume: (-?[\d.]+)", ff("-i", f, "-vn", "-af", "volumedetect", "-f", "null", "-").stderr)
            thr = max(-50.0, min(-28.0, float(m[1]) - 14)) if m else -35.0
        log = ff("-i", f, "-vn", "-af", f"silencedetect=noise={thr}dB:d={a.min_pause}", "-f", "null", "-").stderr
        dur = info["duration"]
        s = [max(0.0, float(x)) for x in re.findall(r"silence_start: (-?[\d.e-]+)", log)]
        e = [float(x) for x in re.findall(r"silence_end: (-?[\d.e-]+)", log)]
        e += [dur] * (len(s) - len(e))
        keep, pos = [], 0.0
        for x, y in zip(s, e):
            keep.append([pos, x]); pos = y
        keep.append([pos, dur])
        merged = []
        for x, y in keep:
            if y - x < a.min_keep:
                continue
            x, y = max(0, x - a.pad), min(dur, y + a.pad)
            if merged and x <= merged[-1][1]:
                merged[-1][1] = y
            else:
                merged.append([x, y])
        if not merged:
            die(f"{f}: everything is below {thr:.0f} dB; pass a lower --threshold")
        got = sum(y - x for x, y in merged)
        before += dur; after += got
        print(f"{f}: threshold {thr:.1f} dB, {len(merged)} clips, {dur:.1f}s -> {got:.1f}s")
        clips += [{"src": os.path.abspath(f), "in": round(x, 3), "out": round(y, 3)} for x, y in merged]
    Path(a.output).write_text(json.dumps({"output": {}, "clips": clips}, indent=1))
    print(f"removed {before - after:.1f}s of {before:.1f}s; wrote {a.output}")


# ---------------------------------------------------------------- transcribe

PARAKEET = "sherpa-onnx-nemo-parakeet-tdt-0.6b-{}-int8"
PARAKEET_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/{}.tar.bz2"
V3 = set("bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv ru uk".split())


def parakeet(wav, lang):
    try:
        import numpy as np, sherpa_onnx
    except ImportError:
        die("needs: pip install sherpa-onnx numpy")
    name = PARAKEET.format("v2" if lang == "en" else "v3")
    cache = Path(os.environ.get("VEDIT_CACHE", Path.home() / ".cache" / "vedit"))
    model = cache / name
    if not (model / "tokens.txt").exists():
        cache.mkdir(parents=True, exist_ok=True)
        print(f"downloading speech model {name} (about 480 MB, once)", file=sys.stderr)
        with tempfile.TemporaryDirectory(dir=cache) as t:
            run(["curl", "-fsSL", "--retry", "3", "-o", f"{t}/m.tar.bz2", PARAKEET_URL.format(name)])
            run(["tar", "xjf", f"{t}/m.tar.bz2", "-C", t])
            shutil.rmtree(model, ignore_errors=True)
            os.rename(f"{t}/{name}", model)
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(model / "encoder.int8.onnx"), decoder=str(model / "decoder.int8.onnx"),
        joiner=str(model / "joiner.int8.onnx"), tokens=str(model / "tokens.txt"),
        model_type="nemo_transducer", num_threads=min(8, os.cpu_count() or 2))
    pcm = np.fromfile(wav, np.int16).astype(np.float32) / 32768
    words, pos, n = [], 0, len(pcm)
    while pos < n:
        end = min(n, pos + 30 * 16000)
        if end < n:  # split at the quietest moment of the last 10 s, not mid-word
            tail = pcm[end - 160000:end]
            hop = 1600
            e = [float((tail[i:i + hop] ** 2).sum()) for i in range(0, len(tail) - hop, hop)]
            end = end - 160000 + (int(np.argmin(e)) * hop) + hop // 2
        st = rec.create_stream()
        st.accept_waveform(16000, pcm[pos:end])
        rec.decode_stream(st)
        off, limit = pos / 16000, end / 16000
        toks, ts = st.result.tokens, st.result.timestamps
        durs = getattr(st.result, "durations", None) or []
        for i, (tok, x) in enumerate(zip(toks, ts)):
            d = durs[i] if i < len(durs) else 0.12
            stop = off + x + max(d, 0.08)
            if tok.startswith((" ", "\u2581")) or not words:
                words.append({"start": off + x, "end": stop, "text": tok.strip(" \u2581")})
            else:
                words[-1]["text"] += tok
                if any(c.isalnum() for c in tok):  # trailing punctuation adds no time
                    words[-1]["end"] = stop
            words[-1]["end"] = min(words[-1]["end"], limit)
        pos = end
    return [w for w in words if w["text"]]


def whisper(wav_file, lang, model):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        die("needs: pip install faster-whisper (and access to huggingface.co for the model)")
    segs, _ = WhisperModel(model, compute_type="int8").transcribe(
        wav_file, language=None if lang == "auto" else lang, word_timestamps=True, vad_filter=True)
    return [{"start": w.start, "end": w.end, "text": w.word.strip()} for s in segs for w in s.words]


def cmd_transcribe(a):
    if not probe(a.file)["audio"]:
        die("no audio stream")
    engine = a.engine or ("parakeet" if a.lang in V3 else "whisper")
    with tempfile.TemporaryDirectory() as t:
        if engine == "parakeet":
            ff("-i", a.file, "-vn", "-ac", 1, "-ar", 16000, "-f", "s16le", f"{t}/a.raw")
            words = parakeet(f"{t}/a.raw", a.lang)
        else:
            ff("-i", a.file, "-vn", "-ac", 1, "-ar", 16000, f"{t}/a.wav")
            words = whisper(f"{t}/a.wav", a.lang, a.model)
    if not words:
        die("no speech recognised")
    for w in words:
        w["start"], w["end"] = round(w["start"], 3), round(w["end"], 3)
    Path(a.output + ".words.json").write_text(
        "[\n" + ",\n".join(json.dumps(w, ensure_ascii=False) for w in words) + "\n]\n")
    cues = group(words, 42, 2)
    Path(a.output + ".srt").write_text(to_srt(cues))
    print(f"wrote {a.output}.words.json ({len(words)} words) and {a.output}.srt")


# ---------------------------------------------------------------- captions

def group(words, max_chars, lines, gap=0.6):
    """Words -> cues. Break at pauses and sentence ends, then split long runs evenly
    (preferring commas) so no single word is left on screen alone."""
    runs, cur = [], []
    for w in words:
        if cur and (w["start"] - cur[-1]["end"] > gap or w.get("clip") != cur[-1].get("clip")
                    or re.search(r"[.!?…。！？।]$", cur[-1]["text"])):
            runs.append(cur); cur = []
        cur.append(w)
    if cur:
        runs.append(cur)
    limit, cues = max_chars * lines, []
    for r in runs:
        size = lambda i, j: sum(len(x["text"]) + 1 for x in r[i:j]) - 1
        goal = size(0, len(r)) / math.ceil(size(0, len(r)) / limit)
        best = [(0, 0)] + [(math.inf, 0)] * len(r)  # best[j] = (cost, start of last cue)
        for j in range(1, len(r) + 1):
            for i in range(j - 1, -1, -1):
                n = size(i, j)
                if n > limit and j - i > 1:
                    break
                cost = best[i][0] + (n - goal) ** 2 + goal ** 2 / 4
                if j < len(r) and not re.search(r"[,;:،、]$", r[j - 1]["text"]):
                    cost += goal ** 2 / 10
                if cost < best[j][0]:
                    best[j] = (cost, i)
        cut, j = [], len(r)
        while j:
            i = best[j][1]; cut.append(r[i:j]); j = i
        cues += reversed(cut)
    out = [{"start": c[0]["start"], "end": c[-1]["end"], "words": c, "text": " ".join(x["text"] for x in c)}
           for c in cues]
    for i, c in enumerate(out):  # hold briefly so short cues are readable, never into the next cue
        nxt = out[i + 1]["start"] if i + 1 < len(out) else math.inf
        c["end"] = max(c["start"] + 0.05, min(max(c["end"] + 0.25, c["start"] + 0.8), nxt))
    return out


def srt_time(s):
    ms = int(round(s * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(cues):
    return "".join(f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['text']}\n\n"
                   for i, c in enumerate(cues, 1))


def read_captions(path):
    """-> list of items with start/end/text, and whether they are single words."""
    raw = Path(path).read_text(encoding="utf-8-sig")
    if str(path).endswith(".json"):
        return json.loads(raw), True
    def sec(t):
        h, m, s = ("0:" + t if t.count(":") == 1 else t).replace(",", ".").split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)
    out = []
    for block in re.split(r"\n\s*\n", raw.replace("\r", "")):
        m = re.search(r"([\d:.,]+)\s*-->\s*([\d:.,]+)[^\n]*\n(.+)", block, re.S)
        if m:
            out.append({"start": sec(m[1]), "end": sec(m[2]),
                        "text": " ".join(re.sub(r"<[^>]+>", "", m[3]).split())})
    if not out:
        die(f"no captions found in {path}")
    return out, False


def remap(items, src, clips):
    """Move source-time captions to where that moment lands in the edit; drop what was cut."""
    out = []
    for i, c in enumerate(clips):
        if c["src"] != src or c["volume"] == 0:
            continue
        for w in items:
            mid = (w["start"] + w["end"]) / 2
            x, y = max(w["start"], c["in"]), min(w["end"], c["out"])
            # a word belongs to the clip that has its middle; a longer cue needs a real overlap
            if not (c["in"] <= mid < c["out"] or y - x > 0.4):
                continue
            f = lambda t: c["at"] + (t - c["in"]) / c["speed"]
            out.append({**w, "start": f(x), "end": f(y), "clip": i})
    return out


def ass_time(s):
    cs = int(round(max(0, s) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def ass_color(h, alpha=0):
    h = h.lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        die(f"colour must look like #RRGGBB, got {h}")
    return f"&H{alpha:02X}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


def esc(t):
    return t.replace("\\", "\u29f5").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def write_ass(path, W, H, cues, cap, titles):
    short = min(W, H)
    font = cap.get("font", "Inter")
    size = round(cap.get("size", 0.078 if H > W else 0.055) * short)
    side = round(W * 0.08)
    # vertical video: keep above the like/caption overlay that apps draw over the bottom
    bottom = round(H * cap.get("margin", 0.22 if H > W else 0.07))
    pos = {"bottom": (2, bottom), "center": (5, 0), "top": (8, round(H * 0.12))}
    al, mv = pos.get(cap.get("position", "bottom")) or die("captions.position: bottom, center or top")
    box = cap.get("box", False)
    base = ass_color(cap.get("color", "#FFFFFF"))
    edge = ass_color("#000000", 0x50 if box else 0)
    L = ["[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 0",
         "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
         "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,"
         "Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,"
         "MarginV,Encoding",
         f"Style: Cap,{font},{size},{base},{base},{edge},{edge},-1,0,0,0,100,100,0,0,{3 if box else 1},"
         f"{size * (0.22 if box else 0.08):.1f},0,{al},{side},{side},{mv},1", "", "[Events]",
         "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text"]
    line = lambda s, e, t, layer=0: L.append(
        f"Dialogue: {layer},{ass_time(s)},{ass_time(e)},Cap,,0,0,0,,{t}")
    hl = cap.get("highlight")
    for c in cues:
        text = lambda w: esc(w["text"].upper() if cap.get("uppercase") else w["text"])
        ws = c.get("words") or [c]
        if hl and len(ws) > 1:
            col = ass_color(hl)
            for i, w in enumerate(ws):
                s = c["start"] if i == 0 else w["start"]
                e = ws[i + 1]["start"] if i + 1 < len(ws) else c["end"]
                line(s, e, " ".join(f"{{\\1c{col}&}}{text(x)}{{\\1c{base}&}}" if j == i else text(x)
                                    for j, x in enumerate(ws)))
        else:
            line(c["start"], c["end"], " ".join(text(w) for w in ws))
    for t in titles:
        a2, y = {"top": (8, round(H * 0.12)), "center": (5, H // 2), "bottom": (2, H - bottom)}.get(
            t.get("position", "center")) or die("titles.position: top, center or bottom")
        tag = (f"{{\\an{a2}\\pos({W // 2},{y})\\fn{t.get('font', font)}\\fs{round(t.get('size', 0.1) * short)}"
               f"\\1c{ass_color(t.get('color', '#FFFFFF'))}&\\3c&H000000&\\bord{short * 0.006:.1f}\\shad0\\fad(200,200)}}")
        line(t["start"], t["end"], tag + esc(t["text"]), 1)
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- render

def check_keys(d, allowed, where):
    bad = set(d) - set(allowed.split())
    if bad:
        die(f"unknown key in {where}: {', '.join(sorted(bad))} (allowed: {allowed})")


def load_plan(path):
    try:
        p = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        die(f"{path}: {e}")
    root = Path(path).resolve().parent
    res = lambda f: str(root / os.path.expanduser(f))
    check_keys(p, "output clips crossfade fade_in fade_out captions titles overlays music", "plan")
    out = p.setdefault("output", {}); check_keys(out, "size fps fit loudness crf", "output")
    if not p.get("clips"):
        die("plan has no clips")
    infos = {}
    for n, c in enumerate(p["clips"]):
        w = f"clips[{n}]"
        check_keys(c, "src in out speed volume fit focus_x focus_y note", w)
        c["src"] = res(c["src"])
        i = infos.setdefault(c["src"], probe(c["src"]))
        if not i["video"]:
            die(f"{w}: no video stream in {c['src']}")
        img = is_image(c["src"])
        c["in"] = float(c.get("in", 0))
        c["out"] = float(c.get("out", 3 if img else i["duration"]))
        if not img and c["out"] > i["duration"] + 0.1:
            die(f"{w}: out={c['out']} is past the end of the source ({i['duration']}s)")
        if not 0 <= c["in"] < c["out"]:
            die(f"{w}: need 0 <= in < out")
        c["speed"] = float(c.get("speed", 1)); c["volume"] = float(c.get("volume", 1))
        if not 0.1 <= c["speed"] <= 20:
            die(f"{w}: speed must be 0.1 to 20")
        c["has_audio"] = bool(i["audio"]) and not img
        c["hdr"] = i["video"]["hdr"]
    for n, o in enumerate(p.setdefault("overlays", [])):
        check_keys(o, "src start end in mode position width opacity", f"overlays[{n}]")
        o["src"] = res(o["src"]); infos.setdefault(o["src"], probe(o["src"]))
        if not infos[o["src"]]["video"]:
            die(f"overlays[{n}]: no video or image in {o['src']}")
        o["hdr"] = infos[o["src"]]["video"]["hdr"]
    for n, t in enumerate(p.setdefault("titles", [])):
        check_keys(t, "text start end position size color font", f"titles[{n}]")
    if p.get("music"):
        check_keys(p["music"], "src volume duck in", "music"); p["music"]["src"] = res(p["music"]["src"])
        if not probe(p["music"]["src"])["audio"]:
            die("music file has no audio")
    if p.get("captions"):
        cap = p["captions"]
        check_keys(cap, "tracks file font size color highlight uppercase box position margin max_chars lines burn", "captions")
        for t in cap.get("tracks", []):
            check_keys(t, "src file", "captions.tracks"); t["src"], t["file"] = res(t["src"]), res(t["file"])
            if t["src"] not in {c["src"] for c in p["clips"]}:
                die(f"captions.tracks: {t['src']} is not used by any clip")
        if cap.get("file"):
            cap["file"] = res(cap["file"])
    v = infos[p["clips"][0]["src"]]["video"]
    size = str(out.get("size", f"{v['width']}x{v['height']}"))
    m = re.fullmatch(r"(\d+)x(\d+)", size) or die(f"output.size must look like 1080x1920, got {size}")
    W, H = even(int(m[1])), even(int(m[2]))
    if "fps" in out:
        fps = Fraction(str(out["fps"])).limit_denominator(1001)
    else:
        src = next((infos[c["src"]]["video"]["fps"] for c in p["clips"] if not is_image(c["src"])), 30)
        fps = min(RATES, key=lambda r: abs(float(r) - src))
    return p, W, H, fps


SDR = "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"


def fit_filter(fit, W, H, fx=0.5, fy=0.5, inp="[0:v]", out="[v]", pre="", post=""):
    sq = "scale=iw*sar:ih,setsar=1,"
    tail = f",setsar=1,format=yuv420p{post}{out}"
    if fit == "crop":
        return (f"{inp}{pre}{sq}scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={W}:{H}:(iw-ow)*{fx}:(ih-oh)*{fy}{tail}")
    small = f"scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
    if fit == "pad":
        return f"{inp}{pre}{sq}{small},pad={W}:{H}:(ow-iw)/2:(oh-ih)/2{tail}"
    if fit == "blur":  # blur at 1/4 size: same look, far cheaper
        w, h = even(W / 4), even(H / 4)
        return (f"{inp}{pre}{sq}split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"gblur=sigma=12,eq=brightness=-0.08,scale={W}:{H},setsar=1[bg];[b]{small},setsar=1[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2{tail}")
    die(f"fit must be crop, blur or pad, got {fit}")


def tempo(s):
    parts = []
    while s < 0.5:
        parts.append("atempo=0.5"); s /= 0.5
    return ",".join(parts + [f"atempo={s:.6f}"])


def cmd_render(a):
    p, W, H, fps = load_plan(a.plan)
    o = p["output"]
    final = Path(a.output).resolve()
    used = {c["src"] for c in p["clips"]} | {x["src"] for x in p["overlays"]}
    if str(final) in {str(Path(s).resolve()) for s in used}:
        die("the output would overwrite a source file; choose another name")
    if a.draft:
        k = min(1, 540 / min(W, H)); W, H = even(W * k), even(H * k)
        fps = fps if fps <= 30 else fps / 2
    clips, xf = p["clips"], float(p.get("crossfade", 0))
    # lay clips on the frame grid so picture and sound have exactly the same length
    t = 0
    xn = round(xf * fps)
    for c in clips:
        c["n"] = max(1, round(Fraction(c["out"] - c["in"]).limit_denominator(10**6) / Fraction(c["speed"]).limit_denominator(10**4) * fps))
        if xn and len(clips) > 1 and c["n"] <= 2 * xn:
            die(f"a clip at {c['in']}s is too short for a {xf}s crossfade")
        c["at"] = float(t / fps); t += c["n"] - xn
    total_n = t + xn
    total = float(total_n / fps)
    final.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=final.parent, prefix=".vedit-") as tmp:
        tmp = Path(tmp)

        def segment(i):
            c = clips[i]; img = is_image(c["src"]); dur = float(c["n"] / fps); src_dur = c["out"] - c["in"]
            inp = ["-loop", 1, "-t", f"{dur + 1:.4f}", "-i", c["src"]] if img else \
                  ["-ss", f"{c['in']:.4f}", "-t", f"{src_dur + 0.5:.4f}", "-i", c["src"]]
            vf = fit_filter(c.get("fit", o.get("fit", "crop")), W, H, c.get("focus_x", 0.5), c.get("focus_y", 0.5),
                            pre=(SDR if c["hdr"] else ""),
                            post=f",setpts=(PTS-STARTPTS)/{c['speed']},fps={fps},tpad=stop_mode=clone:stop_duration=1")
            fade = min(0.008, dur / 4)  # inaudible; stops clicks at the cuts
            shape = (f"aresample={SR}:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                     f"atrim=0:{src_dur:.5f},{tempo(c['speed'])},volume={c['volume']},apad,atrim=0:{dur:.6f},"
                     f"afade=t=in:d={fade:.4f},afade=t=out:st={dur - fade:.6f}:d={fade:.4f}[a]")
            if c["has_audio"]:
                af = "[0:a:0]" + shape
            else:
                inp += ["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo"]
                af = f"[1:a]atrim=0:{dur:.6f}[a]"
            ff(*inp, "-filter_complex", vf + ";" + af, "-map", "[v]", "-map", "[a]", "-frames:v", c["n"],
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", 23 if a.draft else 8, "-pix_fmt", "yuv420p",
               "-video_track_timescale", fps.numerator * 100, "-c:a", "pcm_s16le", "-t", f"{dur:.6f}", tmp / f"{i:04d}.mov")

        with cf.ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) // 2))) as ex:
            list(ex.map(segment, range(len(clips))))

        inputs, fc = [], []
        if xn and len(clips) > 1:
            for i in range(len(clips)):
                inputs += ["-i", tmp / f"{i:04d}.mov"]
            d = float(xn / fps); v, au = "0:v", "0:a"
            for i in range(1, len(clips)):
                fc.append(f"[{v}][{i}:v]xfade=transition=fade:duration={d:.6f}:offset={clips[i]['at']:.6f}[xv{i}]")
                fc.append(f"[{au}][{i}:a]acrossfade=d={d:.6f}[xa{i}]")
                v, au = f"xv{i}", f"xa{i}"
            k = len(clips)
        else:
            (tmp / "list.txt").write_text("".join(f"file '{i:04d}.mov'\n" for i in range(len(clips))))
            inputs += ["-f", "concat", "-safe", 0, "-i", tmp / "list.txt"]
            v, au, k = "0:v", "0:a", 1

        for n, x in enumerate(p["overlays"]):
            s, e = float(x["start"]), min(float(x["end"]), total)
            if not 0 <= s < e:
                die(f"overlays[{n}]: start/end do not fall inside the {total:.1f}s edit")
            if is_image(x["src"]):
                inputs += ["-loop", 1, "-framerate", str(fps), "-t", f"{e - s:.4f}", "-i", x["src"]]
            else:
                inputs += ["-ss", x.get("in", 0), "-t", f"{e - s:.4f}", "-i", x["src"]]
            sdr = SDR if x["hdr"] else ""
            if x.get("mode", "full") == "full":
                fc.append(fit_filter(o.get("fit", "crop"), W, H, inp=f"[{k}:v]", out=f"[o{n}]",
                                     pre=sdr, post=f",fps={fps},setpts=PTS-STARTPTS+{s}/TB")
                          .replace("[a]", f"[oa{n}]").replace("[b]", f"[ob{n}]")
                          .replace("[bg]", f"[obg{n}]").replace("[fg]", f"[ofg{n}]"))
                xy = "0:0"
            else:
                m = round(min(W, H) * 0.04)
                spots = {"top-left": f"{m}:{m}", "top-right": f"W-w-{m}:{m}", "bottom-left": f"{m}:H-h-{m}",
                         "bottom-right": f"W-w-{m}:H-h-{m}", "center": "(W-w)/2:(H-h)/2"}
                xy = spots.get(x.get("position", "bottom-right")) or die(f"overlay position: {', '.join(spots)}")
                fc.append(f"[{k}:v]{sdr}fps={fps},scale={even(W * x.get('width', 0.3))}:-2,format=yuva420p,"
                          f"colorchannelmixer=aa={x.get('opacity', 1)},setpts=PTS-STARTPTS+{s}/TB[o{n}]")
            fc.append(f"[{v}][o{n}]overlay={xy}:eof_action=pass:enable='between(t,{s},{e - 0.5 / float(fps):.4f})'[v{n}]")
            v = f"v{n}"; k += 1

        cap, cues = p.get("captions") or {}, []
        if cap:
            mc, ln = cap.get("max_chars", 18 if H > W else 38), cap.get("lines", 2)
            for tr in cap.get("tracks", []):
                items, single = read_captions(tr["file"])
                items = remap(items, tr["src"], clips)
                cues += group(sorted(items, key=lambda w: w["start"]), mc, ln) if single else items
            if cap.get("file"):
                items, single = read_captions(cap["file"])
                cues += group(items, mc, ln) if single else items
            cues.sort(key=lambda c: c["start"])
            if not cues:
                die("captions: nothing lands inside the edit")
            final.with_suffix(".srt").write_text(to_srt(cues), encoding="utf-8")
        burn = cues if cap.get("burn", True) else []
        if burn or p["titles"]:
            write_ass(tmp / "text.ass", W, H, burn, cap, p["titles"])
            path = str(tmp / "text.ass").replace("\\", "/").replace("'", r"'\\\''").replace(":", r"\:")
            fc.append(f"[{v}]ass=filename='{path}'[vt]"); v = "vt"
        fades = []
        if p.get("fade_in"):
            fades.append(f"fade=t=in:d={p['fade_in']}")
        if p.get("fade_out"):
            fades.append(f"fade=t=out:st={total - p['fade_out']:.4f}:d={p['fade_out']}")
        fc.append(f"[{v}]{','.join(fades + ['format=yuv420p'])}[vout]")

        # sound: mix first, measure it, then apply one fixed gain towards the target
        ac = []
        ain = list(inputs)
        if p.get("music"):
            mu = p["music"]
            ain += ["-stream_loop", -1, "-ss", mu.get("in", 0), "-i", mu["src"]]
            fo = min(2.0, total / 4)
            ac.append(f"[{k}:a:0]aresample={SR},aformat=sample_fmts=fltp:channel_layouts=stereo,atrim=0:{total:.4f},"
                      f"volume={mu.get('volume', 0.2)},afade=t=in:d={min(0.5, total / 8):.3f},"
                      f"afade=t=out:st={total - fo:.4f}:d={fo:.4f}[mus]")
            if mu.get("duck", True):
                ac.append(f"[{au}]asplit[sp][key];[mus][key]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=400[mus2];"
                          f"[sp][mus2]amix=inputs=2:normalize=0:duration=first[am]")
            else:
                ac.append(f"[{au}][mus]amix=inputs=2:normalize=0:duration=first[am]")
            au = "am"
        af = []
        if p.get("fade_in"):
            af.append(f"afade=t=in:d={p['fade_in']}")
        if p.get("fade_out"):
            af.append(f"afade=t=out:st={total - p['fade_out']:.4f}:d={p['fade_out']}")
        audio_fc = [f for f in fc if "acrossfade" in f] + ac + [f"[{au}]{','.join(af + ['anull'])}[aout]"]
        ff(*ain, "-filter_complex", ";".join(audio_fc), "-map", "[aout]", "-c:a", "pcm_f32le",
           "-t", f"{total:.6f}", tmp / "mix.wav")
        target = o.get("loudness", -14)
        gain = "anull"
        if target is not None:
            m = re.search(r"\{[^{}]*input_i[^{}]*\}", ff("-i", tmp / "mix.wav", "-af",
                          f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-").stderr)
            lufs = float(json.loads(m[0])["input_i"]) if m else -math.inf
            if lufs > -70:
                gain = (f"volume={target - lufs:.2f}dB,aresample=192000,alimiter=limit=0.8:level=0:attack=5:release=50,"
                        f"aresample={SR}")

        video_fc = [f for f in fc if "acrossfade" not in f]
        idx = sum(1 for x in inputs if x == "-i")
        ff(*inputs, "-i", tmp / "mix.wav", "-filter_complex", ";".join(video_fc), "-map", "[vout]", "-map", f"{idx}:a",
           "-af", gain, "-frames:v", total_n, "-c:v", "libx264", "-preset", "ultrafast" if a.draft else "medium",
           "-crf", 28 if a.draft else o.get("crf", 19), "-pix_fmt", "yuv420p", "-r", str(fps),
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{total:.6f}", tmp / "out.mp4")
        os.replace(tmp / "out.mp4", final)
    print(f"{a.output}: {W}x{H} @ {float(fps):.3f} fps, {total:.2f}s from {len(clips)} clip(s)"
          + (f"; captions also in {final.with_suffix('.srt').name}" if cues else ""))
    if a.map:
        for c in clips:
            print(f"  {c['at']:8.2f}s  <- {Path(c['src']).name} {c['in']:.2f}-{c['out']:.2f}" + (f"  {c['note']}" if c.get("note") else ""))


def cmd_check(a):
    i = probe(a.file)
    log = ff("-i", a.file, "-map", "0:v:0", "-map", "0:a:0?", "-vf", "blackdetect=d=0.4:pix_th=0.05",
             *(["-af", "ebur128=peak=true"] if i["audio"] else []), "-f", "null", "-").stderr
    probs = []
    errs = [l for l in log.splitlines() if re.search(r"error|corrupt|invalid", l, re.I)]
    if errs:
        probs.append(f"decode problems: {errs[:3]}")
    print(f"{i['video']['width']}x{i['video']['height']} {i['video']['fps']} fps, {i['duration']}s, {i['size_mb']} MB")
    if i["audio"]:
        lu = re.findall(r"I:\s+(-?[\d.]+|-inf|nan) LUFS", log); pk = re.findall(r"Peak:\s+(-?[\d.]+|-inf) dBFS", log)
        print(f"loudness {lu[-1] if lu else '?'} LUFS, true peak {pk[-1] if pk else '?'} dBTP")
        if pk and pk[-1] != "-inf" and float(pk[-1]) > -0.5:
            probs.append("sound peaks above -0.5 dBTP; may distort")
        if abs(i["audio"]["duration"] - i["duration"]) > 0.1:
            probs.append(f"audio lasts {i['audio']['duration']}s, file {i['duration']}s")
    else:
        probs.append("no audio stream")
    for s, e in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", log):
        probs.append(f"black picture {s}-{e}s")
    print("\n".join("CHECK: " + x for x in probs) or "no problems found")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("probe"); x.add_argument("files", nargs="+"); x.set_defaults(f=cmd_probe)
    x = sp.add_parser("frames"); x.add_argument("file"); x.add_argument("-o", "--output", required=True)
    x.add_argument("--count", type=int, default=12); x.add_argument("--cols", type=int, default=4)
    x.add_argument("--width", type=int, default=320); x.add_argument("--start", type=float, default=0)
    x.add_argument("--end", type=float); x.add_argument("--at", help="exact times: 1.5,8,12.2"); x.set_defaults(f=cmd_frames)
    x = sp.add_parser("silence"); x.add_argument("files", nargs="+"); x.add_argument("-o", "--output", required=True)
    x.add_argument("--threshold", type=float, help="dB; default adapts to the recording")
    x.add_argument("--min-pause", type=float, default=0.5); x.add_argument("--pad", type=float, default=0.12)
    x.add_argument("--min-keep", type=float, default=0.15); x.set_defaults(f=cmd_silence)
    x = sp.add_parser("transcribe"); x.add_argument("file"); x.add_argument("-o", "--output", required=True)
    x.add_argument("--lang", default="en"); x.add_argument("--engine", choices=["parakeet", "whisper"])
    x.add_argument("--model", default="small", help="whisper model size"); x.set_defaults(f=cmd_transcribe)
    x = sp.add_parser("render"); x.add_argument("plan"); x.add_argument("-o", "--output", required=True)
    x.add_argument("--draft", action="store_true"); x.add_argument("--map", action="store_true", help="print where each clip lands")
    x.set_defaults(f=cmd_render)
    x = sp.add_parser("check"); x.add_argument("file"); x.set_defaults(f=cmd_check)
    a = ap.parse_args()
    for t in ("ffmpeg", "ffprobe"):
        if not shutil.which(t):
            die(f"{t} not found; install ffmpeg (apt-get install ffmpeg / brew install ffmpeg)")
    a.f(a)


if __name__ == "__main__":
    main()
