"""QMM AutoEdit — free, CPU-only auto-editor. Our own AutoCut/Opus-Clip.

Two jobs, one engine:
  * SHORTEN  -> raw footage into an upload-ready 9:16 Short (dead-air cut, big
    karaoke captions, blurred-bg reframe, optional auto-pick best window).
  * POLISH LONG-FORM -> keep the full 16:9 video and full length, but tighten
    dead air + filler and burn captions. Editing, not just shortening.

Runs cloud-first on a no-GPU rig. Whisper captions are OPTIONAL: if faster-whisper
is absent the silence-cut + reframe still ships (graceful degrade, never a silent no-op).

Modes:
  short     9:16, dead-air cut, captions        (add --clip 60 to auto-pick best window)
  longform  keep aspect + full length, tighten dead air/filler, captions
  clean     keep aspect, dead-air cut only, no captions (fastest tighten)

Usage:
  python -m autoedit RAW.mp4                          # short (default)
  python -m autoedit RAW.mp4 --mode longform          # polish a whole long video
  python -m autoedit RAW.mp4 --mode short --clip 60    # best 60s -> Short
  python -m autoedit RAW.mp4 --mode clean              # just remove dead air
  python -m autoedit RAW.mp4 --out my_edit.mp4
  python -m autoedit RAW.mp4 --logo logo.png            # corner watermark + end card
  python -m autoedit RAW.mp4 --end-image card.png        # end on a different picture
  python -m autoedit RAW.mp4 --color "#FF5FA8"          # caption highlight color
  python -m autoedit RAW.mp4 --format mov              # mp4, mov or hevc (default: like RAW)
"""
from __future__ import annotations

import argparse
import colorsys
import json
import math
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Callable, Optional

# --- tunables -------------------------------------------------------------
SILENCE_DB = -30.0          # below this = "silence" (dBFS)
MIN_SILENCE = 0.45          # a gap must last this long (s) to be cut
KEEP_PAD = 0.12             # padding kept on each side of a loud segment (s)
LONG_MIN_SILENCE = 0.90     # long-form is gentler: only cut the big dead gaps
LONG_KEEP_PAD = 0.22        # and leave more breathing room
MIN_KEEP = 0.30             # drop kept segments shorter than this (s)
W, H = 1080, 1920           # 9:16 canvas
FONT_NAME = os.environ.get("AUTOEDIT_FONT", "Impact")  # any installed font; libass substitutes if absent
TEAL = "&H00A6B814"         # ASS = &HAABBGGRR ; default highlight
WHITE = "&H00F0F0F0"
BLACK_BG = "&H80000000"
MIN_CONTRAST = 7.0          # automatic caption color vs the dark caption outline (WCAG AAA)
WHISPER_MODEL = "base"      # tiny|base|small — base is the sweet spot on CPU/7GB
COLOR_NAMES = {             # --color also takes any hex value
    "teal": "14B8A6", "gold": "F0BE46", "red": "FF4545", "orange": "FF8C1A",
    "yellow": "FFE11A", "green": "33D166", "blue": "3B9DFF", "purple": "A970FF",
    "pink": "FF5FA8",
}
LOGO_CORNER_W = 0.26        # corner logo (glow included) fits within this share of frame width
LOGO_CORNER_H = 0.13        # ...and this share of height (stays below captions)
LOGO_GLOW = 0.13            # soft halo width, as a share of the artwork's short side
LOGO_HALO_OPACITY = 0.60    # 0 = no halo, 1 = solid
LOGO_MARGIN = 0.03          # gap from the frame edges, share of the short side
LOGO_END_W, LOGO_END_H = 0.80, 0.50   # end-card logo fits within this box
LOGO_END_SECONDS = 3.0      # default end-card length (s)
LOGO_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")

H264 = ["-c:v", "libx264", "-preset", "medium", "-crf", "20"]
FORMATS = {                 # --format -> file ending, video encoder settings
    "mp4":  (".mp4", H264),
    "mov":  (".mov", H264),
    # hvc1 is the tag Apple players need; "fast" keeps CPU encoding bearable
    "hevc": (".mp4", ["-c:v", "libx265", "-preset", "fast", "-crf", "24",
                      "-tag:v", "hvc1", "-x265-params", "log-level=error"]),
}


