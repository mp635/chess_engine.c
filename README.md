# A chess engine in C

Kestrel: a UCI chess engine in one C file, with a desktop app to play and analyze.

## Install (Arch Linux)
```bash
sudo pacman -S --needed base-devel python tk python-chess python-pillow
make install
```
Then open **Kestrel Chess** from your app menu (or run `kestrel-chess`). `make uninstall` removes it.
Saved games are kept in `~/.local/share/kestrel/games` and are not touched by uninstall.

## The app
- Play White or Black against Kestrel at 400–2200 Elo, or analyze freely
- Eval bar, blue best-move arrows and the top 3 engine lines (click a line to play its move)
- Opening name of the current position (Lichess opening database)
- Move list; step through the game with ← → (↑/↓ for start/end), the mouse wheel or the buttons;
  play a different move from any earlier position to branch
- Right-click drag to draw arrows, right-click a square to circle it
  (Shift = red, Ctrl/Alt = blue, Shift+Ctrl = yellow)
- Games are saved automatically; **Games** reopens them. **Import** takes a PGN or FEN; **Export**
  copies PGN/FEN or saves a .pgn file

## The engine
- Legal move generation verified against standard perft suites
- Alpha-beta search (PVS) with transposition table, quiescence, null move, late move reductions,
  futility and late-move pruning, aspiration windows
- Evaluation: PeSTO piece-square tables plus mobility, king safety, pawn structure, bishop pair, rooks on open files
- Opening book from the Lichess opening database (see `book/README.md`)
- UCI options: `MultiPV`, `UCI_LimitStrength` + `UCI_Elo`, `OwnBook`, `BookFile`, `Hash`
- Extra commands: `d` board, `legal` legal moves, `book` book entries, `go perft N`

Works with any UCI GUI too. Without the app: `make`, then e.g.
```
position startpos moves e2e4 e7e5
go movetime 2000
```

## Tests
```bash
make test
```

## Notes
- The Elo levels are estimates, not yet calibrated against rated opponents.
- Classic Arduinos (e.g. Uno, 2 KB RAM) are too small for the engine: use the Pi for the engine and
  the Arduino for motors and sensors.

## Credits
- Piece images: "cburnett" set by Colin M.L. Burnett, GPLv2+ (see `pieces/LICENSE`)
- Opening book: Lichess opening database, CC0
- Evaluation tables: PeSTO by Ronald Friederich
