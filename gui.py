#!/usr/bin/env python3
"""Kestrel — chess analysis and play, built around the Kestrel engine.

Modes: Analysis, Play vs Kestrel, Two players, Engine match. Live engine panel (eval, depth, nodes, speed,
hash, candidate lines, book status), evaluation graph, game review with move classification
(method: docs/REVIEW.md), variations, clocks, PGN/FEN import and export, board and piece themes.

Usage: python3 gui.py [path/to/kestrel] [--selftest]
Needs: python, tk, python-pillow, python-chess (the packaged app bundles all of these)
"""
import datetime
import io
import json
import logging
import logging.handlers
import math
import os
import queue
import random
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox

APP = "Kestrel"
FROZEN = getattr(sys, "frozen", False)  # running from a PyInstaller bundle
HERE = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.realpath(__file__))
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
SELFTEST = "--selftest" in sys.argv
# bundled as kestrel-engine: on Windows "kestrel.exe" and the app's "Kestrel.exe" are the same file name
ENGINE = ARGS[0] if ARGS else os.path.join(HERE, ("kestrel-engine" if FROZEN else "kestrel") + (".exe" if os.name == "nt" else ""))
BOOK = os.path.join(HERE, "book", "book.bin")
try:
    with open(os.path.join(HERE, "VERSION"), encoding="utf-8") as _f:
        VERSION = _f.read().strip()
except OSError:
    VERSION = "dev"


def _dirs():
    """(config, data, logs) in each OS's usual place."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        return os.path.join(roaming, APP), os.path.join(roaming, APP), os.path.join(local, APP, "Logs")
    if sys.platform == "darwin":
        sup = os.path.join(home, "Library", "Application Support", APP)
        return sup, sup, os.path.join(home, "Library", "Logs", APP)
    xdg = lambda var, d: os.path.join(os.environ.get(var) or os.path.join(home, d), "kestrel")
    return xdg("XDG_CONFIG_HOME", ".config"), xdg("XDG_DATA_HOME", ".local/share"), xdg("XDG_STATE_HOME", ".local/state")


CONFIG, DATA, LOGS = _dirs()
GAMES = os.path.join(DATA, "games")
SETTINGS = os.path.join(CONFIG, "settings.json")
DEFAULTS = {
    "mode": "analysis", "flip": False, "geometry": "1280x820", "appimage_asked": False,
    # appearance
    "board": "Slate", "pieces": "cburnett", "coords": True, "animate": True, "hints": True, "ui_scale": 0,
    # engine
    "multipv": 3, "hash": 64, "ana_depth": 0, "book": True, "review_ms": 400,
    # play setup
    "elo": 1200, "color": "white", "tc": "5+3", "elo_white": 1500, "elo_black": 1500, "match_ms": 500,
    "sections": {"engine": True, "moves": True, "graph": True, "review": True},
}
log = logging.getLogger(APP)


def setup_logging():
    try:
        os.makedirs(LOGS, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(os.path.join(LOGS, "kestrel.log"), maxBytes=1 << 20,
                                                 backupCount=2, encoding="utf-8")
    except OSError:
        h = logging.NullHandler()  # a read-only home must not stop the app
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.info("start %s %s python %s on %s, frozen=%s", APP, VERSION, sys.version.split()[0], sys.platform, FROZEN)


def fatal(msg):
    """No terminal when started from a launcher, so errors go to a dialog and the log."""
    log.error(msg)
    if not SELFTEST:
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror(APP, msg + f"\n\nLog files: {LOGS}")
            r.destroy()
        except tk.TclError:
            pass
    sys.exit(msg)


def load_settings():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as err:
        log.warning("settings unreadable (%s), using defaults", err)
        try:
            os.replace(SETTINGS, SETTINGS + ".bad")
        except OSError:
            pass
        data = {}
    out = json.loads(json.dumps(DEFAULTS))  # deep copy
    out.update({k: v for k, v in data.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
    out["sections"] = {**DEFAULTS["sections"], **{k: bool(v) for k, v in out["sections"].items()}}
    save_settings(out)  # first launch creates the file
    return out


def save_settings(data):
    try:
        os.makedirs(CONFIG, exist_ok=True)
        with open(SETTINGS + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(SETTINGS + ".tmp", SETTINGS)
    except OSError as err:
        log.warning("could not save settings: %s", err)


setup_logging()

try:
    import chess
    import chess.pgn
    import chess.polyglot
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except ImportError as err:  # only when run from source: the packaged app bundles these
    fatal(f"Missing Python library: {err.name}\n\nOn Arch Linux run:\n  sudo pacman -S python-pillow\n"
          "  pip install --user --break-system-packages chess")

# ---------------------------------------------------------------------------------------------- design system
# Flat dark cards on a near-black ground, one cool accent, semantic colours for move quality. No gradients.
BG, SURFACE, RAISED, HOVER, LINE = "#0d0f12", "#16191e", "#1f2329", "#292e35", "#252a31"
TEXT, BRIGHT, MUTED, FAINT = "#c3c8cf", "#e9ecef", "#7a828c", "#4b525b"
ACCENT, ACCENT_DIM, ON_ACCENT = "#7cb2ec", "#1e3247", "#0b1520"
QUALITY = {"best": "#4aa3df", "good": "#7fb069", "inaccuracy": "#e2b340", "mistake": "#e8853a",
           "blunder": "#e5484d"}
BOARDS = {"Slate": ((222, 227, 232), (139, 154, 171)), "Walnut": ((240, 217, 181), (181, 136, 99)),
          "Moss": ((232, 235, 214), (118, 146, 96))}
PIECE_SETS = ("cburnett", "merida", "chessnut")
LAST_MOVE = (246, 196, 72, 92)
SELECTED = (124, 178, 236, 140)
HINT = (18, 22, 26, 75)
BRUSHES = {"green": (21, 120, 27, 204), "red": (190, 40, 40, 204), "blue": (24, 92, 170, 204),
           "orange": (224, 122, 63, 220)}
ENGINE_ARROWS = [(24, 92, 170, 175, 0.16), (24, 92, 170, 105, 0.11), (24, 92, 170, 70, 0.08)]
SS = 2            # supersampling for smooth arrows and circles
ANIM_MS = 180     # piece slide duration
PANEL_MS = 120    # engine panel refreshes at most this often
SANS, MONOF = {"win32": ("Segoe UI", "Consolas"), "darwin": ("Helvetica Neue", "Menlo")}.get(
    sys.platform, ("DejaVu Sans", "DejaVu Sans Mono"))
F_BODY, F_SMALL, F_LABEL = (SANS, 10), (SANS, 10), (SANS, 10, "bold")  # 9 pt crashes Tk with libXft<2.3.5 + colour emoji font
F_HEAD, F_TITLE, F_EVAL = (SANS, 10, "bold"), (SANS, 12, "bold"), (SANS, 16, "bold")
F_MONO, F_CLOCK, F_MOVES = (MONOF, 10), (MONOF, 13, "bold"), (SANS, 10)
TIME_CONTROLS = ("none", "1+0", "3+0", "3+2", "5+0", "5+3", "10+0", "10+5", "15+10", "30+0")
MODES = (("analysis", "Analysis"), ("engine", "Play vs Kestrel"), ("human", "Two players"), ("match", "Engine match"))
PIECE_VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
START_COUNT = {chess.PAWN: 8, chess.KNIGHT: 2, chess.BISHOP: 2, chess.ROOK: 2, chess.QUEEN: 1}

# Move classification bands: loss of expected score for the player who moved (docs/REVIEW.md)
BANDS = ((0.30, "blunder"), (0.20, "mistake"), (0.10, "inaccuracy"))
SYMBOL = {"blunder": "??", "mistake": "?", "inaccuracy": "?!"}


def expected_score(kind, val):
    """White's expected score 0..1 from a White-POV score. Logistic fit of score vs result, as lichess uses."""
    if kind == "mate":
        return 1.0 if val > 0 else 0.0
    return 1 / (1 + math.exp(-0.00368208 * val))


def fmt_score(kind, val):
    if kind == "mate":
        return f"#{val}" if val > 0 else f"-#{-val}"
    return f"{val / 100:+.1f}"


def fmt_count(n):
    for unit, div in (("G", 1e9), ("M", 1e6), ("k", 1e3)):
        if n >= div:
            return f"{n / div:.1f}{unit}"
    return str(n)


def fmt_clock(ms):
    ms = max(0, ms)
    if ms < 10_000:
        return f"{ms // 1000}.{ms % 1000 // 100}"
    s = ms // 1000
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def parse_tc(tc):
    """'5+3' -> (300000 ms, 3000 ms); 'none' -> None."""
    if tc == "none":
        return None
    base, inc = tc.split("+")
    return int(float(base) * 60000), int(float(inc) * 1000)


def parse_info(t):
    """Fields of a UCI 'info' line. Scores stay as the engine sent them: from the side to move."""
    d = {}
    for key in ("depth", "seldepth", "multipv", "nodes", "nps", "hashfull", "time"):
        if key in t:
            try:
                d[key] = int(t[t.index(key) + 1])
            except (IndexError, ValueError):
                pass
    if "score" in t:
        i = t.index("score")
        try:
            d["kind"], d["val"] = t[i + 1], int(t[i + 2])
        except (IndexError, ValueError):
            pass
    if "pv" in t:
        d["pv"] = t[t.index("pv") + 1:]
    return d


