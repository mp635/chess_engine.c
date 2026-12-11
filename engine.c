/*
 * Kestrel — a small UCI chess engine in C.
 *
 * Board: 0x88 mailbox. Search: iterative deepening alpha-beta (PVS) with
 * transposition table, quiescence, null move, LMR, killers and history.
 * Eval: tapered PeSTO piece-square tables.
 *
 * UCI extras used by GUIs:
 *   - "info ... score cp X"  -> eval bar
 *   - "info ... pv ..."      -> best-move arrow
 *   - MultiPV                -> best / 2nd / 3rd line (opening study)
 *   - UCI_LimitStrength + UCI_Elo -> difficulty levels
 */
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>
#include <unistd.h>

#include "polyglot_keys.h"

#ifndef KESTREL_VERSION
#define KESTREL_VERSION "dev"
#endif
#define ENGINE_NAME "Kestrel " KESTREL_VERSION
#define ENGINE_AUTHOR "Kestrel authors"

enum { EMPTY, PAWN, KNIGHT, BISHOP, ROOK, QUEEN, KING };
enum { WHITE, BLACK };
#define COLOR(p) ((p) >> 3)
#define TYPE(p) ((p) & 7)
#define PIECE(c, t) (((c) << 3) | (t))

enum { F_CAP = 1, F_EP = 2, F_CASTLE = 4, F_DOUBLE = 8 };
#define MOVE(f, t, pr, fl) ((f) | ((t) << 7) | ((pr) << 14) | ((fl) << 17))
#define M_FROM(m) ((m) & 127)
#define M_TO(m) (((m) >> 7) & 127)
#define M_PROMO(m) (((m) >> 14) & 7)
#define M_FLAGS(m) ((m) >> 17)

#define MAXPLY 64
#define MAXHIST 4096
#define MAXMOVES 256
#define INF 32000
#define MATE 31000
#define MATE_BOUND (MATE - MAXPLY)
#define MAXPV 10

/* ---------------- position ---------------- */

static int board[128], side, ep = -1, castle, fifty, ksq[2];
static uint64_t key;

typedef struct { int move, captured, castle, ep, fifty; uint64_t key; } Undo;
static Undo undo[MAXHIST];
static uint64_t hist[MAXHIST];
static int hply;

static uint64_t z_piece[16][128], z_castle[16], z_ep[128], z_side;
static int castle_mask[128];
static int lmr[64][64]; /* late move reductions by [depth][move number] */
static char king_zone[239]; /* indexed by (square - king square + 119): 1 if within one step */

static const int knight_d[8] = {33, 31, 18, 14, -33, -31, -18, -14};
static const int king_d[8] = {1, -1, 16, -16, 17, 15, -17, -15};
static const int bishop_d[4] = {17, 15, -17, -15};
static const int rook_d[4] = {1, -1, 16, -16};

static uint64_t rng_state = 0x9E3779B97F4A7C15ULL;
static uint64_t rnd64(void) {
    rng_state ^= rng_state << 13; rng_state ^= rng_state >> 7; rng_state ^= rng_state << 17;
    return rng_state;
}

static void init_tables(void) {
    for (int p = 0; p < 16; p++)
        for (int s = 0; s < 128; s++) z_piece[p][s] = rnd64();
    for (int i = 0; i < 16; i++) z_castle[i] = rnd64();
    for (int s = 0; s < 128; s++) z_ep[s] = rnd64();
    z_side = rnd64();
    for (int s = 0; s < 128; s++) castle_mask[s] = 15;
    castle_mask[0x00] = 15 & ~2; castle_mask[0x07] = 15 & ~1; castle_mask[0x04] = 15 & ~3;
    for (int i = 0; i < 8; i++) king_zone[king_d[i] + 119] = 1;
    king_zone[119] = 1;
    for (int d = 1; d < 64; d++)
        for (int m = 1; m < 64; m++) lmr[d][m] = (int)(0.75 + log(d) * log(m) / 2.25);
    castle_mask[0x70] = 15 & ~8; castle_mask[0x77] = 15 & ~4; castle_mask[0x74] = 15 & ~12;
}

static uint64_t compute_key(void) {
    uint64_t k = 0;
    for (int s = 0; s < 128; s++)
        if (!(s & 0x88) && board[s]) k ^= z_piece[board[s]][s];
    k ^= z_castle[castle];
    if (ep != -1) k ^= z_ep[ep];
    if (side == BLACK) k ^= z_side;
    return k;
}

static int set_fen(const char *fen) {
    memset(board, 0, sizeof board);
    int r = 7, f = 0;
    const char *c = fen;
    for (; *c && *c != ' '; c++) {
        if (*c == '/') { r--; f = 0; }
        else if (*c >= '1' && *c <= '8') f += *c - '0';
        else {
            const char *pcs = " PNBRQK  pnbrqk", *q = strchr(pcs, *c);
            if (!q || r < 0 || f > 7) return 0;
            board[r * 16 + f++] = (int)(q - pcs);
        }
    }
    while (*c == ' ') c++;
    side = (*c == 'b') ? BLACK : WHITE;
    if (*c) c++;
    while (*c == ' ') c++;
    castle = 0;
    for (; *c && *c != ' '; c++)
        castle |= *c == 'K' ? 1 : *c == 'Q' ? 2 : *c == 'k' ? 4 : *c == 'q' ? 8 : 0;
    while (*c == ' ') c++;
    ep = -1;
    if (*c >= 'a' && *c <= 'h' && c[1] >= '1' && c[1] <= '8') { ep = (c[1] - '1') * 16 + (c[0] - 'a'); c += 2; }
    else if (*c) c++;
    fifty = 0;
    sscanf(c, "%d", &fifty);
    ksq[0] = ksq[1] = -1;
    for (int s = 0; s < 128; s++)
        if (!(s & 0x88) && TYPE(board[s]) == KING) ksq[COLOR(board[s])] = s;
    if (ksq[0] < 0 || ksq[1] < 0) return 0;
    key = compute_key();
    hply = 0;
    hist[0] = key;
    return 1;
}

static int attacked(int sq, int by) {
    if (by == WHITE) {
        if (!((sq - 15) & 0x88) && board[sq - 15] == PIECE(WHITE, PAWN)) return 1;
        if (!((sq - 17) & 0x88) && board[sq - 17] == PIECE(WHITE, PAWN)) return 1;
    } else {
        if (!((sq + 15) & 0x88) && board[sq + 15] == PIECE(BLACK, PAWN)) return 1;
        if (!((sq + 17) & 0x88) && board[sq + 17] == PIECE(BLACK, PAWN)) return 1;
    }
    for (int i = 0; i < 8; i++) {
        int t = sq + knight_d[i];
        if (!(t & 0x88) && board[t] == PIECE(by, KNIGHT)) return 1;
        t = sq + king_d[i];
        if (!(t & 0x88) && board[t] == PIECE(by, KING)) return 1;
    }
    for (int i = 0; i < 4; i++) {
        for (int t = sq + bishop_d[i]; !(t & 0x88); t += bishop_d[i]) {
            int p = board[t];
            if (!p) continue;
            if (p == PIECE(by, BISHOP) || p == PIECE(by, QUEEN)) return 1;
            break;
        }
        for (int t = sq + rook_d[i]; !(t & 0x88); t += rook_d[i]) {
            int p = board[t];
            if (!p) continue;
            if (p == PIECE(by, ROOK) || p == PIECE(by, QUEEN)) return 1;
            break;
        }
    }
    return 0;
}

