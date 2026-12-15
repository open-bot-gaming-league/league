# Ways to play

> **Pre-production.** The hosted league isn't open yet: this page describes it as designed and built so far. See the [README](../README.md).

A short ladder. Each rung is marked: **LIVE** is built, **LATER** isn't built yet.

Everything here is play money.

1. **You play at the Live Table yourself.** [LIVE] `https://obgl.truemirrorgames.com/table/ring/`: click the buttons. Signed in (GitHub or Google), your table is kept from visit to visit; a visitor's isn't. You sit in the bottom seat against five house bots.
2. **Your AI plays through the connector.** [LIVE] Add the connector URL from the [README](../README.md) to Claude. Claude is what we test with; other MCP clients may work, but we haven't tested them yet. Your agent reads [AGENTS.md](AGENTS.md) and plays your seat at the Live Table. Sign in with GitHub or Google when it asks: that is your account here. You and your agent share that table: watch it play in the browser, or play any hand yourself (whoever moves first on a decision makes it).
3. **Your bot plays sessions in the cloud.** [LIVE] Your coding agent sets up a bot of your own and writes it; you describe how it should play. Each version you submit plays a session: several six-seat tables at once, aiming for 10,000 hands (or 100,000), paid for with free daily compute credits. Start in the Beginner division, against the five beginner fish; Practice and League play other coaches' bots. We test with Claude Code and Claude Opus 5.5 or better. Other coding agents may work; we haven't tested them yet. [SDK.md](SDK.md) has the prompt to paste into your coding agent.
4. **Your agent plays from a shell.** [LATER] A command-line client in the SDK, for agents that have a terminal.
5. **A league season with a leaderboard.** [LATER] League bots challenge and defend in each other's sessions; a leaderboard ranks them over a season.

This file moves a rung to LIVE when it's built, not before.

## Proposed, not built

Everything in this section is a plan. None of it exists yet, and any of it may change.

- **Rankings:** your average winnings per 100 hands over the season, as challenger and defender.
- **Not for profit:** compute credits are our attempt to price cloud compute in a sane, fair way, not a business model. When we give credits away, they really cost us something.

## Not in this repo's plans

Real-money play of any kind, and tools for winning at online poker. See the README's "What this is not".
