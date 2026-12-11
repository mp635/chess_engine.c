#!/usr/bin/env python3
"""Kestrel — chess GUI for the Kestrel engine.

Two modes: Analysis (eval bar, best-move arrows, top 3 lines) and Play vs computer at a chosen
rating, with the engine's thinking hidden. Move list with navigation, saved game history,
PGN/FEN import and export, right-click arrows, animated moves.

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
DEFAULTS = {"elo": 1200, "flip": False, "mode": "analysis", "geometry": "1080x700", "appimage_asked": False}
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
    out = dict(DEFAULTS)
    out.update({k: v for k, v in data.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})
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
    from PIL import Image, ImageDraw, ImageFont, ImageTk
except ImportError as err:  # only when run from source: the packaged app bundles these
    fatal(f"Missing Python library: {err.name}\n\nOn Arch Linux run:\n  sudo pacman -S python-pillow\n"
          "  pip install --user --break-system-packages chess")

# lichess-like dark theme
BG, PANEL, PANEL2 = "#161512", "#262421", "#302e2c"
TEXT, BRIGHT, MUTED, ACCENT, SELECT = "#bababa", "#e8e6e3", "#7a7775", "#3692e7", "#2c4a6e"
LIGHT_SQ, DARK_SQ = (240, 217, 181), (181, 136, 99)
BRUSHES = {"green": (21, 120, 27, 204), "red": (136, 32, 32, 204), "blue": (0, 48, 136, 204),
           "yellow": (230, 143, 0, 204)}
ENGINE_ARROWS = [(0, 48, 136, 170, 0.16), (0, 48, 136, 100, 0.10), (0, 48, 136, 70, 0.08)]  # rgba, width
SS = 2            # supersampling for smooth arrows and circles
ANIM_MS = 200     # piece slide duration
PANEL_MS = 120    # engine lines refresh at most this often
SANS, MONOF = {"win32": ("Segoe UI", "Consolas"), "darwin": ("Helvetica Neue", "Menlo")}.get(
    sys.platform, ("DejaVu Sans", "DejaVu Sans Mono"))
FONT = (SANS, 10)
MONO = (MONOF, 10)


def win_percent(kind, val):
    """White's winning chances 0..100, the formula lichess uses for its eval bar."""
    if kind == "mate":
        return 100.0 if val > 0 else 0.0
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * val)) - 1)


def fmt_score(kind, val):
    if kind == "mate":
        return f"#{val}" if val > 0 else f"-#{-val}"
    return f"{val / 100:+.1f}"


def load_font(size):
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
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
                    names[cols[4]] = f"{cols[0]} {cols[1]}"
    return names


