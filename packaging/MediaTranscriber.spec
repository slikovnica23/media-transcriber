# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import importlib.util

from PyInstaller.utils.hooks import collect_all


project_root = Path(SPECPATH).resolve().parent

datas = []
binaries = []
hiddenimports = []
for package_name in ("faster_whisper", "ctranslate2", "av", "yt_dlp"):
    package_datas, package_binaries, package_hiddenimports = collect_all(package_name)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

# 说话人分离是可选功能。只有构建环境安装了可选依赖时，才把它们放入
# Windows 程序；普通转写版本不需要携带 PyTorch 等大型组件。
for package_name in ("pyannote.audio", "torch", "torchcodec"):
    try:
        available = importlib.util.find_spec(package_name) is not None
    except ModuleNotFoundError:
        available = False
    if not available:
        continue
    package_datas, package_binaries, package_hiddenimports = collect_all(package_name)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports


a = Analysis(
    [str(project_root / "media_transcriber_gui.py")],
    pathex=[str(project_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MediaTranscriber",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="MediaTranscriber",
)