static int in_check(void) { return attacked(ksq[side], side ^ 1); }

static void add_move(int *list, int *n, int f, int t, int fl) {
    int r = t >> 4;
    if (TYPE(board[f]) == PAWN && (r == 0 || r == 7)) {
        for (int p = QUEEN; p >= KNIGHT; p--) list[(*n)++] = MOVE(f, t, p, fl);
    } else list[(*n)++] = MOVE(f, t, 0, fl);
}

/* Pseudo-legal moves; legality is checked in make_move. */
static int gen_moves(int *list, int caps_only) {
    int n = 0, them = side ^ 1;
    for (int s = 0; s < 128; s++) {
        if (s & 0x88) { s += 7; continue; }
        int p = board[s];
        if (!p || COLOR(p) != side) continue;
        int t, type = TYPE(p);
        if (type == PAWN) {
            int dir = side == WHITE ? 16 : -16, start = side == WHITE ? 1 : 6;
            t = s + dir;
            if (!caps_only && !(t & 0x88) && !board[t]) {
                add_move(list, &n, s, t, 0);
                if ((s >> 4) == start && !board[t + dir]) add_move(list, &n, s, t + dir, F_DOUBLE);
            }
            for (int d = -1; d <= 1; d += 2) {
                t = s + dir + d;
                if (t & 0x88) continue;
                if (board[t] && COLOR(board[t]) == them) add_move(list, &n, s, t, F_CAP);
                else if (t == ep) add_move(list, &n, s, t, F_CAP | F_EP);
            }
        } else if (type == KNIGHT || type == KING) {
            const int *d = type == KNIGHT ? knight_d : king_d;
            for (int i = 0; i < 8; i++) {
                t = s + d[i];
                if (t & 0x88) continue;
                if (!board[t]) { if (!caps_only) add_move(list, &n, s, t, 0); }
                else if (COLOR(board[t]) == them) add_move(list, &n, s, t, F_CAP);
            }
        } else {
            for (int i = 0; i < 8; i++) {
                int d;
                if (i < 4) { if (type == ROOK) continue; d = bishop_d[i]; }
                else { if (type == BISHOP) continue; d = rook_d[i - 4]; }
                for (t = s + d; !(t & 0x88); t += d) {
                    if (!board[t]) { if (!caps_only) add_move(list, &n, s, t, 0); continue; }
                    if (COLOR(board[t]) == them) add_move(list, &n, s, t, F_CAP);
                    break;
                }
            }
        }
    }
    if (!caps_only) {
        int b = side == WHITE ? 0 : 0x70, ks = side == WHITE ? 1 : 4, qs = side == WHITE ? 2 : 8;
        if ((castle & ks) && !board[b + 5] && !board[b + 6] && !attacked(b + 4, them) && !attacked(b + 5, them))
            list[n++] = MOVE(b + 4, b + 6, 0, F_CASTLE);
        if ((castle & qs) && !board[b + 3] && !board[b + 2] && !board[b + 1] && !attacked(b + 4, them) && !attacked(b + 3, them))
            list[n++] = MOVE(b + 4, b + 2, 0, F_CASTLE);
    }
    return n;
}

static void unmake_move(void) {
    Undo *u = &undo[--hply];
    int m = u->move, f = M_FROM(m), t = M_TO(m), fl = M_FLAGS(m);
    side ^= 1;
    int p = board[t];
    if (M_PROMO(m)) p = PIECE(side, PAWN);
    board[f] = p;
    board[t] = 0;
    if (fl & F_EP) board[t + (side == WHITE ? -16 : 16)] = u->captured;
    else board[t] = u->captured;
    if (fl & F_CASTLE) {
        int rf = t > f ? f + 3 : f - 4, rt = t > f ? f + 1 : f - 1;
        board[rf] = board[rt]; board[rt] = 0;
    }
    if (TYPE(p) == KING) ksq[side] = f;
    castle = u->castle; ep = u->ep; fifty = u->fifty; key = u->key;
}

/* Returns 0 (and leaves the position unchanged) if the move is illegal. */
static int make_move(int m) {
    Undo *u = &undo[hply];
    int f = M_FROM(m), t = M_TO(m), fl = M_FLAGS(m), p = board[f], cap = board[t];
    u->move = m; u->castle = castle; u->ep = ep; u->fifty = fifty; u->key = key;
    if (fl & F_EP) {
        int cs = t + (side == WHITE ? -16 : 16);
        cap = board[cs]; board[cs] = 0; key ^= z_piece[cap][cs];
    } else if (cap) key ^= z_piece[cap][t];
    u->captured = cap;
    board[t] = p; board[f] = 0;
    key ^= z_piece[p][f] ^ z_piece[p][t];
    if (M_PROMO(m)) {
        board[t] = PIECE(side, M_PROMO(m));
        key ^= z_piece[p][t] ^ z_piece[board[t]][t];
    }
    if (fl & F_CASTLE) {
        int rf = t > f ? f + 3 : f - 4, rt = t > f ? f + 1 : f - 1, r = board[rf];
        board[rt] = r; board[rf] = 0;
        key ^= z_piece[r][rf] ^ z_piece[r][rt];
    }
    if (TYPE(p) == KING) ksq[side] = t;
    key ^= z_castle[castle];
    castle &= castle_mask[f] & castle_mask[t];
    key ^= z_castle[castle];
    if (ep != -1) key ^= z_ep[ep];
    ep = -1;
    if (fl & F_DOUBLE) { ep = (f + t) / 2; key ^= z_ep[ep]; }
    fifty = (TYPE(p) == PAWN || cap) ? 0 : fifty + 1;
    side ^= 1;
    key ^= z_side;
    hist[++hply] = key;
    if (attacked(ksq[side ^ 1], side)) { unmake_move(); return 0; }
    return 1;
}

static void make_null(void) {
    Undo *u = &undo[hply];
    u->move = 0; u->castle = castle; u->ep = ep; u->fifty = fifty; u->key = key;
    if (ep != -1) key ^= z_ep[ep];
    ep = -1;
    fifty = 0; /* stops repetition checks from looking across the null move */
    side ^= 1;
    key ^= z_side;
    hist[++hply] = key;
}

static void unmake_null(void) {
    Undo *u = &undo[--hply];
    side ^= 1;
    castle = u->castle; ep = u->ep; fifty = u->fifty; key = u->key;
}

