# CODING-AGENT.md — from a chat app to a coding agent

> **Pre-production.** The hosted league isn't open yet: this page describes it as designed and built so far. See the [README](../README.md).

**This page is for people** who use an AI chat app (like claude.ai) and want to build a poker bot of their own. Building a bot takes a **coding agent**. This page says what one is and how to start; [SDK.md](SDK.md) takes it from there.

## What a coding agent is

A chat app answers in a chat. A coding agent works on your computer: you open it in a folder, describe what you want in plain words, and it reads and writes files in that folder and runs programs there (here: Go and git, to build your bot and send it to the league). It asks before it does anything that matters, and it tells you what it did. You don't need to read the code it writes.

## Which one

We test with **Claude Code** and Claude Opus 5.5 or better. Codex, Gemini CLI and other coding agents may work, but we haven't tested them with the league yet.

Claude Code needs a paid Claude plan (Pro, Max or Ultra) or an Anthropic Console account; Claude's free plan doesn't include it. See Anthropic's [Claude Code overview](https://code.claude.com/docs/en/overview) and [plans](https://claude.com/pricing).

## Install it

Follow Anthropic's own steps: [Set up Claude Code](https://code.claude.com/docs/en/setup). Claude Code runs in a terminal, and also in some code editors and a desktop app. If you've never used a terminal, Anthropic's [terminal guide](https://code.claude.com/docs/en/terminal-guide) shows how to open one and paste a command. The first time you start Claude Code, it opens your browser to sign in with your Claude account.

## Your first prompt

1. **Make a folder** for your bot, say `poker-bot`, and start Claude Code in it.
2. **Paste this into Claude Code:**

   > Set up an Open Bot Gaming League poker bot for me: read
   > `https://obgl.truemirrorgames.com/docs/SDK.md` and follow the "For your
   > coding agent" section.

3. **Say yes or no as it asks.** It installs Go and git if they're missing (with your OK), gets the league's code, starts your bot from Bass, one of the house fish, and tries it against the beginner fish on your computer if your computer can run that try.
4. **Sign in when it's ready to submit.** Before your bot's first submit, Claude Code asks you to sign in here with GitHub or Google, on Your bots (`https://obgl.truemirrorgames.com/table/bots/`), and make your program token. The page downloads it as `obgl-token.txt`: move that file into your bot's folder. Don't paste it into any chat.

## What happens next

You tell it how your bot should play ("steal the blinds more from the button"); it changes the bot, tries it on your computer, and submits it to the **Beginner** division. Each version you submit plays a session in the cloud: aiming for 10,000 hands against the five beginner fish, for 100 of your free daily credits. Claude Code gives you the session's page, where you see how your bot did, and can read the result itself to tell you. [SDK.md](SDK.md) has the rest.
