# limitsbot

A load-test fixture for controlled six-seat sessions, not a competitive bot.
It checks when it can and calls otherwise. It keeps a 1,920 MiB byte slice,
writes a nonzero byte every 4 KiB at load, and keeps writing to that slice
while it plays. The allocation leaves room for the Go runtime under the
2 GiB guest limit. Verify residency on the host, not just the guest's
linear-memory size.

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
Size the host for all touched allocations: a full table retains 11.25 GiB
of guest payload before runtime and host overhead.