def format_like(src: str) -> str:
    """The format matching the source's file type, or mp4 if there is none."""
    return "mov" if src.lower().endswith(".mov") else "mp4"


# --- ffmpeg helpers -------------------------------------------------------
def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


Report = Optional[Callable[[float], None]]   # gets 0.0-1.0 as a step advances


def run_ffmpeg(args: list[str], seconds: float, report: Report = None) -> str:
    """Run ffmpeg, reporting how much of `seconds` of output is done. Returns its log."""
    cmd = ["ffmpeg", "-nostats", "-progress", "pipe:1", *args]
    done = 0.0
    with tempfile.TemporaryFile() as log:         # a file, so a long log cannot block ffmpeg
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log, text=True) as proc:
            for line in proc.stdout:
                key, _, value = line.strip().partition("=")
                if report and seconds > 0 and key == "out_time_us" and value.isdigit():
                    done = max(done, min(int(value) / 1e6 / seconds, 1.0))   # never backwards
                    report(done)
        log.seek(0)
        text = log.read().decode("utf-8", "replace")
    if proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, stderr=text)
    return text


def probe_duration(path: str) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "json", path]).stdout
    return float(json.loads(out)["format"]["duration"])


def has_audio(path: str) -> bool:
    out = run(["ffprobe", "-v", "error", "-select_streams", "a",
               "-show_entries", "stream=index", "-of", "json", path]).stdout
    return bool(json.loads(out).get("streams"))


def frame_size(path: str) -> tuple[int, int]:
    """Width/height as displayed (phone footage may carry a rotation flag)."""
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height:stream_side_data=rotation", "-of", "json", path]).stdout
    st = json.loads(out)["streams"][0]
    w, h = st["width"], st["height"]
    if any(abs(int(d.get("rotation", 0))) % 180 == 90 for d in st.get("side_data_list", [])):
        w, h = h, w
    return w, h


# --- silence detection & keep-list ---------------------------------------
@dataclass(frozen=True)
class Segment:
    start: float
    end: float

    @property
    def dur(self) -> float:
        return self.end - self.start


def detect_silences(path: str, min_silence: float, total: float = 0.0,
                    report: Report = None) -> list[Segment]:
    """Parse ffmpeg silencedetect -> list of silent Segments."""
    log = run_ffmpeg(
        ["-i", path, "-af",
         f"silencedetect=noise={SILENCE_DB}dB:d={min_silence}", "-f", "null", "-"],
        total, report)
    silences, start = [], None
    for line in log.splitlines():
        if "silence_start:" in line:
            start = float(line.split("silence_start:")[1].strip())
        elif "silence_end:" in line and start is not None:
            end = float(line.split("silence_end:")[1].split("|")[0].strip())
            silences.append(Segment(start, end))
            start = None
    return silences


def keep_segments(silences: list[Segment], total: float, pad: float) -> list[Segment]:
    """Invert silences into the loud parts we keep, padded and de-slivered."""
    keeps, cursor = [], 0.0
    for s in silences:
        loud_end = s.start + pad
        if loud_end - cursor >= MIN_KEEP:
            keeps.append(Segment(cursor, min(loud_end, total)))
        cursor = max(cursor, s.end - pad)
    if total - cursor >= MIN_KEEP:
        keeps.append(Segment(cursor, total))
    return keeps or [Segment(0.0, total)]


# --- best-clip finder (Opus-Clip style, audio-energy) ---------------------
def find_best_window(path: str, window: float, total: float) -> Segment:
    """Pick the `window`-second span with the highest speech energy."""
    if window >= total:
        return Segment(0.0, total)
    proc = subprocess.run(
        ["ffmpeg", "-i", path, "-af",
         "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level",
         "-f", "null", "-"], capture_output=True, text=True)
    times, rms, t = [], [], 0.0
    for line in proc.stderr.splitlines():
        if "pts_time:" in line:
            t = float(line.split("pts_time:")[1].strip())
        elif "RMS_level=" in line:
            val = line.split("RMS_level=")[1].strip()
            if val not in ("-inf", "inf", "nan"):
                times.append(t); rms.append(float(val))
    if not rms:
        return Segment(0.0, min(window, total))
    best_start, best_score, start = 0.0, -1e9, 0.0
    while start + window <= total:
        score = sum(r for tt, r in zip(times, rms) if start <= tt < start + window)
        if score > best_score:
            best_score, best_start = score, start
        start += 1.0
    return Segment(best_start, best_start + window)