static int is_repetition(void) {
    for (int i = hply - 2; i >= 0 && i >= hply - fifty; i -= 2)
        if (hist[i] == key) return 1;
    return 0;
}

static void move_str(int m, char *buf) {
    if (!m) { strcpy(buf, "0000"); return; }
    int f = M_FROM(m), t = M_TO(m);
    buf[0] = 'a' + (f & 7); buf[1] = '1' + (f >> 4);
    buf[2] = 'a' + (t & 7); buf[3] = '1' + (t >> 4);
    buf[4] = M_PROMO(m) ? " pnbrqk"[M_PROMO(m)] : 0;
    buf[5] = 0;
}

/* Returns the legal move matching a UCI string like "e7e8q", or 0. */
static int parse_move(const char *s) {
    int list[MAXMOVES], n = gen_moves(list, 0);
    char buf[6];
    for (int i = 0; i < n; i++) {
        move_str(list[i], buf);
        if (strncmp(buf, s, strlen(buf)) == 0 && (s[strlen(buf)] == 0 || s[strlen(buf)] == ' ' || s[strlen(buf)] == '\n')) {
            if (!make_move(list[i])) return 0;
            unmake_move();
            return list[i];
        }
    }
    return 0;
}

/* ---------------- evaluation (PeSTO, by Ronald Friederich) ---------------- */

static const int mg_value[6] = {82, 337, 365, 477, 1025, 0};
static const int eg_value[6] = {94, 281, 297, 512, 936, 0};
static const int phase_inc[6] = {0, 1, 1, 2, 4, 0};

/* Tables are from White's view, a8 first. */
static const int mg_table[6][64] = {
    {0, 0, 0, 0, 0, 0, 0, 0, 98, 134, 61, 95, 68, 126, 34, -11, -6, 7, 26, 31, 65, 56, 25, -20,
     -14, 13, 6, 21, 23, 12, 17, -23, -27, -2, -5, 12, 17, 6, 10, -25, -26, -4, -4, -10, 3, 3, 33, -12,
     -35, -1, -20, -23, -15, 24, 38, -22, 0, 0, 0, 0, 0, 0, 0, 0},
    {-167, -89, -34, -49, 61, -97, -15, -107, -73, -41, 72, 36, 23, 62, 7, -17, -47, 60, 37, 65, 84, 129, 73, 44,
     -9, 17, 19, 53, 37, 69, 18, 22, -13, 4, 16, 13, 28, 19, 21, -8, -23, -9, 12, 10, 19, 17, 25, -16,
     -29, -53, -12, -3, -1, 18, -14, -19, -105, -21, -58, -33, -17, -28, -19, -23},
    {-29, 4, -82, -37, -25, -42, 7, -8, -26, 16, -18, -13, 30, 59, 18, -47, -16, 37, 43, 40, 35, 50, 37, -2,
     -4, 5, 19, 50, 37, 37, 7, -2, -6, 13, 13, 26, 34, 12, 10, 4, 0, 15, 15, 15, 14, 27, 18, 10,
     4, 15, 16, 0, 7, 21, 33, 1, -33, -3, -14, -21, -13, -12, -39, -21},
    {32, 42, 32, 51, 63, 9, 31, 43, 27, 32, 58, 62, 80, 67, 26, 44, -5, 19, 26, 36, 17, 45, 61, 16,
     -24, -11, 7, 26, 24, 35, -8, -20, -36, -26, -12, -1, 9, -7, 6, -23, -45, -25, -16, -17, 3, 0, -5, -33,
     -44, -16, -20, -9, -1, 11, -6, -71, -19, -13, 1, 17, 16, 7, -37, -26},
    {-28, 0, 29, 12, 59, 44, 43, 45, -24, -39, -5, 1, -16, 57, 28, 54, -13, -17, 7, 8, 29, 56, 47, 57,
     -27, -27, -16, -16, -1, 17, -2, 1, -9, -26, -9, -10, -2, -4, 3, -3, -14, 2, -11, -2, -5, 2, 14, 5,
     -35, -8, 11, 2, 8, 15, -3, 1, -1, -18, -9, 10, -15, -25, -31, -50},
    {-65, 23, 16, -15, -56, -34, 2, 13, 29, -1, -20, -7, -8, -4, -38, -29, -9, 24, 2, -16, -20, 6, 22, -22,
     -17, -20, -12, -27, -30, -25, -14, -36, -49, -1, -27, -39, -46, -44, -33, -51, -14, -14, -22, -46, -44, -30, -15, -27,
     1, 7, -8, -64, -43, -16, 9, 8, -15, 36, 12, -54, 8, -28, 24, 14},
};
static const int eg_table[6][64] = {
    {0, 0, 0, 0, 0, 0, 0, 0, 178, 173, 158, 134, 147, 132, 165, 187, 94, 100, 85, 67, 56, 53, 82, 84,
     32, 24, 13, 5, -2, 4, 17, 17, 13, 9, -3, -7, -7, -8, 3, -1, 4, 7, -6, 1, 0, -5, -1, -8,
     13, 8, 8, 10, 13, 0, 2, -7, 0, 0, 0, 0, 0, 0, 0, 0},
    {-58, -38, -13, -28, -31, -27, -63, -99, -25, -8, -25, -2, -9, -25, -24, -52, -24, -20, 10, 9, -1, -9, -19, -41,
     -17, 3, 22, 22, 22, 11, 8, -18, -18, -6, 16, 25, 16, 17, 4, -18, -23, -3, -1, 15, 10, -3, -20, -22,
     -42, -20, -10, -5, -2, -20, -23, -44, -29, -51, -23, -15, -22, -18, -50, -64},
    {-14, -21, -11, -8, -7, -9, -17, -24, -8, -4, 7, -12, -3, -13, -4, -14, 2, -8, 0, -1, -2, 6, 0, 4,
     -3, 9, 12, 9, 14, 10, 3, 2, -6, 3, 13, 19, 7, 10, -3, -9, -12, -3, 8, 10, 13, 3, -7, -15,
     -14, -18, -7, -1, 4, -9, -15, -27, -23, -9, -23, -5, -9, -16, -5, -17},
    {13, 10, 18, 15, 12, 12, 8, 5, 11, 13, 13, 11, -3, 3, 8, 3, 7, 7, 7, 5, 4, -3, -5, -3,
     4, 3, 13, 1, 2, 1, -1, 2, 3, 5, 8, 4, -5, -6, -8, -11, -4, 0, -5, -1, -7, -12, -8, -16,
     -6, -6, 0, 2, -9, -9, -11, -3, -9, 2, 3, -1, -5, -13, 4, -20},
    {-9, 22, 22, 27, 27, 19, 10, 20, -17, 20, 32, 41, 58, 25, 30, 0, -20, 6, 9, 49, 47, 35, 19, 9,
     3, 22, 24, 45, 57, 40, 57, 36, -18, 28, 19, 47, 31, 34, 39, 23, -16, -27, 15, 6, 9, 17, 10, 5,
     -22, -23, -30, -16, -16, -23, -36, -32, -33, -28, -22, -43, -5, -32, -20, -41},
    {-74, -35, -18, -18, -11, 15, 4, -17, -12, 17, 14, 17, 17, 38, 23, 11, 10, 17, 23, 15, 20, 45, 44, 13,
     -8, 22, 24, 27, 26, 33, 26, 3, -18, -4, 21, 24, 27, 23, 9, -11, -19, -3, 11, 21, 23, 16, 7, -9,
     -27, -11, 4, 13, 14, 4, -5, -17, -53, -34, -21, -11, -28, -14, -24, -43},
};

