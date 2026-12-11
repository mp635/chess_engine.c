#!/usr/bin/env python3
"""Builds the standalone Kestrel app for the OS it runs on, into dist/.

  Linux:   dist/Kestrel/ (folder), Kestrel-<v>-linux-x86_64.tar.gz, Kestrel-<v>-x86_64.AppImage
  Windows: dist/Kestrel/ (folder), Kestrel-<v>-windows-x64-setup.exe (needs Inno Setup's iscc)
  macOS:   dist/Kestrel.app, Kestrel-<v>-macos-<arch>.dmg

Needs: a C compiler, Python 3.10+ with tkinter, and `pip install pyinstaller pillow chess`.
Linux also needs appimagetool (set APPIMAGETOOL, or it is downloaded from the AppImage project on GitHub).
"""
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST, BUILD = os.path.join(ROOT, "dist"), os.path.join(ROOT, "build")
VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"


def run(*cmd, **kw):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def build_engine():
    out = os.path.join(BUILD, "engine", "kestrel-engine" + (".exe" if WIN else ""))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cc = os.environ.get("CC") or ("gcc" if WIN else "cc")
    extra = ["-static"] if WIN else []  # no MinGW runtime DLLs to ship
    run(cc, "-O2", "-std=c11", "-D_POSIX_C_SOURCE=200809L", f'-DKESTREL_VERSION="{VERSION}"',
        "-o", out, os.path.join(ROOT, "engine.c"), "-lpthread", "-lm", *extra)


def pyinstaller():
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", DIST, "--workpath", BUILD,
        os.path.join(ROOT, "packaging", "kestrel.spec"))


def linux():
    arch = platform.machine()
    # tarball: input for the Arch package
    name = f"Kestrel-{VERSION}-linux-{arch}"
    with tarfile.open(os.path.join(DIST, name + ".tar.gz"), "w:gz") as t:
        t.add(os.path.join(DIST, "Kestrel"), f"{name}/app")
        t.add(os.path.join(ROOT, "kestrel.desktop"), f"{name}/kestrel.desktop")
        t.add(os.path.join(ROOT, "assets", "kestrel.svg"), f"{name}/icons/kestrel.svg")
        for n in (32, 48, 64, 128, 256, 512):
            t.add(os.path.join(ROOT, "assets", f"kestrel-{n}.png"), f"{name}/icons/kestrel-{n}.png")

    appdir = os.path.join(BUILD, "AppDir")
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(os.path.join(DIST, "Kestrel"), os.path.join(appdir, "usr", "lib", "kestrel"), symlinks=True)
    shutil.copy(os.path.join(ROOT, "kestrel.desktop"), appdir)
    shutil.copy(os.path.join(ROOT, "assets", "kestrel-256.png"), os.path.join(appdir, "kestrel.png"))
    shutil.copy(os.path.join(ROOT, "assets", "kestrel-256.png"), os.path.join(appdir, ".DirIcon"))
    with open(os.path.join(appdir, "AppRun"), "w") as f:
        f.write('#!/bin/sh\nHERE="$(dirname "$(readlink -f "$0")")"\nexec "$HERE/usr/lib/kestrel/Kestrel" "$@"\n')
    os.chmod(os.path.join(appdir, "AppRun"), 0o755)
    tool = os.environ.get("APPIMAGETOOL") or os.path.join(BUILD, f"appimagetool-{arch}.AppImage")
    if not os.path.exists(tool):
        urllib.request.urlretrieve("https://github.com/AppImage/appimagetool/releases/download/continuous/"
                                   f"appimagetool-{arch}.AppImage", tool)
        os.chmod(tool, 0o755)
    env = dict(os.environ, ARCH=arch, APPIMAGE_EXTRACT_AND_RUN="1")  # works without FUSE (CI, containers)
    run(tool, "--no-appstream", appdir, os.path.join(DIST, f"Kestrel-{VERSION}-{arch}.AppImage"), env=env)


def windows():
    iscc = shutil.which("iscc") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    run(iscc, f"/DAppVer={VERSION}", os.path.join(ROOT, "packaging", "windows", "kestrel.iss"))


def macos():
    arch = platform.machine()  # arm64 or x86_64: each runner builds its own
    stage = os.path.join(BUILD, "dmg")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    run("cp", "-R", os.path.join(DIST, "Kestrel.app"), stage)  # cp -R keeps the bundle's symlinks
    os.symlink("/Applications", os.path.join(stage, "Applications"))
    run("hdiutil", "create", "-volname", "Kestrel", "-srcfolder", stage, "-ov", "-format", "UDZO",
        os.path.join(DIST, f"Kestrel-{VERSION}-macos-{arch}.dmg"))


if __name__ == "__main__":
    build_engine()
    pyinstaller()
    (windows if WIN else macos if MAC else linux)()
    print("done:", *sorted(os.listdir(DIST)))
