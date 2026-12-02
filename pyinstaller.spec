# -*- mode: python ; coding: utf-8 -*-
# Build:  pyinstaller --noconfirm pyinstaller.spec        (see scripts/build_windows.ps1)
# One-folder build (default, most reliable): dist/ChildLifeVitalCompliance/ChildLifeVitalCompliance.exe
# Optional one-file build: set the environment variable CLVCR_ONEFILE=1 before running.
import os
onefile = os.environ.get("CLVCR_ONEFILE") == "1"

a = Analysis(
    ["run_app.py"],
    pathex=["."],
    datas=[("frontend/templates", "frontend/templates"), ("frontend/static", "frontend/static")],
    hiddenimports=["lxml._elementpath", "lxml.etree", "xlsxwriter"],
    excludes=["tkinter", "pytest", "openpyxl", "unittest.mock", "pydoc"],
    noarchive=False,
)
pyz = PYZ(a.pure)

if onefile:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="ChildLifeVitalCompliance",
              console=False, upx=False, runtime_tmpdir=None)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ChildLifeVitalCompliance", console=False, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="ChildLifeVitalCompliance", upx=False)
