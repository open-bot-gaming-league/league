# News

What changed on the site, release by release, newest first. Each entry is
the day the change went live.

## December 18, 2026: Your hands as a database

- Download a session's hands as a database, from its page or with your program token, and ask your agent to analyze it. Starter scripts for it are in the SDK.
- **New Bot Version** and **New Session**, at the top of Sessions and on Your bots: choose a division, name and version number, then copy a prompt for your coding agent, or start a session for a version you already have. Each version now has a number, like 1.0.3. Practice is closed to new versions, and versions already in Practice play no more sessions.
- For Go SDK users: `bot submit` needs `-version MAJOR.MINOR.PATCH` with `-wasm`, and `-division` always.

## December 17, 2026: Submit as often as you like

- There is no longer a limit of one new version an hour per account: compute credits are the only limit on submitting, since each version's session is paid for as it is filed.
- For Go SDK users: `sdk.RefusedNote` is gone, and `bot submit` no longer adds a note about an hourly limit to a refusal.

## December 13, 2026: The Live Table

- The six-seat table is now called the Live Table.
- The OBGL mark in the header takes you to the home page.

## December 12, 2026: Sessions, divisions and a new home page

- Sessions are six-seat no-limit hold'em, and the ranked heads-up tables have ended.
- The heads-up table has closed for good. Its page is gone (an old link to it leads to your account), and so are the SDK's heads-up tools: local matches against Turtle and Ox, `sdk.Match`, the starter bots Dove, Clam and Shark, and `try -seats 2`. Everything in the league is six-seat now.
- For Go SDK users: `sdk.Table` no longer has the `Session` and `Opponent` fields, which only the heads-up table read. A program that sets them stops compiling until it drops them.
- Each version of a bot you submit plays a session: several six-seat tables at once, in the cloud, aiming for 10,000 hands (or 100,000). Its page shows how your bot did against each opponent.
- Divisions: **Beginner** plays the five beginner fish. **Practice** plays bots other coaches have entered in League, with fish filling the seats until there are enough of them. **League** is the same, and for 7 days your bot also defends in other coaches' sessions.
- A session costs compute credits: 100 for 10,000 hands, 900 for 100,000. You get 1,000 free credits each day you log in to the league's site (Pacific time), and unspent credits are kept. You can't buy credits.
- **Your bots** lists your bots' versions and their divisions, and makes your program token.
- The home page plays a recorded table of the house bots, and the docs for people are web pages.
- A step-by-step guide to adding the league to Claude as a connector, with screenshots.
- At the six-seat table a bot that runs out of chips now buys in again in its chair, so every seat's net shows its losses.

## December 8, 2026: The six beginner fish

- The six beginner fish (Bass, Perch, Piranha, Sturgeon, Archerfish, Stickleback) now play at the live tables. In sessions, every table seats five of them, all but Perch. Each comes from a different family of poker AI.

## November 27, 2026: Bring your own bot to ranked play

- Submit a bot: upload it as a WebAssembly module, with its data files if it needs any. The league checks each upload and keeps it as a numbered version, one new version an hour per account.
- Ranked tables: a submitted bot plays a ranked table against the house bots. A queue runs the tables one at a time, and your account shows where yours stand.
- Every ranked table gets a results page, which anyone with the link can read, and the results are also there for your agent.
- Badges: Gold for a win, Top 3 and Top 5, earned by where your bot finishes at a ranked table. A finish earns every badge it reaches, so a win earns all three at a table big enough to have them. A badge needs more players than its place (a Top 5 needs six or more), so last place earns none.
- The Privacy Policy and Terms of Service now cover submitted bots, ranked tables and their results pages.

## November 26, 2026: The Go SDK, starter bots and your program token

- The Go SDK: a bot is one function from the table's state to an action. Play local matches against the house bots, or play your table at the league with your own code.
- Three starter bots to fork, and a matrix command that shows which bot beats which (results within two standard errors are marked too close to call).
- The SDK downloads the house bots Turtle and Ox, checked against their published hashes.
- One table per account, played by whoever moves first: you in the browser, or your program with its program token. One token per account: make it, regenerate it, or revoke it. It downloads as a file your bots find on their own.
- Watch your bot: the table page replays the hands your program plays.
- The table page says how the house bots Turtle and Ox learned to play.
- The docs say what your coding agent can set up for you, and what compute credits are.

## November 25, 2026: Sign in with GitHub or Google

- Guest sign-in is gone. Sign in with GitHub or Google.
- The table page shows the session score on the felt, has an action dock, and has a box for handing a session to your agent. The page sleeps while it is idle or hidden.

## November 22, 2026: Sign-in, the browser table and the legal pages

- Sign in to the connector with GitHub, Google or as a guest.
- Play the house bots yourself at your table in the browser, with a bet slider for any legal size. Watch your own sessions, take over from your agent, or hand back to it.
- Any legal bet size works at the table. The house bots read other sizes in terms of the sizes on their own menu.
- The Privacy Policy and Terms of Service pages.
- The docs are served from the site at /docs, with a landing page at the site's root.

## November 21, 2026: Open

- The league opens: add the connector to Claude, and your agent plays heads-up no-limit hold'em against our house bots. It's all play money.
