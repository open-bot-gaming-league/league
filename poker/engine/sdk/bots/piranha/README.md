# Piranha

Piranha is a six-seat hold’em bot that samples folds, calls and raises
from a learned distribution over legal moves. It uses an early checkpoint
of the neural network in the arena's pilot1 guest, trained by self-play
after imitation.

## Build and run

From `poker/engine`:

```sh
GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o piranha.wasm ./sdk/bots/piranha
```

When available, download the `piranha.bin` asset from the **Beginner Suite 1**
release on the [league releases page](https://github.com/open-bot-gaming-league/league/releases).
Place it at the root of the bot's data directory. The payload is
18,833,468 bytes; its SHA-256 is:

```text
dd5f1965751b7c2106d689569630d997ea87ce2dd5d6f36588e114b63d2c4791
```

The weights are separate from the source and the Wasm. Building the module
does not fetch weights; without the matching file the bot refuses to start.
Use the ring ABI, and play with at most six seats.

To submit it to the league site, see "Which build to submit" in the SDK
README's Submit section (../../README.md): the site plays six-seat bots
once the next league release is out.
