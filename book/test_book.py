#!/usr/bin/env python3
"""Opening book tests. Run from the repo root after `make`: python3 book/test_book.py"""
import collections
import os
import struct
import subprocess
import sys
import tempfile

import chess
import chess.engine
import chess.polyglot

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
ENGINE = os.path.join(ROOT, "kestrel")
BOOK = os.path.join(ROOT, "book", "book.bin")
failed = 0


def check(name, ok, detail=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    failed += not ok


def run(cmds):
    return subprocess.run([ENGINE], input="\n".join(cmds) + "\n", capture_output=True, text=True, timeout=60).stdout


def book_moves(board, book=BOOK):
    """Legal moves the book file lists for this position (read independently with python-chess)."""
    with chess.polyglot.open_reader(book) as r:
        return {e.move for e in r.find_all(board)}


def engine_choice(moves, extra=(), go="go movetime 200"):
    out = run(list(extra) + [f"position startpos moves {' '.join(moves)}" if moves else "position startpos", go])
    best = [l.split()[1] for l in out.splitlines() if l.startswith("bestmove")][0]
    return best, "info string book move" in out, out


# 1. Book file integrity: sorted by key, no duplicate (position, move) entries.
raw = open(BOOK, "rb").read()
entries = [struct.unpack(">QHHI", raw[i:i + 16]) for i in range(0, len(raw), 16)]
keys = [e[0] for e in entries]
pairs = collections.Counter((e[0], e[1]) for e in entries)
check("book sorted by key", keys == sorted(keys))
check("no duplicate (position, move) entries", max(pairs.values()) == 1, f"{len(entries)} entries")

# 2. White selection: from the start position the engine plays book moves, with variety.
start_book = {m.uci() for m in book_moves(chess.Board())}
picks = collections.Counter(engine_choice([])[0] for _ in range(40))
check("white: every pick is a book move", set(picks) <= start_book, dict(picks))
check("white: more than one opening chosen", len(picks) >= 2)

# 3. Black selection: after 1.e4 and after 1.d4 the engine answers from the book.
for first in ("e2e4", "d2d4"):
    b = chess.Board()
    b.push_uci(first)
    bm = {m.uci() for m in book_moves(b)}
    picks = collections.Counter(engine_choice([first])[0] for _ in range(20))
    check(f"black after {first}: picks are book moves", set(picks) <= bm, dict(picks))

# 4. Transpositions: 1.d4 Nf6 2.c4 e6 and 1.c4 e6 2.d4 Nf6 reach the same position and the same book moves.
a, b = chess.Board(), chess.Board()
for m in "d2d4 g8f6 c2c4 e7e6".split():
    a.push_uci(m)
for m in "c2c4 e7e6 d2d4 g8f6".split():
    b.push_uci(m)
ka = [l for l in run(["position startpos moves d2d4 g8f6 c2c4 e7e6", "book"]).splitlines()]
kb = [l for l in run(["position startpos moves c2c4 e7e6 d2d4 g8f6", "book"]).splitlines()]
check("transposition: same key and same book entries", ka == kb and len(ka) > 1, f"{len(ka) - 1} book moves")
choice, used, _ = engine_choice("c2c4 e7e6 d2d4 g8f6".split())
check("transposition: engine plays a book move via the other move order", used and choice in {m.uci() for m in book_moves(b)})

# 5. Engine keys agree with the Polyglot standard on every position along random book lines.
lines = [l.split("\t")[3].split() for l in open(os.path.join(ROOT, "book", "openings.tsv"), encoding="utf-8").readlines()[1:]]
mism = 0
cmds, expected = [], []
for ucis in lines[::25]:
    bd = chess.Board()
    for i, u in enumerate(ucis):
        bd.push_uci(u)
        cmds += [f"position startpos moves {' '.join(ucis[:i + 1])}", "book"]
        expected.append(chess.polyglot.zobrist_hash(bd))
got = [int(l.split()[-1], 16) for l in run(cmds).splitlines() if "book key" in l]
check("engine Polyglot keys match the standard", got == expected, f"{len(expected)} positions")

# 6. Illegal book moves are ignored; a book of only illegal moves falls back to search.
def make_book(path, moves_for_start):
    k = chess.polyglot.zobrist_hash(chess.Board())
    with open(path, "wb") as f:
        for pm, w in sorted(moves_for_start, key=lambda x: -x[1]):
            f.write(struct.pack(">QHHI", k, pm, w, 0))

def pg(frm, to):
    f, t = chess.parse_square(frm), chess.parse_square(to)
    return chess.square_file(t) | chess.square_rank(t) << 3 | chess.square_file(f) << 6 | chess.square_rank(f) << 9

with tempfile.TemporaryDirectory() as tmp:
    bad = os.path.join(tmp, "bad.bin")
    make_book(bad, [(pg("e2", "e5"), 5000), (pg("e1", "h1"), 5000), (pg("d1", "d8"), 5000), (pg("d2", "d4"), 1)])
    picks = {engine_choice([], [f"setoption name BookFile value {bad}"])[0] for _ in range(15)}
    check("illegal entries skipped, legal one played", picks == {"d2d4"}, picks)
    only_bad = os.path.join(tmp, "only_bad.bin")
    make_book(only_bad, [(pg("e2", "e5"), 100), (pg("a1", "a8"), 100)])
    choice, used, out = engine_choice([], [f"setoption name BookFile value {only_bad}"])
    check("only illegal entries: falls back to search", not used and "info depth" in out and
          chess.Move.from_uci(choice) in chess.Board().legal_moves, choice)
    junk = os.path.join(tmp, "junk.bin")
    open(junk, "wb").write(b"not a book")
    choice, used, out = engine_choice([], [f"setoption name BookFile value {junk}"])
    check("corrupt book file rejected, engine still plays", "invalid opening book" in out and not used and choice != "0000")

# 7. Positions outside the book use the normal search.
fen = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N1PN2/PP3PPP/R2QKB1R w KQ - 0 8"
out = run([f"position fen {fen}", "go movetime 200"])
best = [l.split()[1] for l in out.splitlines() if l.startswith("bestmove")][0]
check("out of book: normal search", "book move" not in out and "info depth" in out and
      chess.Move.from_uci(best) in chess.Board(fen).legal_moves, best)

# 8. OwnBook false disables the book.
_, used, out = engine_choice([], ["setoption name OwnBook value false"])
check("OwnBook false: no book move", not used and "info depth" in out)

# 9. Transition from book to search in a full engine-vs-engine game.
eng = chess.engine.SimpleEngine.popen_uci(ENGINE)
board, plies = chess.Board(), []
while not board.is_game_over() and board.ply() < 40:
    in_book = bool(book_moves(board))
    res = eng.play(board, chess.engine.Limit(time=0.05), info=chess.engine.INFO_ALL)
    used = str(res.info.get("string", "")).startswith("book move")
    plies.append((used, in_book, res.move in board.legal_moves))
    board.push(res.move)
eng.quit()
pattern = "".join("B" if u else "S" for u, _, _ in plies)
first_search = pattern.find("S")
check("game: plays from book while the book has the position", all(u == ib for u, ib, _ in plies), pattern)
check("game: switches from book to search", pattern.startswith("B") and first_search > 0, pattern)
check("game: every move legal", all(ok for _, _, ok in plies))

# 10. Weaker levels leave the book sooner (Elo / 100 plies).
_, used, _ = engine_choice("e2e4 e7e5 g1f3 b8c6 f1b5".split(),
                           ["setoption name UCI_LimitStrength value true", "setoption name UCI_Elo value 400"])
check("Elo 400 leaves the book after 4 plies", not used)

print("\nall book tests passed" if not failed else f"\n{failed} book test(s) failed")
sys.exit(1 if failed else 0)
