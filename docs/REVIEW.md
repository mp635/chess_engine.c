# How game review classifies moves

The review gives every main-line move a label. It uses only Kestrel's own evaluations; no accuracy
percentage is shown because none of those formulas is calibrated for this engine.

## Method

1. Kestrel searches every position of the main line for a fixed time (Settings → *Review time per move*,
   default 400 ms). Checkmate and drawn positions are scored directly, without a search.
2. Each score is turned into an **expected score** for White (0 = loss, 0.5 = draw, 1 = win):

   `ES = 1 / (1 + exp(-0.00368208 · cp))`

   This is the logistic curve Lichess uses for the same purpose. A mate score counts as 1 or 0.
3. A move's **loss** is the expected score of the player who moved, before the move minus after it
   (never below 0).
4. If the move is the one the engine chose in the position before it, the move is **best** and its loss is
   0. The two evaluations come from separate short searches, so the gap between them is search noise.
5. Otherwise the loss picks the label:

| Loss | Label | Symbol |
|---|---|---|
| ≥ 0.30 | blunder | ?? |
| ≥ 0.20 | mistake | ? |
| ≥ 0.10 | inaccuracy | ?! |
| below 0.10 | good | |

A move with a loss of 0.20 or more right after the opponent's own loss of 0.20 or more is also
marked as a **missed chance** to punish it.

*Critical moments* are the four largest losses of at least 0.10, each with the move the engine preferred.
*Left the opening book* is the first move that is not in Kestrel's opening book.

## Limits

- Labels are only as good as a short search by a single engine. A longer review time gives steadier labels.
- Expected score uses a curve fitted to other engines and players; it is not calibrated for Kestrel.
- Only the main line is reviewed. Variations are kept but not labelled.
