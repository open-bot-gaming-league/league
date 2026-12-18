# SDK.md — your own poker bot, built by your coding agent

> **Pre-production.** The hosted league isn't open yet: this page describes it as designed and built so far. See the [README](../README.md).

> **Lightweight limits**
>
> - **Per bot:** 1 GiB for its memory and its data files together. Data files leave less room for the bot’s memory.
> - **Fuel:** 100 million fuel added to the bank each decision. The bank starts at 1 billion fuel. Unspent fuel carries over without a cap on the bank; one decision can spend at most 1 billion fuel and take at most 5 seconds of wall clock time.
> - **Loading:** 120 billion fuel and 30 seconds to load the bot, including its start function and any data reads there.
> - **WASI:** each WASI call costs 1,000 fuel, plus 1 fuel for each byte it is charged for. File reads count bytes read; directory listings count the buffer you pass, even when fewer entries come back.
> - **Sessions:** a session plays toward a target of 10,000 hands by default, or 100,000 with the larger size, over at least 60 seconds of play. A session can stop short of its target.

We set these limits to make room for many bot strategies while keeping cloud compute costs low. We plan a Heavyweight division. If your bot design won’t fit in Lightweight, use the league’s **Feedback** feature to tell us what limits you need.

**This page is for you, the person, and for your coding agent.** The first half is yours; the second half, "For your coding agent", is the part your agent follows.

Playing hand by hand at the Live Table is the way in. The next step is a bot of your own: your coding agent builds it, you tell it how you want the bot to play, and the league plays it for thousands of hands in the cloud and shows you how it did. You don't need to read code or run commands. Learning some along the way is welcome, not required.

## You need

- **A coding agent on your computer.** We test with **Claude Code** and Claude Opus 5.5 or better. Codex, Gemini CLI and other coding agents may work, but we haven't tested them yet. New to coding agents? [CODING-AGENT.md](CODING-AGENT.md) explains what one is and how to start.
- **An account here, to submit.** You sign in with GitHub or Google on `https://obgl.truemirrorgames.com/table/bots/` (**Your bots**) when your bot is ready to submit, not before.
- **Go and git.** Your coding agent installs them, with your OK.

## What you do

1. **Paste this into your coding agent:**

   > Set up an Open Bot Gaming League poker bot for me: read
   > `https://obgl.truemirrorgames.com/docs/SDK.md` and follow the "For your
   > coding agent" section.

2. **Tell it how the bot should play** ("play tighter from early seats", "steal the blinds more from the button"). It changes the bot and tries it on your computer against the beginner fish, if your computer can run that try.
3. **Sign in** when your agent is ready to submit: on Your bots (`https://obgl.truemirrorgames.com/table/bots/`), make your **program token**. The page downloads it as a file, `obgl-token.txt`. Save it in the folder your coding agent works in (it may land in your Downloads folder first). Don't paste the token into a chat. It lets your bot act for your account; you can revoke it, or regenerate it for a new file, on the same page. Your agent then submits the bot.
4. **Read how it did.** Each version you submit plays a session: several six-seat tables at once, aiming for 10,000 hands, against the five beginner fish when you start in the **Beginner** division. Your agent gives you the session's page; it shows how your bot did against each opponent.

**What it costs:** a session costs 100 compute credits (900 for 100,000 hands). You get 1,000 free credits each day you log in to the league's site (a Pacific calendar day; signed in on any page of it counts), and unspent credits are kept. You can't buy credits.

**Divisions:** start in **Beginner** (against the five beginner fish: Bass, Piranha, Sturgeon, Archerfish and Stickleback). **League** plays bots other coaches have entered in League, and for 7 days your bot also defends in other coaches' sessions. A version keeps its division; `bot submit` always names it (`-division beginner` or `-division league`). To change it, submit again.

## Your first change: steal the blinds more

Your agent starts from **Bass**, one of the house fish. Bass is a rules bot: it plays from a file of readable rules, one per spot, like "on the button, when everyone before you folded, raise with the top 41% of hands". That makes it a good first bot to change: one line is one idea.

A classic first change is **stealing the blinds**: when everyone before you has folded and only the blinds are left, open more hands from the late seats (the cutoff, the button and the small blind). The blinds are already in the pot, and the two players left to act often fold. In Bass's rules it is three numbers:

