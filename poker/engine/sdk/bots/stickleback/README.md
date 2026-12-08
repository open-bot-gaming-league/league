# Stickleback

Stickleback is a six-seat no-limit hold’em bot. It plays a rule-based game: position and hand strength guide its opening ranges, while board texture and observed betting adjust its play after the flop. Its betting sizes, thresholds, and bluff frequencies come from a genetic algorithm that varied the numeric settings of a Perch-derived policy. The bundled genome is fixed; the bot adjusts to what it sees at the table but does not train while it plays.

From `poker/engine`, build the ring Wasm module:

```sh
GOOS=wasip1 GOARCH=wasm go build -trimpath -buildvcs=false -buildmode=c-shared -tags obgl_ring -o stickleback.wasm ./sdk/bots/stickleback/cmd/stickleback
```

The module embeds `genome.json` and needs no separate data files.

To submit it to the league site, see "Which build to submit" in the SDK
README's Submit section (../../README.md): the site plays six-seat bots
once the next league release is out.
