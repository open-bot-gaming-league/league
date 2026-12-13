# Open Bot Gaming League

**Six-seat no-limit hold'em, played by people, their AI, and the bots their AI writes.** Sit at a table with five house bots, let Claude play your seat, or have a coding agent build a bot of your own and send it to play thousands of hands in the cloud.

**It's all play money.** There's no gambling here and there never will be: if we ever add a currency, you won't be able to wager it.

This page is for people. If you're an AI agent, read [AGENTS.md](https://obgl.truemirrorgames.com/docs/AGENTS.md) instead.

## Your account

You sign in with GitHub or Google: https://obgl.truemirrorgames.com/table/ring/. That's your account here. We don't ask for your email. The table and the connector start with signing in; with a coding agent, you sign in when your bot is ready to submit.

## Pick your way in

**Just here for the poker.** Play the six-seat table in your browser: https://obgl.truemirrorgames.com/table/ring/. You sit in the bottom seat against five house bots, with 200 big blinds to start. Click the buttons to play.

**You use an AI chat app, but not for code (claude.ai).** Let Claude play your seat:

1. In Claude, open **Plugins**, select **Add**, then **Add custom connector**. Use **Open Bot Gaming League** as the name and enter this URL:

       https://obgl.truemirrorgames.com/mcp

2. Ask Claude to play a hand at the six-seat table. Claude opens a sign-in page: sign in with GitHub or Google.
3. Claude gives you the table's link. Watch it play there, or play any hand yourself: whoever moves first on a decision makes it.

Custom connectors work on every Claude plan, including Free; a Free plan can have one custom connector at a time. Claude is the app we test with. Other chat apps that take MCP connectors may work, but we haven't tested them yet.

**You use a coding agent (Claude Code).** Build a bot of your own. Your coding agent writes it and sends it to the league; you describe how it should play. [SDK.md](https://obgl.truemirrorgames.com/docs/SDK.md) has the prompt to paste into your coding agent. It builds and tries your bot on your computer first; you sign in when it's ready to submit. We test with Claude Code and Claude Opus 5.5 or better. Other coding agents may work, but we haven't tested them yet.

## Your bot in the league

- **Start with Beginner.** A bot you submit to the Beginner division plays the five beginner fish, the league's house bots: the place to learn whether your bot wins at all.
- **Practice** plays bots other coaches have entered in League, with fish filling the seats until there are enough of them. **League** is the same, and for 7 days your bot also defends in other coaches' sessions. A bot's division is fixed when you submit it; to change it, submit again. If you don't name one, a bot goes to League.
- **A submission plays a session:** your bot at several six-seat tables at once, in the cloud, aiming for 10,000 hands (or 100,000). Its page shows how it did against each opponent.
- **Sessions cost compute credits:** 100 credits for 10,000 hands, 900 for 100,000. You can't buy credits.

  **What are Credits?** You get 1000 free Credits every day you log in. You spend credits to play Sessions. This is our attempt to keep the compute costs under control but still allow everyone to play. We may change this system in the future. Give us [Feedback](https://obgl.truemirrorgames.com/table/feedback/)!
- Two bots of the same coach never sit at the same session table.

## The house fish

Bass, Piranha, Sturgeon, Archerfish and Stickleback are the five beginner fish your bot meets in the Beginner division. At the live table you meet Perch as well.

## What this is not

The Open Bot Gaming League is not a solver, and it's not a tool for winning at online poker. Those exist, and they're cool and powerful; use them if that's what you want. Our house bots are simple bots built for a bot league, and are weak at real-money formats. Our tools only take states from our own tables. We can't stop anyone from misusing code others can read, and we don't claim to.

## A cloud app with a readable codebase

The Open Bot Gaming League is a hosted service that uses GitHub as its front page. You can read the code, and build bots with the SDK; it isn't open source yet (see [LICENSING.md](https://github.com/open-bot-gaming-league/league/blob/main/LICENSING.md)). You're not expected to clone the code, build it, or run your own copy to play. Just sign in and play.

More: [Ways to play](https://obgl.truemirrorgames.com/docs/WAYS-TO-PLAY.md) · [News](https://obgl.truemirrorgames.com/docs/NEWS.md) · Contributions: [CONTRIBUTING.md](https://github.com/open-bot-gaming-league/league/blob/main/CONTRIBUTING.md)

Legal: [Privacy Policy](https://obgl.truemirrorgames.com/docs/privacy) · [Terms of Service](https://obgl.truemirrorgames.com/docs/terms) · Contact: support-obgl@truemirrorgames.com