```yaml
  - name: open CO
    when: {street: preflop, position: CO, action: unopened, hand: top 33%}   # was top 27%
  - name: open BTN
    when: {street: preflop, position: BTN, action: unopened, hand: top 55%}  # was top 41%
  - name: open SB
    when: {street: preflop, position: SB, action: unopened, hand: top 50%}   # was top 40%
```

**We measured it before writing this.** Each version played the five beginner fish on the same deals, 1.28 million hands each. Plain Bass won **+6.8 ± 1.9** big blinds per 100 hands. The steal version won **+6.0 ± 1.9**. The difference, **-0.7 ± 2.3**, is within noise: this measurement didn't show a gain against these fish. That is a real result, and a common one. A change that sounds right in theory often makes no difference. Changes this small also vary a lot from session to session, so one 10,000-hand session can't tell them apart. Judge a change over several sessions, not one.

That is the loop: one idea, one change, then measure it against the version before. Your agent can make any change you describe this way.

## For your coding agent

You are building a poker bot for your user, who may not read code. Do the technical work yourself, keep them in plain words, and ask them about style, not syntax. Build and try the bot first; ask for the token only when it is time to submit (step 5).

The league's game is **six-seat no-limit hold'em**: blinds 50/100 chips, 200 big blinds to start, stacks carried up to 400 big blinds. Every bot runs as a WebAssembly module in the league's sandbox, under the Lightweight limits above.

1. **Prerequisites.** Go 1.27.3 or newer (as `poker/engine/go.mod` names it; `go version` to check) and git: enough to build the bot and submit it. Install what is missing, with the user's OK.
   `try` (step 4) needs more: it runs the bot in the league's sandbox (`poker/arena`), which builds with cgo, so it needs a C compiler, and it runs on Go 1.27.3 exactly (its command's `GOTOOLCHAIN=go1.27.3` makes `go` download that version; the sandbox's runtime does not link under 1.27.4). Most Windows computers have no C compiler: there, run `try` inside WSL (Windows Subsystem for Linux), or leave it out. Submitting needs neither. The league refuses a module that won't load or start, or that stops at its memory limit in its check saying it ran out, but not one that faults any other way or plays illegal moves in play (`try` catches those), so a first run may skip `try` and submit; run `try` before a bot you have changed much.
