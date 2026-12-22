# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（Windows / macOS / Linux 通用）。

用法：
    pyinstaller --noconfirm --clean packaging/powerlens.spec

产物：
    dist/PowerLens/PowerLens(.exe)   目录式，启动快
    dist/PowerLens.app               macOS 额外生成

想要单文件（启动慢 1~2 秒、体积更大），把最后一行改成：
    exe = EXE(pyz, a.scripts, a.binaries, a.zipfiles, a.datas, name='PowerLens', console=False)
"""
import os
import sys

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 - SPECPATH 由 PyInstaller 注入

datas = [(os.path.join(ROOT, "powerlens", "web"), "web")]
hiddenimports = collect_submodules("psutil")

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "powerlens", "__main__.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PowerLens",
    debug=False,
    strip=False,
    upx=False,
    console=(os.environ.get("POWERLENS_CONSOLE") == "1"),  # 需要看日志时设 POWERLENS_CONSOLE=1
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="PowerLens",
)

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name="PowerLens.app",
        bundle_identifier="com.powerlens.monitor",
        info_plist={
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            "CFBundleShortVersionString": "0.1.0",
        },
    )
