# deploy/cloudrun/data/ -- staged, not committed

Not in git (see ../.gitignore): the six-seat bots' data is large (about
180 MB) and reproducible from training, not something a repo should
carry.

Before `docker build` (see ../Dockerfile, ../CLOUDRUN.md), stage a copy
here (`../../local/stage-data.sh` does it for the local stack). The
image copies only these two folders:

- `piranha/piranha.bin` -- Piranha's weights, for sessions
  (`../session-pool.json`): 18,833,468 bytes, sha256
  `dd5f1965751b7c2106d689569630d997ea87ce2dd5d6f36588e114b63d2c4791`. The
  bot checks that sha256 when it loads, and the image build checks it too
  (`../../local/ring-data.sha256`, which `sha256sum -c` reads from this
  directory).
- `sturgeon/cfr6.bp` -- Sturgeon's blueprint, for sessions: 162,931,995
  bytes, sha256
  `235d67290d39579c442ef6076c97f2cd251e87ea23b6f33bfc7b7cff0ad45681`. The
  bot checks only that the file is a blueprint of its abstraction; the
  image build's `ring-data.sha256` check is what pins the bytes.

Anything else here (the heads-up bots' bucket files and blueprints,
`served.json`, `pilot1/`, which older shas' builds use) is not copied
into the image, but a Cloud Build upload still carries it. Leave it in
place if you build older shas from this directory; for an upload of
this one, stage a clean build context with only `piranha/` and
`sturgeon/`.

Ask whoever trained the bots for the current location of these files
(they live on the training box's own output directory, not in this repo).