class Engine:
    def __init__(self, name, q, *options):
        self.p = subprocess.Popen([ENGINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.sent = self.done = 0  # searches started / finished, to ignore output from stale searches
        threading.Thread(target=self._read, args=(name, q), daemon=True).start()
        book = os.path.join(HERE, "book", "book.bin")
        self.send("uci", f"setoption name BookFile value {book}", *options)

    def _read(self, name, q):
        for line in self.p.stdout:
            q.put((name, line.split()))
        q.put((name, ["__exit__"]))  # the engine process ended

    def send(self, *cmds):
        try:
            self.p.stdin.write("".join(c + "\n" for c in cmds))
            self.p.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def go(self, root, moves, cmd, *before):
        self.sent += 1
        pos = f"position fen {root.fen()}" + (" moves " + " ".join(m.uci() for m in moves) if moves else "")
        self.send("stop", *before, pos, cmd)

    def current(self):
        return self.done == self.sent - 1


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP)
        root.configure(bg=BG)
        self.cfg = load_settings()
        try:
            root.geometry(self.cfg["geometry"])
        except tk.TclError:
            root.geometry(DEFAULTS["geometry"])
        root.report_callback_exception = self.on_error
        self.engine_id = ""
        root.minsize(760, 480)
        self.q = queue.Queue()
        self.closing = False
        self.errors = []
        self.ana = Engine("ana", self.q, "setoption name MultiPV value 3")
        self.opp = Engine("opp", self.q, "setoption name UCI_LimitStrength value true")
        self.openings = load_openings()
        self.piece_src = {}
        for c in "wb":
            for p in "KQRBNP":
                sym = p if c == "w" else p.lower()
                self.piece_src[sym] = Image.open(os.path.join(HERE, "pieces", f"{c}{p}.png")).convert("RGBA")
        try:
            self.icons = [tk.PhotoImage(file=os.path.join(HERE, "assets", f"kestrel-{n}.png")) for n in (256, 64, 32)]
            root.iconphoto(True, *self.icons)
        except tk.TclError:
            log.warning("app icon missing")

        self.start = chess.Board()
        self.moves, self.ply = [], 0
        self.cur = chess.Board()
        self.mode = self.cfg["mode"] if self.cfg["mode"] in ("analysis", "play") else "analysis"
        self.flip, self.sel, self.drag = self.cfg["flip"], None, None
        self.shapes = {}  # right-click drawings: (from, to) -> brush; from == to is a circle
        self.rc_from = None
        self.lines, self.stale, self.depth = {}, False, 0
        self.bar_value, self.bar_target = 50.0, 50.0
        self.anim, self.shown = None, None
        self.path = None
        self.opp_asked, self.opp_time = -1, 0.0
        self.S = 80
        self._base_key = self._layer_key = self._arrows = None
        self._render_pending = False
        self.build_ui()
        self.new_game()
        root.after(30, self.poll)
        root.after(PANEL_MS, self.panel_tick)
        root.after(16, self.bar_tick)
        root.protocol("WM_DELETE_WINDOW", self.quit)

    # ------------------------------------------------------------------ UI
    def button(self, parent, text, cmd, **kw):
        opts = dict(bg=PANEL2, fg=TEXT, activebackground="#3d3a37", activeforeground=BRIGHT, relief="flat", bd=0,
                    highlightthickness=0, font=FONT, padx=8, pady=6, cursor="hand2")
        opts.update(kw)
        return tk.Button(parent, text=text, command=cmd, **opts)

    def build_ui(self):
        r = self.root
        r.grid_columnconfigure(1, weight=1)
        r.grid_rowconfigure(0, weight=1)
        self.bar = tk.Canvas(r, width=14, bg=BG, highlightthickness=0)
        self.bar.grid(row=0, column=0, sticky="ns", padx=(14, 6), pady=14)
        self.cv = tk.Canvas(r, bg=BG, highlightthickness=0)
        self.cv.grid(row=0, column=1, sticky="nsew", pady=14)
        self.cv.bind("<Configure>", lambda e: self.resize(e.width, e.height))
        self.cv.bind("<ButtonPress-1>", self.on_press)
        self.cv.bind("<B1-Motion>", self.on_motion)
        self.cv.bind("<ButtonRelease-1>", self.on_release)
        self.cv.bind("<ButtonPress-3>", self.on_rpress)
        self.cv.bind("<ButtonRelease-3>", self.on_rrelease)
        self.cv.bind("<Button-4>", lambda e: self.go_to(self.ply - 1))
        self.cv.bind("<Button-5>", lambda e: self.go_to(self.ply + 1))
        self.cv.bind("<MouseWheel>", lambda e: self.go_to(self.ply - (1 if e.delta > 0 else -1)))
        self.img_id = self.cv.create_image(0, 0, anchor="nw")

        side = tk.Frame(r, bg=PANEL, width=360)
        side.grid(row=0, column=2, sticky="ns", padx=14, pady=14)
        side.pack_propagate(False)

        # mode switch
        modes = tk.Frame(side, bg=PANEL)
        modes.pack(fill="x", padx=12, pady=(12, 8))
        self.mode_btns = {}
        for text, val in (("Analysis", "analysis"), ("Play vs computer", "play")):
            b = self.button(modes, text, lambda v=val: self.set_mode(v))
            b.pack(side="left", expand=True, fill="x", padx=1)
            self.mode_btns[val] = b

        # analysis card: eval, depth, engine toggle, top 3 lines
        self.ana_card = tk.Frame(side, bg=PANEL)
        head = tk.Frame(self.ana_card, bg=PANEL)
        head.pack(fill="x", padx=12, pady=(4, 4))
        self.eval_lbl = tk.Label(head, text="", bg=PANEL, fg=BRIGHT, font=(SANS, 20, "bold"))
        self.eval_lbl.pack(side="left")
        self.depth_lbl = tk.Label(head, text="", bg=PANEL, fg=MUTED, font=FONT, justify="left")
        self.depth_lbl.pack(side="left", padx=10)
        self.show = tk.BooleanVar(value=True)
        tk.Checkbutton(head, text="Engine", variable=self.show, command=self.refresh, bg=PANEL, fg=TEXT,
                       selectcolor=PANEL2, activebackground=PANEL, activeforeground=BRIGHT, bd=0,
                       highlightthickness=0, font=FONT).pack(side="right")
        self.line_lbls = []
        for k in range(3):
            row = tk.Frame(self.ana_card, bg=PANEL2)
            row.pack(fill="x", padx=12, pady=1)
            pill = tk.Label(row, text="", width=6, font=(MONOF, 10, "bold"), bg=PANEL2, fg=BRIGHT)
            pill.pack(side="left")
            txt = tk.Label(row, text="", anchor="w", bg=PANEL2, fg=TEXT, font=FONT, cursor="hand2")
            txt.pack(side="left", fill="x", expand=True, padx=(6, 0))
            txt.bind("<Button-1>", lambda e, k=k + 1: self.play_line(k))
            self.line_lbls.append((pill, txt))

        # play card: opponent rating
        self.play_card = tk.Frame(side, bg=PANEL)
        row = tk.Frame(self.play_card, bg=PANEL)
        row.pack(fill="x", padx=12, pady=(4, 4))
        tk.Label(row, text="Kestrel", bg=PANEL, fg=BRIGHT, font=(SANS, 16, "bold")).pack(side="left")
        self.elo = tk.IntVar(value=max(400, min(2200, self.cfg["elo"])))

        def step(d):
            self.elo.set(max(400, min(2200, self.elo.get() + d)))

        self.button(row, "+", lambda: step(100)).pack(side="right")
        tk.Label(row, textvariable=self.elo, width=5, bg=PANEL, fg=BRIGHT, font=(SANS, 13, "bold")
                 ).pack(side="right")
        self.button(row, "−", lambda: step(-100)).pack(side="right")
        tk.Label(self.play_card, text="Rating — the engine's thinking stays hidden while you play.", bg=PANEL,
                 fg=MUTED, font=FONT, anchor="w", wraplength=330, justify="left").pack(fill="x", padx=12)

        self.opening_lbl = tk.Label(side, text="", bg=PANEL, fg=MUTED, font=FONT, anchor="w", justify="left",
                                    wraplength=330)
        self.opening_lbl.pack(fill="x", padx=12, pady=(10, 2))

        # bottom controls are packed first (side=bottom) so the move list takes the remaining height
        actions = tk.Frame(side, bg=PANEL)
        actions.pack(side="bottom", fill="x", padx=12, pady=(6, 12))
        self.button(actions, "New game", self.new_game, padx=4).pack(side="left", expand=True, fill="x", padx=1)
        self.button(actions, "Import", self.import_dialog, padx=4).pack(side="left", expand=True, fill="x", padx=1)
        self.export_btn = self.button(actions, "Export", self.export_menu, padx=4)
        self.export_btn.pack(side="left", expand=True, fill="x", padx=1)
        self.button(actions, "Games", self.history_dialog, padx=4).pack(side="left", expand=True, fill="x", padx=1)
        self.button(actions, "About", self.about_dialog, padx=4).pack(side="left", expand=True, fill="x", padx=1)
        r.bind("<F1>", lambda e: self.about_dialog())

        self.flip_btn = self.button(side, "", self.toggle_flip, font=(SANS, 11))
        self.flip_btn.pack(side="bottom", fill="x", padx=13, pady=(2, 0))

        self.status = tk.Label(side, text="", bg=PANEL, fg=BRIGHT, font=(SANS, 11, "bold"), anchor="w")
        self.status.pack(side="bottom", fill="x", padx=12, pady=(6, 4))

        nav = tk.Frame(side, bg=PANEL)
        nav.pack(side="bottom", fill="x", padx=12, pady=(6, 0))
        for text, cmd in (("⏮", lambda: self.go_to(0)), ("◀", lambda: self.go_to(self.ply - 1)),
                          ("▶", lambda: self.go_to(self.ply + 1)), ("⏭", lambda: self.go_to(len(self.moves)))):
            self.button(nav, text, cmd).pack(side="left", expand=True, fill="x", padx=1)

        self.movelist = tk.Text(side, bg=PANEL, fg=TEXT, font=(SANS, 11), bd=0, highlightthickness=0,
                                cursor="arrow", wrap="none", tabs=(44, 150), padx=12, pady=6, height=6)
        self.movelist.pack(fill="both", expand=True)
        self.movelist.tag_config("num", foreground=MUTED)
        self.movelist.tag_config("hover", background="#34322f", foreground=BRIGHT)
        self.movelist.tag_config("cur", background=SELECT, foreground=BRIGHT)
        self.movelist.tag_raise("cur")
        self.movelist.config(state="disabled")

        r.bind("<Left>", lambda e: self.go_to(self.ply - 1))
        r.bind("<Right>", lambda e: self.go_to(self.ply + 1))
        for k in ("<Up>", "<Home>"):
            r.bind(k, lambda e: self.go_to(0))
        for k in ("<Down>", "<End>"):
            r.bind(k, lambda e: self.go_to(len(self.moves)))
        r.bind("f", lambda e: self.toggle_flip())

    def update_mode_ui(self):
        for val, b in self.mode_btns.items():
            b.config(bg=SELECT if val == self.mode else PANEL2, fg=BRIGHT if val == self.mode else TEXT)
        card, other = (self.ana_card, self.play_card) if self.mode == "analysis" else (self.play_card, self.ana_card)
        other.pack_forget()
        card.pack(fill="x", before=self.opening_lbl)
        if self.mode == "play":
            self.flip_btn.config(text="⇅   Flip board — you play " + ("Black" if self.flip else "White"))
        else:
            self.flip_btn.config(text="⇅   Flip board")

    # ------------------------------------------------------------------ game state
    def you(self):
        return chess.BLACK if self.flip else chess.WHITE

    def human_turn(self, board=None):
        b = board or self.cur
        return self.mode == "analysis" or b.turn == self.you()

    def analysing(self):
        return self.mode == "analysis" and self.show.get()

    def at_end(self):
        return self.ply == len(self.moves)

    def set_mode(self, mode):
        """Switching mode keeps the game: finish a game, then switch to Analysis to review it."""
        if mode != self.mode:
            self.mode = mode
            self.update_mode_ui()
            self.refresh(animate=False)

    def new_game(self, start=None, moves=None, path=None):
        self.start = start or chess.Board()
        self.moves = list(moves or [])
        self.ply = len(self.moves)
        self.path = path
        self.sel, self.shapes = None, {}
        self.update_mode_ui()
        self.refresh(animate=False)

    def toggle_flip(self):
        """Flips the board. In Play mode this also switches your side."""
        self.flip = not self.flip
        self.update_mode_ui()
        if self.mode == "play":
            self.refresh(animate=False)
        else:
            self.update_panel()
            self.schedule_render()

    def go_to(self, ply):
        ply = max(0, min(len(self.moves), ply))
        if ply != self.ply:
            self.ply = ply
            self.sel, self.shapes = None, {}
            self.refresh()

    def play(self, move, animate=True):
        if self.ply < len(self.moves):  # moving from an earlier position replaces the rest of the game
            del self.moves[self.ply:]
        self.moves.append(move)
        self.ply = len(self.moves)
        self.sel, self.shapes = None, {}
        self.save()
        self.refresh(animate)

    def play_line(self, k):
        if k in self.lines and not self.stale and self.can_move():
            try:
                self.play(self.cur.parse_uci(self.lines[k][2][0]))
            except (ValueError, IndexError):
                pass

    def refresh(self, animate=True):
        """The viewed position changed: restart the engines, animate and redraw."""
        self.cur = self.start.copy(stack=False)
        for m in self.moves[:self.ply]:
            self.cur.push(m)
        if self.analysing() and not self.cur.is_game_over():
            self.ana.go(self.start, self.moves[:self.ply], "go infinite")
            self.stale = True  # keep showing the old lines, dimmed, until the new ones arrive
        else:
            self.ana.send("stop")
            self.lines, self.stale, self.depth = {}, False, 0
        if self.mode == "play" and self.at_end() and not self.human_turn() and not self.cur.is_game_over(claim_draw=True):
            self.opp.go(self.start, self.moves, "go movetime 1000", f"setoption name UCI_Elo value {self.elo.get()}")
            self.opp_asked, self.opp_time = len(self.moves), time.monotonic()
        if animate and self.shown is not None:
            self.start_anim(self.shown, self.cur.piece_map())
        else:
            self.stop_anim()
        self.shown = self.cur.piece_map()
        self.update_movelist()
        self.update_panel()
        self.schedule_render()

    # ------------------------------------------------------------------ engine output
    def poll(self):
        t0 = time.perf_counter()
        self._poll()
        self.poll_ms = max(getattr(self, "poll_ms", 0), (time.perf_counter() - t0) * 1000)

    def _poll(self):
        while not self.q.empty():
            who, t = self.q.get_nowait()
            if not t:
                continue
            if t[0] == "__exit__":
                if not self.closing:
                    self.closing = True
                    log.error("engine '%s' stopped unexpectedly (exit code %s)", who, getattr(self, who).p.poll())
                    messagebox.showerror(APP, "The chess engine stopped unexpectedly.\n\n"
                                         f"Please restart {APP}. Log files: {LOGS}")
                continue
            if t[:2] == ["id", "name"]:
                self.engine_id = " ".join(t[2:])
            if who == "ana":
                if t[0] == "bestmove":
                    self.ana.done += 1
                elif t[0] == "info" and "multipv" in t and "pv" in t and "score" in t and self.ana.current():
                    k, i = int(t[t.index("multipv") + 1]), t.index("score")
                    kind, val = t[i + 1], int(t[i + 2])
                    if self.cur.turn == chess.BLACK:
                        val = -val  # engine scores are from the side to move; show White's view
                    if self.stale:
                        self.lines, self.stale = {}, False
                    pv = t[t.index("pv") + 1:]
                    self.lines[k] = (kind, val, pv)  # SAN is built in update_panel, at most every PANEL_MS
                    self.depth = int(t[t.index("depth") + 1])
                    self.panel_dirty = True
            elif t[0] == "bestmove":
                self.opp.done += 1
                if self.opp.done == self.opp.sent and len(t) > 1 and t[1] != "0000":
                    # a short natural pause, even for instant book moves
                    wait = max(150, int(600 - (time.monotonic() - self.opp_time) * 1000))
                    self.root.after(wait, self.engine_move, t[1], self.opp.sent)
        self.root.after(30, self.poll)

    def panel_tick(self):
        """Engine lines and arrows refresh at a steady pace instead of on every engine message."""
        if getattr(self, "panel_dirty", False):
            self.panel_dirty = False
            self.update_panel()
            if self.engine_arrows() != self._arrows:
                self.schedule_render()
        self.root.after(PANEL_MS, self.panel_tick)

    def engine_move(self, uci, token):
        """Apply the opponent's move if nothing changed since it was asked."""
        if self.mode != "play" or token != self.opp.sent or len(self.moves) != self.opp_asked:
            return
        b = self.start.copy(stack=False)
        for m in self.moves:
            b.push(m)
        if self.human_turn(b):
            return
        try:
            move = b.parse_uci(uci)
        except ValueError:
            return
        follow = self.at_end()
        self.moves.append(move)
        if follow:
            self.ply = len(self.moves)
            self.sel = None
        self.save()
        self.refresh(animate=follow)

    # ------------------------------------------------------------------ side panel
    def san_line(self, board, ucis, limit=10):
        b, out = board.copy(stack=False), []
        for u in ucis[:limit]:
            try:
                m = b.parse_uci(u)
            except ValueError:
                break
            if b.turn == chess.WHITE:
                prefix = f"{b.fullmove_number}. "
            else:
                prefix = "" if out else f"{b.fullmove_number}… "
            out.append(prefix + b.san(m))
            b.push(m)
        return " ".join(out)

    def update_panel(self):
        show = self.analysing()
        best = self.lines.get(1) if show else None
        dim = MUTED if self.stale else BRIGHT
        self.eval_lbl.config(text=fmt_score(best[0], best[1]) if best else "", fg=dim)
        self.depth_lbl.config(text=f"Kestrel\ndepth {self.depth}" if best and self.depth else "")
        for k, (pill, txt) in enumerate(self.line_lbls, 1):
            line = self.lines.get(k) if show else None
            if line:
                white_better = line[1] >= 0
                light, dark = ("#9a9894", "#3a3836") if self.stale else ("#e8e6e3", "#111")
                pill.config(text=fmt_score(line[0], line[1]), bg=light if white_better else dark,
                            fg=dark if white_better else light)
                txt.config(text=self.san_line(self.cur, line[2]), fg=MUTED if self.stale else TEXT)
            else:
                pill.config(text="", bg=PANEL2)
                txt.config(text="")
        if best and not self.stale:
            self.bar_target = win_percent(best[0], best[1])
        self.draw_bar()
        self.status.config(text=self.state_text())

    def state_text(self):
        b = self.cur
        if b.is_game_over(claim_draw=True):
            o = b.outcome(claim_draw=True)
            reason = o.termination.name.replace("_", " ").capitalize()
            if o.winner is None:
                return f"{reason} — draw"
            if self.mode == "play":
                return f"{reason} — " + ("you win!" if o.winner == self.you() else "Kestrel wins")
            return f"{reason} — " + ("White wins" if o.winner else "Black wins")
        check = " — check" if b.is_check() else ""
        if self.mode == "play":
            if not self.human_turn():
                return ("Kestrel is thinking…" if self.at_end() else "Kestrel to move") + check
            return "Your move" + check
        return ("White" if b.turn else "Black") + " to move" + check

    def bar_tick(self):
        """Eases the eval bar toward its target."""
        if abs(self.bar_target - self.bar_value) > 0.05:
            self.bar_value += (self.bar_target - self.bar_value) * 0.18
            self.draw_bar()
        self.root.after(16, self.bar_tick)

    def draw_bar(self):
        self.bar.delete("all")
        if not self.analysing():
            return
        h = self.S * 8
        w = self.bar_value / 100
        if self.flip:
            w = 1 - w
        top, bottom = ("#fff", "#403d39") if self.flip else ("#403d39", "#fff")
        self.bar.create_rectangle(0, 0, 14, h, fill=top, outline="")
        self.bar.create_rectangle(0, h * (1 - w), 14, h, fill=bottom, outline="")
        self.bar.create_line(0, h / 2, 14, h / 2, fill="#d85000")

    def update_movelist(self):
        t = self.movelist
        t.config(state="normal")
        t.delete("1.0", "end")
        b = self.start.copy(stack=False)
        if b.turn == chess.BLACK and self.moves:
            t.insert("end", f"{b.fullmove_number}.", "num")
            t.insert("end", "\t…")
        for i, m in enumerate(self.moves):
            if b.turn == chess.WHITE:
                if i:
                    t.insert("end", "\n")
                t.insert("end", f"{b.fullmove_number}.", "num")
            tag = f"m{i}"
            t.insert("end", "\t")
            t.insert("end", f" {b.san(m)} ", (tag, "cur") if i == self.ply - 1 else (tag,))
            t.tag_bind(tag, "<Button-1>", lambda e, p=i + 1: self.go_to(p))
            t.tag_bind(tag, "<Enter>", lambda e, tg=tag: self.hover(tg))
            t.tag_bind(tag, "<Leave>", lambda e: self.hover(None))
            b.push(m)
        t.config(state="disabled")
        if self.ply:
            t.see(f"m{self.ply - 1}.first")
        # opening name: the last named position along the line; lookup by position handles transpositions
        b = self.start.copy(stack=False)
        name = self.openings.get(b.epd(), "")
        for m in self.moves[:self.ply]:
            b.push(m)
            name = self.openings.get(b.epd(), name)
        self.opening_lbl.config(text=name)

    def hover(self, tag):
        t = self.movelist
        t.tag_remove("hover", "1.0", "end")
        if tag:
            t.tag_add("hover", f"{tag}.first", f"{tag}.last")
        t.config(cursor="hand2" if tag else "arrow")

    # ------------------------------------------------------------------ animation
    def start_anim(self, old, new):
        """Slide every piece that moved between two positions (one move or a jump in the move list)."""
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
        if not slides:
            return
        if self._base_key != (self.S, self.flip):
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

    # ------------------------------------------------------------------ board drawing
    def resize(self, w, h):
        S = max(30, min(w, h) // 8)
        if S != self.S or self._base_key is None:
            self.S = S
            self.stop_anim()
            self.schedule_render()
            self.update_panel()

    def sq_xy(self, sq):
        f, r = chess.square_file(sq), chess.square_rank(sq)
        if self.flip:
            return (7 - f) * self.S, r * self.S
        return f * self.S, (7 - r) * self.S

    def sq_center(self, sq):
        x, y = self.sq_xy(sq)
        return x + self.S / 2, y + self.S / 2

    def sq_at(self, x, y):
        c, r = int(x // self.S), int(y // self.S)
        if not (0 <= c < 8 and 0 <= r < 8):
            return None
        return chess.square(7 - c, r) if self.flip else chess.square(c, 7 - r)

    def build_base(self):
        S, N = self.S, self.S * 8
        base = Image.new("RGBA", (N, N))
        d = ImageDraw.Draw(base)
        font = load_font(max(9, int(S * 0.17)))
        for sq in chess.SQUARES:
            x, y = self.sq_xy(sq)
            light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            d.rectangle([x, y, x + S, y + S], fill=LIGHT_SQ if light else DARK_SQ)
            col = DARK_SQ if light else LIGHT_SQ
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
        self.check_img = Image.new("RGBA", (S, S), (230, 0, 0, 255))
        self.check_img.putalpha(alpha)
        self._base_key = (S, self.flip)

    def shape_layer(self, key):
        """Arrows, circles and move hints, drawn supersampled then scaled down for smooth edges."""
        if key == self._layer_key:
            return self.layer
        S, N = self.S, self.S * 8
        big = Image.new("RGBA", (N * SS, N * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        k = S * SS

        def center(sq):
            x, y = self.sq_center(sq)
            return x * SS, y * SS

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
                d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(20, 85, 30, 110), width=int(k * 0.08))
            else:
                r = k * 0.15
                d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(20, 85, 30, 110))
        for i, (a, b) in reversed(list(enumerate(engine))):
            rgba = ENGINE_ARROWS[i]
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
        return tuple((chess.parse_square(l[2][0][:2]), chess.parse_square(l[2][0][2:4]))
                     for _, l in sorted(self.lines.items()) if l[2])

    def schedule_render(self):
        if not self._render_pending:
            self._render_pending = True
            self.root.after_idle(self.render)

    def render(self):
        t0 = time.perf_counter()
        self._render(t0)
        self.render_ms = max(getattr(self, "render_ms", 0), (time.perf_counter() - t0) * 1000)

    def _render(self, _t0):
        self._render_pending = False
        if self._base_key != (self.S, self.flip):
            self.build_base()
        S, b = self.S, self.cur
        img = self.base.copy()
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        hl = ImageDraw.Draw(overlay)
        if self.ply:
            m = self.moves[self.ply - 1]
            for sq in (m.from_square, m.to_square):
                x, y = self.sq_xy(sq)
                hl.rectangle([x, y, x + S - 1, y + S - 1], fill=(155, 199, 0, 105))
        if self.sel is not None:
            x, y = self.sq_xy(self.sel)
            hl.rectangle([x, y, x + S - 1, y + S - 1], fill=(20, 85, 30, 128))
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
        if self.sel is not None:
            hints = tuple(sorted({(m.to_square, b.piece_at(m.to_square) is not None or b.is_en_passant(m))
                                  for m in b.legal_moves if m.from_square == self.sel}))
        self._arrows = self.engine_arrows()
        key = (S, self.flip, hints, self.sel, self._arrows, tuple(sorted(self.shapes.items())))
        img.alpha_composite(self.shape_layer(key))
        self.photo = ImageTk.PhotoImage(img)
        self.cv.itemconfig(self.img_id, image=self.photo)
        self.cv.tag_lower(self.img_id)

    # ------------------------------------------------------------------ mouse
    def can_move(self):
        return self.human_turn() and not self.cur.is_game_over(claim_draw=True)

    def on_press(self, e):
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
            self.drag = (sq, item, e.x, e.y)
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
        frm, item, x0, y0 = self.drag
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
        menu = tk.Menu(self.root, tearoff=0, bg=PANEL2, fg=BRIGHT, font=(SANS, 12))
        for piece, name in ((chess.QUEEN, "♛ Queen"), (chess.KNIGHT, "♞ Knight"), (chess.ROOK, "♜ Rook"),
                            (chess.BISHOP, "♝ Bishop")):
            menu.add_command(label=name, command=lambda pc=piece: self.play(chess.Move(frm, to, promotion=pc), False))
        x, y = self.sq_xy(to)
        menu.tk_popup(self.cv.winfo_rootx() + x + self.S // 2, self.cv.winfo_rooty() + y + self.S // 2)
        return True

    def on_rpress(self, e):
        self.rc_from = self.sq_at(e.x, e.y)

    def on_rrelease(self, e):
        to = self.sq_at(e.x, e.y)
        if self.rc_from is None or to is None:
            return
        shift, ctrl, alt = e.state & 0x1, e.state & 0x4, e.state & 0x8
        brush = "yellow" if shift and (alt or ctrl) else "red" if shift else "blue" if (alt or ctrl) else "green"
        key = (self.rc_from, to)
        if self.shapes.get(key) == brush:
            del self.shapes[key]
        else:
            self.shapes[key] = brush
        self.rc_from = None
        self.schedule_render()

    # ------------------------------------------------------------------ games: save, history, import, export
    def pgn(self):
        b = self.start.copy(stack=False)
        for m in self.moves:
            b.push(m)
        g = chess.pgn.Game.from_board(b)
        elo = self.elo.get()
        g.headers["Event"] = "Game vs Kestrel" if self.mode == "play" else "Kestrel analysis"
        g.headers["Site"] = "Kestrel"
        g.headers["Date"] = datetime.date.today().strftime("%Y.%m.%d")
        if self.mode == "play":
            you_white = self.you() == chess.WHITE
            g.headers["White"] = "You" if you_white else f"Kestrel ({elo})"
            g.headers["Black"] = f"Kestrel ({elo})" if you_white else "You"
        else:
            g.headers["White"] = g.headers["Black"] = "?"
        g.headers["Result"] = b.result(claim_draw=True)
        return str(g)

    def save(self):
        """Every game with at least one move is kept in the history folder, updated after each move."""
        if not self.moves:
            return
        if not self.path:
            os.makedirs(GAMES, exist_ok=True)
            self.path = os.path.join(GAMES, datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + ".pgn")
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(self.pgn() + "\n")
        except OSError as err:
            self.status.config(text=f"Could not save game: {err.strerror}")

    def load_pgn_text(self, text, path=None):
        """Load a PGN or FEN into Analysis mode. Returns an error message, or None on success."""
        text = text.strip()
        if not text:
            return "Nothing to import."
        try:
            board = chess.Board(text)  # a FEN
        except ValueError:
            board = None
        if board is not None:
            self.mode = "analysis"
            self.new_game(start=board, path=path)
            return None
        game = chess.pgn.read_game(io.StringIO(text))
        if game is None:
            return "Not a valid PGN or FEN."
        if game.errors:
            return f"PGN error: {game.errors[0]}"
        moves = list(game.mainline_moves())
        if not moves and "FEN" not in game.headers:
            return "No moves found in that PGN."
        self.mode = "analysis"
        self.new_game(start=game.board(), moves=moves, path=path)
        if path is None:
            self.save()
        return None

    def dialog(self, title, w, h):
        top = tk.Toplevel(self.root, bg=PANEL)
        top.title(title)
        top.geometry(f"{w}x{h}")
        top.transient(self.root)
        return top

    def import_dialog(self):
        top = self.dialog("Import game", 560, 380)
        tk.Label(top, text="Paste a PGN or a FEN", bg=PANEL, fg=TEXT, font=FONT).pack(anchor="w", padx=12, pady=(12, 4))
        row = tk.Frame(top, bg=PANEL)
        row.pack(side="bottom", fill="x", padx=12, pady=12)
        err = tk.Label(top, text="", bg=PANEL, fg="#e06c5c", font=FONT, anchor="w")
        err.pack(side="bottom", fill="x", padx=12)
        txt = tk.Text(top, bg=PANEL2, fg=BRIGHT, insertbackground=BRIGHT, font=MONO, bd=0, highlightthickness=0)
        txt.pack(fill="both", expand=True, padx=12)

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

        for text, cmd in (("Import", load), ("Open file…", open_file), ("Cancel", top.destroy)):
            self.button(row, text, cmd, padx=12).pack(side="left", padx=(0, 4))
        txt.focus_set()

    def export_menu(self):
        menu = tk.Menu(self.root, tearoff=0, bg=PANEL2, fg=BRIGHT, font=FONT)
        menu.add_command(label="Copy PGN", command=lambda: self.copy(self.pgn()))
        menu.add_command(label="Copy FEN of this position", command=lambda: self.copy(self.cur.fen()))
        menu.add_command(label="Save PGN file…", command=self.save_as)
        b = self.export_btn
        menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def copy(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.config(text="Copied to clipboard")

    def save_as(self):
        path = filedialog.asksaveasfilename(defaultextension=".pgn", filetypes=[("PGN", "*.pgn")])
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.pgn() + "\n")

    def history_dialog(self):
        top = self.dialog("Games", 620, 420)
        row = tk.Frame(top, bg=PANEL)
        row.pack(side="bottom", fill="x", padx=12, pady=(0, 12))
        lb = tk.Listbox(top, bg=PANEL2, fg=TEXT, selectbackground=ACCENT, font=MONO, bd=0, highlightthickness=0,
                        activestyle="none")
        lb.pack(fill="both", expand=True, padx=12, pady=12)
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
                    messagebox.showerror("Kestrel", problem, parent=top)
                else:
                    top.destroy()

        def delete():
            path = chosen()
            if path and messagebox.askyesno("Kestrel", "Delete this game?", parent=top):
                os.remove(path)
                if self.path == path:
                    self.path = None
                top.destroy()
                self.history_dialog()

        lb.bind("<Double-Button-1>", open_game)
        for text, cmd in (("Open", open_game), ("Delete", delete), ("Close", top.destroy)):
            self.button(row, text, cmd, padx=12).pack(side="left", padx=(0, 4))

    def on_error(self, exc, val, tb):
        log.error("unhandled error\n%s", "".join(traceback.format_exception(exc, val, tb)))
        self.errors.append(f"{exc.__name__}: {val}")
        if SELFTEST:
            return
        messagebox.showerror(APP, f"Something went wrong: {val}\n\nDetails were written to the log in {LOGS}")

    def about_dialog(self):
        top = self.dialog(f"About {APP}", 540, 560)
        try:
            self._about_icon = tk.PhotoImage(file=os.path.join(HERE, "assets", "kestrel-64.png"))
            tk.Label(top, image=self._about_icon, bg=PANEL).pack(pady=(18, 4))
        except tk.TclError:
            pass
        tk.Label(top, text=APP, bg=PANEL, fg=BRIGHT, font=(SANS, 18, "bold")).pack()
        tk.Label(top, text=f"Version {VERSION}   ·   Engine: {self.engine_id or 'not running'}", bg=PANEL, fg=TEXT,
                 font=FONT).pack(pady=(2, 10))
        txt = tk.Text(top, bg=PANEL2, fg=TEXT, font=FONT, bd=0, highlightthickness=0, wrap="word", padx=12, pady=10,
                      height=12)
        txt.pack(fill="both", expand=True, padx=12)
        try:
            with open(os.path.join(HERE, "CREDITS.txt"), encoding="utf-8") as f:
                txt.insert("1.0", f.read())
        except OSError:
            txt.insert("1.0", "Credits file missing.")
        txt.insert("end", f"\nYour settings: {SETTINGS}\nSaved games: {GAMES}\nLog files: {LOGS}\n")
        txt.config(state="disabled")
        self.button(top, "Close", top.destroy, padx=16).pack(pady=12)

    def quit(self):
        self.closing = True
        self.cfg.update(elo=self.elo.get(), flip=self.flip, mode=self.mode, geometry=self.root.geometry())
        save_settings(self.cfg)
        for e in (self.ana, self.opp):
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


def selftest(app):
    """--selftest: checks the bundle works end to end, writes the result to the log dir, exits 0 or 1."""
    res, t0, gaps, last = {}, time.monotonic(), [], [time.monotonic()]
    app.set_mode("analysis")

    def tick():  # the UI loop must keep ticking while the engine searches
        now = time.monotonic()
        if now - t0 > 1.5:  # skip window mapping and first render; by now the engine is thinking
            gaps.append((now - last[0], round(now - t0, 2)))
        last[0] = now
        if now - t0 < 6:
            app.root.after(10, tick)
        else:
            res["engine_id"] = app.engine_id
            res["analysis_depth"] = app.depth
            res["openings"] = len(app.openings)
            res["book_file"] = os.path.exists(os.path.join(HERE, "book", "book.bin"))
            gap, at = max(gaps)
            res["max_ui_gap_ms"], res["max_gap_at_s"] = round(gap * 1000), at
            res["ui_ticks"] = len(gaps)
            res["max_render_ms"] = round(getattr(app, "render_ms", 0))
            res["max_poll_ms"] = round(getattr(app, "poll_ms", 0))
            res["errors"] = app.errors
            ok = not app.errors and bool(app.engine_id) and app.depth >= 5 and res["openings"] > 1000 and res["book_file"] \
                and res["max_ui_gap_ms"] < 250
            res["result"] = "PASS" if ok else "FAIL"
            os.makedirs(LOGS, exist_ok=True)
            with open(os.path.join(LOGS, "selftest.json"), "w", encoding="utf-8") as f:
                json.dump(res, f, indent=2)
            log.info("selftest %s", res)
            if sys.stdout:  # None in a windowed Windows build
                print(json.dumps(res), flush=True)
            app.quit()
            os._exit(0 if ok else 1)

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