# --- brand color ----------------------------------------------------------
def _luma(r: float, g: float, b: float) -> float:
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(r: float, g: float, b: float) -> float:
    """WCAG contrast ratio between a color and the dark caption outline (#101010)."""
    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return (_luma(linear(r), linear(g), linear(b)) + 0.05) / (linear(16 / 255) + 0.05)


def logo_color(path: str) -> str | None:
    """The logo's most prominent real color as an ASS color, or None if it has
    none (black/white/gray). Dark colors are lightened to stay readable."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1",
         "-vf", "scale=100:100:flags=neighbor,format=rgba", "-f", "rawvideo", "-"],
        check=True, capture_output=True).stdout
    buckets: dict[int, list[tuple[float, float, float]]] = {}
    for i in range(0, len(raw), 4):
        if raw[i + 3] < 200:                       # skip transparent pixels
            continue
        rgb = (raw[i] / 255, raw[i + 1] / 255, raw[i + 2] / 255)
        hue, sat, val = colorsys.rgb_to_hsv(*rgb)
        if sat < 0.15 or val < 0.15:               # skip white, gray, black
            continue
        buckets.setdefault(int(hue * 24) % 24, []).append(rgb)
    if not buckets:
        return None
    best = max(buckets.values(), key=len)
    if len(best) < 0.005 * len(raw) / 4:           # just a stray speck
        return None
    r, g, b = (sum(c) / len(best) for c in zip(*best))
    # brighten first (keeps hue and saturation), then blend toward white if needed
    while _contrast(r, g, b) < MIN_CONTRAST and max(r, g, b) < 1:
        lift = min(1.03, 1 / max(r, g, b))
        r, g, b = r * lift, g * lift, b * lift
    while _contrast(r, g, b) < MIN_CONTRAST:
        r, g, b = (c + (1 - c) * 0.03 for c in (r, g, b))
    return f"&H00{round(b * 255):02X}{round(g * 255):02X}{round(r * 255):02X}"


def parse_color(value: str) -> str:
    """'teal' or '#14B8A6' -> ASS color (&H00BBGGRR)."""
    text = value.strip().lower()
    code = COLOR_NAMES.get(text, text.removeprefix("#")).upper()
    if len(code) != 6 or any(c not in "0123456789ABCDEF" for c in code):
        raise argparse.ArgumentTypeError(
            f"'{value}' is not a color: use a hex value like '#14B8A6' "
            f"or one of {', '.join(COLOR_NAMES)}")
    return f"&H00{code[4:]}{code[2:4]}{code[:2]}"


# --- transcription (optional) --------------------------------------------
@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


def transcribe(path: str, report: Report = None) -> list[Word]:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("  [captions] faster-whisper not installed -> skipping captions")
        return []
    print(f"  [captions] transcribing with whisper '{WHISPER_MODEL}' (CPU)...")
    model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    segments, info = model.transcribe(path, word_timestamps=True, vad_filter=True)
    words: list[Word] = []
    for seg in segments:
        for w in (seg.words or []):
            txt = w.word.strip()
            if txt:
                words.append(Word(w.start, w.end, txt))
        if report and info.duration:
            report(min(seg.end / info.duration, 1.0))
    return words


def _ass_time(t: float) -> str:
    h = int(t // 3600); m = int((t % 3600) // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def build_ass(words: list[Word], path: str, play_w: int, play_h: int,
              group: int = 4, highlight: str = TEAL) -> None:
    """Karaoke-pop captions: small word groups, current word highlighted."""
    fs = int(play_h * 0.052)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_w}
PlayResY: {play_h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Base,{FONT_NAME},{fs},{WHITE},&H00101010,{BLACK_BG},1,4,2,2,60,60,{int(play_h*0.18)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for i in range(0, len(words), group):
        grp = words[i:i + group]
        for j, cur in enumerate(grp):
            seg_end = grp[j + 1].start if j + 1 < len(grp) else grp[-1].end
            parts = []
            for k, w in enumerate(grp):
                tok = w.text.upper().replace("{", "").replace("}", "").strip(", ")
                parts.append(f"{{\\c{highlight}}}{tok}{{\\c{WHITE}}}" if k == j else tok)
            lines.append(f"Dialogue: 0,{_ass_time(cur.start)},{_ass_time(seg_end)},"
                         f"Base,,0,0,0,,{' '.join(parts)}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(lines) + "\n")


# --- render ---------------------------------------------------------------
def _select_expr(keeps: list[Segment]) -> str:
    return "+".join(f"between(t,{s.start:.3f},{s.end:.3f})" for s in keeps)


def render_cut(src: str, keeps: list[Segment], out: str, report: Report = None) -> None:
    """Concatenate the kept segments back into one continuous clip."""
    expr = _select_expr(keeps)
    run_ffmpeg(["-y", "-loglevel", "error", "-i", src,
                "-vf", f"select='{expr}',setpts=N/FRAME_RATE/TB",
                "-af", f"aselect='{expr}',asetpts=N/SR/TB",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", out], sum(k.dur for k in keeps), report)


def _fit(box_w: float, box_h: float) -> str:
    """Scale filter: largest size inside the box, keeping the logo's shape."""
    return (f"scale={int(box_w)}:{int(box_h)}:"
            "force_original_aspect_ratio=decrease,format=rgba")


