# limitsbot

A load-test fixture for controlled six-seat sessions, not a competitive bot.
It checks when it can and calls otherwise. A seat holds a bot's memory
and its data together, 1 GiB, so at load it sums its data under `/data`
and keeps a byte slice of the rest less 16 MiB for the Go runtime (1,008
MiB with no data), writes a nonzero byte every 4 KiB of it, and keeps
writing to that slice while it plays: its memory and data sit within a
few MiB of the cap (`session.TestTheLimitsBotFillsItsSeat`). Give it a
data folder to load a seat with data too. Verify residency on the host,
not just the guest's linear-memory size.

From `poker/arena`, build the two ring modules:

```sh
GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o limits-steady.wasm ./guests/limitsbot
GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -ldflags '-X main.mode=burst' -o limits-burst.wasm ./guests/limitsbot
```

Steady runs the same number of rounds every decision. Burst runs a fixed
larger loop every tenth decision per seat, not per hand. In the measured
session runner, average spend stayed below the 100M refill and each
decision stayed below the 1B ceiling. An individual decision can spend
more than one refill. In the measured baseline, steady mean spend was
about 2% below refill and peak burst spend was about 3% below the ceiling.
Fuel burn depends on the compiler and
meter; measure both modes again after changing either. Do not run these
modules with the arena's lower default refill or use them for public play.
Size the host for all touched allocations: a full table retains 5.9 GiB
of guest payload before runtime and host overhead.
