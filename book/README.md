# Opening book

Kestrel's opening book is built from the **Lichess opening database**
(https://github.com/lichess-org/chess-openings), released under **CC0** (public domain).
The five source files are kept unchanged in `src/`.

| File | What it is |
|---|---|
| `src/[a-e].tsv` | Lichess source: ECO code, name, PGN |
| `openings.tsv` | Every named line: ECO, name, PGN, UCI moves, EPD of the final position |
| `book.bin` | The book the engine uses, in the standard Polyglot format |
| `evals.tsv` | Cached Kestrel evaluations of every book move |
| `build_book.py` | Builds the three files above from `src/` |
| `test_book.py` | Book tests |

**How moves are chosen.** Every position along every line is indexed by its Polyglot Zobrist key, so
transpositions share entries. Each book move was scored by Kestrel's own search (depth 10). Moves more
than 50 cp worse than the best book move in that position, or worse than −150 cp for the side moving,
are dropped. The rest are weighted by closeness to the best move times the number of named database
lines that continue through the move. No master-game statistics are used: none were available to the build.

Rebuild with `make book`, test with `python3 book/test_book.py`.
Engine options: `OwnBook` (on/off), `BookFile` (path; default `book/book.bin` next to the engine).
