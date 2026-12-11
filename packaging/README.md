# Packaging

Kestrel ships as a standalone app: Python, Tk, python-chess, Pillow, the engine, the pieces and the opening
book are all inside the package. Users need no terminal, Python, pip or compiler.

| Platform | Package | Made by |
|---|---|---|
| Linux (any distro, x86_64) | `Kestrel-<v>-x86_64.AppImage` | PyInstaller + appimagetool |
| Arch Linux | `kestrel-chess-<v>-1-x86_64.pkg.tar.zst` | `arch/PKGBUILD` (repackages the Linux build) |
| Windows 10/11 x64 | `Kestrel-<v>-windows-x64-setup.exe` | PyInstaller + Inno Setup (`windows/kestrel.iss`) |
| macOS Apple Silicon / Intel | `Kestrel-<v>-macos-arm64.dmg`, `…-macos-x86_64.dmg` | PyInstaller + hdiutil |

Why these tools: the app is a Python/Tk program plus a C engine, so PyInstaller bundles it without changing
the code. Electron, Qt or Flutter would mean rewriting the GUI for no gain.

## Build locally

```bash
pip install pyinstaller pillow chess
python packaging/build.py      # or: make dist
```

This builds the app for the OS you run it on into `dist/`. You can't cross-build: Windows packages need
Windows and macOS packages need a Mac.

## Release

CI (`.github/workflows/build.yml`) builds every push. On each OS it installs the package, launches the app
with `--selftest` and uninstalls it. To publish a release:

1. Set the new version in `VERSION`.
2. Commit, then `git tag v<version>` and `git push --tags`.

The `release` job attaches all packages to a GitHub Release.

`--selftest` starts the full GUI and runs the engine for 6 seconds. It checks that:
- the engine answers and reaches depth 5 or more
- the opening names and the book are bundled
- no UI callback raised an error
- the UI never froze for more than 250 ms while the engine was thinking

It writes `selftest.json` to the log folder and exits with 0 (pass) or 1 (fail).

## Where the app keeps its files

| | Settings | Saved games | Logs |
|---|---|---|---|
| Linux | `~/.config/kestrel/settings.json` | `~/.local/share/kestrel/games` | `~/.local/state/kestrel` |
| Windows | `%APPDATA%\Kestrel\settings.json` | `%APPDATA%\Kestrel\games` | `%LOCALAPPDATA%\Kestrel\Logs` |
| macOS | `~/Library/Application Support/Kestrel/settings.json` | `…/Application Support/Kestrel/games` | `~/Library/Logs/Kestrel` |

The settings file is created on first launch. If it is corrupted, it is renamed to `settings.json.bad` and
defaults are used. Uninstalling never deletes saved games or settings. The About page (F1) shows these paths.

## Code signing (not done yet: it needs paid accounts)

The packages are **unsigned**. What that means for users, and how to fix it:

**macOS**
- Gatekeeper blocks unsigned apps downloaded from the internet.
- Workaround for users: right-click *Kestrel* → *Open* → *Open*. On macOS 15 and later: *System Settings* →
  *Privacy & Security* → *Open Anyway*.
- Public distribution needs an Apple Developer Program membership (99 USD/year) and a *Developer ID
  Application* certificate. The app must be signed with the hardened runtime, including the bundled `kestrel`
  engine and every `.dylib`/`.so`, for example: `codesign --deep --force --options runtime --timestamp -s
  "Developer ID Application: …" Kestrel.app`. Then notarise and staple it:
  `xcrun notarytool submit Kestrel.dmg --apple-id … --team-id … --wait` and
  `xcrun stapler staple Kestrel.dmg`.
- In CI, store the certificate (.p12) and an app-specific password as repository secrets, and import them
  into a temporary keychain before signing.
- PyInstaller already ad-hoc signs the arm64 build, which Apple Silicon needs to run it at all.

**Windows**
- SmartScreen shows "Windows protected your PC" for unsigned installers. Users click *More info* →
  *Run anyway*.
- To remove the warning, sign `Kestrel.exe`, `kestrel.exe` and the setup file with an Authenticode
  certificate (OV/EV from a CA, or Azure Trusted Signing) using `signtool sign /fd sha256 /tr <timestamp
  url> /td sha256`. Inno Setup can do this through its `SignTool=` directive.

**Linux**
- AppImages and pacman packages built locally need no signing. Publishing to the AUR would add a PKGBUILD
  that points at the release tarball with its checksum (CI writes that PKGBUILD as a release asset).

## Known limitations

- Linux runs under X11, or XWayland on Wayland compositors such as Hyprland, GNOME and KDE: Tk has no
  native Wayland backend. Hyprland enables XWayland by default. If you turned it off, Kestrel will not
  start.
- An AppImage is a single file, not an installed app. On first launch Kestrel offers to add itself to the
  applications menu, so launchers like rofi, wofi and fuzzel find it by name. To uninstall, delete the
  file; the menu entry has `TryExec` set, so launchers hide it once the file is gone. The leftover entry is
  `~/.local/share/applications/kestrel.desktop`.
- There is no automatic update check. Updating means installing the newer package: the Windows installer
  and `pacman -U` upgrade in place, and an AppImage is replaced by the new file.
- Builds are x86_64 only on Linux and Windows. macOS has separate Apple Silicon and Intel builds, not one
  universal app.