def load_font(size):
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "arialbd.ttf", "Arial Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def load_openings():
    """EPD -> 'ECO Name' from the Lichess opening database (see book/README.md)."""
    names = {}
    path = os.path.join(HERE, "book", "openings.tsv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            next(f, None)
            for line in f:
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 5:
                    names[cols[4]] = (cols[0], cols[1])
    return names


def san_line(board, ucis, limit=12):
    b, out = board.copy(stack=False), []
    for u in ucis[:limit]:
        try:
            m = b.parse_uci(u)
        except ValueError:
            break
        if b.turn == chess.WHITE:
            out.append(f"{b.fullmove_number}. {b.san(m)}")
        else:
            out.append(("" if out else f"{b.fullmove_number}… ") + b.san(m))
        b.push(m)
    return " ".join(out)


def classify_game(boards, moves, evals):
    """Per-move review from per-position evaluations. boards[i] is the position before moves[i];
    evals[i] = (kind, val White-POV, best uci) for boards[i], with len(evals) == len(moves) + 1.
    Returns a list of dicts (one per move) — see docs/REVIEW.md for the method."""
    out = []
    for i, m in enumerate(moves):
        if evals[i] is None or evals[i + 1] is None:
            out.append(None)
            continue
        white = boards[i].turn == chess.WHITE
        before, after = expected_score(*evals[i][:2]), expected_score(*evals[i + 1][:2])
        if not white:
            before, after = 1 - before, 1 - after
        best = m.uci() == evals[i][2]
        loss = 0.0 if best else max(0.0, before - after)  # the engine's own choice can't lose; gaps are noise
        label = "best" if best else "good"
        for limit, name in BANDS:
            if loss >= limit:
                label = name
                break
        out.append({"label": label, "loss": loss, "best": evals[i][2], "white": white})
    for i, r in enumerate(out):  # a mistake right after the opponent's mistake failed to punish it
        if r and i and out[i - 1] and out[i - 1]["loss"] >= 0.20 and r["loss"] >= 0.20:
            r["missed"] = True
    return out


class Engine:
    """One UCI engine process. A reader thread turns its output into queue items for the UI thread."""

    def __init__(self, name, q, *options):
        self.name = name
        self.p = subprocess.Popen([ENGINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.sent = self.done = 0  # searches started / finished, to ignore output from stale searches
        self.turn = chess.WHITE    # side to move in the position being searched
        self.idle = True           # set when the caller stopped the search and wants none of its output
        threading.Thread(target=self._read, args=(name, q), daemon=True).start()
        self.send("uci", f"setoption name BookFile value {BOOK}", *options)

    def _read(self, name, q):
        for line in self.p.stdout:
            q.put((name, line.split()))
        q.put((name, ["__exit__"]))  # the engine process ended

    def send(self, *cmds):
        try:
            self.p.stdin.write("".join(c + "\n" for c in cmds))
            self.p.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass

    def go(self, board, cmd, *before):
        """Search board (its move stack is sent, so the engine sees repetitions)."""
        self.sent += 1
        self.idle = False
        self.turn = board.turn
        root = board.root()
        moves = " ".join(m.uci() for m in board.move_stack)
        self.send("stop", *before, f"position fen {root.fen()}" + (f" moves {moves}" if moves else ""), cmd)

    def current(self):
        return not self.idle and self.done == self.sent - 1


class Section:
    """A side-panel block with a clickable header that collapses its body."""

    def __init__(self, app, parent, key, title, expand=False):
        self.app, self.key, self.expand = app, key, expand
        self.frame = tk.Frame(parent, bg=SURFACE, highlightthickness=1, highlightbackground=LINE, highlightcolor=LINE)
        self.head = tk.Frame(self.frame, bg=SURFACE, cursor="hand2")
        self.head.pack(fill="x")
        self.arrow = tk.Label(self.head, text="", bg=SURFACE, fg=MUTED, font=F_LABEL, width=2)
        self.arrow.pack(side="left", padx=(8, 0), pady=(8, 6))
        self.title = tk.Label(self.head, text=title.upper(), bg=SURFACE, fg=MUTED, font=F_LABEL)
        self.title.pack(side="left", pady=(8, 6))
        self.extra = tk.Label(self.head, text="", bg=SURFACE, fg=MUTED, font=F_SMALL)
        self.extra.pack(side="right", padx=12)
        for w in (self.head, self.arrow, self.title):
            w.bind("<Button-1>", lambda e: self.toggle())
        self.body = tk.Frame(self.frame, bg=SURFACE)
        self.show(app.cfg["sections"].get(key, True))

    def show(self, open_):
        self.open = open_
        self.arrow.config(text="▾" if open_ else "▸")
        if open_:
            self.body.pack(fill="both", expand=self.expand)
        else:
            self.body.pack_forget()
        if self.frame.winfo_manager():
            self.frame.pack_configure(expand=self.expand and open_)

    def toggle(self):
        self.show(not self.open)
        self.app.cfg["sections"][self.key] = self.open


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP)
        root.configure(bg=BG)
        self.cfg = load_settings()
        if self.cfg["ui_scale"]:
            root.tk.call("tk", "scaling", self.cfg["ui_scale"] / 100 * 96 / 72)
        try:
            root.geometry(self.cfg["geometry"])
        except tk.TclError:
            root.geometry(DEFAULTS["geometry"])
        root.minsize(720, 520)
        root.report_callback_exception = self.on_error
        self.engine_id, self.engine_options = "", set()
        self.q = queue.Queue()
        self.closing, self.errors = False, []
        self.ana = Engine("ana", self.q, f"setoption name Hash value {self.cfg['hash']}",
                          f"setoption name MultiPV value {self.cfg['multipv']}")
        self.opp = Engine("opp", self.q, f"setoption name Hash value {self.cfg['hash']}")
        self.rev = None  # started on first review
        self.openings = load_openings()
        try:
            self.book = chess.polyglot.open_reader(BOOK)
        except OSError:
            self.book = None
            log.warning("opening book missing: %s", BOOK)
        self.load_pieces()
        try:
            self.icons = [tk.PhotoImage(file=os.path.join(HERE, "assets", f"kestrel-{n}.png")) for n in (256, 64, 32)]
            root.iconphoto(True, *self.icons)
        except tk.TclError:
            log.warning("app icon missing")

        self.game = chess.pgn.Game()
        self.node = self.game
        self.cur = chess.Board()
        self.mode = self.cfg["mode"] if self.cfg["mode"] in dict(MODES) else "analysis"
        self.flip, self.sel, self.drag, self.promo = self.cfg["flip"], None, None, None
        self.human = chess.WHITE  # your side in Play vs Kestrel
        self.shapes, self.rc_from = {}, None
        self.lines, self.stats, self.stale = {}, {}, False
        self.evals = {}          # epd -> (kind, val White-POV, best uci, depth): from live analysis and review
        self.review = None       # {"key": mainline ucis, "moves": [...]} after a finished review
        self.rv = None           # running review state
        self.bar_value, self.bar_target = 50.0, 50.0
        self.anim, self.shown = None, None
        self.path = None
        self.clock, self.flag_result = None, None
        self.opp_asked, self.opp_time, self.paused = -1, 0.0, False
        self.S = 80
        self._base_key = self._layer_key = self._arrows = None
        self._render_pending = self.panel_dirty = False
        self.build_ui()
        self.new_game(setup=False)
        root.after(30, self.poll)
        root.after(PANEL_MS, self.panel_tick)
        root.after(16, self.bar_tick)
        root.after(100, self.clock_tick)
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def load_pieces(self):
        name = self.cfg["pieces"] if self.cfg["pieces"] in PIECE_SETS else PIECE_SETS[0]
        self.piece_src = {}
        for c in "wb":
            for p in "KQRBNP":
                self.piece_src[p if c == "w" else p.lower()] = Image.open(
                    os.path.join(HERE, "pieces", name, f"{c}{p}.png")).convert("RGBA")
        self.small = {k: ImageTk.PhotoImage(v.resize((18, 18), Image.LANCZOS)) for k, v in self.piece_src.items()}
        self._base_key = None

    # ------------------------------------------------------------------------------------------ widgets
    def button(self, parent, text, cmd, kind="normal", **kw):
        bg = {"normal": RAISED, "accent": ACCENT, "ghost": SURFACE}[kind]
        fg = {"normal": TEXT, "accent": ON_ACCENT, "ghost": MUTED}[kind]
        opts = dict(bg=bg, fg=fg, activebackground=HOVER if kind != "accent" else "#9cc6f2",
                    activeforeground=BRIGHT if kind != "accent" else ON_ACCENT, relief="flat", bd=0,
                    highlightthickness=0, font=F_BODY, padx=10, pady=5, cursor="hand2")
        opts.update(kw)
        b = tk.Button(parent, text=text, command=cmd, **opts)
        return b

    def label(self, parent, text="", fg=TEXT, font=F_BODY, bg=SURFACE, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=bg, font=font, **kw)

    def build_ui(self):
        r = self.root
        # top bar: identity, modes, actions
        top = tk.Frame(r, bg=BG)
        top.grid(row=0, column=0, columnspan=3, sticky="ew", padx=16, pady=(12, 6))
        try:
            self._logo = tk.PhotoImage(file=os.path.join(HERE, "assets", "kestrel-32.png"))
            tk.Label(top, image=self._logo, bg=BG).pack(side="left")
        except tk.TclError:
            pass
        tk.Label(top, text="Kestrel", bg=BG, fg=BRIGHT, font=F_TITLE).pack(side="left", padx=(8, 20))
        seg = tk.Frame(top, bg=RAISED)
        seg.pack(side="left")
        self.mode_btns = {}
        for val, text in MODES:
            b = self.button(seg, text, lambda v=val: self.choose_mode(v), padx=12)
            b.pack(side="left", padx=1, pady=1)
            self.mode_btns[val] = b
        for text, cmd in (("About", self.about_dialog), ("Settings", self.settings_dialog),
                          ("Games", self.history_dialog), ("Export", self.export_menu),
                          ("Import", self.import_dialog)):
            b = self.button(top, text, cmd, kind="ghost", padx=8)
            b.pack(side="right", padx=1)
            if text == "Export":
                self.export_btn = b
        self.button(top, "New game", lambda: self.new_game(), kind="accent", padx=12).pack(side="right", padx=(0, 10))

        r.grid_columnconfigure(1, weight=1)
        r.grid_rowconfigure(1, weight=1)
        # eval bar | board column | side panel
        self.bar = tk.Canvas(r, width=12, bg=BG, highlightthickness=0)
        self.bar.grid(row=1, column=0, sticky="ns", padx=(16, 8), pady=(6, 16))
        col = tk.Frame(r, bg=BG)
        col.grid(row=1, column=1, sticky="nsew", pady=(6, 16))
        self.strips = {}
        for pos in ("top", "bottom"):
            s = tk.Frame(col, bg=BG, height=34)
            s.pack_propagate(False)
            s.pack(side=pos, fill="x")
            name = tk.Label(s, text="", bg=BG, fg=BRIGHT, font=F_HEAD)
            name.pack(side="left")
            cap = tk.Canvas(s, height=22, width=200, bg=BG, highlightthickness=0)
            cap.pack(side="left", padx=10)
            clock = tk.Label(s, text="", bg=RAISED, fg=TEXT, font=F_CLOCK, padx=10, width=7, anchor="e")
            self.strips[pos] = {"frame": s, "name": name, "cap": cap, "clock": clock}
        self.cv = tk.Canvas(col, bg=BG, highlightthickness=0)
        self.cv.pack(fill="both", expand=True, pady=4)
        self.cv.bind("<Configure>", lambda e: self.resize(e.width, e.height))
        self.cv.bind("<ButtonPress-1>", self.on_press)
        self.cv.bind("<B1-Motion>", self.on_motion)
        self.cv.bind("<ButtonRelease-1>", self.on_release)
        self.cv.bind("<ButtonPress-3>", self.on_rpress)
        self.cv.bind("<ButtonRelease-3>", self.on_rrelease)
        self.cv.bind("<Button-4>", lambda e: self.step(-1))
        self.cv.bind("<Button-5>", lambda e: self.step(1))
        self.cv.bind("<MouseWheel>", lambda e: self.step(-1 if e.delta > 0 else 1))
        self.img_id = self.cv.create_image(0, 0, anchor="nw")

        self.side = side = tk.Frame(r, bg=BG, width=390)
        side.grid(row=1, column=2, sticky="ns", padx=16, pady=(6, 16))
        side.pack_propagate(False)
        r.bind("<Configure>", self.on_root_resize)

        # status + game controls at the bottom
        foot = tk.Frame(side, bg=SURFACE, highlightthickness=1, highlightbackground=LINE, highlightcolor=LINE)
        foot.pack(side="bottom", fill="x")
        nav = tk.Frame(foot, bg=SURFACE)
        nav.pack(fill="x", padx=10, pady=(10, 0))
        for text, cmd, tip in (("⏮", self.go_start, "Start (Home)"), ("◀", lambda: self.step(-1), "Back (←)"),
                               ("▶", lambda: self.step(1), "Forward (→)"), ("⏭", self.go_end, "End (End)"),
                               ("⇅", self.toggle_flip, "Flip board (F)")):
            self.button(nav, text, cmd).pack(side="left", expand=True, fill="x", padx=1)
        row = tk.Frame(foot, bg=SURFACE)
        row.pack(fill="x", padx=10, pady=(8, 0))
        self.status = self.label(row, font=F_HEAD, fg=BRIGHT, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        # shown when a game in a play mode has ended: same game, same moves, now with the engine on
        self.analyse_btn = self.button(foot, "Analyse this game", self.analyse_game, kind="accent", padx=10, pady=2,
                                       font=F_SMALL)
        self.substatus = self.label(foot, font=F_SMALL, fg=MUTED, anchor="w", justify="left", wraplength=360)
        self.substatus.pack(fill="x", padx=10, pady=(0, 10))

        # engine section
        self.sec_engine = Section(self, side, "engine", "Engine")
        b = self.sec_engine.body
        head = tk.Frame(b, bg=SURFACE)
        head.pack(fill="x", padx=12, pady=(0, 4))
        self.eval_lbl = self.label(head, font=F_EVAL, fg=BRIGHT, width=6, anchor="w")
        self.eval_lbl.pack(side="left")
        grid = tk.Frame(head, bg=SURFACE)
        grid.pack(side="left", fill="x", expand=True)
        self.stat_lbls = {}
        for i, key in enumerate(("Depth", "Nodes", "Speed", "Time", "Hash")):
            self.label(grid, key, fg=MUTED, font=F_SMALL).grid(row=i % 3, column=(i // 3) * 2, sticky="w", padx=(0, 6))
            v = self.label(grid, "–", fg=TEXT, font=F_MONO)
            v.grid(row=i % 3, column=(i // 3) * 2 + 1, sticky="w", padx=(0, 14))
            self.stat_lbls[key] = v
        self.ana_on = tk.BooleanVar(value=True)
        self.ana_chk = tk.Checkbutton(self.sec_engine.head, text="On", variable=self.ana_on, command=self.refresh,
                                      bg=SURFACE, fg=TEXT, selectcolor=RAISED, activebackground=SURFACE,
                                      activeforeground=BRIGHT, bd=0, highlightthickness=0, font=F_SMALL)
        self.ana_chk.pack(side="right", padx=(0, 4))
        self.lines_frame = tk.Frame(b, bg=SURFACE)
        self.lines_frame.pack(fill="x", padx=12)
        self.build_line_rows()
        self.engine_note = self.label(b, fg=MUTED, font=F_SMALL, anchor="w", justify="left", wraplength=360)
        self.engine_note.pack(fill="x", padx=12, pady=(6, 0))
        self._eng_layout = (True, True)
        self.info = info = tk.Frame(b, bg=SURFACE)
        info.pack(fill="x", padx=12, pady=(4, 8))
        self.label(info, "Book", fg=MUTED, font=F_SMALL, width=10, anchor="w").grid(row=0, column=0, sticky="w")
        self.book_lbl = self.label(info, "", font=F_SMALL, anchor="w")
        self.book_lbl.grid(row=0, column=1, sticky="w")
        self.label(info, "Tablebases", fg=MUTED, font=F_SMALL, width=10, anchor="w").grid(row=1, column=0, sticky="w")
        self.label(info, "not supported by this engine version", fg=FAINT, font=F_SMALL, anchor="w").grid(
            row=1, column=1, sticky="w")

        # graph
        self.sec_graph = Section(self, side, "graph", "Evaluation graph")
        self.graph = tk.Canvas(self.sec_graph.body, height=64, bg=RAISED, highlightthickness=0, cursor="hand2")
        self.graph.pack(fill="x", padx=12, pady=(0, 4))
        self.graph.bind("<Button-1>", self.on_graph_click)
        self.graph.bind("<B1-Motion>", self.on_graph_click)
        self.graph.bind("<Motion>", self.on_graph_hover)
        self.graph.bind("<Leave>", lambda e: (self.graph_tip.config(text=""), self.graph.delete("hover")))
        self.graph.bind("<Configure>", lambda e: self.draw_graph())
        row = tk.Frame(self.sec_graph.body, bg=SURFACE)
        row.pack(fill="x", padx=12, pady=(0, 8))
        self.graph_tip = self.label(row, font=F_SMALL, fg=MUTED, anchor="w")
        self.graph_tip.pack(side="left")
        self.review_btn = self.button(row, "Review game", self.start_review, padx=8, pady=2, font=F_SMALL)
        self.review_btn.pack(side="right")

        # review summary
        self.sec_review = Section(self, side, "review", "Game review")
        self.review_txt = tk.Text(self.sec_review.body, bg=SURFACE, fg=TEXT, font=F_SMALL, bd=0, highlightthickness=0,
                                  wrap="word", height=7, padx=12, pady=2, cursor="arrow",
                                  tabs=("56p", "right", "106p", "right", "162p", "right", "214p", "right"))
        self.review_txt.pack(fill="x")
        for name, color in QUALITY.items():
            self.review_txt.tag_config(name, foreground=color)
        self.review_txt.tag_config("muted", foreground=MUTED)
        self.review_txt.tag_config("head", foreground=BRIGHT, font=F_LABEL)
        self.review_txt.config(state="disabled")

        # moves (takes the remaining height)
        self.sec_moves = Section(self, side, "moves", "Moves", expand=True)
        self.opening_lbl = self.label(self.sec_moves.body, fg=ACCENT, font=F_SMALL, anchor="w", justify="left",
                                      wraplength=360)
        self.opening_lbl.pack(fill="x", padx=12, pady=(0, 4))
        self.movelist = tk.Text(self.sec_moves.body, bg=SURFACE, fg=TEXT, font=F_MOVES, bd=0, highlightthickness=0,
                                cursor="arrow", wrap="word", padx=12, pady=4, height=4, spacing1=2, spacing3=2)
        self.movelist.pack(fill="both", expand=True)
        self.movelist.tag_config("num", foreground=MUTED)
        self.movelist.tag_config("var", foreground=MUTED, lmargin1=24, lmargin2=24, font=(SANS, 10))
        self.movelist.tag_config("hover", background=HOVER, foreground=BRIGHT)
        self.movelist.tag_config("cur", background=ACCENT_DIM, foreground=BRIGHT)
        for name, color in QUALITY.items():
            self.movelist.tag_config("q_" + name, foreground=color)
        self.movelist.tag_raise("cur")
        self.movelist.config(state="disabled")
        for s in (self.sec_moves, self.sec_engine, self.sec_graph, self.sec_review):
            s.frame.pack(side="bottom" if s.expand else "top", fill="both" if s.expand else "x",
                         expand=s.expand and s.open, pady=(0, 8))

        # keyboard
        keys = {"<Left>": lambda e: self.step(-1), "<Right>": lambda e: self.step(1), "<Home>": lambda e: self.go_start(),
                "<End>": lambda e: self.go_end(), "<Up>": lambda e: self.go_start(), "<Down>": lambda e: self.go_end(),
                "<F11>": lambda e: self.toggle_fullscreen(), "<F1>": lambda e: self.about_dialog(),
                "<Escape>": lambda e: self.escape(), "<Control-n>": lambda e: self.new_game(),
                "<Control-o>": lambda e: self.import_dialog(), "<Control-s>": lambda e: self.save_as(),
                "<Control-comma>": lambda e: self.settings_dialog()}
        for k, f in keys.items():
            r.bind(k, f)
        # root bindings only fire for widgets in the main window, so typing in a dialog is unaffected
        for k, f in {"f": self.toggle_flip, "r": self.start_review, "space": self.toggle_analysis}.items():
            r.bind(f"<KeyPress-{k}>", lambda e, f=f: f())

    def build_line_rows(self):
        for w in self.lines_frame.winfo_children():
            w.destroy()
        self.line_lbls = []
        for k in range(self.cfg["multipv"]):
            row = tk.Frame(self.lines_frame, bg=RAISED)
            row.pack(fill="x", pady=1)
            pill = tk.Label(row, text="", width=6, font=(MONOF, 10, "bold"), bg=RAISED, fg=BRIGHT)
            pill.pack(side="left")
            txt = tk.Label(row, text="", anchor="w", bg=RAISED, fg=TEXT, font=F_SMALL, cursor="hand2")
            txt.pack(side="left", fill="x", expand=True, padx=(6, 0), pady=3)
            txt.bind("<Button-1>", lambda e, k=k + 1: self.play_line(k))
            self.line_lbls.append((pill, txt))

    def on_root_resize(self, e):
        if e.widget is not self.root:
            return
        w = 300 if e.width < 1100 else 390
        if int(self.side.cget("width")) != w:
            self.side.config(width=w)
            for lbl in (self.substatus, self.engine_note, self.opening_lbl):
                lbl.config(wraplength=w - 30)

    # ------------------------------------------------------------------------------------------ modes and games
    def players(self):
        """(white name, black name) for the strips and the PGN."""
        if self.mode == "engine":
            lvl = f"Kestrel · level {self.cfg['elo']}"
            return ("You", lvl) if self.you() == chess.WHITE else (lvl, "You")
        if self.mode == "match":
            return tuple(f"Kestrel · level {self.cfg[k]}" if self.cfg[k] < 2300 else "Kestrel · full strength"
                         for k in ("elo_white", "elo_black"))
        return "White", "Black"

    def you(self):
        return self.human

    def choose_mode(self, mode):
        if mode == "analysis":
            self.set_mode("analysis")  # keeps the game: finish a game, then analyse it
        else:
            self.setup_dialog(mode)

    def analyse_game(self):
        self.set_mode("analysis")
        self.ana_on.set(True)
        self.go_end()

    def set_mode(self, mode):
        self.mode, self.cfg["mode"] = mode, mode
        self.paused = False
        if mode == "analysis":
            self.clock = None
        self.update_mode_ui()
        self.refresh(animate=False)

    def update_mode_ui(self):
        for val, b in self.mode_btns.items():
            on = val == self.mode
            b.config(bg=ACCENT_DIM if on else RAISED, fg=ACCENT if on else TEXT)
        self.ana_chk.config(state="normal" if self.mode == "analysis" else "disabled")
        for pos in ("top", "bottom"):
            c = self.strips[pos]["clock"]
            if self.clock:
                c.pack(side="right")
            else:
                c.pack_forget()

    def new_game(self, setup=True, start=None, game=None, path=None):
        """setup: ask for play options first in the play modes."""
        if setup and self.mode != "analysis" and start is None and game is None:
            return self.setup_dialog(self.mode)
        self.cancel_review()
        if game is None:
            game = chess.pgn.Game()
            if start is not None and start.fen() != chess.STARTING_FEN:
                game.setup(start)
        self.game, self.node = game, game.end() if path or game.variations else game
        self.path, self.review, self.flag_result, self.sel, self.shapes = path, None, None, None, {}
        self.opp_asked = -1
        tc = parse_tc(self.cfg["tc"]) if self.mode in ("engine", "human") else None
        self.clock = {"left": {chess.WHITE: tc[0], chess.BLACK: tc[0]}, "inc": tc[1], "since": None} if tc else None
        if self.mode == "engine":
            color = self.cfg["color"] if self.cfg["color"] != "random" else random.choice(("white", "black"))
            self.human = chess.WHITE if color == "white" else chess.BLACK
            self.flip = self.human == chess.BLACK
        self.ana.send("ucinewgame")
        self.opp.send("ucinewgame")
        self.update_mode_ui()
        self.refresh(animate=False)

    def setup_dialog(self, mode):
        """Options for a new game in a play mode, then start it."""
        top = self.dialog(dict(MODES)[mode], 420, 330)
        body = tk.Frame(top, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=18, pady=14)
        v = {}

        def row(label, widget_fn):
            f = tk.Frame(body, bg=SURFACE)
            f.pack(fill="x", pady=5)
            self.label(f, label, fg=MUTED, width=14, anchor="w").pack(side="left")
            widget_fn(f)

        def choice(key, options, f, labels=None):
            v[key] = tk.StringVar(value=str(self.cfg[key]))
            m = tk.OptionMenu(f, v[key], *options)
            m.config(bg=RAISED, fg=TEXT, activebackground=HOVER, activeforeground=BRIGHT, bd=0, highlightthickness=0,
                     font=F_BODY, relief="flat", width=14)
            m["menu"].config(bg=RAISED, fg=TEXT, activebackground=ACCENT_DIM, font=F_BODY)
            m.pack(side="left")

        def level(key, f, allow_full=False):
            v[key] = tk.IntVar(value=self.cfg[key])
            top_val = 2300 if allow_full else 2200
            txt = tk.Label(f, width=16, bg=SURFACE, fg=BRIGHT, font=F_HEAD, anchor="w")

            def show():
                n = v[key].get()
                txt.config(text="full strength" if n >= 2300 else f"level {n}")

            def stepv(d):
                v[key].set(max(400, min(top_val, v[key].get() + d)))
                show()
            self.button(f, "−", lambda: stepv(-100), padx=8).pack(side="left")
            self.button(f, "+", lambda: stepv(100), padx=8).pack(side="left", padx=(2, 8))
            txt.pack(side="left")
            show()

        if mode == "engine":
            row("You play", lambda f: choice("color", ("white", "black", "random"), f))
            row("Kestrel", lambda f: level("elo", f))
            row("Time control", lambda f: choice("tc", TIME_CONTROLS, f))
            note = ("Levels are approximate: they limit search depth and add noise, and have not yet been "
                    "calibrated against rated players. Kestrel's thinking stays hidden while you play.")
        elif mode == "human":
            row("Time control", lambda f: choice("tc", TIME_CONTROLS, f))
            note = "Two people on one board. The engine stays off until you switch to Analysis."
        else:
            row("White", lambda f: level("elo_white", f, True))
            row("Black", lambda f: level("elo_black", f, True))
            row("Time per move", lambda f: choice("match_ms", ("100", "250", "500", "1000", "2000", "5000"), f))
            note = "Kestrel plays itself. Time per move in milliseconds. Pause by switching to Analysis."
        self.label(body, note, fg=MUTED, font=F_SMALL, wraplength=370, justify="left", anchor="w").pack(fill="x",
                                                                                                        pady=(8, 0))

        def start():
            for k, var in v.items():
                val = var.get()
                self.cfg[k] = int(val) if isinstance(self.cfg[k], int) else val
            top.destroy()
            self.mode = self.cfg["mode"] = mode
            self.new_game(setup=False)
        btns = tk.Frame(top, bg=SURFACE)
        btns.pack(fill="x", padx=18, pady=(0, 16))
        self.button(btns, "Start", start, kind="accent", padx=18).pack(side="right")
        self.button(btns, "Cancel", top.destroy).pack(side="right", padx=6)
        top.bind("<Return>", lambda e: start())

    # ------------------------------------------------------------------------------------------ game state
    def mainline_nodes(self):
        return list(self.game.mainline())

    def on_mainline(self, node=None):
        node = node or self.node
        while node.parent is not None:
            if node.parent.variations[0] is not node:
                return False
            node = node.parent
        return True

    def at_end(self):
        return self.node is self.game.end()

    def outcome(self):
        """(result, reason) if the game in self.cur is over, else None."""
        if self.flag_result and self.at_end():
            return self.flag_result
        o = self.cur.outcome(claim_draw=True)
        if o is None:
            return None
        return o.result(), o.termination.name.replace("_", " ").capitalize()

    def human_turn(self, board=None):
        b = board or self.cur
        if self.mode == "engine":
            return b.turn == self.you()
        return self.mode != "match"

    def analysing(self):
        return self.mode == "analysis" and self.ana_on.get()

    def can_move(self):
        if self.outcome() or self.promo:
            return False
        if self.mode == "analysis":
            return True
        return self.at_end() and self.human_turn()

    def go_node(self, node, animate=True):
        if node is not self.node:
            self.node = node
            self.sel, self.shapes = None, {}
            self.cancel_promo()
            self.refresh(animate)

    def step(self, d):
        if d < 0 and self.node.parent is not None:
            self.go_node(self.node.parent)
        elif d > 0 and self.node.variations:
            self.go_node(self.node.variations[0])

    def go_start(self):
        self.go_node(self.game)

    def go_end(self):
        n = self.node
        while n.variations:
            n = n.variations[0]
        self.go_node(n)

    def play(self, move, animate=True):
        for child in self.node.variations:
            if child.move == move:
                self.node = child
                break
        else:
            extends = self.at_end()  # the end of the main line
            self.node = self.node.add_variation(move)
            if extends:
                self.clock_moved(self.cur.turn)
        self.sel, self.shapes = None, {}
        self.save()
        self.refresh(animate)

    def play_line(self, k):
        if k in self.lines and not self.stale and self.can_move():
            try:
                self.play(self.cur.parse_uci(self.lines[k]["pv"][0]))
            except (ValueError, IndexError, KeyError):
                pass

    def refresh(self, animate=True):
        """The viewed position changed: restart engines, animate and redraw."""
        self.cur = self.node.board()
        over = self.outcome()
        if self.analysing() and not over:
            depth = self.cfg["ana_depth"]
            self.ana.go(self.cur, f"go depth {depth}" if depth else "go infinite")
            self.stale = True  # keep the old lines, dimmed, until new ones arrive
        else:
            self.ana.idle = True
            self.ana.send("stop")
            self.lines, self.stale = {}, False
            if self.mode != "match":
                self.stats = {}
        if over and self.at_end() and self.on_mainline():
            self.game.headers["Result"] = over[0]
            if self.clock:
                self.clock["since"] = None
        if self.mode in ("engine", "match") and not self.paused and self.at_end() and not self.human_turn() \
                and not over and len(self.mainline_nodes()) != self.opp_asked:
            self.ask_engine_move()
        if self.cfg["animate"] and animate and self.shown is not None:
            self.start_anim(self.shown, self.cur.piece_map())
        else:
            self.stop_anim()
        self.shown = self.cur.piece_map()
        self.update_movelist()
        self.update_strips()
        self.update_panel()
        self.draw_graph()
        self.show_review()
        self.schedule_render()

    def ask_engine_move(self):
        board = self.game.end().board()
        if self.mode == "engine":
            opts = ["setoption name UCI_LimitStrength value true", f"setoption name UCI_Elo value {self.cfg['elo']}",
                    f"setoption name OwnBook value {str(self.cfg['book']).lower()}"]
        else:
            elo = self.cfg["elo_white" if board.turn == chess.WHITE else "elo_black"]
            opts = [f"setoption name UCI_LimitStrength value {'true' if elo < 2300 else 'false'}",
                    f"setoption name UCI_Elo value {min(elo, 2200)}",
                    f"setoption name OwnBook value {str(self.cfg['book']).lower()}"]
        if self.clock:
            left, inc = self.clock["left"], self.clock["inc"]
            cmd = f"go wtime {left[chess.WHITE]} btime {left[chess.BLACK]} winc {inc} binc {inc}"
        elif self.mode == "match":
            cmd = f"go movetime {self.cfg['match_ms']}"
        else:
            cmd = "go movetime 1000"
        self.opp.go(board, cmd, *opts)
        self.opp_asked, self.opp_time = len(self.mainline_nodes()), time.monotonic()

    # ------------------------------------------------------------------------------------------ clocks
    def clock_moved(self, mover):
        """mover just finished a move on the main line: charge their time, add increment, start the other clock."""
        c = self.clock
        if not c:
            return
        now = time.monotonic()
        if c["since"] is not None:
            c["left"][mover] -= int((now - c["since"]) * 1000)
            c["left"][mover] += c["inc"]
        c["since"] = now  # clocks start after White's first move

    def clock_tick(self):
        c = self.clock
        if c and c["since"] is not None and not self.flag_result:
            board = self.game.end().board()
            if board.outcome(claim_draw=True):
                c["since"] = None
            else:
                side = board.turn
                left = c["left"][side] - int((time.monotonic() - c["since"]) * 1000)
                if left <= 0:
                    c["left"][side], c["since"] = 0, None
                    other = not side
                    draw = not any(board.pieces(pt, other) for pt in (chess.PAWN, chess.KNIGHT, chess.BISHOP,
                                                                       chess.ROOK, chess.QUEEN))
                    res = "1/2-1/2" if draw else ("0-1" if side == chess.WHITE else "1-0")
                    self.flag_result = (res, "Time forfeit" + (" (insufficient material)" if draw else ""))
                    self.game.headers["Result"] = res
                    self.game.headers["Termination"] = "time forfeit"
                    self.opp.send("stop")  # its reply is ignored: engine_move checks flag_result
                    self.save()
                    self.refresh(animate=False)
        self.update_clocks()
        self.root.after(100, self.clock_tick)

    def update_clocks(self):
        c = self.clock
        if not c:
            return
        board_turn = self.game.end().board().turn
        for pos, color in (("bottom", self.you_bottom()), ("top", not self.you_bottom())):
            left = c["left"][color]
            running = c["since"] is not None and board_turn == color and not self.flag_result
            if running:
                left -= int((time.monotonic() - c["since"]) * 1000)
            lbl = self.strips[pos]["clock"]
            lbl.config(text=fmt_clock(left), bg=BRIGHT if running else RAISED,
                       fg=("#c0392b" if left < 10_000 else BG) if running else (TEXT if left > 0 else QUALITY["blunder"]))

    def you_bottom(self):
        return chess.BLACK if self.flip else chess.WHITE

    # ------------------------------------------------------------------------------------------ engine output
    def poll(self):
        t0 = time.perf_counter()
        self._poll()
        self.poll_ms = max(getattr(self, "poll_ms", 0), (time.perf_counter() - t0) * 1000)
        self.root.after(30, self.poll)

    def _poll(self):
        for _ in range(2000):  # bounded, so a flood of engine output cannot stall the UI
            try:
                who, t = self.q.get_nowait()
            except queue.Empty:
                return
            if not t:
                continue
            if t[0] == "__exit__":
                if not self.closing:
                    self.closing = True
                    log.error("engine '%s' stopped unexpectedly", who)
                    messagebox.showerror(APP, "The chess engine stopped unexpectedly.\n\n"
                                         f"Please restart {APP}. Log files: {LOGS}")
                continue
            if t[:2] == ["id", "name"]:
                self.engine_id = " ".join(t[2:])
            elif t[0] == "option" and "name" in t and "type" in t:
                self.engine_options.add(" ".join(t[t.index("name") + 1:t.index("type")]))
            if who == "ana":
                self.on_ana(t)
            elif who == "opp":
                self.on_opp(t)
            else:
                self.on_rev(t)

    def on_ana(self, t):
        if t[0] == "bestmove":
            self.ana.done += 1
            return
        if t[0] != "info" or (len(t) > 1 and t[1] == "string") or not self.ana.current():
            return
        d = parse_info(t)
        if "pv" not in d or "kind" not in d or "lowerbound" in t or "upperbound" in t:
            return
        if self.ana.turn == chess.BLACK:
            d["val"] = -d["val"]  # engine scores are from the side to move; show White's view
        if self.stale:
            self.lines, self.stale = {}, False
        k = d.get("multipv", 1)
        self.lines[k] = d
        if k == 1:
            self.stats = d
            old = self.evals.get(self.cur.epd())
            if d.get("depth", 0) >= 10 and (old is None or old[3] <= d["depth"]):
                self.evals[self.cur.epd()] = (d["kind"], d["val"], d["pv"][0], d["depth"])
        self.panel_dirty = True

    def on_opp(self, t):
        if t[0] == "info" and self.mode == "match" and self.opp.done == self.opp.sent - 1:
            d = parse_info(t)
            if "kind" in d and "pv" in d:
                if self.opp.turn == chess.BLACK:
                    d["val"] = -d["val"]
                self.stats = d
                self.panel_dirty = True
        elif t[0] == "bestmove":
            self.opp.done += 1
            if self.opp.done == self.opp.sent and len(t) > 1 and t[1] != "0000":
                # a short pause so instant book moves do not feel abrupt; never longer than a move takes anyway
                wait = 0 if self.mode == "match" else max(0, int(350 - (time.monotonic() - self.opp_time) * 1000))
                self.root.after(wait, self.engine_move, t[1], self.opp.sent)

    def engine_move(self, uci, token):
        """Apply the engine's move if nothing changed since it was asked."""
        if self.mode not in ("engine", "match") or token != self.opp.sent or self.flag_result:
            return
        end = self.game.end()
        if len(self.mainline_nodes()) != self.opp_asked:
            return
        board = end.board()
        if self.human_turn(board):
            return
        try:
            move = board.parse_uci(uci)
        except ValueError:
            return
        follow = self.node is end
        new = end.add_main_variation(move) if end.variations else end.add_variation(move)
        self.clock_moved(board.turn)
        if follow:
            self.node, self.sel = new, None
        self.save()
        self.refresh(animate=follow)

    # ------------------------------------------------------------------------------------------ side panel
    def panel_tick(self):
        """Engine panel and arrows refresh at a steady pace instead of on every engine message."""
        if self.panel_dirty:
            self.panel_dirty = False
            self.update_panel()
            if self.engine_arrows() != self._arrows:
                self.schedule_render()
        self.root.after(PANEL_MS, self.panel_tick)

    def update_panel(self):
        show = self.analysing() or (self.mode == "match" and self.stats)
        d = self.stats if show else {}
        best = self.lines.get(1) if self.analysing() else (d or None)
        dim = MUTED if self.stale else BRIGHT
        over = self.outcome()
        ev = fmt_score(best["kind"], best["val"]) if best else "–"
        self.eval_lbl.config(text=over[0].replace("1/2", "½") if over else ev, fg=dim)
        if d:
            secs = d.get("time", 0) / 1000
            self.stat_lbls["Depth"].config(text=f"{d.get('depth', '–')}/{d.get('seldepth', '–')}")
            self.stat_lbls["Nodes"].config(text=fmt_count(d.get("nodes", 0)))
            self.stat_lbls["Speed"].config(text=fmt_count(d.get("nps", 0)) + "/s")
            self.stat_lbls["Time"].config(text=f"{secs:.1f}s")
            self.stat_lbls["Hash"].config(text=f"{d['hashfull'] / 10:.0f}%" if "hashfull" in d else "n/a")
        else:
            for v in self.stat_lbls.values():
                v.config(text="–")
        for k, (pill, txt) in enumerate(self.line_lbls, 1):
            line = self.lines.get(k) if self.analysing() else None
            if line:
                white_better = line["val"] >= 0
                light, dark = ("#9aa0a6", "#3a3f45") if self.stale else ("#e9ecef", "#15181b")
                pill.config(text=fmt_score(line["kind"], line["val"]), bg=light if white_better else dark,
                            fg=dark if white_better else light)
                txt.config(text=san_line(self.cur, line["pv"]), fg=MUTED if self.stale else TEXT)
            else:
                pill.config(text="", bg=RAISED)
                txt.config(text="")
        if self.mode == "analysis":
            note = "" if self.ana_on.get() else "Analysis is off. Press Space to turn it on."
        elif self.mode == "match":
            note = "Showing the search of the engine to move."
        else:
            note = "Engine analysis is hidden while you play. Switch to Analysis to review the game."
        self.engine_note.config(text=note)
        want = (self.analysing() and not over, bool(note))
        if want != self._eng_layout:
            self._eng_layout = want
            self.lines_frame.pack_forget()
            self.engine_note.pack_forget()
            if want[0]:
                self.lines_frame.pack(fill="x", padx=12, before=self.info)
            if want[1]:
                self.engine_note.pack(fill="x", padx=12, pady=(6, 0), before=self.info)
        self.book_lbl.config(text=self.book_text(), fg=TEXT)
        if best and not self.stale and show:
            self.bar_target = expected_score(best["kind"], best["val"]) * 100
        self.draw_bar()
        self.status.config(text=self.state_text())
        if (self.mode != "analysis" and bool(over)) != bool(self.analyse_btn.winfo_manager()):
            if self.mode != "analysis" and over:
                self.analyse_btn.pack(fill="x", padx=10, pady=(6, 0), before=self.substatus)
            else:
                self.analyse_btn.pack_forget()

    def book_text(self):
        if self.book is None:
            return "book file missing"
        try:
            entries = list(self.book.find_all(self.cur))
        except (OSError, ValueError):
            return "book unreadable"
        total = sum(e.weight for e in entries)
        if not entries or not total:
            return "out of book"
        parts = [f"{self.cur.san(e.move)} {e.weight * 100 / total:.0f}%" for e in entries[:4]]
        return " · ".join(parts) + ("" if self.cfg["book"] else "  (off for play)")

    def state_text(self):
        over = self.outcome()
        names = self.players()
        if over:
            res, reason = over
            if res == "1/2-1/2":
                return f"{reason} — draw"
            winner = names[0] if res == "1-0" else names[1]
            if self.mode == "engine":
                return f"{reason} — " + ("you win" if winner == "You" else "Kestrel wins")
            return f"{reason} — {winner} wins" if self.mode == "match" else \
                f"{reason} — {'White' if res == '1-0' else 'Black'} wins"
        check = " · check" if self.cur.is_check() else ""
        if self.mode == "engine":
            if not self.at_end():
                return "Viewing an earlier position"
            return ("Kestrel is thinking…" if not self.human_turn() else "Your move") + check
        if self.mode == "match" and self.at_end():
            return f"{names[0] if self.cur.turn else names[1]} is thinking…" + check
        return ("White" if self.cur.turn else "Black") + " to move" + check

    def bar_tick(self):
        if abs(self.bar_target - self.bar_value) > 0.05:
            self.bar_value += (self.bar_target - self.bar_value) * 0.18
            self.draw_bar()
        self.root.after(16, self.bar_tick)

    def draw_bar(self):
        self.bar.delete("all")
        if not (self.analysing() or (self.mode == "match" and self.stats)):
            return
        h = self.S * 8
        top_pad = 38 + getattr(self, "oy", 0)  # top strip (34) + canvas padding (4) + board offset
        w = self.bar_value / 100
        if self.flip:
            w = 1 - w
        top, bottom = ("#e9ecef", "#3a3f45") if self.flip else ("#3a3f45", "#e9ecef")
        self.bar.create_rectangle(0, top_pad, 12, top_pad + h, fill=top, outline="")
        self.bar.create_rectangle(0, top_pad + h * (1 - w), 12, top_pad + h, fill=bottom, outline="")
        self.bar.create_line(0, top_pad + h / 2, 12, top_pad + h / 2, fill=ACCENT)

    def update_strips(self):
        names = self.players()
        board = self.cur
        counts = {c: {pt: len(board.pieces(pt, c)) for pt in START_COUNT} for c in (chess.WHITE, chess.BLACK)}
        material = {c: sum(PIECE_VALUE[pt] * n for pt, n in counts[c].items()) for c in counts}
        for pos, color in (("bottom", self.you_bottom()), ("top", not self.you_bottom())):
            s = self.strips[pos]
            s["name"].config(text=names[0] if color == chess.WHITE else names[1])
            cap = s["cap"]
            cap.delete("all")
            x = 0
            other = not color  # pieces this side has captured are the opponent's missing ones
            for pt in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT, chess.PAWN):
                for _ in range(max(0, START_COUNT[pt] - counts[other][pt])):
                    sym = chess.Piece(pt, other).symbol()
                    cap.create_image(x, 11, image=self.small[sym], anchor="w")
                    x += 11
                if START_COUNT[pt] - counts[other][pt] > 0:
                    x += 6
            diff = material[color] - material[other]
            if diff > 0:
                cap.create_text(x + 4, 11, text=f"+{diff}", fill=MUTED, font=F_SMALL, anchor="w")
        self.update_clocks()

    def update_movelist(self):
        t = self.movelist
        t.config(state="normal")
        t.delete("1.0", "end")
        self._tag_nodes = {}
        quality = self.review_quality()
        if self.game.variations:
            self.write_line(t, self.game.variations[0], self.game.board(), 0, True, quality)
        t.config(state="disabled")
        cur_tag = f"n{id(self.node)}"
        if self.node is not self.game and cur_tag in self._tag_nodes:
            t.see(f"{cur_tag}.first")
        # opening: the last named position along the path; lookup by position handles transpositions
        name, b = None, self.game.board()
        for n in self.node_path():
            b.push(n.move)
            name = self.openings.get(b.epd(), name)
        self.opening_lbl.config(text=f"{name[0]} · {name[1]}" if name else "")

    def node_path(self):
        out, n = [], self.node
        while n.parent is not None:
            out.append(n)
            n = n.parent
        return out[::-1]

    def write_line(self, t, node, board, depth, force_num, quality):
        tag_base = ("var",) if depth else ()
        while True:
            parent = node.parent
            san = board.san(node.move)
            if board.turn == chess.WHITE:
                t.insert("end", f"{board.fullmove_number}. ", tag_base + ("num",))
            elif force_num:
                t.insert("end", f"{board.fullmove_number}… ", tag_base + ("num",))
            force_num = False
            tag = f"n{id(node)}"
            self._tag_nodes[tag] = node
            q = quality.get(id(node))
            tags = tag_base + (tag,) + (("q_" + q,) if q else ()) + (("cur",) if node is self.node else ())
            t.insert("end", san + (SYMBOL.get(q, "") if q else ""), tags)
            t.insert("end", " ", tag_base)
            t.tag_bind(tag, "<Button-1>", lambda e, n=node: self.go_node(n))
            t.tag_bind(tag, "<Button-3>", lambda e, n=node: self.move_menu(e, n))
            t.tag_bind(tag, "<Enter>", lambda e, tg=tag: self.hover(tg))
            t.tag_bind(tag, "<Leave>", lambda e: self.hover(None))
            siblings = parent.variations[1:] if parent.variations[0] is node else []
            before = board.copy(stack=False)
            board.push(node.move)
            if siblings:
                for sib in siblings:
                    t.insert("end", "\n", tag_base)
                    t.insert("end", "(", ("var",))
                    self.write_line(t, sib, before.copy(stack=False), depth + 1, True, quality)
                    t.delete("end-2c")
                    t.insert("end", ")", ("var",))
                t.insert("end", "\n", tag_base)
                force_num = True
            if not node.variations:
                return
            node = node.variations[0]

    def hover(self, tag):
        t = self.movelist
        t.tag_remove("hover", "1.0", "end")
        if tag:
            t.tag_add("hover", f"{tag}.first", f"{tag}.last")
        t.config(cursor="hand2" if tag else "arrow")

    def move_menu(self, e, node):
        menu = tk.Menu(self.root, tearoff=0, bg=RAISED, fg=TEXT, activebackground=ACCENT_DIM, font=F_BODY)
        parent = node.parent
        if parent.variations[0] is not node:
            menu.add_command(label="Promote variation", command=lambda: (parent.promote(node), self.refresh(False)))
            menu.add_command(label="Make main line", command=lambda: (parent.promote_to_main(node),
                                                                       self.refresh(False)))
        menu.add_command(label="Delete from here", command=lambda: self.delete_node(node))
        menu.tk_popup(e.x_root, e.y_root)

    def delete_node(self, node):
        if self.mode != "analysis" and self.on_mainline(node):
            return  # a game in progress keeps its moves
        parent = node.parent
        n = self.node
        while n is not None and n is not node:
            n = n.parent
        if n is node:
            self.node = parent
        parent.remove_variation(node)
        self.save()
        self.refresh(animate=False)

    # ------------------------------------------------------------------------------------------ evaluation graph
    def graph_points(self):
        """White's expected score per main-line position (None where unknown)."""
        nodes = [self.game] + self.mainline_nodes()
        pts = []
        for n in nodes:
            e = self.evals.get(n.board().epd())
            pts.append(None if e is None else expected_score(e[0], e[1]))
        return nodes, pts

    def draw_graph(self):
        g = self.graph
        g.delete("all")
        self._graph_nodes = ([], [])
        w, h = g.winfo_width(), int(g.cget("height"))
        if w < 10:
            return
        nodes, pts = self.graph_points()
        n = len(nodes)
        g.create_line(0, h / 2, w, h / 2, fill=LINE)
        known = sum(p is not None for p in pts)
        if n < 2 or known < 2:
            g.create_text(w / 2, h / 2, text="No evaluations yet — analyse or review the game",
                          fill=FAINT, font=F_SMALL)
            return
        xs = [i * (w - 1) / (n - 1) for i in range(n)]
        seg = []
        for i, p in enumerate(pts):
            if p is None:
                self._graph_area(seg, h)
                seg = []
            else:
                seg.append((xs[i], h - p * h))
        self._graph_area(seg, h)
        quality = self.review_quality()
        for i, node in enumerate(nodes):
            q = quality.get(id(node))
            if q in ("mistake", "blunder", "inaccuracy") and pts[i] is not None:
                y = h - pts[i] * h
                g.create_oval(xs[i] - 3, y - 3, xs[i] + 3, y + 3, fill=QUALITY[q], outline="")
        if self.node in nodes:
            x = xs[nodes.index(self.node)]
            g.create_line(x, 0, x, h, fill=ACCENT)
        self._graph_nodes, self._graph_pts = (nodes, xs), pts

    def _graph_area(self, seg, h):
        if len(seg) == 1:
            seg = [seg[0], (seg[0][0] + 1, seg[0][1])]
        if len(seg) >= 2:
            self.graph.create_polygon([(seg[0][0], h)] + seg + [(seg[-1][0], h)], fill="#c9ced3", outline="")
            self.graph.create_line(seg, fill="#eef0f2", width=1)

    def graph_index(self, x):
        nodes, xs = getattr(self, "_graph_nodes", ([], []))
        if not nodes:
            return None
        return min(range(len(xs)), key=lambda i: abs(xs[i] - x))

    def on_graph_click(self, e):
        i = self.graph_index(e.x)
        if i is not None and self._graph_nodes[0][i] is not self.node:
            self.go_node(self._graph_nodes[0][i], animate=False)
        self.on_graph_hover(e)

    def on_graph_hover(self, e):
        i = self.graph_index(e.x)
        if i is None:
            return
        node = self._graph_nodes[0][i]
        g, x, h = self.graph, self._graph_nodes[1][i], int(self.graph.cget("height"))
        g.delete("hover")
        g.create_line(x, 0, x, h, fill=MUTED, dash=(2, 2), tags="hover")
        p = self._graph_pts[i]
        if p is not None:
            g.create_oval(x - 3, h - p * h - 3, x + 3, h - p * h + 3, fill=BRIGHT, outline=BG, tags="hover")
        ev = self.evals.get(node.board().epd())
        if node is self.game:
            txt = "Start"
        else:
            b = node.parent.board()
            txt = f"{b.fullmove_number}{'.' if b.turn else '…'} {b.san(node.move)}"
        self.graph_tip.config(text=txt + (f"   {fmt_score(ev[0], ev[1])}" if ev else ""))

    # ------------------------------------------------------------------------------------------ game review
    def review_quality(self):
        """id(node) -> label, when the review matches the current main line."""
        if not self.review or self.review["key"] != tuple(n.move.uci() for n in self.mainline_nodes()):
            return {}
        return {id(n): r["label"] for n, r in zip(self.mainline_nodes(), self.review["moves"]) if r}

    def start_review(self):
        nodes = self.mainline_nodes()
        if not nodes or self.rv:
            return
        if self.mode != "analysis" and not self.outcome():
            if not messagebox.askyesno(APP, "The game is still going. Review it anyway?", parent=self.root):
                return
        if self.rev is None:
            self.rev = Engine("rev", self.q, "setoption name OwnBook value false", "setoption name Hash value 64")
        boards = [self.game.board()] + [n.board() for n in nodes]
        self.rv = {"boards": boards, "nodes": nodes, "i": 0, "evals": [None] * len(boards), "last": None,
                   "key": tuple(n.move.uci() for n in nodes)}
        self.rev.send("ucinewgame")
        self.review_btn.config(text="Cancel review", command=self.cancel_review)
        self.review_next()

    def review_next(self):
        rv = self.rv
        while rv["i"] < len(rv["boards"]):
            b = rv["boards"][rv["i"]]
            if b.is_checkmate():
                rv["evals"][rv["i"]] = ("mate", -1 if b.turn == chess.WHITE else 1, None)
            elif b.is_game_over(claim_draw=True):
                rv["evals"][rv["i"]] = ("cp", 0, None)
            else:
                rv["last"] = None
                self.rev.go(b, f"go movetime {self.cfg['review_ms']}")
                self.sec_review.extra.config(text=f"analysing {rv['i'] + 1}/{len(rv['boards'])}")
                return
            rv["i"] += 1
        self.finish_review()

    def on_rev(self, t):
        rv = self.rv
        if t[0] == "bestmove":
            self.rev.done += 1
        if not rv:
            return
        if t[0] == "info" and self.rev.done == self.rev.sent - 1:
            d = parse_info(t)
            if "kind" in d and "pv" in d and d.get("multipv", 1) == 1 and "lowerbound" not in t and \
                    "upperbound" not in t:
                rv["last"] = d
        elif t[0] == "bestmove":
            if self.rev.done != self.rev.sent:
                return
            d = rv["last"]
            b = rv["boards"][rv["i"]]
            if d:
                val = d["val"] if b.turn == chess.WHITE else -d["val"]
                best = t[1] if len(t) > 1 else None
                rv["evals"][rv["i"]] = (d["kind"], val, best)
                self.evals[b.epd()] = (d["kind"], val, best, d.get("depth", 0))
            rv["i"] += 1
            self.draw_graph()
            self.review_next()

    def finish_review(self):
        rv = self.rv
        moves = [n.move for n in rv["nodes"]]
        self.review = {"key": rv["key"], "moves": classify_game(rv["boards"], moves, rv["evals"]),
                       "evals": rv["evals"], "boards": rv["boards"]}
        self.rv = None
        self.sec_review.extra.config(text="")
        self.review_btn.config(text="Review again", command=self.start_review)
        if not self.sec_review.open:
            self.sec_review.toggle()
        self.show_review()
        self.update_movelist()
        self.draw_graph()

    def cancel_review(self):
        if self.rv:
            self.rv = None
            if self.rev:
                self.rev.send("stop")
        self.sec_review.extra.config(text="")
        self.review_btn.config(text="Review game", command=self.start_review)

    def show_review(self):
        t = self.review_txt
        t.config(state="normal")
        t.delete("1.0", "end")
        rev = self.review
        if not rev or rev["key"] != tuple(n.move.uci() for n in self.mainline_nodes()):
            t.insert("end", "Press R or “Review game” to classify every move of the main line.", "muted")
            t.config(state="disabled", height=2)
            t.config(state="disabled")
            return
        names = ("best", "inaccuracy", "mistake", "blunder")
        for nm in names:
            t.insert("end", "\t" + ("Inacc." if nm == "inaccuracy" else nm.capitalize()), ("head", nm))
        for white, who in ((True, "White"), (False, "Black")):
            t.insert("end", f"\n{who}")
            for nm in names:
                c = sum(1 for r in rev["moves"] if r and r["white"] == white and r["label"] == nm)
                t.insert("end", f"\t{c}", nm)
        nodes = self.mainline_nodes()
        crit = sorted((i for i, r in enumerate(rev["moves"]) if r and r["loss"] >= 0.10),
                      key=lambda i: -rev["moves"][i]["loss"])[:4]
        if crit:
            t.insert("end", "\n\nCritical moments\n", "head")
            for i in sorted(crit):
                r, b = rev["moves"][i], rev["boards"][i]
                num = f"{b.fullmove_number}{'.' if b.turn else '…'}"
                best = b.san(chess.Move.from_uci(r["best"])) if r["best"] else "?"
                tag = f"crit{i}"
                t.insert("end", f"{num} {b.san(nodes[i].move)}{SYMBOL.get(r['label'], '')}", (r["label"], tag))
                t.insert("end", f"  best was {best}" + ("  · missed a chance to punish" if r.get("missed") else "")
                         + "\n", ("muted", tag))
                t.tag_bind(tag, "<Button-1>", lambda e, n=nodes[i].parent: self.go_node(n))
                t.tag_config(tag, underline=False)
        left = next((i for i, n in enumerate(nodes) if self.book is None or
                     not any(e.move == n.move for e in self.book.find_all(rev["boards"][i]))), None)
        if left is not None:
            b = rev["boards"][left]
            t.insert("end", f"\nLeft the opening book at move {b.fullmove_number} "
                            f"({'White' if b.turn else 'Black'}).", "muted")
        t.insert("end", "\nMethod: expected-score loss per move (docs/REVIEW.md in the source).", "muted")
        t.config(state="disabled", height=min(16, int(t.index("end-1c").split(".")[0]) + 1))

    # ------------------------------------------------------------------------------------------ animation
    def start_anim(self, old, new):
        """Slide every piece that moved between two positions. The game state is already updated, so an
        animation never delays play; it is purely visual."""
        self.stop_anim()
        gone = {s: p for s, p in old.items() if new.get(s) != p}
        slides = []
        for s, p in new.items():
            if old.get(s) == p:
                continue
            sources = [g for g, q in gone.items() if q == p]
            if sources:
                g = min(sources, key=lambda c: chess.square_distance(c, s))
                del gone[g]
                slides.append((g, s, p))
        if not slides or len(slides) > 6:
            return
        if self._base_key != (self.S, self.flip, self.cfg["board"], self.cfg["coords"], self.cfg["pieces"]):
            self.build_base()
        items = [(self.cv.create_image(*self.sq_center(g), image=self.piece_photos[p.symbol()]), g, s)
                 for g, s, p in slides]
        self.anim = {"t0": time.monotonic(), "items": items, "hide": {s for _, s, _ in slides}, "after": None}
        self.anim_tick()

    def anim_tick(self):
        a = self.anim
        if not a:
            return
        t = min(1.0, (time.monotonic() - a["t0"]) * 1000 / ANIM_MS)
        e = 1 - (1 - t) ** 3  # ease-out
        for item, g, s in a["items"]:
            (x1, y1), (x2, y2) = self.sq_center(g), self.sq_center(s)
            self.cv.coords(item, x1 + (x2 - x1) * e, y1 + (y2 - y1) * e)
        if t < 1:
            a["after"] = self.root.after(8, self.anim_tick)
        else:
            self.stop_anim()
            self.schedule_render()

    def stop_anim(self):
        if self.anim:
            if self.anim["after"]:
                self.root.after_cancel(self.anim["after"])
            for item, _, _ in self.anim["items"]:
                self.cv.delete(item)
            self.anim = None

    # ------------------------------------------------------------------------------------------ board drawing
    def resize(self, w, h):
        S = max(30, min(w, h) // 8)
        self.ox, self.oy = (w - 8 * S) // 2, (h - 8 * S) // 2
        if S != self.S or self._base_key is None:
            self.S = S
            self.stop_anim()
            self.cancel_promo()
        self.cv.coords(self.img_id, self.ox, self.oy)
        for s in self.strips.values():
            s["frame"].pack_configure(padx=(self.ox, max(0, w - self.ox - 8 * S)))
        self.schedule_render()
        self.draw_bar()

    def sq_xy(self, sq):
        """Top-left corner of a square in board-image coordinates."""
        f, r = chess.square_file(sq), chess.square_rank(sq)
        if self.flip:
            return (7 - f) * self.S, r * self.S
        return f * self.S, (7 - r) * self.S

    def sq_center(self, sq):
        """Centre of a square in canvas coordinates."""
        x, y = self.sq_xy(sq)
        return self.ox + x + self.S / 2, self.oy + y + self.S / 2

    def sq_at(self, x, y):
        c, r = int((x - self.ox) // self.S), int((y - self.oy) // self.S)
        if not (0 <= c < 8 and 0 <= r < 8) or x < self.ox or y < self.oy:
            return None
        return chess.square(7 - c, r) if self.flip else chess.square(c, 7 - r)

    def build_base(self):
        S, N = self.S, self.S * 8
        light_sq, dark_sq = BOARDS.get(self.cfg["board"], BOARDS["Slate"])
        base = Image.new("RGBA", (N, N))
        d = ImageDraw.Draw(base)
        font = load_font(max(9, int(S * 0.16)))
        for sq in chess.SQUARES:
            x, y = self.sq_xy(sq)
            light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            d.rectangle([x, y, x + S, y + S], fill=light_sq if light else dark_sq)
            if not self.cfg["coords"]:
                continue
            col = dark_sq if light else light_sq
            if x == 0:
                d.text((x + S * 0.05, y + S * 0.03), str(chess.square_rank(sq) + 1), font=font, fill=col)
            if y == 7 * S:
                d.text((x + S * 0.95, y + S * 0.97), chess.FILE_NAMES[chess.square_file(sq)], font=font, fill=col,
                       anchor="rd")
        self.base = base
        self.pieces = {k: v.resize((S, S), Image.LANCZOS) for k, v in self.piece_src.items()}
        self.piece_photos = {k: ImageTk.PhotoImage(v) for k, v in self.pieces.items()}
        g = Image.radial_gradient("L").resize((S, S))
        alpha = g.point(lambda v: 255 if v < 64 else max(0, int(255 * (228 - v) / 164)))
        self.check_img = Image.new("RGBA", (S, S), (229, 72, 77, 255))
        self.check_img.putalpha(alpha)
        self._base_key = (S, self.flip, self.cfg["board"], self.cfg["coords"], self.cfg["pieces"])
        self._layer_key = None

    def shape_layer(self, key):
        """Arrows, circles and move hints, drawn supersampled then scaled down for smooth edges."""
        if key == self._layer_key:
            return self.layer
        S, N = self.S, self.S * 8
        big = Image.new("RGBA", (N * SS, N * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        k = S * SS

        def center(sq):
            x, y = self.sq_xy(sq)
            return (x + S / 2) * SS, (y + S / 2) * SS

        def arrow(a, b, color, width):
            (x1, y1), (x2, y2) = center(a), center(b)
            L = math.hypot(x2 - x1, y2 - y1)
            ux, uy = (x2 - x1) / L, (y2 - y1) / L
            px, py = -uy, ux
            w, hl, hw = width * k / 2, k * 0.42, k * 0.26
            x2, y2 = x2 - ux * k * 0.08, y2 - uy * k * 0.08
            sx, sy = x2 - ux * hl, y2 - uy * hl
            x1, y1 = x1 + ux * k * 0.12, y1 + uy * k * 0.12
            d.polygon([(x1 + px * w, y1 + py * w), (sx + px * w, sy + py * w), (sx - px * w, sy - py * w),
                       (x1 - px * w, y1 - py * w)], fill=color)
            d.polygon([(sx + px * hw, sy + py * hw), (x2, y2), (sx - px * hw, sy - py * hw)], fill=color)

        hints, engine, drawn = key[2], key[4], key[5]
        for to, capture in hints:
            cx, cy = center(to)
            if capture:
                r = k * 0.47
                d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=HINT, width=int(k * 0.08))
            else:
                r = k * 0.15
                d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=HINT)
        for i, (a, b) in reversed(list(enumerate(engine))):
            rgba = ENGINE_ARROWS[min(i, len(ENGINE_ARROWS) - 1)]
            arrow(a, b, rgba[:4], rgba[4])
        for (a, b), brush in drawn:
            color = BRUSHES[brush]
            if a == b:
                cx, cy = center(a)
                r = k * 0.46
                d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=int(k * 0.07))
            else:
                arrow(a, b, color, 0.16)
        self.layer = big.resize((N, N), Image.LANCZOS)
        self._layer_key = key
        return self.layer

    def engine_arrows(self):
        if not self.analysing() or self.stale:
            return ()
        out = []
        for _, l in sorted(self.lines.items())[:3]:
            try:
                out.append((chess.parse_square(l["pv"][0][:2]), chess.parse_square(l["pv"][0][2:4])))
            except (ValueError, IndexError):
                pass
        return tuple(out)

    def schedule_render(self):
        if not self._render_pending:
            self._render_pending = True
            self.root.after_idle(self.render)

    def render(self):
        t0 = time.perf_counter()
        self._render()
        self.render_ms = max(getattr(self, "render_ms", 0), (time.perf_counter() - t0) * 1000)

    def _render(self):
        self._render_pending = False
        if not hasattr(self, "ox"):
            return
        if self._base_key != (self.S, self.flip, self.cfg["board"], self.cfg["coords"], self.cfg["pieces"]):
            self.build_base()
        S, b = self.S, self.cur
        img = self.base.copy()
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        hl = ImageDraw.Draw(overlay)
        if self.node.move:
            for sq in (self.node.move.from_square, self.node.move.to_square):
                x, y = self.sq_xy(sq)
                hl.rectangle([x, y, x + S - 1, y + S - 1], fill=LAST_MOVE)
        if self.sel is not None:
            x, y = self.sq_xy(self.sel)
            hl.rectangle([x, y, x + S - 1, y + S - 1], fill=SELECTED)
        img.alpha_composite(overlay)
        if b.is_check():
            img.alpha_composite(self.check_img, dest=self.sq_xy(b.king(b.turn)))
        hidden = set(self.anim["hide"]) if self.anim else set()
        if self.drag:
            hidden.add(self.drag[0])
        for sq, p in b.piece_map().items():
            if sq not in hidden:
                img.alpha_composite(self.pieces[p.symbol()], dest=self.sq_xy(sq))
        hints = ()
        if self.sel is not None and self.cfg["hints"]:
            hints = tuple(sorted({(m.to_square, b.piece_at(m.to_square) is not None or b.is_en_passant(m))
                                  for m in b.legal_moves if m.from_square == self.sel}))
        self._arrows = self.engine_arrows()
        key = (S, self.flip, hints, self.sel, self._arrows, tuple(sorted(self.shapes.items())))
        img.alpha_composite(self.shape_layer(key))
        if self.promo:
            img.alpha_composite(Image.new("RGBA", img.size, (0, 0, 0, 140)))
        self.photo = ImageTk.PhotoImage(img)
        self.cv.itemconfig(self.img_id, image=self.photo)
        self.cv.tag_lower(self.img_id)

    # ------------------------------------------------------------------------------------------ mouse
    def on_press(self, e):
        if self.promo:
            return self.promo_click(e)
        self.shapes = {}
        sq = self.sq_at(e.x, e.y)
        if sq is None or not self.can_move():
            self.sel = None
            return self.schedule_render()
        if self.sel is not None and self.sel != sq and self.try_move(self.sel, sq, animate=True):
            return
        p = self.cur.piece_at(sq)
        if p and p.color == self.cur.turn:
            self.stop_anim()
            self.sel = sq
            item = self.cv.create_image(e.x, e.y, image=self.piece_photos[p.symbol()])
            self.drag = (sq, item)
        else:
            self.sel = None
        self.schedule_render()

    def on_motion(self, e):
        if self.drag:
            self.cv.coords(self.drag[1], e.x, e.y)
            self.cv.tag_raise(self.drag[1])

    def on_release(self, e):
        if not self.drag:
            return
        frm, item = self.drag
        self.cv.delete(item)
        self.drag = None
        to = self.sq_at(e.x, e.y)
        if to is not None and to != frm and self.try_move(frm, to, animate=False):  # dropped: no slide
            return
        self.schedule_render()  # dropped back on its square: stays selected for click-to-move

    def try_move(self, frm, to, animate):
        options = [m for m in self.cur.legal_moves if m.from_square == frm and m.to_square == to]
        if not options:
            return False
        if len(options) == 1:
            self.play(options[0], animate)
            return True
        self.show_promo(frm, to)
        return True

    def show_promo(self, frm, to):
        """Graphical promotion picker: four pieces stacked from the promotion square toward the board centre."""
        color = self.cur.turn
        x, y = self.sq_center(to)
        down = y < self.oy + 4 * self.S
        items, hits = [], {}
        for i, pt in enumerate((chess.QUEEN, chess.KNIGHT, chess.ROOK, chess.BISHOP)):
            cy = y + (i if down else -i) * self.S
            items.append(self.cv.create_oval(x - self.S * 0.48, cy - self.S * 0.48, x + self.S * 0.48,
                                             cy + self.S * 0.48, fill="#dfe3e8", outline=ACCENT, width=2))
            items.append(self.cv.create_image(x, cy, image=self.piece_photos[chess.Piece(pt, color).symbol()]))
            hits[pt] = (x, cy)
        self.promo = {"frm": frm, "to": to, "items": items, "hits": hits, "photos": self.piece_photos}
        self.sel = None
        self.schedule_render()

    def promo_click(self, e):
        p = self.promo
        for pt, (x, y) in p["hits"].items():
            if abs(e.x - x) <= self.S / 2 and abs(e.y - y) <= self.S / 2:
                self.cancel_promo()
                self.play(chess.Move(p["frm"], p["to"], promotion=pt), animate=False)
                return
        self.cancel_promo()

    def cancel_promo(self):
        if self.promo:
            for item in self.promo["items"]:
                self.cv.delete(item)
            self.promo = None
            self.schedule_render()

    def on_rpress(self, e):
        self.rc_from = self.sq_at(e.x, e.y)

    def on_rrelease(self, e):
        to = self.sq_at(e.x, e.y)
        if self.rc_from is None or to is None:
            return
        shift, ctrl, alt = e.state & 0x1, e.state & 0x4, e.state & 0x8
        brush = "orange" if shift and (alt or ctrl) else "red" if shift else "blue" if (alt or ctrl) else "green"
        key = (self.rc_from, to)
        if self.shapes.get(key) == brush:
            del self.shapes[key]
        else:
            self.shapes[key] = brush
        self.rc_from = None
        self.schedule_render()

    def escape(self):
        if self.promo:
            self.cancel_promo()
        elif self.root.attributes("-fullscreen"):
            self.root.attributes("-fullscreen", False)
        else:
            self.sel, self.shapes = None, {}
            self.schedule_render()

    def toggle_flip(self):
        """Turns the board; your side in a game does not change."""
        self.flip = not self.flip
        self.cfg["flip"] = self.flip
        self.cancel_promo()
        self.update_strips()
        self.draw_bar()
        self.schedule_render()

    def toggle_analysis(self):
        if self.mode == "analysis":
            self.ana_on.set(not self.ana_on.get())
            self.refresh(animate=False)

    def toggle_fullscreen(self):
        self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen"))

    # ------------------------------------------------------------------------------------------ games: save, history, import, export
    def pgn(self):
        g = self.game
        white, black = self.players()
        g.headers["Event"] = {"analysis": "Kestrel analysis", "engine": "Game vs Kestrel", "human": "Casual game",
                              "match": "Kestrel engine match"}[self.mode]
        g.headers["Site"] = "Kestrel"
        g.headers.setdefault("Date", datetime.date.today().strftime("%Y.%m.%d"))
        if self.mode != "analysis" or g.headers.get("White", "?") == "?":
            g.headers["White"], g.headers["Black"] = white, black
        if self.mode in ("engine", "human") and self.cfg["tc"] != "none":
            base, inc = parse_tc(self.cfg["tc"])
            g.headers["TimeControl"] = f"{base // 1000}+{inc // 1000}"
        g.headers["Result"] = self.flag_result[0] if self.flag_result else g.end().board().result(claim_draw=True)
        return g.accept(chess.pgn.StringExporter(headers=True, variations=True, comments=True))

    def save(self):
        """Every game with at least one move is kept in the history folder, updated after each move."""
        if not self.game.variations:
            return
        if not self.path:
            os.makedirs(GAMES, exist_ok=True)
            self.path = os.path.join(GAMES, datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + ".pgn")
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(self.pgn() + "\n")
        except OSError as err:
            self.substatus.config(text=f"Could not save game: {err.strerror}")

    def load_pgn_text(self, text, path=None):
        """Load a PGN (with its variations) or a FEN into Analysis mode. Returns an error message or None."""
        text = text.strip()
        if not text:
            return "Nothing to import."
        try:
            board = chess.Board(text)  # a FEN
        except ValueError:
            board = None
        self.mode = self.cfg["mode"] = "analysis"
        if board is not None:
            if not board.is_valid():
                return "That FEN is not a legal position."
            self.new_game(setup=False, start=board, path=path)
            return None
        game = chess.pgn.read_game(io.StringIO(text))
        if game is None:
            return "Not a valid PGN or FEN."
        if game.errors:
            return f"PGN error: {game.errors[0]}"
        if not game.variations and "FEN" not in game.headers:
            return "No moves found in that PGN."
        self.new_game(setup=False, game=game, path=path)
        if path is None:
            self.save()
        return None

    def dialog(self, title, w, h):
        top = tk.Toplevel(self.root, bg=SURFACE)
        top.title(title)
        r = self.root
        top.geometry(f"{w}x{h}+{r.winfo_rootx() + max(0, (r.winfo_width() - w) // 2)}"
                     f"+{r.winfo_rooty() + max(0, (r.winfo_height() - h) // 3)}")
        top.transient(self.root)
        top.bind("<Escape>", lambda e: top.destroy())
        return top

    def import_dialog(self):
        top = self.dialog("Import game or position", 580, 400)
        self.label(top, "Paste a PGN (variations are kept) or a FEN position", fg=TEXT).pack(anchor="w", padx=14,
                                                                                           pady=(14, 6))
        row = tk.Frame(top, bg=SURFACE)
        row.pack(side="bottom", fill="x", padx=14, pady=14)
        err = self.label(top, fg=QUALITY["blunder"], anchor="w")
        err.pack(side="bottom", fill="x", padx=14)
        txt = tk.Text(top, bg=RAISED, fg=BRIGHT, insertbackground=BRIGHT, font=F_MONO, bd=0, highlightthickness=0,
                      padx=8, pady=6)
        txt.pack(fill="both", expand=True, padx=14)

        def load():
            problem = self.load_pgn_text(txt.get("1.0", "end"))
            if problem:
                err.config(text=problem)
            else:
                top.destroy()

        def open_file():
            path = filedialog.askopenfilename(parent=top, filetypes=[("PGN", "*.pgn"), ("All files", "*")])
            if path:
                with open(path, encoding="utf-8", errors="replace") as f:
                    txt.delete("1.0", "end")
                    txt.insert("1.0", f.read())

        self.button(row, "Import", load, kind="accent", padx=16).pack(side="right")
        self.button(row, "Open file…", open_file).pack(side="right", padx=6)
        self.button(row, "Cancel", top.destroy, kind="ghost").pack(side="left")
        txt.focus_set()

    def export_menu(self):
        menu = tk.Menu(self.root, tearoff=0, bg=RAISED, fg=TEXT, activebackground=ACCENT_DIM, font=F_BODY)
        menu.add_command(label="Copy PGN", command=lambda: self.copy(self.pgn()))
        menu.add_command(label="Copy FEN of this position", command=lambda: self.copy(self.cur.fen()))
        menu.add_command(label="Save PGN file…  (Ctrl+S)", command=self.save_as)
        b = self.export_btn
        menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def copy(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.substatus.config(text="Copied to clipboard")

    def save_as(self):
        path = filedialog.asksaveasfilename(defaultextension=".pgn", filetypes=[("PGN", "*.pgn")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.pgn() + "\n")

    def history_dialog(self):
        top = self.dialog("Saved games", 640, 440)
        row = tk.Frame(top, bg=SURFACE)
        row.pack(side="bottom", fill="x", padx=14, pady=(0, 14))
        lb = tk.Listbox(top, bg=RAISED, fg=TEXT, selectbackground=ACCENT_DIM, selectforeground=BRIGHT, font=F_MONO,
                        bd=0, highlightthickness=0, activestyle="none")
        lb.pack(fill="both", expand=True, padx=14, pady=14)
        files = sorted((f for f in os.listdir(GAMES) if f.endswith(".pgn")), reverse=True) if os.path.isdir(GAMES) else []
        for f in files:
            with open(os.path.join(GAMES, f), encoding="utf-8", errors="replace") as fh:
                h = chess.pgn.read_headers(fh) or {}
            when = f"{f[:10]} {f[11:16].replace('-', ':')}"
            lb.insert("end", f"{when}  {h.get('White', '?')} – {h.get('Black', '?')}  {h.get('Result', '*')}")
        if not files:
            lb.insert("end", "No saved games yet. Games are saved automatically as you play.")

        def chosen():
            s = lb.curselection()
            return os.path.join(GAMES, files[s[0]]) if s and files else None

        def open_game(_=None):
            path = chosen()
            if path:
                with open(path, encoding="utf-8") as f:
                    problem = self.load_pgn_text(f.read(), path=path)
                if problem:
                    messagebox.showerror(APP, problem, parent=top)
                else:
                    top.destroy()

        def delete():
            path = chosen()
            if path and messagebox.askyesno(APP, "Delete this game?", parent=top):
                os.remove(path)
                if self.path == path:
                    self.path = None
                top.destroy()
                self.history_dialog()

        lb.bind("<Double-Button-1>", open_game)
        self.button(row, "Open", open_game, kind="accent", padx=16).pack(side="right")
        self.button(row, "Delete", delete).pack(side="right", padx=6)
        self.button(row, "Close", top.destroy, kind="ghost").pack(side="left")

    # ------------------------------------------------------------------------------------------ settings
    def settings_dialog(self):
        top = self.dialog("Settings", 520, 560)
        body = tk.Frame(top, bg=SURFACE)
        body.pack(fill="both", expand=True, padx=18, pady=10)

        def heading(text):
            self.label(body, text.upper(), fg=MUTED, font=F_LABEL, anchor="w").pack(fill="x", pady=(12, 4))

        def row(text, widget_fn, note=None):
            f = tk.Frame(body, bg=SURFACE)
            f.pack(fill="x", pady=3)
            self.label(f, text, width=20, anchor="w").pack(side="left")
            widget_fn(f)
            if note:
                self.label(f, note, fg=FAINT, font=F_SMALL).pack(side="left", padx=8)

        def menu(key, options, apply, f, fmt=str):
            var = tk.StringVar(value=fmt(self.cfg[key]))
            labels = {fmt(o): o for o in options}

            def changed(*_):
                self.cfg[key] = labels[var.get()]
                apply()
            m = tk.OptionMenu(f, var, *labels, command=lambda _: changed())
            m.config(bg=RAISED, fg=TEXT, activebackground=HOVER, activeforeground=BRIGHT, bd=0, highlightthickness=0,
                     font=F_BODY, relief="flat", width=12)
            m["menu"].config(bg=RAISED, fg=TEXT, activebackground=ACCENT_DIM, font=F_BODY)
            m.pack(side="left")

        def check(key, apply, f):
            var = tk.BooleanVar(value=self.cfg[key])

            def changed():
                self.cfg[key] = var.get()
                apply()
            tk.Checkbutton(f, variable=var, command=changed, bg=SURFACE, fg=BRIGHT, selectcolor=RAISED,
                           activebackground=SURFACE,
                           bd=0, highlightthickness=0).pack(side="left")

        def redraw():
            self._base_key = None
            self.schedule_render()

        def pieces():
            self.load_pieces()
            self.update_strips()
            redraw()

        def engine_opts():
            for e in (self.ana, self.opp):
                e.send("stop", f"setoption name Hash value {self.cfg['hash']}")
            self.ana.send(f"setoption name MultiPV value {self.cfg['multipv']}")
            self.build_line_rows()
            self.refresh(animate=False)

        heading("Appearance")
        row("Board", lambda f: menu("board", list(BOARDS), redraw, f))
        row("Pieces", lambda f: menu("pieces", list(PIECE_SETS), pieces, f))
        row("Coordinates", lambda f: check("coords", redraw, f))
        row("Legal-move hints", lambda f: check("hints", redraw, f))
        row("Animations", lambda f: check("animate", lambda: None, f), "purely visual, never delay moves")
        row("Interface scale", lambda f: menu("ui_scale", [0, 100, 125, 150, 175, 200], lambda: None, f,
                                              lambda v: "auto" if v == 0 else f"{v}%"), "applies after restart")
        heading("Engine")
        row("Candidate lines", lambda f: menu("multipv", [1, 2, 3, 4, 5], engine_opts, f))
        row("Analysis depth", lambda f: menu("ana_depth", [0, 12, 16, 20, 24], engine_opts, f,
                                             lambda v: "unlimited" if v == 0 else f"{v} plies"))
        row("Hash memory", lambda f: menu("hash", [16, 32, 64, 128, 256, 512], engine_opts, f, lambda v: f"{v} MB"))
        row("Opening book in play", lambda f: check("book", lambda: self.update_panel(), f))
        row("Review time per move", lambda f: menu("review_ms", [100, 200, 400, 800, 1500], lambda: None, f,
                                                   lambda v: f"{v} ms"))
        threads = "Threads" in self.engine_options
        row("Threads", lambda f: self.label(f, "set by engine" if threads else "1 — this engine searches on one core",
                                            fg=MUTED, font=F_SMALL).pack(side="left"))
        row("Evaluation", lambda f: self.label(f, "classical — the only one built in",
                                               fg=MUTED, font=F_SMALL).pack(side="left"))
        row("Tablebases", lambda f: self.label(f, "not supported yet", fg=MUTED, font=F_SMALL).pack(side="left"))

        def close():
            save_settings(self.cfg)
            top.destroy()
        self.button(top, "Done", close, kind="accent", padx=18).pack(side="right", padx=18, pady=14)
        top.protocol("WM_DELETE_WINDOW", close)

    # ------------------------------------------------------------------------------------------ errors, about, quit
    def on_error(self, exc, val, tb):
        log.error("unhandled error\n%s", "".join(traceback.format_exception(exc, val, tb)))
        self.errors.append(f"{exc.__name__}: {val}")
        if SELFTEST:
            return
        messagebox.showerror(APP, f"Something went wrong: {val}\n\nDetails were written to the log in {LOGS}")

    def about_dialog(self):
        top = self.dialog(f"About {APP}", 560, 600)
        try:
            self._about_icon = tk.PhotoImage(file=os.path.join(HERE, "assets", "kestrel-64.png"))
            tk.Label(top, image=self._about_icon, bg=SURFACE).pack(pady=(18, 4))
        except tk.TclError:
            pass
        self.label(top, APP, fg=BRIGHT, font=(SANS, 18, "bold")).pack()
        self.label(top, f"Version {VERSION}   ·   Engine: {self.engine_id or 'not running'}").pack(pady=(2, 10))
        txt = tk.Text(top, bg=RAISED, fg=TEXT, font=F_BODY, bd=0, highlightthickness=0, wrap="word", padx=12, pady=10)
        txt.pack(fill="both", expand=True, padx=14)
        txt.insert("end", "Keyboard\n  ← →  back / forward     Home End  start / end     F  flip board\n"
                          "  Space  analysis on/off     R  review game     F11  full screen     Esc  cancel\n"
                          "  Ctrl+N  new game     Ctrl+O  import     Ctrl+S  save PGN     Ctrl+,  settings\n"
                          "  Right-drag on the board: arrows (Shift red, Ctrl blue, Shift+Ctrl orange)\n\n")
        try:
            with open(os.path.join(HERE, "CREDITS.txt"), encoding="utf-8") as f:
                txt.insert("end", f.read())
        except OSError:
            txt.insert("end", "Credits file missing.")
        txt.insert("end", f"\nYour settings: {SETTINGS}\nSaved games: {GAMES}\nLog files: {LOGS}\n")
        txt.config(state="disabled")
        self.button(top, "Close", top.destroy, padx=16).pack(pady=12)

    def quit(self):
        self.closing = True
        self.cfg.update(flip=self.flip, mode=self.mode, geometry=self.root.geometry())
        save_settings(self.cfg)
        for e in (self.ana, self.opp, self.rev):
            if e:
                e.send("quit")
        log.info("exit")
        self.root.destroy()


def appimage_menu_entry(app):
    """An AppImage is a single file with no installer: offer once to add it to the app menu (so launchers
    such as rofi, wofi or fuzzel find it), and keep the entry pointing at the file if it was moved."""
    img = os.environ.get("APPIMAGE")
    if not img or not sys.platform.startswith("linux"):
        return
    share = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    desktop = os.path.join(share, "applications", "kestrel.desktop")
    try:
        if os.path.exists(desktop):
            with open(desktop, encoding="utf-8") as f:
                if "X-Kestrel-AppImage=true" not in f.read():
                    return  # installed another way (package or make install): leave it alone
        elif app.cfg["appimage_asked"]:
            return
        else:
            app.cfg["appimage_asked"] = True
            save_settings(app.cfg)
            if not messagebox.askyesno(APP, f"Add {APP} to your applications menu?\n\nYou can then start it by "
                                       "searching for its name. To remove it later, delete the AppImage file.",
                                       parent=app.root):
                return
        icon = os.path.join(share, "icons", "hicolor", "256x256", "apps", "kestrel.png")
        os.makedirs(os.path.dirname(icon), exist_ok=True)
        os.makedirs(os.path.dirname(desktop), exist_ok=True)
        with open(os.path.join(HERE, "assets", "kestrel-256.png"), "rb") as src, open(icon, "wb") as dst:
            dst.write(src.read())
        exe = img.replace("\\", "\\\\").replace('"', '\\"')
        with open(desktop, "w", encoding="utf-8") as f:
            f.write(f"[Desktop Entry]\nType=Application\nName={APP}\nGenericName=Chess\n"
                    f"Comment=Play and analyse chess against the Kestrel engine\nExec=\"{exe}\"\nTryExec={img}\n"
                    "Icon=kestrel\nTerminal=false\nCategories=Game;BoardGame;\nKeywords=chess;board;engine;\n"
                    "StartupWMClass=Kestrel\nX-Kestrel-AppImage=true\n")
        log.info("app menu entry written for %s", img)
    except OSError as err:
        log.warning("could not add app menu entry: %s", err)


SELFTEST_PGN = "1. e4 e5 2. Qh5 Nc6 (2... g6 3. Qf3) 3. Bc4 Nf6 4. Qxf7#"


def selftest(app):
    """--selftest: checks the bundle works end to end, writes the result to the log dir, exits 0 or 1.
    Phase 1: live analysis for 6 s while measuring UI stalls. Phase 2: import a PGN with a variation and
    review it; the review must flag 3... Nf6 (allows mate in one) as a blunder."""
    res, t0, gaps, last = {}, time.monotonic(), [], [time.monotonic()]
    app.cfg["review_ms"] = 100
    app.set_mode("analysis")

    def finish(ok):
        res["errors"] = app.errors
        ok = ok and not app.errors
        res["result"] = "PASS" if ok else "FAIL"
        os.makedirs(LOGS, exist_ok=True)
        with open(os.path.join(LOGS, "selftest.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=2)
        log.info("selftest %s", res)
        if sys.stdout:  # None in a windowed Windows build
            print(json.dumps(res), flush=True)
        app.quit()
        os._exit(0 if ok else 1)

    def phase2(started):
        if app.review is None and time.monotonic() - started < 30:
            return app.root.after(100, phase2, started)
        labels = [r["label"] if r else None for r in app.review["moves"]] if app.review else []
        res["review_labels"] = labels
        res["variation_in_movelist"] = "g6" in app.movelist.get("1.0", "end")
        finish(res["phase1_ok"] and len(labels) == 7 and labels[5] == "blunder" and res["variation_in_movelist"])

    def tick():  # the UI loop must keep ticking while the engine searches
        now = time.monotonic()
        if now - t0 > 1.5:  # skip window mapping and first render; by now the engine is thinking
            gaps.append((now - last[0], round(now - t0, 2)))
        last[0] = now
        if now - t0 < 6:
            return app.root.after(10, tick)
        res["engine_id"] = app.engine_id
        res["analysis_depth"] = app.stats.get("depth", 0)
        res["hashfull_reported"] = "hashfull" in app.stats
        res["openings"] = len(app.openings)
        res["book"] = app.book_text()
        gap, at = max(gaps)
        res["max_ui_gap_ms"], res["max_gap_at_s"] = round(gap * 1000), at
        res["ui_ticks"] = len(gaps)
        res["max_render_ms"] = round(getattr(app, "render_ms", 0))
        res["max_poll_ms"] = round(getattr(app, "poll_ms", 0))
        res["phase1_ok"] = bool(app.engine_id) and res["analysis_depth"] >= 5 and res["openings"] > 1000 \
            and "%" in res["book"] and res["max_ui_gap_ms"] < 250
        err = app.load_pgn_text(SELFTEST_PGN)
        res["import"] = err or "ok"
        app.start_review()
        app.root.after(100, phase2, time.monotonic())

    app.root.after(10, tick)


def main():
    if not os.path.exists(ENGINE):
        fatal(f"The chess engine is missing ({ENGINE}).\nPlease reinstall {APP}." if FROZEN
              else f"Engine not found at {ENGINE}.\nBuild it first with: make")
    try:
        root = tk.Tk(className=APP)  # window class: lets launchers and docks match the window to the app icon
        app = App(root)
    except Exception as err:  # e.g. missing piece images
        log.exception("startup failed")
        fatal(f"{APP} could not start: {err}")
    if SELFTEST:
        selftest(app)
    else:
        root.after(800, appimage_menu_entry, app)
    root.mainloop()


if __name__ == "__main__":
    main()
