# -*- mode: python ; coding: utf-8 -*-
# Build: pyinstaller desktop/seo-crawler.spec  (dalla cartella principale del repo)
import os
import sys

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
sys.path.insert(0, ROOT)

datas = [(os.path.join(ROOT, "app", "templates"), "app/templates"), (os.path.join(ROOT, "app", "static"), "app/static")]
binaries = []
hiddenimports = collect_submodules("uvicorn") + collect_submodules("app")
for pkg in ("playwright",):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SEO-Crawler",
    console=True,
    upx=False,
    icon=None,
)
