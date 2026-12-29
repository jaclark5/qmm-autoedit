# PyInstaller recipe: a self-contained app with Python, FFmpeg and the caption
# model inside. Windows and Linux get one file, macOS gets AutoEdit.app.
# PyInstaller builds for the system it runs on, so each one has to be built on
# that system (.github/workflows/desktop-app.yml does all three).
#
#   FFMPEG_DIR = folder holding ffmpeg and ffprobe
#   MODEL_DIR  = folder holding the faster-whisper "base" model
import os
import sys
from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.dirname(SPECPATH)
EXE_EXT = ".exe" if os.name == "nt" else ""
FFMPEG_DIR = os.path.abspath(os.environ["FFMPEG_DIR"])
MODEL_DIR = os.path.abspath(os.environ["MODEL_DIR"])
tools = [(os.path.join(FFMPEG_DIR, n + EXE_EXT), ".") for n in ("ffmpeg", "ffprobe")]
model = [(os.path.join(MODEL_DIR, n), "model")
         for n in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")]

a = Analysis(
    ["app.py"],
    pathex=[ROOT],
    binaries=tools,
    datas=[*model, *collect_data_files("faster_whisper")],
    hiddenimports=["faster_whisper"],
    excludes=["torch", "matplotlib", "scipy", "pandas", "IPython"],
)
MAC = sys.platform == "darwin"
exe = EXE(
    PYZ(a.pure), a.scripts, *([] if MAC else [a.binaries, a.datas]),
    [("X utf8_mode=1", None, "OPTION")],        # FFmpeg talks UTF-8; Windows defaults to cp1252
    name="AutoEdit",
    exclude_binaries=MAC,
    console=False,
    upx=False,
)
if MAC:                                         # a .app is a folder, so nothing unpacks at launch
    BUNDLE(
        COLLECT(exe, a.binaries, a.datas, name="AutoEdit", upx=False),
        name="AutoEdit.app",
        bundle_identifier="qmm.autoedit",
        info_plist={"LSMinimumSystemVersion": "14.0", "NSHighResolutionCapable": True},
    )