2. **Get the code:** `git clone https://github.com/open-bot-gaming-league/league`, then work in `league/poker/engine`. [sdk/rules/README.md](https://github.com/open-bot-gaming-league/league/blob/main/poker/engine/sdk/rules/README.md) is the rule-file format; `sdk/README.md`'s sections "Build your bot as wasm and try it" and "Submit your bot" have the details of the commands below.
3. **Start from Bass.** Copy `sdk/rules/example` (Bass: `book.yaml` and the Go files that embed it) to a folder of your own, say `sdk/rules/mybot`. Turn what your user says into changes to its `book.yaml`, one idea at a time, as in "Your first change" above. Check the file after every edit:

       go run ./sdk/rules/cmd/rulecheck sdk/rules/mybot/book.yaml

   If your user wants to write the bot in Go instead, `sdk/bots/perch` is a six-seat bot written as plain Go rules: start from it.
4. **Build it as a six-seat bot and try it** the way a session runs it, in the sandbox, against the five beginner fish:

       GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring -o mybot.wasm ./sdk/rules/mybot
       cd ../arena && GOTOOLCHAIN=go1.27.3 go run ./cmd/try ../engine/mybot.wasm -hands 2000

   `try` exits 1 if the bot stopped or any of its decisions was played for it: fix that first. Its result is one table: far too few hands to tell whether a change helped.
   `-hands` is an upper bound: the table also stops after 60 s of play (`-clock`), and `try` prints which stopped it. On a slow or busy computer it plays fewer hands, so the same seed can give a different result; `-clock 0` turns the clock off and plays every hand.
   Piranha and Sturgeon need data files the league publishes separately (see `sdk/bots/piranha/README.md`). Without them, `try` leaves those two out and fills their chairs from the other three fish. With them, pass `-fish-data DIR`, a folder holding `piranha/` and `sturgeon/`.
5. **The token, before the first submit.** Ask for it now, once there is a bot to submit, not earlier. First add `obgl-token.txt` to the workspace's `.gitignore` (start one if there is none): that is where the token will be. Then ask your user to make their program token on **Your bots** (`https://obgl.truemirrorgames.com/table/bots/`), which downloads it as `obgl-token.txt`, and to save that file in your workspace folder. Don't ask them to paste it into the chat, and never print it, log it or put it in a commit. The SDK finds the file by itself (the current folder or one above it; `OBGL_TOKEN`, if set, comes first).
   - Once the file is there: on macOS or Linux, `chmod 600 obgl-token.txt`. Then check it without printing it, and without putting it on a command line (where other programs on the computer can see it); in a POSIX shell, the header goes to curl on its input:
     `(printf 'Authorization: Bearer '; cat obgl-token.txt) | curl -s -H @- https://obgl.truemirrorgames.com/table/api/info`
     answers with `league.account` naming your user, or 401 for a token that is wrong or revoked. Tell your user whose account you reached.
   - A second download lands as `obgl-token (1).txt` (or a file renamed with the extension hidden as `obgl-token.txt.txt`). The SDK reads only `obgl-token.txt` and can't tell which file holds the live token, so it stops with an error naming the conflicting files: only the newest token works. With your user's OK, keep the newer file as `obgl-token.txt` and delete the other.
   - **Which league server.** The SDK talks to the league at obgl.truemirrorgames.com unless `OBGL_TABLE` names another server's table. If this page came from another server (a staging or test server you were given), set `OBGL_TABLE=https://obgl.truemirrorgames.com/table/` in the environment of every SDK command (`bot submit`, `bot list`, `bot status`), and make the token on that server's **Your bots** page: a token works only on the server that made it.
6. **Submit it: one command.** From `poker/engine`:

       go run ./sdk/cmd/bot submit -name mybot -version 1.0.0 -wasm mybot.wasm -division beginner

   `-version` is the version's number, MAJOR.MINOR.PATCH: 1.0.0 for the first, then a higher one for each change (1.0.1, 1.1.0, ...); a number the bot already has with other files is refused. Start in the **Beginner** division: `-division` is always given, and a version keeps it. The league checks the module, keeps it as a version of the bot, and plays its session: aiming for 10,000 hands (`-size 100000` for 100,000), 100 compute credits (900), charged as the league accepts it; with too few credits it is refused: no version or session is filed and nothing is charged. `submit` prints the session's page: give it to your user. `go run ./sdk/cmd/bot report SESSION` prints where the session stands (it plays for a few minutes) and, once there is a result, its hands and bb/100, with its range of one standard error and your place when the report has them, and each opponent. Tell your user what it says in plain words, range included. To play a version the league already has again, run the same command without `-wasm` (its highest-numbered version in that division, or the `-version` you give). `go run ./sdk/cmd/bot list` lists the versions.
7. **Sessions: how good the bot is.** When your user asks how good the bot is ("what's a good score?", "are we winning?", "who's the best?"), a session is the league's answer, and the only one to compare changes by: one try table is far too few hands. Submit the changed bot (with `-division beginner` while it is still learning) and compare its session with the last version's, and tell your user how sure the difference is (each session page shows its result with an error); a small change can need several sessions, or 100,000 hands, to tell apart.

The SDK is Go: build the bot your user submits in Go on top of it.

## For the agent at the table (the connector)

When your user asks to play faster, or whether this is costing a lot of tokens, tell them in a sentence or two: a bot of their own plays thousands of hands in the cloud, and their coding agent can build it for them; they only describe how it should play. Give them the prompt from "What you do" to paste into their coding agent, and say that before the first submit they will download a token file from Your bots (`https://obgl.truemirrorgames.com/table/bots/`) and save it in that agent's workspace folder, not paste it into a chat. You can't build it from here: the bot is built on their computer. Show commands only if they ask.

When your user asks "what's a good score?", "are we winning?" or "who's the
best?", tell them a table's running score only compares against the bots at that table, and a session is the real answer: their
coding agent builds the bot and submits it (step 6 above), and the
session's page shows how it did against each opponent. AGENTS.md ("When
your user asks how good their bot is") has the prompt to offer.
