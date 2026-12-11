# PyInstaller spec: one folder with Python, Tk, python-chess, Pillow, the engine and assets.
import glob
import os
import sys

root = os.path.abspath(os.path.join(SPECPATH, ".."))
version = open(os.path.join(root, "VERSION")).read().strip()
engine = os.path.join(root, "build", "engine", "kestrel-engine" + (".exe" if sys.platform == "win32" else ""))
icon = os.path.join(root, "assets", "kestrel.ico" if sys.platform == "win32" else "kestrel-1024.png")

datas = [(os.path.join(root, "pieces"), "pieces"),
         (os.path.join(root, "book", "book.bin"), "book"),
         (os.path.join(root, "book", "openings.tsv"), "book")]
datas += [(os.path.join(root, f), ".") for f in ("VERSION", "CREDITS.txt", "LICENSE")]
datas += [(f, "assets") for f in glob.glob(os.path.join(root, "assets", "kestrel-*.png"))
          if os.path.basename(f) in ("kestrel-32.png", "kestrel-64.png", "kestrel-256.png")]

a = Analysis([os.path.join(root, "gui.py")], binaries=[(engine, ".")], datas=datas,
             hiddenimports=["PIL._tkinter_finder"],  # ImageTk needs it; PyInstaller misses it
             excludes=["numpy", "unittest", "pydoc", "test", "chess.variant", "chess.svg"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Kestrel", console=False, icon=icon)
coll = COLLECT(exe, a.binaries, a.datas, name="Kestrel")
if sys.platform == "darwin":
    app = BUNDLE(coll, name="Kestrel.app", icon=icon, bundle_identifier="io.github.mp635.kestrel",
                 version=version,
                 info_plist={"CFBundleName": "Kestrel", "CFBundleDisplayName": "Kestrel",
                             "CFBundleShortVersionString": version, "CFBundleVersion": version,
                             "NSHighResolutionCapable": True,
                             "LSApplicationCategoryType": "public.app-category.board-games",
                             "NSHumanReadableCopyright": "GPL-3.0-or-later"})
