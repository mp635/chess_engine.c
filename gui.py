#!/usr/bin/env python3
"""Kestrel GUI: play or analyze with an eval bar, a best-move arrow and the top 3 lines.

Python standard library only (tkinter). Usage: python3 gui.py [path/to/kestrel]
"""
import math
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk

ENGINE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "kestrel")
SQ = 72
LIGHT, DARK, SEL = "#f0d9b5", "#b58863", "#f6f669"
GLYPH = {"k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}
OUTLINE = {"k": "♔", "q": "♕", "r": "♖", "b": "♗", "n": "♘", "p": "♙"}
MODES = ["Analyze", "Play as White", "Play as Black"]


def start_board():
    b = {}
    for i, row in enumerate("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR".split("/")):
        f = 0
        for ch in row:
            if ch.isdigit():
                f += int(ch)
            else:
                b["abcdefgh"[f] + str(8 - i)] = ch
                f += 1
    return b


def apply_move(b, m):
    """Apply a legal UCI move (the engine has already checked legality)."""
    fr, to, promo = m[:2], m[2:4], m[4:]
    p = b.pop(fr)
    if p in "Kk" and abs(ord(fr[0]) - ord(to[0])) == 2:  # castling: move the rook too
        rf, rt = ("h", "f") if to[0] == "g" else ("a", "d")
        b[rt + fr[1]] = b.pop(rf + fr[1])
    if p in "Pp" and fr[0] != to[0] and to not in b:  # en passant
        b.pop(to[0] + fr[1], None)
    b[to] = (promo.upper() if p == "P" else promo) if promo else p


class Engine:
    def __init__(self, name, q, *options):
        self.p = subprocess.Popen([ENGINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.sent = self.done = 0  # searches started / finished, to ignore output from stale searches
        threading.Thread(target=self._read, args=(name, q), daemon=True).start()
        self.send("uci", *options)

    def _read(self, name, q):
        for line in self.p.stdout:
            q.put((name, line.split()))

    def send(self, *cmds):
        self.p.stdin.write("".join(c + "\n" for c in cmds))
        self.p.stdin.flush()

    def position(self, moves):
        self.send("stop", "position startpos" + (" moves " + " ".join(moves) if moves else ""))

    def go(self, cmd):
        self.sent += 1
        self.send(cmd)

    def current(self):
        return self.done == self.sent - 1


class App:
    def __init__(self, root):
        self.root = root
        root.title("Kestrel")
        self.q = queue.Queue()
        self.ana = Engine("ana", self.q, "setoption name MultiPV value 3")
        self.opp = Engine("opp", self.q, "setoption name UCI_LimitStrength value true")
        self.moves, self.board, self.sel = [], start_board(), None
        self.legal, self.legal_known, self.in_check, self.lines, self.depth = set(), False, False, {}, 0

        self.bar = tk.Canvas(root, width=24, height=8 * SQ, highlightthickness=1, highlightbackground="#555")
        self.bar.grid(row=0, column=0, padx=(8, 4), pady=8)
        self.cv = tk.Canvas(root, width=8 * SQ, height=8 * SQ, highlightthickness=0)
        self.cv.grid(row=0, column=1, pady=8)
        self.cv.bind("<Button-1>", self.click)

        side = tk.Frame(root)
        side.grid(row=0, column=2, sticky="n", padx=8, pady=8)
        self.mode = tk.StringVar(value=MODES[0])
        tk.OptionMenu(side, self.mode, *MODES, command=lambda _: self.new_game()).pack(fill="x")
        tk.Label(side, text="Engine Elo (when playing)").pack(anchor="w", pady=(10, 0))
        self.elo = tk.Scale(side, from_=400, to=2200, resolution=100, orient="horizontal", length=260,
                            command=lambda v: self.opp.send(f"setoption name UCI_Elo value {v}"))
        self.elo.set(1200)
        self.elo.pack(fill="x")
        self.show = tk.BooleanVar(value=True)
        tk.Checkbutton(side, text="Show eval bar, arrow and lines", variable=self.show,
                       command=self.refresh).pack(anchor="w")
        row = tk.Frame(side)
        row.pack(fill="x", pady=6)
        tk.Button(row, text="New game", command=self.new_game).pack(side="left", expand=True, fill="x")
        tk.Button(row, text="Undo", command=self.undo).pack(side="left", expand=True, fill="x")
        self.status = tk.Label(side, text="", font=("TkDefaultFont", 11, "bold"))
        self.status.pack(anchor="w", pady=(6, 2))
        self.info = tk.Label(side, text="", justify="left", anchor="w", font=("DejaVu Sans Mono", 10),
                             wraplength=300)
        self.info.pack(anchor="w")

        self.refresh()
        root.after(30, self.poll)
        root.protocol("WM_DELETE_WINDOW", self.quit)

    # ---- game state ----
    def white_to_move(self):
        return len(self.moves) % 2 == 0

    def human_turn(self):
        m = self.mode.get()
        return m == "Analyze" or (m == "Play as White") == self.white_to_move()

    def flipped(self):
        return self.mode.get() == "Play as Black"

    def play(self, m):
        self.moves.append(m)
        apply_move(self.board, m)
        self.sel = None
        self.refresh()

    def new_game(self):
        self.moves, self.board, self.sel = [], start_board(), None
        self.refresh()

    def undo(self):
        if self.moves:
            self.moves.pop()
        if self.moves and not self.human_turn():  # also take back the engine's reply
            self.moves.pop()
        self.board = start_board()
        for m in self.moves:
            apply_move(self.board, m)
        self.sel = None
        self.refresh()

    def refresh(self):
        """Position changed: restart analysis and, if it's the engine's turn, let it move."""
        self.legal, self.legal_known, self.in_check, self.lines, self.depth = set(), False, False, {}, 0
        self.ana.position(self.moves)
        self.ana.send("legal")
        if self.show.get():
            self.ana.go("go infinite")
        if not self.human_turn():
            self.opp.position(self.moves)
            self.opp.go("go movetime 1000")
        self.draw()

    # ---- engine output ----
    def poll(self):
        while not self.q.empty():
            who, t = self.q.get_nowait()
            if not t:
                continue
            if who == "ana":
                if t[0] == "bestmove":
                    self.ana.done += 1
                elif t[0] == "legal":
                    self.in_check, self.legal, self.legal_known = t[1] == "1", set(t[2:]), True
                    self.draw()
                elif t[0] == "info" and "multipv" in t and "pv" in t and self.ana.current():
                    self.read_info(t)
            elif t[0] == "bestmove":
                self.opp.done += 1
                if self.opp.done == self.opp.sent and not self.human_turn() and t[1] != "0000":
                    self.play(t[1])
        self.root.after(30, self.poll)

    def read_info(self, t):
        k, depth = int(t[t.index("multipv") + 1]), int(t[t.index("depth") + 1])
        i = t.index("score")
        kind, val = t[i + 1], int(t[i + 2])
        if not self.white_to_move():
            val = -val  # engine scores are from the side to move; show White's view
        self.lines[k] = (kind, val, t[t.index("pv") + 1:])
        self.depth = depth
        self.draw()

    # ---- drawing ----
    def xy(self, sq):
        f, r = ord(sq[0]) - 97, int(sq[1]) - 1
        if self.flipped():
            f, r = 7 - f, 7 - r
        return f * SQ, (7 - r) * SQ

    def click(self, e):
        f, r = e.x // SQ, 7 - e.y // SQ
        if self.flipped():
            f, r = 7 - f, 7 - r
        if not (0 <= f < 8 and 0 <= r < 8) or not self.human_turn():
            return
        sq = "abcdefgh"[f] + str(r + 1)
        if self.sel:
            m = self.sel + sq
            # shortcut: always promotes to a queen; add a piece picker if under-promotion is wanted
            for cand in (m, m + "q"):
                if cand in self.legal:
                    return self.play(cand)
        p = self.board.get(sq)
        self.sel = sq if p and p.isupper() == self.white_to_move() else None
        self.draw()

    def draw(self):
        cv = self.cv
        cv.delete("all")
        targets = {m[2:4] for m in self.legal if self.sel and m.startswith(self.sel)}
        for f in range(8):
            for r in range(8):
                sq = "abcdefgh"[f] + str(r + 1)
                x, y = self.xy(sq)
                color = SEL if sq == self.sel else (LIGHT if (f + r) % 2 else DARK)
                cv.create_rectangle(x, y, x + SQ, y + SQ, fill=color, outline="")
                if sq in targets:
                    cv.create_oval(x + SQ * .4, y + SQ * .4, x + SQ * .6, y + SQ * .6, fill="#6a8f3a", outline="")
        for sq, p in self.board.items():
            x, y = self.xy(sq)
            cx, cy, font = x + SQ / 2, y + SQ / 2 + 2, ("DejaVu Sans", int(SQ * .62))
            if p.isupper():  # white piece: white fill with a black outline glyph on top
                cv.create_text(cx, cy, text=GLYPH[p.lower()], fill="white", font=font)
                cv.create_text(cx, cy, text=OUTLINE[p.lower()], fill="black", font=font)
            else:
                cv.create_text(cx, cy, text=GLYPH[p], fill="black", font=font)

        show = self.show.get()
        self.bar.delete("all")
        if show and 1 in self.lines:
            kind, val, pv = self.lines[1]
            x1, y1 = self.xy(pv[0][:2])
            x2, y2 = self.xy(pv[0][2:4])
            cv.create_line(x1 + SQ / 2, y1 + SQ / 2, x2 + SQ / 2, y2 + SQ / 2, fill="#1e6fd9", width=10,
                           arrow="last", arrowshape=(22, 26, 10), capstyle="round")
            white = (1.0 if val > 0 else 0.0) if kind == "mate" else 1 / (1 + 10 ** (-val / 400))
            if self.flipped():
                white = 1 - white
            h = 8 * SQ
            self.bar.create_rectangle(0, 0, 24, h, fill="#333" if not self.flipped() else "#fff", outline="")
            self.bar.create_rectangle(0, h * (1 - white), 24, h, fill="#fff" if not self.flipped() else "#333",
                                      outline="")
            self.bar.create_text(12, h - 10 if (white >= .5) else 10, text=self.fmt(kind, val), font=("TkDefaultFont", 7))

        text = []
        if show:
            for k in sorted(self.lines):
                kind, val, pv = self.lines[k]
                text.append(f"{k}. {self.fmt(kind, val):>6}  {' '.join(pv[:8])}")
            if self.depth:
                text.append(f"\ndepth {self.depth}")
        self.info.config(text="\n".join(text))
        self.status.config(text=self.state_text())

    def fmt(self, kind, val):
        if kind == "mate":
            return f"#{val}" if val > 0 else f"-#{-val}"
        return f"{val / 100:+.2f}"

    def state_text(self):
        mover = "White" if self.white_to_move() else "Black"
        if self.legal_known and not self.legal:
            return f"Checkmate — {'Black' if mover == 'White' else 'White'} wins" if self.in_check else "Stalemate — draw"
        if not self.human_turn():
            return "Kestrel is thinking…"
        return f"{mover} to move" + (" (check)" if self.in_check else "")

    def quit(self):
        for e in (self.ana, self.opp):
            e.send("quit")
        self.root.destroy()


if __name__ == "__main__":
    if not os.path.exists(ENGINE):
        sys.exit(f"Engine not found at {ENGINE}. Run `make` first.")
    App(tk.Tk()).root.mainloop()
