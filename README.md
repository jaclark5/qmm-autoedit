# QMM AutoEdit

Free, CPU-only auto-editor: cuts dead air, burns karaoke captions and reframes to 9:16.

There are two ways to use it: [download the app](#download-the-app) and click buttons, or [install the code](#install-and-run-the-code) and type commands, which gives you more options.

### Download the app

Nothing else needs installing, and it works offline. Get the file for your computer from the [latest release](https://github.com/jaclark5/qmm-autoedit/releases/latest):

| Computer | File | First launch |
|----------|------|--------------|
| Windows 10 or 11 (64-bit) | [AutoEdit-Windows.exe](https://github.com/jaclark5/qmm-autoedit/releases/latest/download/AutoEdit-Windows.exe) | Double-click it. If Windows says it protected your PC, choose **More info**, then **Run anyway**. |
| Mac with Apple silicon (M1 or later), macOS 14+ | [AutoEdit-macOS.zip](https://github.com/jaclark5/qmm-autoedit/releases/latest/download/AutoEdit-macOS.zip) | Unzip and open **AutoEdit**. If macOS blocks it, go to **System Settings > Privacy & Security** and choose **Open Anyway**. |
| Linux (64-bit Intel/AMD), Ubuntu 24.04 or similar and newer | [AutoEdit-Linux.tar.gz](https://github.com/jaclark5/qmm-autoedit/releases/latest/download/AutoEdit-Linux.tar.gz) | Run `tar -xzf AutoEdit-Linux.tar.gz`, then `./AutoEdit`. |

The warnings appear because the app is not signed. On an Intel Mac, install the code instead.

In the app:

1. Choose your **video**.
2. If you want, choose a **logo** (corner watermark and end card) and an **end image** (shown on the end card instead of the logo).
3. Turn **Add captions** on or off, and pick a **caption color** if you don't want the automatic one.
4. Set how long a pause has to be before it is cut (0.5 seconds to start with).
5. Choose the **video shape** (vertical 9:16, or keep the original) and the **export format**. The format matches your original if it is an MP4 or MOV; anything else is saved as MP4. HEVC makes a smaller file but takes longer.
6. Click **Make my video**. The window shows each stage and how far along it is. The new video is saved next to the original, with `_edited` added to its name.

### Install and run the code

Requires Python 3.9+ and [FFmpeg](https://ffmpeg.org) (with `ffmpeg` and `ffprobe` on your `PATH`).

On a Mac, Homebrew's standard `ffmpeg` cannot burn captions. Run `brew install ffmpeg-full`, then `export PATH="$(brew --prefix ffmpeg-full)/bin:$PATH"`.

```bash
git clone https://github.com/jaclark5/qmm-autoedit.git
cd qmm-autoedit
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install ".[captions]"
python -m autoedit RAW.mp4                   # 9:16 Short
python -m autoedit RAW.mp4 --mode longform   # keep aspect, tighten and caption
python -m autoedit RAW.mp4 --mode clean      # cut dead air only
```

## Command options

| Option | What it does |
|--------|--------------|
| `--mode short` | 9:16 with blurred background, cuts pauses of 0.45s+, captions (default) |
| `--mode longform` | Keeps source aspect, cuts pauses of 0.9s+, captions |
| `--mode clean` | Like `longform` without captions |
| `--out FILE` | Output path (default: next to the source, e.g. `RAW_QMM_short.mp4`) |
| `--format FORMAT` | `mp4`, `mov` or `hevc` (a smaller MP4, slower to make). Default: `mov` for a MOV source, else `mp4`. With `--out`, the file name's ending decides between MP4 and MOV |
| `--pause SECONDS` | Cuts pauses at least this long, in any mode (default: 0.45 for `short`, 0.9 for `longform` and `clean`) |
| `--clip N` | First keeps only the loudest N-second window |
| `--captions` / `--no-captions` | Forces captions on or off |
| `--color COLOR` | Highlighted caption word: `teal`, `gold`, `red`, `orange`, `yellow`, `green`, `blue`, `purple`, `pink` or a quoted hex such as `"#14B8A6"` (default: logo color, else teal) |
| `--logo IMAGE` | Bottom-left watermark and end card |
| `--end-image IMAGE` | Shows this picture on the end card instead of the logo; works without `--logo` |
| `--end-seconds SECONDS` | End-card length, added to the video (default 3, `0` = none); also `--logo-seconds` |
| `-h`, `--help` | Lists the options |

Images can be PNG, JPG, WEBP, BMP or TIFF. Set the `AUTOEDIT_FONT` environment variable to change the caption font (default `Impact`).

## Building the app

`desktop_app/` holds the window and its build recipe. To publish new downloads for all three systems, open the **Actions** tab on GitHub, choose [Desktop apps](.github/workflows/desktop-app.yml) and click **Run workflow**. It builds and tests each app, then adds them to a new release.

[Contributing](CONTRIBUTING.md) · [MIT License](LICENSE) · Built by Quantum Melanin Media
