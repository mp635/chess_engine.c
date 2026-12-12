# Engine change log

Every engine change is tested on its own against the version before it. A change is kept only when an SPRT
match accepts it. Results are copied here from the fastchess output; nothing is estimated.

**Test conditions** (all SPRT runs unless noted): fastchess, 5 s + 0.05 s per game, Hash 16 MB, 1 thread,
own book off, openings from `8moves_v3.pgn` played twice with colours reversed, 4 games at a time on a
4-core cloud VM. SPRT on normalized Elo with bounds [0, 10], α = 0.05, β = 0.10.
Script: [benchmarks/sprt.sh](../benchmarks/sprt.sh).

`bench` = node count of the built-in fixed-depth benchmark; it changes whenever search behaviour changes.

## Baseline: v1.1.0

bench 918529.

Gauntlet against Stockfish 19 with `UCI_LimitStrength`, 8 s + 0.08 s, 200 games per opponent, Kestrel's
own book was **on** (it could leave the 8-move openings through its book):

| Opponent | Score | W / D / L | Elo diff (95%) |
|---|---|---|---|
| SF `UCI_Elo` 1500 | 98.8% | 197 / 1 / 2 | too lopsided to measure |
| SF `UCI_Elo` 1900 | 94.0% | 187 / 2 / 11 | +478 (+397 … +617) |
| SF `UCI_Elo` 2300 | 80.8% | – | +249 ± 62 |
| SF `UCI_Elo` 2700 | 41.0% | – | −63 ± 43 |

Combined from the last two: about 2610 ± 35 on Stockfish's `UCI_Elo` scale at this time control.

## Audit of v1.1.0 (checked against the code)

| Finding | Status |
|---|---|
| qsearch stands pat while in check and only tries captures, so it cannot see mates or quiet evasions | patch 1 |
| qsearch never generates quiet (non-capture) promotions | patch 1 |
| Captures are ordered by MVV-LVA only; losing captures are tried before killers and quiet moves | patch 2 (SEE) |
| qsearch searches losing captures | patch 2 (SEE) |
| Transposition table always replaces the entry | planned: depth-preferred + aging |
| Futility pruning and late-move pruning skip quiet moves before knowing whether they give check | planned test |
| Time management: stops starting new iterations after half the allotted time; no instability-based extension | planned |
| Mate scores in the TT are stored relative to the node (correct) | ok |
| Null move is skipped without non-pawn material (zugzwang guard) | ok |
| Internal iterative reduction (depth − 1 without a hash move) | already present |
| Repetition: two-fold inside the search counts as a draw, checks only back to the last irreversible move | ok |

## Patches

### 1. qsearch: check evasions, mate detection, quiet promotions

*Hypothesis:* standing pat in check hides mates and defensive resources at the horizon; searching all
evasions when in check (and returning a mate score when there are none) fixes tactical errors.
Underpromotions are left to the main search; quiet queen promotions are added to qsearch.

bench 952917. perft and mate tests pass. SPRT vs v1.1.0: *running*.

### 2. SEE: ordering and qsearch pruning

*Hypothesis:* trying losing captures after the quiet moves, and skipping them in qsearch, saves nodes
without missing tactics.

Static exchange evaluation by the swap algorithm, with x-rays found by removing pieces from the board.
Six SEE unit tests in `test.sh`. bench 707354 (−26% nodes at the same depth). SPRT vs patch 1: *pending*.
