# QMM AutoEdit

Free, CPU-only auto-editor: cuts dead air, burns karaoke captions and reframes to 9:16.

Requires Python 3.9+ and [FFmpeg](https://ffmpeg.org).

```bash
git clone https://github.com/respectfulnrespected59-source/qmm-autoedit.git
cd qmm-autoedit
python3 -m venv .venv && source .venv/bin/activate
pip install ".[captions]"
python -m autoedit RAW.mp4                   # 9:16 Short
python -m autoedit RAW.mp4 --mode longform   # keep aspect, tighten and caption
python -m autoedit RAW.mp4 --mode clean      # cut dead air only
```

## Options

| Option | What it does |
|--------|--------------|
| `--mode short` | 9:16 with blurred background, cuts pauses of 0.45s+, captions (default) |
| `--mode longform` | Keeps source aspect, cuts pauses of 0.9s+, captions |
| `--mode clean` | Like `longform` without captions |
| `--out FILE` | Output path (default: next to the source, e.g. `RAW_QMM_short.mp4`) |
| `--clip N` | First keeps only the loudest N-second window |
| `--captions` / `--no-captions` | Forces captions on or off |
| `--color COLOR` | Highlighted caption word: `teal`, `gold`, `red`, `orange`, `yellow`, `green`, `blue`, `purple`, `pink` or a quoted hex such as `"#14B8A6"` (default: logo color, else teal) |
| `--logo IMAGE` | Bottom-left watermark and end card |
| `--end-image IMAGE` | Shows this picture on the end card instead of the logo; works without `--logo` |
| `--end-seconds SECONDS` | End-card length, added to the video (default 3, `0` = none); also `--logo-seconds` |
| `-h`, `--help` | Lists the options |

Images can be PNG, JPG, WEBP, BMP or TIFF. Set the `AUTOEDIT_FONT` environment variable to change the caption font (default `Impact`).

[Contributing](CONTRIBUTING.md) · [MIT License](LICENSE) · Built by Quantum Melanin Media