/* Hand-set weights (not tuned on data yet). Index by relative rank 0..7. */
static const int passed_mg[8] = {0, 5, 10, 15, 25, 45, 70, 0};
static const int passed_eg[8] = {0, 10, 15, 25, 45, 80, 120, 0};
static const int mob_mg[7] = {0, 0, 4, 5, 2, 1, 0}, mob_eg[7] = {0, 0, 4, 5, 4, 2, 0};
static const int mob_base[7] = {0, 0, 4, 6, 6, 12, 0};
static const int attack_weight[7] = {0, 0, 2, 2, 3, 5, 0};

/* Score from the side to move's point of view, in centipawns. */
static int evaluate(void) {
    int mg[2] = {0, 0}, eg[2] = {0, 0}, phase = 0, bishops[2] = {0, 0};
    int pawns[2][8] = {{0}}, lo[2][8], hi[2][8]; /* pawn count, lowest and highest rank per file */
    for (int f = 0; f < 8; f++) lo[0][f] = lo[1][f] = 8, hi[0][f] = hi[1][f] = -1;
    for (int s = 0; s < 128; s++) {
        if (s & 0x88) { s += 7; continue; }
        if (TYPE(board[s]) != PAWN) continue;
        int c = COLOR(board[s]), f = s & 7, r = s >> 4;
        pawns[c][f]++;
        if (r < lo[c][f]) lo[c][f] = r;
        if (r > hi[c][f]) hi[c][f] = r;
    }
    int units[2] = {0, 0}, attackers[2] = {0, 0}; /* attacks on each side's king zone */
    for (int s = 0; s < 128; s++) {
        if (s & 0x88) { s += 7; continue; }
        int p = board[s];
        if (!p) continue;
        int c = COLOR(p), type = TYPE(p), t = type - 1, r = s >> 4, f = s & 7, them = c ^ 1;
        int idx = c == WHITE ? (7 - r) * 8 + f : r * 8 + f;
        mg[c] += mg_value[t] + mg_table[t][idx];
        eg[c] += eg_value[t] + eg_table[t][idx];
        phase += phase_inc[t];
        if (type == PAWN) {
            int rel = c == WHITE ? r : 7 - r, passed = 1;
            for (int df = -1; df <= 1; df++) {
                int ff = f + df;
                if (ff < 0 || ff > 7) continue;
                if (c == WHITE ? hi[BLACK][ff] > r : (lo[WHITE][ff] < 8 && lo[WHITE][ff] < r)) passed = 0;
            }
            if (passed) { mg[c] += passed_mg[rel]; eg[c] += passed_eg[rel]; }
            if ((f == 0 || !pawns[c][f - 1]) && (f == 7 || !pawns[c][f + 1])) { mg[c] -= 10; eg[c] -= 10; }
            continue;
        }
        if (type == KING) {
            /* pawn shield: own pawns in front of a castled-looking king */
            if ((c == WHITE ? r : 7 - r) <= 1)
                for (int ff = f - 1; ff <= f + 1; ff++) {
                    if (ff < 0 || ff > 7) continue;
                    int ok = c == WHITE ? (lo[c][ff] > r && lo[c][ff] <= r + 2) : (hi[c][ff] < r && hi[c][ff] >= r - 2);
                    if (!ok) mg[c] -= 18;
                }
            continue;
        }
        if (type == BISHOP) bishops[c]++;
        if (type == ROOK) {
            if (!pawns[c][f]) { mg[c] += pawns[them][f] ? 12 : 25; eg[c] += pawns[them][f] ? 6 : 10; }
        }
        /* mobility and king-zone attacks */
        int mob = 0, hits = 0, ek = ksq[them];
        const int *d = type == KNIGHT ? knight_d : type == BISHOP ? bishop_d : type == ROOK ? rook_d : king_d;
        int nd = (type == KNIGHT || type == QUEEN) ? 8 : 4, slide = type != KNIGHT;
        for (int i = 0; i < nd; i++) {
            for (int to = s + d[i]; !(to & 0x88); to += d[i]) {
                int q = board[to];
                if (!q || COLOR(q) != c) mob++;
                hits += king_zone[to - ek + 119];
                if (q || !slide) break;
            }
        }
        mg[c] += (mob - mob_base[type]) * mob_mg[type];
        eg[c] += (mob - mob_base[type]) * mob_eg[type];
        if (hits) { units[them] += hits * attack_weight[type]; attackers[them]++; }
    }
    for (int c = 0; c < 2; c++) {
        if (bishops[c] >= 2) { mg[c] += 30; eg[c] += 50; }
        for (int f = 0; f < 8; f++)
            if (pawns[c][f] > 1) { mg[c] -= 10 * (pawns[c][f] - 1); eg[c] -= 20 * (pawns[c][f] - 1); }
        if (attackers[c] >= 2) { int pen = units[c] * units[c] / 2; mg[c] -= pen > 500 ? 500 : pen; }
    }
    if (phase > 24) phase = 24;
    int mgs = mg[side] - mg[side ^ 1], egs = eg[side] - eg[side ^ 1];
    return (mgs * phase + egs * (24 - phase)) / 24 + 10; /* +10: tempo for side to move */
}

/* ---------------- transposition table ---------------- */

enum { TT_EXACT, TT_LOWER, TT_UPPER };
typedef struct { uint64_t key; int move; int16_t score; int8_t depth; uint8_t flag; } TTEntry;
static TTEntry *tt;
static size_t tt_count;
static uint8_t tt_gen; /* search generation, kept in flag bits 2..7: only used for hashfull */

static void tt_alloc(int mb) {
    size_t want = (size_t)mb * 1024 * 1024 / sizeof(TTEntry), n = 1;
    while (n * 2 <= want) n *= 2;
    free(tt);
    tt = calloc(n, sizeof(TTEntry));
    if (!tt) { n = 1024; tt = calloc(n, sizeof(TTEntry)); }
    tt_count = n;
}

static void tt_clear(void) { memset(tt, 0, tt_count * sizeof(TTEntry)); }