def flat_edge_color(path: str) -> str | None:
    """The image's border color as ffmpeg 0xRRGGBB, if its four corners are
    opaque and alike; None for photos and transparent images."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1",
         "-vf", "scale=100:100,format=rgba", "-f", "rawvideo", "-"],
        check=True, capture_output=True).stdout
    corners = [raw[(y * 100 + x) * 4:][:4] for y in (0, 99) for x in (0, 99)]
    if any(c[3] < 250 for c in corners):
        return None
    if any(max(c[k] for c in corners) - min(c[k] for c in corners) > 12 for k in range(3)):
        return None
    return "0x" + "".join(f"{sum(c[k] for c in corners) // 4:02X}" for k in range(3))


def soft_badge(logo: str, out: str) -> None:
    """Write the corner watermark: the artwork, fully intact, resting on a soft
    halo. The fade starts outside the artwork, so it never cuts into it."""
    fit = "scale=400:400:force_original_aspect_ratio=decrease,format=rgba"
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", logo, "-frames:v", "1", "-vf", fit,
         "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    w, h = frame_size(logo)
    scale = min(400 / w, 400 / h)
    w, h = round(w * scale), round(h * scale)
    if len(raw) != w * h * 4:
        sys.exit(f"ERROR: could not read logo: {logo}")
    px = [raw[i:i + 4] for i in range(0, len(raw), 4)]

    # "ink" is whatever stands out from the background (transparent or flat)
    corners = [px[0], px[w - 1], px[-w], px[-1]]
    clear = any(c[3] < 128 for c in corners)
    if clear:
        ink = [i for i, p in enumerate(px) if p[3] > 24]
    else:
        paper = tuple(sorted(c[k] for c in corners)[2] for k in range(3))
        ink = [i for i, p in enumerate(px)
               if max(abs(p[k] - paper[k]) for k in range(3)) > 24]
    if not ink:
        ink = list(range(len(px)))
    if clear:   # light artwork gets a dark halo, dark artwork a white one
        light = sum(_luma(*px[i][:3]) for i in ink) / len(ink) > 160
        paper = (24, 24, 24) if light else (255, 255, 255)

    xs, ys = [i % w for i in ink], [i // w for i in ink]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    half_w, half_h = (x1 - x0) / 2 + 1, (y1 - y0) / 2 + 1
    glow = max(8.0, 2 * min(half_w, half_h) * LOGO_GLOW)
    round_mark = 0.8 <= half_w / half_h <= 1.25
    if round_mark:
        radius = max(math.hypot(x - cx, y - cy) for x, y in zip(xs, ys)) + 2
        reach_x = reach_y = radius + glow
    else:
        reach_x, reach_y = half_w + glow, half_h + glow

    out_w, out_h = int(2 * reach_x), int(2 * reach_y)
    buf = bytearray(out_w * out_h * 4)
    for oy in range(out_h):
        dy = oy - out_h / 2
        sy = round(cy + dy)
        for ox in range(out_w):
            dx = ox - out_w / 2
            sx = round(cx + dx)
            # distance outside the solid core (a circle, or the artwork's box)
            if round_mark:
                d = math.hypot(dx, dy) - radius
            else:
                d = math.hypot(max(abs(dx) - half_w, 0), max(abs(dy) - half_h, 0))
            t = min(max(d / glow, 0.0), 1.0)
            alpha = 1 - t * t * (3 - 2 * t)          # smooth S-curve falloff
            color = paper
            if 0 <= sx < w and 0 <= sy < h:
                r, g, b, a = px[sy * w + sx]
                k = a / 255
                color = tuple(round(c * k + bg * (1 - k))
                              for c, bg in zip((r, g, b), paper))
            # the halo is see-through; the artwork itself stays solid
            solid = min(max(abs(c - bg) for c, bg in zip(color, paper)) / 96, 1.0)
            alpha *= LOGO_HALO_OPACITY + (1 - LOGO_HALO_OPACITY) * solid
            o = (oy * out_w + ox) * 4
            buf[o:o + 4] = bytes((*color, round(alpha * 255)))
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
         "-s", f"{out_w}x{out_h}", "-i", "-", "-frames:v", "1", out],
        input=bytes(buf), check=True, capture_output=True)


def render_final(cut: str, out: str, reframe: bool, ass: str | None,
                 logo: str | None = None, logo_seconds: float = 0.0,
                 end_image: str | None = None, report: Report = None,
                 fmt: str = "mp4") -> None:
    """Reframe to 9:16 blurred-bg (or keep aspect), burn captions, add logo
    watermark and end card."""
    if reframe:
        chain = [f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H},boxblur=40:2[bg];"
                 f"[0:v]scale={W}:-2:force_original_aspect_ratio=decrease[fg];"
                 f"[bg][fg]overlay=(W-w)/2:(H-h)/2[v]"]
    else:
        chain = ["[0:v]copy[v]"]
    last = "[v]"
    if ass:
        esc = ass.replace("\\", "/").replace(":", "\\:")
        chain.append(f"{last}ass='{esc}'[vo]")
        last = "[vo]"

    inputs = ["-i", cut]
    audio = has_audio(cut)
    audio_map, limit = "0:a", []
    dur = length = probe_duration(cut)
    if logo or end_image:
        fw, fh = (W, H) if reframe else frame_size(cut)
        end_card = logo_seconds > 0
        total = dur + logo_seconds
        after = f"enable='gte(t,{dur:.3f})'"

        if end_card:
            # hold the last frame, then blur + dim it (before the watermark goes
            # on, so no ghost of the corner logo shows behind the end card)
            chain.append(f"{last}tpad=stop_mode=clone:stop_duration={logo_seconds},"
                         f"gblur=sigma=30:{after},"
                         f"colorchannelmixer=rr=0.4:gg=0.4:bb=0.4:{after}[back]")
            last = "[back]"

        if logo:
            # corner watermark: the logo on a soft halo, built once as a still image
            badge = os.path.join(tempfile.mkdtemp(prefix="qmm_logo_"), "badge.png")
            soft_badge(logo, badge)
            n = inputs.count("-i")
            inputs += ["-i", badge]
            margin = int(min(fw, fh) * LOGO_MARGIN)
            hide = f":enable='lt(t,{dur:.3f})'" if end_card else ""
            chain.append(f"[{n}:v]{_fit(fw * LOGO_CORNER_W, fh * LOGO_CORNER_H)}[mark]")
            chain.append(f"{last}[mark]overlay={margin}:H-h-{margin}{hide}[marked]")
            last = "[marked]"

        if end_card:
            # fade the end image (or the full logo) in over the held frame
            fade = min(0.6, logo_seconds / 2)
            n = inputs.count("-i")
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", end_image or logo]
            if end_image:
                # whole picture, never cropped; a flat border color fills the rest
                pic = _fit(fw, fh)
                edge = flat_edge_color(end_image)
                if edge:
                    pic += f",pad={fw}:{fh}:(ow-iw)/2:(oh-ih)/2:color={edge}"
            else:
                pic = _fit(fw * LOGO_END_W, fh * LOGO_END_H)
            chain.append(f"[{n}:v]{pic},fade=t=in:st={dur:.3f}:d={fade:.3f}:alpha=1[full]")
            chain.append(f"{last}[full]overlay=(W-w)/2:(H-h)/2:{after}[carded]")
            last = "[carded]"
            limit = ["-t", f"{total:.3f}"]
            length = total
            if audio:
                chain.append(f"[0:a]apad=pad_dur={logo_seconds}[a]")
                audio_map = "[a]"

    cmd = ["-y", "-loglevel", "error", *inputs,
           "-filter_complex", ";".join(chain), "-map", last]
    if audio:
        cmd += ["-map", audio_map, "-c:a", "aac", "-b:a", "192k"]
    cmd += [*FORMATS[fmt][1], "-pix_fmt", "yuv420p", *limit, out]
    run_ffmpeg(cmd, length, report)


# --- modes ----------------------------------------------------------------
@dataclass(frozen=True)
class Mode:
    reframe: bool        # 9:16 blurred-bg vs keep source aspect
    captions: bool       # burn karaoke captions
    min_silence: float   # silence gap threshold
    keep_pad: float      # breathing room around kept audio


MODES = {
    "short":    Mode(reframe=True,  captions=True,  min_silence=MIN_SILENCE,      keep_pad=KEEP_PAD),
    "longform": Mode(reframe=False, captions=True,  min_silence=LONG_MIN_SILENCE, keep_pad=LONG_KEEP_PAD),
    "clean":    Mode(reframe=False, captions=False, min_silence=LONG_MIN_SILENCE, keep_pad=LONG_KEEP_PAD),
}


# --- orchestration --------------------------------------------------------
def autoedit(src: str, out: str, mode_name: str, clip: float | None,
             captions_override: bool | None, logo: str | None = None,
             logo_seconds: float = LOGO_END_SECONDS,
             color: str | None = None, end_image: str | None = None,
             progress: Callable[[str, float], None] | None = None,
             fmt: str = "mp4", pause: float | None = None) -> None:
    """Edit src into out. progress(stage, 0.0-1.0) is called along the way; the
    stages are "pauses", "cut", "captions" and "finish". pause overrides the mode's
    shortest gap to cut (seconds)."""
    def step(stage: str) -> Report:
        if not progress:
            return None
        progress(stage, 0.0)
        return lambda done: progress(stage, done)

    if not os.path.exists(src):
        sys.exit(f"ERROR: not found: {src}")
    for label, image in (("logo", logo), ("end image", end_image)):
        if not image:
            continue
        if not os.path.isfile(image):
            sys.exit(f"ERROR: {label} not found: {image}")
        if not image.lower().endswith(LOGO_EXTS):
            sys.exit(f"ERROR: {label} must be one of {', '.join(LOGO_EXTS)}: {image}")
    if end_image and logo_seconds <= 0:
        sys.exit("ERROR: --end-image needs an end card longer than 0 seconds")
    if pause is not None and not 0 < pause < math.inf:
        sys.exit("ERROR: the pause length must be more than 0 seconds")
    mode = MODES[mode_name]
    min_silence, keep_pad = mode.min_silence, mode.keep_pad
    if pause is not None:       # same cuts in every mode; short gaps get less padding
        min_silence, keep_pad = pause, min(KEEP_PAD, pause / 4)
    want_captions = mode.captions if captions_override is None else captions_override
    audio = has_audio(src)
    total = probe_duration(src)
    print(f"QMM AutoEdit [{mode_name}]  |  {os.path.basename(src)}  "
          f"({total:.1f}s, audio={audio})")

    work = tempfile.mkdtemp(prefix="qmm_autoedit_")
    stage = src

    # 1) optional best-clip crop (short mode only)
    if clip:
        win = find_best_window(src, clip, total) if audio else Segment(0.0, min(clip, total))
        print(f"  [clip] best {clip:.0f}s window @ {win.start:.1f}-{win.end:.1f}s")
        clipped = os.path.join(work, "clip.mp4")
        run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{win.start:.3f}", "-i", src,
             "-t", f"{win.dur:.3f}", "-c:v", "libx264", "-preset", "veryfast",
             "-crf", "20", "-pix_fmt", "yuv420p", clipped])
        stage, total = clipped, win.dur

    # 2) dead-air cut
    if audio:
        sils = detect_silences(stage, min_silence, total, step("pauses"))
        keeps = keep_segments(sils, total, keep_pad)
        cut_dur = sum(k.dur for k in keeps)
        tighter = 100 * (1 - cut_dur / total) if total else 0
        print(f"  [cut] {len(sils)} dead gaps removed -> {cut_dur:.1f}s ({tighter:.0f}% tighter)")
        cut = os.path.join(work, "cut.mp4")
        render_cut(stage, keeps, cut, step("cut"))
    else:
        print("  [cut] no audio -> keeping full footage (silence-cut skipped)")
        cut = stage

    # 3) captions on the cut clip (timing already correct post-cut)
    ass = None
    if want_captions and audio:
        words = transcribe(cut, step("captions"))
        if words:
            play_w, play_h = (W, H) if mode.reframe else frame_size(cut)
            ass = os.path.join(work, "caps.ass")
            highlight = color or TEAL
            if logo and not color:
                brand = logo_color(logo)
                if brand:
                    highlight = brand
                    rgb = brand[8:] + brand[6:8] + brand[4:6]
                    print(f"  [captions] highlight color from logo: #{rgb}")
                else:
                    print("  [captions] no usable color in logo -> keeping teal")
            build_ass(words, ass, play_w, play_h, highlight=highlight)
            print(f"  [captions] {len(words)} words burned")

    # 4) reframe + burn
    render_final(cut, out, mode.reframe, ass, logo, logo_seconds, end_image,
                 step("finish"), fmt)
    print(f"BUILT  {out}  ({probe_duration(out):.1f}s)  <- upload-ready")


def main() -> None:
    ap = argparse.ArgumentParser(description="QMM AutoEdit — free auto-editor")
    ap.add_argument("src", help="video file to edit")
    ap.add_argument("--mode", choices=list(MODES), default="short",
                    help="short: 9:16 with captions (default); longform: keep aspect, "
                         "trim long pauses, caption; clean: trim long pauses only")
    ap.add_argument("--out", default=None, metavar="FILE",
                    help="output path (default: next to the source, e.g. "
                         "RAW_QMM_short.mp4)")
    ap.add_argument("--format", choices=list(FORMATS), default=None,
                    help="mp4: plays anywhere; mov: for Apple and pro editors; hevc: smaller "
                         "mp4, slower to make (default: same type as the source, else mp4)")
    ap.add_argument("--pause", type=float, default=None, metavar="SECONDS",
                    help="cut pauses at least this long (default: 0.45 in short mode, "
                         "0.9 in longform and clean)")
    ap.add_argument("--clip", type=float, default=None, metavar="N",
                    help="first keep only the loudest N-second window")
    cap = ap.add_mutually_exclusive_group()
    cap.add_argument("--captions", dest="captions", action="store_true", default=None,
                     help="burn captions, e.g. in clean mode (needs faster-whisper)")
    cap.add_argument("--no-captions", dest="captions", action="store_false",
                     help="do not burn captions")
    ap.add_argument("--logo", default=None, metavar="IMAGE",
                    help="logo image: bottom-left watermark + end card")
    ap.add_argument("--end-image", default=None, metavar="IMAGE",
                    help="picture to show on the end card instead of the logo")
    ap.add_argument("--end-seconds", "--logo-seconds", dest="logo_seconds",
                    type=float, default=LOGO_END_SECONDS, metavar="SECONDS",
                    help="end-card length (default: 3, 0 = no end card)")
    ap.add_argument("--color", type=parse_color, default=None,
                    help="highlighted caption word: name or hex like '#14B8A6' "
                         "(default: logo color, else teal)")
    a = ap.parse_args()
    suffix = {"short": "_QMM_short", "longform": "_QMM_edit", "clean": "_QMM_clean"}[a.mode]
    fmt = a.format or format_like(a.src)
    out = a.out or os.path.splitext(a.src)[0] + suffix + FORMATS[fmt][0]
    autoedit(a.src, out, a.mode, a.clip, a.captions, a.logo, a.logo_seconds, a.color,
             a.end_image, fmt=fmt, pause=a.pause)


if __name__ == "__main__":
    main()
