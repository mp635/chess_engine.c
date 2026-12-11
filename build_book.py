#!/usr/bin/env python3
"""Build Kestrel's opening book from the Lichess opening database (book/src/*.tsv, CC0).

Outputs
  book/openings.tsv  one row per named line: eco, name, pgn, uci, epd (final position)
  book/book.bin      Polyglot-format book (sorted by Zobrist key), every intermediate position indexed
  book/evals.tsv     cache of engine evaluations so rebuilds are fast

Weights: each candidate move is scored by Kestrel's own search (no master-game statistics are
used; none were available offline). Moves clearly worse than the best book move in that position,
or losing outright, are dropped. The rest are weighted by how close they are to the best move and by
how much named theory the database has after the move (a popularity proxy from the database itself).

Usage: python3 book/build_book.py [--engine ./kestrel] [--depth 10] [--reeval]
"""
import argparse
import math
import os
import struct
import sys
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

import chess
import chess.engine
import chess.polyglot

HERE = os.path.dirname(os.path.abspath(__file__))
MARGIN = 50        # drop moves more than this many centipawns worse than the best book move
FLOOR = -150       # drop moves that leave the mover worse than this
CLOSENESS = 40     # weight decays by e for every CLOSENESS cp below the best move


def polyglot_move(board, move):
    """Encode a move the Polyglot way (castling is written as king-takes-rook)."""
    to = move.to_square
    if board.is_castling(move):
        to = chess.square(7 if chess.square_file(move.to_square) == 6 else 0, chess.square_rank(move.from_square))
    promo = {None: 0, chess.KNIGHT: 1, chess.BISHOP: 2, chess.ROOK: 3, chess.QUEEN: 4}[move.promotion]
    return (chess.square_file(to) | chess.square_rank(to) << 3 | chess.square_file(move.from_square) << 6
            | chess.square_rank(move.from_square) << 9 | promo << 12)


def read_lines():
    rows, problems = [], []
    for letter in "abcde":
        path = os.path.join(HERE, "src", f"{letter}.tsv")
        with open(path, encoding="utf-8") as f:
            header = f.readline().rstrip("\n").split("\t")
            if header[:3] != ["eco", "name", "pgn"]:
                sys.exit(f"{path}: unexpected header {header}")
            for n, line in enumerate(f, 2):
                if not line.strip():
                    continue
                eco, name, pgn = line.rstrip("\n").split("\t")[:3]
                board, ucis = chess.Board(), []
                try:
                    for tok in pgn.split():
                        if tok.endswith(".") or tok[0].isdigit() and "." in tok:
                            continue  # move numbers like "1." or "12..."
                        move = board.parse_san(tok)  # raises on an illegal or ambiguous move
                        ucis.append(move)
                        board.push(move)
                except ValueError as err:
                    problems.append(f"{letter}.tsv:{n} {eco} {name}: {err}")
                    continue
                rows.append((eco, name, pgn, ucis, board.epd()))
    return rows, problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", default=os.path.join(HERE, "..", "kestrel"))
    ap.add_argument("--depth", type=int, default=10)
    ap.add_argument("--reeval", action="store_true", help="ignore the evaluation cache")
    args = ap.parse_args()

    rows, problems = read_lines()
    print(f"named lines imported: {len(rows)}  rejected: {len(problems)}")
    for p in problems:
        print("  rejected:", p)

    with open(os.path.join(HERE, "openings.tsv"), "w", encoding="utf-8") as f:
        f.write("eco\tname\tpgn\tuci\tepd\n")
        for eco, name, pgn, moves, epd in rows:
            f.write(f"{eco}\t{name}\t{pgn}\t{' '.join(m.uci() for m in moves)}\t{epd}\n")

    # Index every position along every line. Transpositions merge because the key is the position.
    through = defaultdict(int)  # (key, polyglot move) -> named lines through this move
    info = {}                   # (key, polyglot move) -> (epd before, uci, board copy)
    positions = set()
    for _, _, _, moves, _ in rows:
        board = chess.Board()
        for m in moves:
            k = chess.polyglot.zobrist_hash(board)
            positions.add(k)
            pm = polyglot_move(board, m)
            through[(k, pm)] += 1
            info.setdefault((k, pm), (board.epd(), m.uci(), board.copy(stack=False)))
            board.push(m)
        positions.add(chess.polyglot.zobrist_hash(board))
    print(f"unique positions: {len(positions)}  unique (position, move) pairs: {len(through)}")

    # Evaluate each candidate move with Kestrel (cached).
    cache_path = os.path.join(HERE, "evals.tsv")
    cache = {}
    if os.path.exists(cache_path) and not args.reeval:
        with open(cache_path, encoding="utf-8") as f:
            for line in f:
                epd, uci, score, depth = line.rstrip("\n").split("\t")
                if int(depth) >= args.depth:
                    cache[(epd, uci)] = int(score)
    todo = [key for key, (epd, uci, _) in info.items() if (epd, uci) not in cache]
    print(f"evaluating {len(todo)} moves at depth {args.depth} ({len(info) - len(todo)} cached)")
    local = threading.local()
    engines = []
    lock = threading.Lock()

    def evaluate(key):
        if not hasattr(local, "eng"):
            local.eng = chess.engine.SimpleEngine.popen_uci(args.engine)
            local.eng.configure({"OwnBook": False})
            with lock:
                engines.append(local.eng)
        epd, uci, board = info[key]
        child = board.copy(stack=False)
        child.push_uci(uci)
        if child.is_checkmate():
            score = 10000
        elif child.is_game_over():
            score = 0
        else:
            res = local.eng.analyse(child, chess.engine.Limit(depth=args.depth))
            score = -res["score"].pov(child.turn).score(mate_score=10000)
        return (epd, uci), score

    done = 0
    with ThreadPoolExecutor(os.cpu_count() or 2) as ex:
        for k, score in ex.map(evaluate, todo):
            cache[k] = score
            done += 1
            if done % 1000 == 0:
                print(f"  {done}/{len(todo)}")
    for e in engines:
        e.quit()
    with open(cache_path, "w", encoding="utf-8") as f:
        for (epd, uci), score in sorted(cache.items()):
            f.write(f"{epd}\t{uci}\t{score}\t{args.depth}\n")

    # Filter and weight per position.
    by_pos = defaultdict(list)
    for (k, pm), n in through.items():
        epd, uci, _ = info[(k, pm)]
        by_pos[k].append((pm, n, cache[(epd, uci)]))
    entries, dropped, empty = [], 0, 0
    for k, cands in by_pos.items():
        best = max(s for _, _, s in cands)
        kept = 0
        for pm, n, s in cands:
            if s < best - MARGIN or s < FLOOR:
                dropped += 1
                continue
            w = n * 20 * math.exp(-(best - s) / CLOSENESS)
            entries.append((k, pm, max(1, min(65535, round(w)))))
            kept += 1
        empty += kept == 0
    entries.sort(key=lambda e: (e[0], -e[2], e[1]))
    with open(os.path.join(HERE, "book.bin"), "wb") as f:
        for k, pm, w in entries:
            f.write(struct.pack(">QHHI", k, pm, w, 0))
    print(f"book moves kept: {len(entries)}  dropped as weak: {dropped}  "
          f"positions with book moves: {len(by_pos) - empty}  positions where every move was dropped: {empty}")


if __name__ == "__main__":
    main()