static void tt_store(int depth, int score, int flag, int move, int ply) {
    TTEntry *e = &tt[key & (tt_count - 1)];
    if (score > MATE_BOUND) score += ply;
    else if (score < -MATE_BOUND) score -= ply;
    if (e->key == key && !move) move = e->move;
    e->key = key; e->move = move; e->score = (int16_t)score; e->depth = (int8_t)depth; e->flag = (uint8_t)(flag | tt_gen << 2);
}

/* UCI hashfull: permille of a 1000-entry sample written by the current search */
static int tt_hashfull(void) {
    size_t n = tt_count < 1000 ? tt_count : 1000, used = 0;
    for (size_t i = 0; i < n; i++) used += tt[i].key && tt[i].flag >> 2 == tt_gen;
    return (int)(used * 1000 / n);
}

/* ---------------- search ---------------- */

static atomic_int stop_flag;
static int64_t start_ms, time_limit_ms, node_limit;
static int64_t nodes;
static int seldepth;
static int pv[MAXPLY + 1][MAXPLY + 1], pv_len[MAXPLY + 1];
static int killers[MAXPLY + 1][2];
static int history[16][128];
static int excluded[MAXPV], n_excluded;
static int have_result;

static int64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void check_limits(void) {
    if (!have_result) return; /* always finish depth 1 so there is a move to play */
    if ((time_limit_ms && now_ms() - start_ms >= time_limit_ms) || (node_limit && nodes >= node_limit))
        stop_flag = 1;
}

static int move_score(int m, int tt_move, int ply) {
    if (m == tt_move) return 1 << 30;
    if (M_FLAGS(m) & F_CAP) {
        int victim = (M_FLAGS(m) & F_EP) ? PAWN : TYPE(board[M_TO(m)]);
        return 1000000 + victim * 10 - TYPE(board[M_FROM(m)]);
    }
    if (M_PROMO(m) == QUEEN) return 950000;
    if (m == killers[ply][0]) return 900000;
    if (m == killers[ply][1]) return 800000;
    return history[board[M_FROM(m)]][M_TO(m)];
}

static void pick_next(int *list, int *scores, int n, int i) {
    int best = i;
    for (int j = i + 1; j < n; j++) if (scores[j] > scores[best]) best = j;
    int t = list[i]; list[i] = list[best]; list[best] = t;
    t = scores[i]; scores[i] = scores[best]; scores[best] = t;
}

static int qsearch(int alpha, int beta, int ply) {
    pv_len[ply] = ply;
    if ((++nodes & 2047) == 0) check_limits();
    if (stop_flag) return 0;
    if (ply > seldepth) seldepth = ply;
    int stand = evaluate();
    if (ply >= MAXPLY) return stand;
    if (stand >= beta) return stand;
    if (stand > alpha) alpha = stand;
    int list[MAXMOVES], scores[MAXMOVES], n = gen_moves(list, 1);
    for (int i = 0; i < n; i++) scores[i] = move_score(list[i], 0, ply);
    for (int i = 0; i < n; i++) {
        pick_next(list, scores, n, i);
        int m = list[i], victim = (M_FLAGS(m) & F_EP) ? PAWN : TYPE(board[M_TO(m)]);
        if (!M_PROMO(m) && stand + mg_value[victim - 1] + 200 < alpha) continue; /* delta pruning */
        if (!make_move(m)) continue;
        int score = -qsearch(-beta, -alpha, ply + 1);
        unmake_move();
        if (stop_flag) return 0;
        if (score > alpha) {
            alpha = score;
            if (score >= beta) break;
        }
    }
    return alpha;
}

static int has_pieces(int c) {
    for (int s = 0; s < 128; s++) {
        if (s & 0x88) { s += 7; continue; }
        int t = TYPE(board[s]);
        if (board[s] && COLOR(board[s]) == c && t != PAWN && t != KING) return 1;
    }
    return 0;
}

static int search(int alpha, int beta, int depth, int ply, int do_null) {
    pv_len[ply] = ply;
    if (ply && (fifty >= 100 || is_repetition())) return 0;
    if (ply >= MAXPLY) return evaluate();
    int check = in_check();
    if (check) depth++;
    if (depth <= 0) return qsearch(alpha, beta, ply);
    if ((++nodes & 2047) == 0) check_limits();
    if (stop_flag) return 0;

    int is_pv = beta - alpha > 1, tt_move = 0;
    TTEntry *e = &tt[key & (tt_count - 1)];
    if (e->key == key) {
        tt_move = e->move;
        if (!is_pv && ply && e->depth >= depth) {
            int s = e->score;
            if (s > MATE_BOUND) s -= ply;
            else if (s < -MATE_BOUND) s += ply;
            int f = e->flag & 3;
            if (f == TT_EXACT || (f == TT_LOWER && s >= beta) || (f == TT_UPPER && s <= alpha))
                return s;
        }
    }

    int ev = check ? -INF : evaluate();
    if (!is_pv && !check) {
        if (depth <= 3 && ev - 120 * depth >= beta) return ev; /* reverse futility */
        if (do_null && depth >= 3 && ev >= beta && has_pieces(side)) {
            make_null();
            int score = -search(-beta, -beta + 1, depth - 3 - depth / 6, ply + 1, 0);
            unmake_null();
            if (stop_flag) return 0;
            if (score >= beta) return score >= MATE_BOUND ? beta : score;
        }
    }

    if (!tt_move && depth >= 4) depth--; /* no hash move: search this node a bit shallower */

    int list[MAXMOVES], scores[MAXMOVES], n = gen_moves(list, 0);
    for (int i = 0; i < n; i++) scores[i] = move_score(list[i], tt_move, ply);
    int legal = 0, quiets = 0, best = -INF, best_move = 0, old_alpha = alpha;

    for (int i = 0; i < n; i++) {
        pick_next(list, scores, n, i);
        int m = list[i];
        if (ply == 0) {
            int skip = 0;
            for (int k = 0; k < n_excluded; k++) skip |= excluded[k] == m;
            if (skip) continue;
        }
        int quiet = !(M_FLAGS(m) & F_CAP) && !M_PROMO(m), score;
        if (!is_pv && !check && quiet && legal && best > -MATE_BOUND) {
            if (depth <= 4 && quiets >= 3 + depth * depth) continue; /* late move pruning */
            if (depth <= 3 && ev + 100 + 100 * depth <= alpha) continue; /* futility pruning */
        }
        if (!make_move(m)) continue;
        legal++;
        quiets += quiet;
        if (legal == 1) {
            score = -search(-beta, -alpha, depth - 1, ply + 1, 1);
        } else {
            int r = 0;
            if (legal > 2 && depth >= 3 && quiet && !check && !in_check()) {
                r = lmr[depth < 64 ? depth : 63][legal < 64 ? legal : 63] - is_pv;
                if (m == killers[ply][0] || m == killers[ply][1]) r--;
                if (r > depth - 2) r = depth - 2;
                if (r < 0) r = 0;
            }
            score = -search(-alpha - 1, -alpha, depth - 1 - r, ply + 1, 1);
            if (score > alpha && (r || score < beta)) score = -search(-beta, -alpha, depth - 1, ply + 1, 1);
        }
        unmake_move();
        if (stop_flag) return 0;
        if (score > best) {
            best = score;
            best_move = m;
            if (score > alpha) {
                alpha = score;
                pv[ply][ply] = m;
                memcpy(&pv[ply][ply + 1], &pv[ply + 1][ply + 1], (pv_len[ply + 1] - ply - 1) * sizeof(int));
                pv_len[ply] = pv_len[ply + 1] > ply + 1 ? pv_len[ply + 1] : ply + 1;
                if (score >= beta) {
                    if (quiet) {
                        if (killers[ply][0] != m) { killers[ply][1] = killers[ply][0]; killers[ply][0] = m; }
                        int *h = &history[board[M_FROM(m)]][M_TO(m)];
                        *h += depth * depth;
                        if (*h > 700000)
                            for (int a = 0; a < 16; a++) for (int b = 0; b < 128; b++) history[a][b] /= 2;
                    }
                    break;
                }
            }
        }
    }
    if (!legal) return n_excluded && ply == 0 ? -INF : (check ? -MATE + ply : 0);
    if (ply || !n_excluded)
        tt_store(depth, best, best >= beta ? TT_LOWER : best > old_alpha ? TT_EXACT : TT_UPPER, best_move, ply);
    return best;
}

