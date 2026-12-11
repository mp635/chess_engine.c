# A chess engine in C

**Kestrel** is a chess engine written from scratch in C, with a desktop app to play against it or
analyze games — eval bar, best-move arrows, top engine lines and the Lichess opening database built in.

![Kestrel analyzing the Sicilian Najdorf](screenshot.png)

## Features

**Play and analyze**
- **Play vs computer**: choose Kestrel's rating (**400–2200**); its thinking stays hidden while you play.
  Use **⇅ Flip board** to play Black
- **Analysis**: live **eval bar**, blue **best-move arrows** and the **top 3 engine lines** (click a line
  to play it). Finished a game? Switch to Analysis to review it
- Smooth piece animations; drag pieces or click to move
- Shows the **opening name** of the current position (3,865 named openings)
- Click any move in the list to jump to it, or step with ← → (↑/↓ start/end), the mouse wheel or the buttons;
  play a different move from any earlier position to try another line
- **Draw on the board** like on lichess: right-click drag for arrows, right-click a square for a circle
  (Shift = red, Ctrl/Alt = blue, Shift+Ctrl = yellow)
- **Game history**: every game is saved automatically and can be reopened from *Games*
- **Import / export** games as PGN or positions as FEN

**The engine**
- Legal move generation verified against standard perft test positions
- Alpha-beta search (PVS) with transposition table, quiescence search, null move, late move reductions,
  futility and late-move pruning, aspiration windows
- Evaluation: piece-square tables plus mobility, king safety, pawn structure, bishop pair and rooks on open files
- Opening book built from the Lichess opening database, weighted toward sound, popular lines
- Speaks the standard **UCI** protocol, so it also works in other chess apps (En Croissant, Arena, Cute Chess…)

## Install (Arch Linux)

```bash
sudo pacman -S --needed base-devel git python tk python-pillow
pip install --user --break-system-packages chess
git clone https://github.com/mp635/chess_engine.c
cd chess_engine.c
make install
```

`python-chess` is not in Arch's official repos: install it with pip as above, or from the AUR (`yay -S python-chess`).

## Start

Open **Kestrel Chess** from your app menu, or run:

```bash
kestrel-chess
```

If that command is not found, `~/.local/bin` is not on your PATH; run `python3 ~/.local/lib/kestrel/gui.py` instead.
To update later: `git pull && make install`. To remove: `make uninstall` (your saved games stay in
`~/.local/share/kestrel/games`).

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
| `Makefile` | Build, test, install |

## Roadmap

- Calibrate the Elo levels against rated opponents (they are estimates today)
- Tune the evaluation on real game data
- Run on a Raspberry Pi inside a self-moving chessboard

## Credits

- Opening data: [Lichess opening database](https://github.com/lichess-org/chess-openings) (CC0)
- Piece images: "cburnett" set by Colin M.L. Burnett, GPLv2+ (see `pieces/LICENSE`)
- Evaluation tables: PeSTO by Ronald Friederich
