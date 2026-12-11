# A chess engine in C

**Kestrel** is a chess engine written from scratch in C, with a desktop app to play against it or
analyze games — eval bar, best-move arrows, top engine lines and the Lichess opening database built in.

![Kestrel reviewing the Opera Game](screenshot.png)

## Features

**Play and analyze**
- **Modes**: Analysis, **Play vs Kestrel** (level 400–2200, approximate; pick your colour and a clock),
  **Two players** on one board, and **Engine match** (Kestrel vs Kestrel at two levels)
- **Clocks** with increment (1+0 up to 30+0) — or play without one
- **Engine panel** from the engine's real output: eval, depth/seldepth, nodes, speed, time, hash usage,
  1–5 candidate lines (click one to play it), opening-book moves with their weights
- **Evaluation graph** of the game — click it to jump to a move
- **Game review**: labels every move best / good / inaccuracy / mistake / blunder from the drop in
  expected score, lists the critical moments with the engine's preferred move
  ([method](docs/REVIEW.md)). No made-up accuracy percentage
- **Variations**: play a different move anywhere to start a side line; the game is kept. Right-click a move to
  promote it, make it the main line or delete it. PGN export keeps the variations
- Drag or click to move, legal-move hints, graphical promotion picker, optional animations that never delay play
- Three board themes and three piece sets (Settings), coordinates on/off, flip with **F**
- Opening name and ECO code of the current position (3,865 named openings)
- **Draw on the board**: right-click drag for arrows, right-click a square for a circle
  (Shift = red, Ctrl/Alt = blue, Shift+Ctrl = yellow)
- **Game history**: every game is saved automatically and can be reopened from *Games*
- **Import / export** games as PGN or positions as FEN
- Keyboard: ← → step, Home/End, F flip, R review, Space analysis on/off, Ctrl+N/O/S, F11 full screen, F1 help

**The engine**
- Legal move generation verified against standard perft test positions
- Alpha-beta search (PVS) with transposition table, quiescence search, null move, late move reductions,
  futility and late-move pruning, aspiration windows
- Evaluation: piece-square tables plus mobility, king safety, pawn structure, bishop pair and rooks on open files
- Opening book built from the Lichess opening database, weighted toward sound, popular lines
- Speaks the standard **UCI** protocol, so it also works in other chess apps (En Croissant, Arena, Cute Chess…)

## Download and install

Get the package for your system from the **[latest release](https://github.com/mp635/chess_engine.c/releases/latest)**.
Nothing else needs installing — Python and every library are bundled.

| System | File | How |
|---|---|---|
| **Windows 10/11** | `Kestrel-…-windows-x64-setup.exe` | Run it. Kestrel appears in the Start Menu (and on the desktop if you tick the box). |
| **macOS** (Apple Silicon or Intel) | `Kestrel-…-macos-arm64.dmg` / `…-x86_64.dmg` | Open the dmg and drag Kestrel to Applications. The first time, right-click it → **Open** (the app is not yet signed by Apple). |
| **Arch Linux** | `kestrel-chess-…-x86_64.pkg.tar.zst` | `sudo pacman -U kestrel-chess-*.pkg.tar.zst`, then open **Kestrel** from your launcher. |
| **Any Linux** | `Kestrel-…-x86_64.AppImage` | Make it executable (file properties, or `chmod +x`) and double-click it. It offers to add itself to your applications menu, so you can then find it by name (works with rofi, wofi, fuzzel on Hyprland too). |

Windows may show "Windows protected your PC" because the installer is not code-signed: click
*More info* → *Run anyway*. See [packaging/README.md](packaging/README.md) for where settings, saved games and
logs are kept, how uninstalling works, and known limitations.

**Uninstall:** Windows *Settings → Apps → Kestrel → Uninstall*; macOS drag Kestrel from Applications to the
Bin; Arch `sudo pacman -R kestrel-chess`; AppImage delete the file. Your saved games are kept.

## Build from source (Arch Linux)

```bash
sudo pacman -S --needed base-devel git python tk python-pillow
pip install --user --break-system-packages chess
git clone https://github.com/mp635/chess_engine.c
cd chess_engine.c
make install
```

`python-chess` is not in Arch's official repos: install it with pip as above, or from the AUR (`yay -S python-chess`).
Open **Kestrel** from your app menu, or run `kestrel-chess`. If that command is not found, `~/.local/bin` is not
on your PATH. To update: `git pull && make install`. To remove: `make uninstall`.
To build the standalone packages yourself: `make dist` (see [packaging/README.md](packaging/README.md)).

## Use the engine on its own

```bash
make
./kestrel
```
```
uci
setoption name MultiPV value 3
position startpos moves e2e4 e7e5
go movetime 2000
```

| UCI option | What it does |
|---|---|
| `MultiPV` | Number of best lines to show (1–10) |
| `UCI_LimitStrength`, `UCI_Elo` | Play at a chosen strength (400–2200) |
| `OwnBook`, `BookFile` | Turn the opening book on/off, or use another Polyglot book |
| `Hash` | Transposition table size in MB |

Extra commands: `d` shows the board, `legal` lists legal moves, `book` lists book moves, `go perft N` counts positions.

## Tests

```bash
make test
```

Runs the move-generator checks (perft), a mate-finding check, and the opening-book tests.

## Project layout

| Path | What it is |
|---|---|
| `engine.c` | The engine |
| `gui.py` | The desktop app |
| `book/` | Opening book: Lichess source data, build script, book file, tests |
| `pieces/` | Piece images |
| `assets/` | App icon (SVG source and exported sizes) |
| `packaging/` | Standalone app builds: PyInstaller spec, Windows installer, Arch PKGBUILD |
| `.github/workflows/` | CI: builds, installs and tests the app on Linux, Windows and macOS; publishes releases |
| `Makefile` | Build, test, install |

## Roadmap

- Calibrate the Elo levels against rated opponents (they are estimates today)
- Tune the evaluation on real game data
- Run on a Raspberry Pi inside a self-moving chessboard

## Credits

- Opening data: [Lichess opening database](https://github.com/lichess-org/chess-openings) (CC0)
- Piece images: "cburnett" set by Colin M.L. Burnett, GPLv2+ (see `pieces/LICENSE`)
- Evaluation tables: PeSTO by Ronald Friederich
- Full list, including bundled libraries: [CREDITS.txt](CREDITS.txt)

## Licence

GPL-3.0-or-later (see [LICENSE](LICENSE)). The packaged app bundles python-chess, which is GPLv3, so the
packages have to be distributed under GPLv3-compatible terms.