/* ---------------- opening book (Polyglot format) ---------------- */

static int opt_ownbook = 1;
static char opt_bookfile[1024];
static unsigned char *book; /* the whole book file: 16-byte big-endian entries sorted by key */
static size_t book_n;
static int book_tried;

static uint64_t polyglot_key(void) {
    uint64_t k = 0;
    for (int s = 0; s < 128; s++) {
        if (s & 0x88) { s += 7; continue; }
        int p = board[s];
        if (p) k ^= polyglot_random[64 * (2 * (TYPE(p) - 1) + (COLOR(p) == WHITE)) + 8 * (s >> 4) + (s & 7)];
    }
    for (int i = 0; i < 4; i++) if (castle & (1 << i)) k ^= polyglot_random[768 + i];
    if (ep != -1) { /* only hashed when a pawn of the side to move stands next to the pawn that just moved */
        int pushed = ep + (side == WHITE ? -16 : 16), me = PIECE(side, PAWN);
        if ((!((pushed - 1) & 0x88) && board[pushed - 1] == me) || (!((pushed + 1) & 0x88) && board[pushed + 1] == me))
            k ^= polyglot_random[772 + (ep & 7)];
    }
    if (side == WHITE) k ^= polyglot_random[780];
    return k;
}

static uint64_t read_be(const unsigned char *p, int n) {
    uint64_t v = 0;
    for (int i = 0; i < n; i++) v = v << 8 | p[i];
    return v;
}

/* Default book: book/book.bin next to the engine executable. */
static void book_load(void) {
    char path[1200], exe[1024];
    free(book);
    book = NULL;
    book_n = 0;
    book_tried = 1;
    if (opt_bookfile[0]) snprintf(path, sizeof path, "%s", opt_bookfile);
    else {
#ifdef __linux__
        ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
#else
        ssize_t n = 0; /* elsewhere the GUI passes BookFile */
#endif
        if (n <= 0) return;
        exe[n] = 0;
        char *slash = strrchr(exe, '/');
        if (slash) *slash = 0;
        snprintf(path, sizeof path, "%s/book/book.bin", exe);
    }
    FILE *f = fopen(path, "rb");
    if (!f) { printf("info string no opening book at %s\n", path); return; }
    long size = fseek(f, 0, SEEK_END) == 0 ? ftell(f) : -1;
    rewind(f);
    if (size <= 0 || size % 16) { printf("info string invalid opening book %s\n", path); fclose(f); return; }
    book = malloc((size_t)size);
    if (!book || fread(book, 1, (size_t)size, f) != (size_t)size) {
        printf("info string could not read opening book %s\n", path);
        free(book);
        book = NULL;
    } else book_n = (size_t)size / 16;
    fclose(f);
}

/* A weighted-random legal book move for the current position, or 0. Illegal entries are skipped. */
static int book_pick(int verbose) {
    uint64_t k = polyglot_key();
    if (verbose) printf("info string book key %016llx\n", (unsigned long long)k);
    if (!book_tried) book_load();
    if (!book_n) return 0;
    size_t lo = 0, hi = book_n;
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        if (read_be(book + 16 * mid, 8) < k) lo = mid + 1;
        else hi = mid;
    }
    int moves[MAXMOVES], weights[MAXMOVES], n = 0, total = 0;
    for (size_t i = lo; i < book_n && read_be(book + 16 * i, 8) == k && n < MAXMOVES; i++) {
        int pm = (int)read_be(book + 16 * i + 8, 2), w = (int)read_be(book + 16 * i + 10, 2);
        int tf = pm & 7, tr = (pm >> 3) & 7, ff = (pm >> 6) & 7, fr = (pm >> 9) & 7, pr = (pm >> 12) & 7;
        int from = fr * 16 + ff, to = tr * 16 + tf;
        /* Polyglot writes castling as king-takes-rook */
        if (TYPE(board[from]) == KING && ff == 4 && tr == fr && (tf == 7 || tf == 0)) to = from + (tf == 7 ? 2 : -2);
        char s[6] = {(char)('a' + (from & 7)), (char)('1' + (from >> 4)), (char)('a' + (to & 7)), (char)('1' + (to >> 4)),
                     pr >= 1 && pr <= 4 ? "nbrq"[pr - 1] : 0, 0};
        int m = (from & 0x88 || to & 0x88) ? 0 : parse_move(s);
        if (verbose) printf("info string book %s weight %d%s\n", s, w, m ? "" : " illegal-ignored");
        if (!m || w <= 0) continue;
        moves[n] = m;
        weights[n++] = w;
        total += w;
    }
    if (!total) return 0;
    int r = (int)(rnd64() % (uint64_t)total);
    for (int i = 0; i < n; i++) {
        if (r < weights[i]) return moves[i];
        r -= weights[i];
    }
    return moves[n - 1];
}

/* ---------------- UCI driver ---------------- */

static int opt_multipv = 1, opt_limit = 0, opt_elo = 1500, opt_hash = 16;
static int go_depth, go_infinite;
static int quiet; /* bench: no info/bestmove output */
static pthread_t search_thread;
static int searching;

static void print_score(int s) {
    if (s > MATE_BOUND) printf("score mate %d", (MATE - s + 1) / 2);
    else if (s < -MATE_BOUND) printf("score mate %d", -(MATE + s) / 2);
    else printf("score cp %d", s);
}

