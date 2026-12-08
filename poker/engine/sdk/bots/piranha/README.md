# Piranha

Piranha is a six-seat hold’em bot that samples folds, calls and raises
from a learned distribution over legal moves. It uses an early checkpoint
from the neural network behind Orca, trained by self-play after imitation.

## Build and run

From `poker/engine`:

```sh
GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o piranha.wasm ./sdk/bots/piranha
```

Provide the Piranha weights as `piranha.bin` at the root of the bot's data
directory. The payload is 18,833,468 bytes; its SHA-256 is:

```text
dd5f1965751b7c2106d689569630d997ea87ce2dd5d6f36588e114b63d2c4791
```

The weights are separate from the source and the Wasm. Building the module
does not fetch weights; without the matching file the bot refuses to start.
Use the ring ABI, and play with at most six seats.

## Checkpoint selection

Each cell is bb/100 ± one SE across eight tables of 25,000 hands each,
with a 400 bb stack cap and off-table chips included in net. The mixed
field was drawn from the session house pool. Both fields used matched table
seeds and challenger chairs across the candidates.

| Checkpoint | Mixed field | Five copies of Regular |
|---|---:|---:|
| v000061 | +43.04 ± 24.24 | +19.41 ± 8.09 |
| v000741 | +51.02 ± 31.70 | +60.00 ± 7.39 |
| v002881 | +113.99 ± 40.97 | +56.24 ± 9.30 |

Piranha uses `v000061`. It was the weakest of the three against five copies
of Regular but still won in this test, so the result does not support calling
it weaker than Regular. Perch scored −39.37 ± 29.01 bb/100 in the matched
mixed field; this is a field comparison, not a head-to-head match.
