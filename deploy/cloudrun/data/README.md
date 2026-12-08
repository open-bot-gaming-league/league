# deploy/cloudrun/data/ -- staged, not committed

Not in git (see ../.gitignore): the bot data the table server needs at
startup is large (hundreds of MB per bucket file) and reproducible
from training, not something a repo should carry.

Before `docker build` (see ../Dockerfile, ../CLOUDRUN.md), stage a copy
here:

- `served.json` -- the bots-on-offer file loadBots reads (see
  `../../poker/engine/cmd/table/main.go`). `served.example.json` one
  level up is the served set (ids `turtle`, `ox`); copy it
  here as `served.json`, or write your own with the same fields
  (`id`, `name`, `trained`, `abs`, `blueprint`; `note`, a line on the
  bot's style, optional) -- `loadBots` refuses a bot missing an `id` or
  `name`.
- The two bucket files and two blueprints `served.json` names (one
  bucket file + one blueprint per bot -- see `served.example.json`).
  The two blueprint files are named `turtle-k200-1500.bp` and
  `ox-k2000-1e9.bp` in `served.example.json` on purpose (by bot, not by training run); the files as they come off
  training have their own, more generic names and need renaming to
  match when staged here.

- `pilot1/pilot1.bin` -- the neural player's weights, for the six-seat
  ring table (`OBGL_RING`, see `../CLOUDRUN.md`): 18,833,468 bytes,
  sha256 `80f89814bc78845fde40aecf624610b10e72171bf635aa3abe190712d290ae57`.
  The bot checks that sha256 when it loads and refuses any other file, and
  the image build checks it too (`../../local/ring-data.sha256`, which
  `sha256sum -c` reads from this directory).
- `piranha/piranha.bin` -- Piranha's weights, for sessions
  (`../session-pool.json`): 18,833,468 bytes, sha256
  `dd5f1965751b7c2106d689569630d997ea87ce2dd5d6f36588e114b63d2c4791`. The
  bot checks that sha256 when it loads.
- `sturgeon/cfr6.bp` -- Sturgeon's blueprint, for sessions: 162,931,995
  bytes, sha256
  `235d67290d39579c442ef6076c97f2cd251e87ea23b6f33bfc7b7cff0ad45681`. The
  bot checks only that the file is a blueprint of its abstraction; the
  image build's `ring-data.sha256` check is what pins the bytes.

Ask whoever trained the bots on offer for the current location of
these files (they live on the training box's own output directory,
not in this repo) and for which of their files is which bot's.
`hands.jsonl` is not staged here either way: the table server creates
its session-state file fresh on first run, under its own path
(`$OBGL_STATE_DIR`, default `/state` -- see `../CLOUDRUN.md` and
`../entrypoint.sh`), deliberately not under this directory.