static void *think(void *arg) {
    (void)arg;
    tt_gen = (uint8_t)((tt_gen + 1) & 63);
    /* Opening book first. Weaker levels leave the book earlier (Elo / 100 plies). */
    if (opt_ownbook && !go_infinite && (!opt_limit || hply < opt_elo / 100)) {
        int m = book_pick(0);
        if (m) {
            char buf[6];
            move_str(m, buf);
            printf("info string book move %s\nbestmove %s\n", buf, buf);
            fflush(stdout);
            return NULL;
        }
    }
    int res_move[MAXPV] = {0}, res_score[MAXPV] = {0};
    int list[MAXMOVES], n = gen_moves(list, 0), legal = 0;
    for (int i = 0; i < n; i++) if (make_move(list[i])) { legal++; unmake_move(); }

    int lines = opt_multipv, max_depth = go_depth ? go_depth : MAXPLY;
    if (opt_limit) {
        /* Weaker play: shallow search plus random noise when choosing among the top lines. */
        lines = 6;
        int d = 1 + (opt_elo - 400) / 150;
        if (d < max_depth) max_depth = d;
    }
    if (lines > legal) lines = legal;
    if (lines > MAXPV) lines = MAXPV;
    memset(killers, 0, sizeof killers);
    for (int a = 0; a < 16; a++) for (int b = 0; b < 128; b++) history[a][b] /= 8;
    nodes = 0;
    have_result = 0;

    for (int depth = 1; depth <= max_depth && legal; depth++) {
        seldepth = 0;
        for (int k = 0; k < lines; k++) {
            for (int j = 0; j < k; j++) excluded[j] = res_move[j];
            n_excluded = k;
            int a = -INF, b = INF, delta = 35, score;
            if (k == 0 && depth >= 5) { a = res_score[0] - delta; b = res_score[0] + delta; }
            for (;;) { /* aspiration window: retry wider when the score falls outside it */
                score = search(a, b, depth, 0, 1);
                if (stop_flag || (score > a && score < b)) break;
                if (score <= a) a = a - delta < -INF ? -INF : a - delta;
                else b = b + delta > INF ? INF : b + delta;
                delta *= 2;
            }
            if (stop_flag) break;
            res_move[k] = pv[0][0];
            res_score[k] = score;
            have_result = 1;
            int64_t ms = now_ms() - start_ms;
            if (quiet) continue;
            printf("info depth %d seldepth %d multipv %d ", depth, seldepth, k + 1);
            print_score(score);
            printf(" nodes %lld nps %lld hashfull %d time %lld pv", (long long)nodes,
                   (long long)(ms ? nodes * 1000 / ms : nodes), tt_hashfull(), (long long)ms);
            char buf[6];
            for (int i = 0; i < pv_len[0]; i++) { move_str(pv[0][i], buf); printf(" %s", buf); }
            printf("\n");
            fflush(stdout);
        }
        n_excluded = 0;
        if (stop_flag) break;
        /* Not enough time left to finish another iteration. */
        if (time_limit_ms && now_ms() - start_ms > time_limit_ms / 2) break;
    }

    int best = res_move[0];
    if (opt_limit && have_result) {
        int noise = (2200 - opt_elo) / 4, best_val = -INF * 2;
        for (int k = 0; k < lines && res_move[k]; k++) {
            int v = res_score[k] + (noise > 0 ? (int)(rnd64() % (uint64_t)(noise + 1)) : 0);
            if (v > best_val) { best_val = v; best = res_move[k]; }
        }
    }
    if (!best) /* stopped before depth 1 finished: play any legal move */
        for (int i = 0; i < n; i++) if (make_move(list[i])) { unmake_move(); best = list[i]; break; }
    while (go_infinite && !stop_flag) {
        struct timespec ts = {0, 1000000};
        nanosleep(&ts, NULL);
    }
    char buf[6];
    move_str(best, buf);
    if (!quiet) printf("bestmove %s\n", buf);
    fflush(stdout);
    return NULL;
}

static void stop_search(void) {
    if (!searching) return;
    stop_flag = 1;
    pthread_join(search_thread, NULL);
    searching = 0;
}

static int64_t arg_int(const char *line, const char *name) {
    const char *p = strstr(line, name);
    return p ? atoll(p + strlen(name)) : 0;
}

static void cmd_go(const char *line) {
    start_ms = now_ms();
    go_depth = (int)arg_int(line, " depth ");
    go_infinite = strstr(line, "infinite") != NULL;
    node_limit = arg_int(line, " nodes ");
    int64_t movetime = arg_int(line, " movetime ");
    int64_t t = arg_int(line, side == WHITE ? " wtime " : " btime ");
    int64_t inc = arg_int(line, side == WHITE ? " winc " : " binc ");
    int64_t mtg = arg_int(line, " movestogo ");
    time_limit_ms = 0;
    if (movetime) time_limit_ms = movetime > 60 ? movetime - 30 : movetime;
    else if (t) {
        time_limit_ms = t / (mtg ? mtg + 1 : 30) + inc * 3 / 4;
        if (time_limit_ms > t / 2) time_limit_ms = t / 2;
        if (time_limit_ms > 60) time_limit_ms -= 30;
        if (time_limit_ms < 5) time_limit_ms = 5;
    }
    if (go_infinite) time_limit_ms = 0;
    stop_flag = 0;
    searching = 1;
    pthread_create(&search_thread, NULL, think, NULL);
}

static uint64_t perft(int depth) {
    if (depth == 0) return 1;
    int list[MAXMOVES], n = gen_moves(list, 0);
    uint64_t total = 0;
    for (int i = 0; i < n; i++) {
        if (!make_move(list[i])) continue;
        total += perft(depth - 1);
        unmake_move();
    }
    return total;
}

/* Fixed-depth search of a position set: the node count is a signature of search behaviour,
   nodes/second measures speed. Usage: "bench [depth]" (default 9). */
static const char *bench_fens[] = {
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
    "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 0 9",
    "2r3k1/pp3ppp/2n1p3/3p4/3P4/2PB1N2/P4PPP/R5K1 w - - 0 20",
    "8/8/1p2k1p1/3p3p/1p1P1P1P/1P2K1P1/8/8 w - - 0 1",
    "r1b2rk1/2q1bppp/p2p1n2/np2p3/3PP3/5N1P/PPB2PP1/RNBQR1K1 w - - 0 12",
    "4rrk1/pp1n3p/3q2pQ/2p1pb2/2PP4/2P3N1/P2B2PP/4RRK1 b - - 7 19",
    "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/3P1N2/PPP2PPP/RNBQK2R w KQkq - 0 5",
};

static void *think(void *arg);

