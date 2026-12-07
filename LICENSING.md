# Licensing

Different parts of the Open Bot Gaming League are under different licenses, by path:

- **Server, table and MCP connector code** (including the bot sandbox and ranked-table runner in `poker/arena/`, and the league tables in `poker/engine/league/`): GNU Affero General Public License v3.0 ([LICENSE](LICENSE)). You can read, run and modify it; if you host a modified copy as a service, you must publish your changes.
- **SDK, bot templates and examples** (when they land, under `sdk/`): MIT. Bots you build on them are yours.
- **House-bot files** (downloaded by the SDK from our releases): see the NOTICE.txt shipped with them.
- **Third-party code** that the Go modules use keeps its own license: `go.yaml.in/yaml/v3` v3.0.6 (used by `poker/engine/sdk/rules` to read rule files) is under the MIT and Apache 2.0 licenses, as its LICENSE file says.

Each of those directories will carry its own license file when it's added.
