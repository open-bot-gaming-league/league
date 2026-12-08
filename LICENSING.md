# Licensing

All of the Open Bot Gaming League's code in this repository is, for now,
"all rights reserved": see [LICENSE](LICENSE). We haven't chosen an
open-source license yet; we want to get that right with legal advice, and
we plan to open the code up properly. This page will say when that happens.

Until then you may read the code, and you may download, run and modify the
SDK (`poker/engine/sdk`, with the `poker/engine` Go module it builds in)
and copy and adapt the examples (`examples/`), on your own machines or in
sandboxes you use for your coding agent, to build bots and play them on the
league. Please don't
redistribute the code or use it for anything else yet. The code you write
yourself is yours.

- **Earlier versions** of this repository keep the licenses they were
  published with.
- **Third-party code** that the Go modules use keeps its own license:
  `go.yaml.in/yaml/v3` v3.0.6 (used by `poker/engine/sdk/rules` to read
  rule files) is under the MIT and Apache 2.0 licenses, as its LICENSE file
  says.
- **The table's card deck** (`poker/arena/cmd/ringtable/static/cards/`, the
  52 card faces) is dedicated to the public domain under CC0 1.0, as
  [its README](poker/arena/cmd/ringtable/static/cards/README.md) says.
- **The `house-bots-1` release** (Turtle and Ox's files) is not part of the
  SDK; the NOTICE.txt shipped with those files governs them.
