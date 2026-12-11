# Kestrel — a chess engine in C

A small, dependency-free UCI chess engine (one C file). Built to run on a Raspberry Pi
inside a self-moving chessboard.

## Features
- Legal move generation, verified against standard perft suites
- Alpha-beta search (PVS) with transposition table, quiescence, null move, LMR, killer/history ordering
- Tapered PeSTO evaluation
- **Eval bar**: reports `score cp` / `score mate` every iteration
- **Best-move arrow**: reports the principal variation (`pv`)
- **Top lines for opening study**: `MultiPV` 1–10 (best, 2nd best, 3rd best…)
- **Difficulty levels**: `UCI_LimitStrength` + `UCI_Elo` (400–2200)

## Build and test
```bash
make
make test
```

## Use it with a GUI
Any UCI GUI works. [En Croissant](https://encroissant.org) (free) shows the eval bar,
best-move arrows and multiple lines: *Engines → Add new → Local* and pick the `kestrel` binary.

Or talk to it directly:
```
uci
setoption name MultiPV value 3
position startpos moves e2e4 e7e5
go movetime 2000
```
Play at a set level:
```
setoption name UCI_LimitStrength value true
setoption name UCI_Elo value 1200
```
Extra commands: `d` prints the board, `go perft N` counts positions.

## Notes
- The Elo levels are approximate, not calibrated against rated players.
- Runs on any Raspberry Pi with `make`. Classic Arduinos (e.g. Uno, 2 KB RAM) are too small;
  use the Arduino for motors/sensors and the Pi for the engine.
