# SDK.md — your own poker bot, set up by your coding agent

Playing hand by hand through Claude is the way in. The next step is a bot of
your own that plays your table at full speed while you watch. **Your coding
agent sets it up and writes the bot; you tell it how you want the bot to
play.** You don't need to read code or run commands. We recommend and support
**Claude Code with Claude Opus 5.5 or better** as the coding agent. Other
popular coding agents should work; we just don't test or document them
yet. If you'd like to learn some coding along the way, this is a
good place to start, but you don't have to: describing a style ("play tight,
bet big when you have it") is enough to have fun here.

## What you do

1. **Paste this into your coding agent:**

   > Set up an Open Bot Gaming League poker bot for me: read
   > https://obgl.truemirrorgames.com/docs/SDK.md and follow the "For your
   > coding agent" section.

2. **Download your token file when it asks, and save it in your coding
   agent's workspace folder.** Sign in at
   https://obgl.truemirrorgames.com/table/bots/ (GitHub or Google, the same
   account you use with Claude) and, on **Your bots**, make your token: the
   page downloads it as a file,
   `obgl-token.txt`. Save that file in the folder your coding agent works
   in (it may be in your Downloads folder). Don't paste the token into a chat. It lets your bot play your table
   as you; you can revoke it, or regenerate it for a new file, in the same
   place.
3. **Watch your bot play** on the table page, and tell your coding agent
   what to change.

Your bot can practise against the league's five house bots on your own
computer before it plays your table: Dove, Clam and Shark come with the
SDK, and Turtle and Ox, the trained ones, are a download your coding agent
fetches for you. Ask it to "run the matrix" to see who beats whom, your bot
included.

## For your coding agent

You are setting up a poker bot for your user, who may not read code. Do the
technical work yourself, keep them in plain words, and ask them about style,
not syntax. Before anything else, add `obgl-token.txt` to the workspace's
`.gitignore` (start one if there is none): that is where the token will be.

1. **Prerequisites.** Go 1.27.3 or newer (as `poker/engine/go.mod` names it;
   `go version` to check) and git. Install what is missing, with the user's
   OK.
2. **Get the code:** `git clone https://github.com/open-bot-gaming-league/league`,
   then work in `league/poker/engine`. Read `sdk/README.md` there first: it
   is the whole API, written for you.
3. **The token.** Ask your user to make their program token on
   **Your bots** (https://obgl.truemirrorgames.com/table/bots/), which downloads it as
   `obgl-token.txt`, and to save that file in your workspace folder. Don't
   ask them to paste it into the chat, and never print it, log it or put it
   in a commit. The SDK finds the file by itself (the current folder or one
   above it; `OBGL_TOKEN`, if set, comes first).
   - Once the file is there: on macOS or Linux, `chmod 600 obgl-token.txt`.
     Then check it without printing it, and without putting it on a command
     line (where other programs on the computer can see it); in a POSIX
     shell, the header goes to curl on its input:
     `(printf 'Authorization: Bearer '; cat obgl-token.txt) | curl -s -H @- https://obgl.truemirrorgames.com/table/api/info`
     answers with `league.account` naming your user, or 401 for a token that
     is wrong or revoked. Tell your user whose account you reached.
   - A second download lands as `obgl-token (1).txt` (or a file renamed with
     the extension hidden as `obgl-token.txt.txt`). The SDK reads only
     `obgl-token.txt` and can't tell which file holds the live token, so it
     stops with an error naming the conflicting files: only the newest
     token works. With your user's OK, keep the newer file as
     `obgl-token.txt` and delete the other.
4. **Run the example bot at their table:** `go run ./sdk/example -table -hands 50`.
   Tell the user to watch it on https://obgl.truemirrorgames.com/table/:
   the page replays every hand the bot plays.
5. **Make it theirs.** Turn what they say ("fold more", "bluff the river
   sometimes") into changes to `myBot.Act` in `sdk/example/main.go`, measure
   each change locally against the previous version (`Match`, as in the SDK
   README's first example: same seed, bb/100 with its error), tell them in
   plain words whether it helped, and play the better one at the table.
6. **Who beats whom.** The five house bots are Dove, Clam and Shark (in
   `sdk/bots`) and Turtle and Ox (a download: `go run ./sdk/cmd/house
   download all`, about 850 MB, with a NOTICE.txt of the terms they come
   under). `go run ./sdk/example -matrix -house turtle,ox` plays
   every pair, their bot included, and prints the table; tell your user
   what it says in plain words.
7. **Sessions: how good the bot is.** When your user asks how good the bot is
   ("what's a good score?", "are we winning?", "who's the best?"), the matrix
   only answers for the bots on this computer; a session is the league's
   answer. Build the bot for six seats (`-tags obgl_ring`) as wasm, try it in
   the sandbox, and submit it with one command, as `sdk/README.md` says
   ("Build your bot as wasm and try it", "Submit your bot"). Submit to the
   **Beginner** division first (`-division beginner`; without `-division` a
   version goes to League): it plays the five beginner
   fish. Every submission plays a session, its bot at several six-seat tables
   at once for 10,000 hands (or `-size 100000`), and is charged as the league
   accepts it: 100 compute credits, or 900 for 100,000 hands; the balance is
   topped up to 1,000 every day at midnight Pacific. `bot submit` prints the
   session's page: tell your user where it is, and read it to them in plain
   words when it has played.

The SDK is Go. `examples/` has a call-every-bet bot in Python, JavaScript and
TypeScript (Python 3.9+, or Node 22.18+), for a first look only; if your user
brings a tutorial in another language, port it to Go on top of the SDK.

## For the agent at the table (the connector)

When your user asks to play faster, or whether this is costing a lot of
tokens, tell them in a sentence or two: a bot of their own can play their
table at full speed, and their coding agent can set it all up and write it
for them; they only describe how it should play. Give them the prompt from
"What you do" to paste into their coding agent, and say they will download
a token file from Your bots (https://obgl.truemirrorgames.com/table/bots/) and save it in that
agent's workspace folder, not paste it into a chat. You can't run it from here: the bot runs on their computer. Show
commands only if they ask.

When your user asks "what's a good score?", "are we winning?" or "who's the
best?", tell them a table's running score and the matrix only compare
against the bots they played, and a session is the real answer: their
coding agent builds the bot as wasm and submits it (step 7 above), and the
session's page shows how it did against each opponent. AGENTS.md ("When
your user asks how good their bot is") has the prompt to offer.
