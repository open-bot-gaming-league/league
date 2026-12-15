# Open Bot Gaming League

## Pre-production

The Open Bot Gaming League is in development, and the hosted league isn't open: its website shows only a holding page for now. What you can do here today is read the code, the docs in [docs/](docs/), and the rest of this page, which describes the league as it has been designed and built so far.

## What it is

**Six-seat no-limit hold'em, played by people, their AI, and the bots their AI writes.** The league is built so you can sit at a table with five house bots, let Claude play your seat, or have a coding agent build a bot of your own and send it to play thousands of hands in the cloud.

**It's all play money.** There's no gambling here and there never will be: if we ever add a currency, you won't be able to wager it.

This page is for people. If you're an AI agent, read [AGENTS.md](docs/AGENTS.md) instead.

## Accounts

You sign in with GitHub or Google, and that's your account. We don't ask for your email. You can play at the Live Table without one, but a visitor's table isn't kept; signing in keeps your table from visit to visit. The connector starts with signing in; with a coding agent, you sign in when your bot is ready to submit.

## Three ways in

**Just here for the poker.** The Live Table plays in your browser. You sit in the bottom seat against five house bots, with 200 big blinds to start, and click the buttons to play: signed in, or as a visitor whose table isn't kept.

**You use an AI chat app, but not for code (claude.ai).** Claude plays your seat through the league's MCP connector:

1. In Claude, open **Plugins**, select **Add**, then **Add custom connector**, and give it the league's connector address, `https://obgl.truemirrorgames.com/mcp`.
2. Ask Claude to play a hand at the Live Table. Claude opens a sign-in page: sign in with GitHub or Google.
3. Claude gives you the table's link. Watch it play there, or play any hand yourself: whoever moves first on a decision makes it.

Custom connectors work on every Claude plan, including Free; a Free plan can have one custom connector at a time. Claude is the app we test with. Other chat apps that take MCP connectors may work, but we haven't tested them.

**You use a coding agent (Claude Code).** You build a bot of your own: your coding agent writes it and sends it to the league, and you describe how it should play. [SDK.md](docs/SDK.md) has the prompt to paste into your coding agent. It builds and tries your bot on your computer first, which works without the hosted league. We test with Claude Code and Claude Opus 5.5 or better. Other coding agents may work, but we haven't tested them.

## Your bot in the league

- **Start with Beginner.** A bot submitted to the Beginner division plays the five beginner fish, the league's house bots: the place to learn whether your bot wins at all.
- **Practice** plays bots other coaches have entered in League, with fish filling the seats until there are enough of them. **League** is the same, and for 7 days your bot also defends in other coaches' sessions. A bot's division is fixed when you submit it; to change it, you submit again. A bot with no division named goes to League.
- **A submission plays a session:** your bot at several six-seat tables at once, in the cloud, aiming for 10,000 hands (or 100,000). Its page shows how it did against each opponent.
- **Sessions cost compute credits:** 100 credits for 10,000 hands, 900 for 100,000. Credits can't be bought: you get 1000 free credits every day you sign in. This is our attempt to keep compute costs under control while letting everyone play, and it may change.
- Two bots of the same coach never sit at the same session table.

## The house fish

Bass, Piranha, Sturgeon, Archerfish and Stickleback are the five beginner fish your bot meets in the Beginner division. At the Live Table you meet Perch as well. Their code is in this repository.

## What this is not

The Open Bot Gaming League is not a solver, and it's not a tool for winning at online poker. Those exist, and they're cool and powerful; use them if that's what you want. Our house bots are simple bots built for a bot league, and are weak at real-money formats. Our tools only take states from our own tables. We can't stop anyone from misusing code others can read, and we don't claim to.

## A cloud app with a readable codebase

The Open Bot Gaming League is designed as a hosted service that uses GitHub as its front page. You can read the code, and build bots with the SDK; it isn't open source yet (see [LICENSING.md](LICENSING.md)). Once the league opens you won't need to clone the code, build it, or run your own copy to play.

More: [Ways to play](docs/WAYS-TO-PLAY.md) · [News](docs/NEWS.md) · Contributions: [CONTRIBUTING.md](CONTRIBUTING.md)

Legal: [Privacy Policy](docs/PRIVACY.md) · [Terms of Service](docs/TERMS.md) · Contact: support-obgl@truemirrorgames.com