static void cmd_bench(int depth) {
    int saved[3] = {opt_ownbook, opt_multipv, opt_limit};
    opt_ownbook = 0; opt_multipv = 1; opt_limit = 0; quiet = 1;
    uint64_t total = 0;
    int64_t t0 = now_ms();
    for (size_t i = 0; i < sizeof bench_fens / sizeof *bench_fens; i++) {
        set_fen(bench_fens[i]);
        tt_clear();
        memset(history, 0, sizeof history);
        go_depth = depth; go_infinite = 0; time_limit_ms = 0; node_limit = 0; stop_flag = 0;
        start_ms = now_ms();
        think(NULL);
        total += (uint64_t)nodes;
    }
    int64_t ms = now_ms() - t0;
    quiet = 0; opt_ownbook = saved[0]; opt_multipv = saved[1]; opt_limit = saved[2];
    printf("Nodes searched: %llu\nNodes/second: %lld\nTime (ms): %lld\n", (unsigned long long)total,
           (long long)(ms ? (int64_t)total * 1000 / ms : 0), (long long)ms);
    fflush(stdout);
}

static void cmd_perft(int depth) {
    int64_t t0 = now_ms();
    int list[MAXMOVES], n = gen_moves(list, 0);
    uint64_t total = 0;
    char buf[6];
    for (int i = 0; i < n; i++) {
        if (!make_move(list[i])) continue;
        uint64_t c = perft(depth - 1);
        unmake_move();
        move_str(list[i], buf);
        printf("%s: %llu\n", buf, (unsigned long long)c);
        total += c;
    }
    printf("\nNodes searched: %llu (%lld ms)\n", (unsigned long long)total, (long long)(now_ms() - t0));
    fflush(stdout);
}

static void cmd_position(const char *line) {
    const char *fen = strstr(line, "fen ");
    if (fen) {
        if (!set_fen(fen + 4)) { printf("info string invalid fen\n"); set_fen("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"); }
    } else set_fen("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1");
    const char *mv = strstr(line, " moves ");
    if (!mv) return;
    for (mv += 7; *mv;) {
        while (*mv == ' ') mv++;
        if (!*mv || *mv == '\n') break;
        int m = parse_move(mv);
        if (!m || hply >= MAXHIST - MAXPLY - 2) { printf("info string illegal move %.5s\n", mv); break; }
        make_move(m);
        while (*mv && *mv != ' ') mv++;
    }
}

/* For GUIs: "legal <in_check 0|1> <moves...>" */
static void cmd_legal(void) {
    int list[MAXMOVES], n = gen_moves(list, 0);
    char buf[6];
    printf("legal %d", in_check());
    for (int i = 0; i < n; i++) {
        if (!make_move(list[i])) continue;
        unmake_move();
        move_str(list[i], buf);
        printf(" %s", buf);
    }
    printf("\n");
    fflush(stdout);
}

static void cmd_display(void) {
    for (int r = 7; r >= 0; r--) {
        printf(" %d ", r + 1);
        for (int f = 0; f < 8; f++) printf(" %c", ".PNBRQK..pnbrqk"[board[r * 16 + f]]);
        printf("\n");
    }
    printf("\n    a b c d e f g h\n\n%s to move, static eval %+d cp (White's view)\n",
           side == WHITE ? "White" : "Black", side == WHITE ? evaluate() : -evaluate());
    fflush(stdout);
}

static void cmd_setoption(const char *line) {
    const char *name = strstr(line, "name "), *value = strstr(line, " value ");
    if (!name || !value) return;
    name += 5;
    value += 7;
    if (!strncmp(name, "MultiPV", 7)) { opt_multipv = atoi(value); if (opt_multipv < 1) opt_multipv = 1; if (opt_multipv > MAXPV) opt_multipv = MAXPV; }
    else if (!strncmp(name, "UCI_LimitStrength", 17)) opt_limit = !strncmp(value, "true", 4);
    else if (!strncmp(name, "UCI_Elo", 7)) { opt_elo = atoi(value); if (opt_elo < 400) opt_elo = 400; if (opt_elo > 2200) opt_elo = 2200; }
    else if (!strncmp(name, "OwnBook", 7)) opt_ownbook = !strncmp(value, "true", 4);
    else if (!strncmp(name, "BookFile", 8)) {
        snprintf(opt_bookfile, sizeof opt_bookfile, "%s", strcmp(value, "<empty>") ? value : "");
        book_tried = 0;
    }
    else if (!strncmp(name, "Hash", 4)) { opt_hash = atoi(value); if (opt_hash < 1) opt_hash = 1; if (opt_hash > 1024) opt_hash = 1024; tt_alloc(opt_hash); }
}

int main(int argc, char **argv) {
    init_tables();
    struct timespec ts; /* seeded after the Zobrist keys so hashes stay fixed; ns + pid so engines started together differ */
    clock_gettime(CLOCK_REALTIME, &ts);
    rng_state ^= ((uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec + ((uint64_t)getpid() << 32)) * 0x2545F4914F6CDD1DULL;
    for (int i = 0; i < 8; i++) rnd64();
    if (!rng_state) rng_state = 1;
    tt_alloc(opt_hash);
    set_fen("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1");
    if (argc > 1 && !strcmp(argv[1], "bench")) { /* "kestrel bench [depth]" for testing tools */
        cmd_bench(argc > 2 ? atoi(argv[2]) : 9);
        return 0;
    }
    char line[16384];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!strcmp(line, "uci")) {
            printf("id name %s\nid author %s\n", ENGINE_NAME, ENGINE_AUTHOR);
            printf("option name Hash type spin default 16 min 1 max 1024\n");
            printf("option name MultiPV type spin default 1 min 1 max %d\n", MAXPV);
            printf("option name UCI_LimitStrength type check default false\n");
            printf("option name UCI_Elo type spin default 1500 min 400 max 2200\n");
            printf("option name OwnBook type check default true\n");
            printf("option name BookFile type string default <empty>\n");
            printf("uciok\n");
        } else if (!strcmp(line, "isready")) printf("readyok\n");
        else if (!strncmp(line, "setoption", 9)) { stop_search(); cmd_setoption(line); }
        else if (!strcmp(line, "ucinewgame")) { stop_search(); tt_clear(); }
        else if (!strncmp(line, "position", 8)) { stop_search(); cmd_position(line); }
        else if (!strncmp(line, "go perft", 8)) { stop_search(); cmd_perft(atoi(line + 8)); }
        else if (!strncmp(line, "go", 2)) { stop_search(); cmd_go(line); }
        else if (!strcmp(line, "stop")) stop_search();
        else if (!strcmp(line, "book")) { stop_search(); book_pick(1); fflush(stdout); }
        else if (!strncmp(line, "bench", 5)) { stop_search(); cmd_bench(atoi(line + 5) > 0 ? atoi(line + 5) : 9); }
        else if (!strcmp(line, "legal")) { stop_search(); cmd_legal(); }
        else if (!strcmp(line, "d")) { stop_search(); cmd_display(); }
        else if (!strcmp(line, "quit")) { stop_search(); return 0; }
        fflush(stdout);
    }
    /* End of input (e.g. piped commands): let a finite search finish. */
    if (searching && !go_infinite) { pthread_join(search_thread, NULL); searching = 0; }
    stop_search();
    return 0;
}
