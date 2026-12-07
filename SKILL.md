---
name: ai-wrapped
description: Use when the user asks for their AI Wrapped, a year-in-review or recap of how they used AI coding agents (Claude Code, OpenCode, Codex, Copilot CLI), or yearly stats on their prompts, tokens, models, projects and habits.
---

# AI Wrapped

A Spotify-Wrapped-style story deck of one year of AI coding-agent usage, built from local data only. The bundled scripts do all the counting. Your job is the voice: short copy written from the numbers.

## Steps

`SKILL_DIR` is the folder holding this file. The scripts need any Python 3.8+ (`python3`, `/usr/bin/python3`). The year defaults to the current one; pass `--year` if the user names another. Output goes to `~/ai-wrapped-YEAR/`.

1. **Extract.** Run `python3 SKILL_DIR/scripts/extract.py --year YEAR`. It reads every supported tool it finds and writes `stats.json`. It takes seconds, not minutes.
   - If it crashes or a tool you know is installed shows no data, a format has changed: read `SKILL_DIR/references/sources.md`, patch `extract.py`, and run `python3 SKILL_DIR/scripts/extract.py --self-test` before running it again.
2. **Read `stats.json`** (`combined`, `per_tool`, `tool_split`, `personality`, `coverage`, `definitions`). It is your only source for the copy: `definitions` says what each number counts. Do not open transcripts, history files or databases to find material.
3. **Write `~/ai-wrapped-YEAR/copy.json`**. Set `lang` to the language the user asked for, else `stats.json`'s `language` (`en` and `fr` get a fully translated deck):

   ```json
   {
     "lang": "en",
     "cards": {
       "hours": {"title": "Time well spent", "line": "412 hours. That's ten work weeks of pair programming."},
       "clock": {"line": "Most prompts land at 22:00. Your AI never sleeps either."}
     },
     "personality": {"why": "11 tool calls per prompt: you hand off the work and review the result."},
     "tldr": ["4,210 prompts over 187 active days", "Top model: claude-sonnet-4.5 (64% of responses)", "Personality: DNSX, The Midnight Orchestrator"]
   }
   ```

   - `cards` keys: intro, hours, prompts, models, projects, languages, tools, clock, days, sessions, words, lineup, tokens, personality, summary, notes. Each takes an optional `title` (max 48 chars) and `line` (max 140). A card you leave out keeps its built-in title. A card without data is skipped (`lineup` needs 2+ tools), so check the data before writing for it.
   - Write a `line` for at least 8 cards. Each one quotes a number from `stats.json`, or simple arithmetic on one (hours ÷ 40 = work weeks), with its unit (hours, prompts, % of responses, days), and teases a little, the way Wrapped does. Never estimate a number the data lacks.
   - When `coverage` shows gaps, a token, model or cost claim says it covers the data kept, and the `notes` line names the gap in plain words.
   - `tldr`: 3 to 5 bullets, max 140 chars each, holding the headline numbers and the personality.
   - The personality `code` and `name` are fixed by the script so teammates can compare. You may write `why` (max 220 chars).
4. **Render.** Run `python3 SKILL_DIR/scripts/render.py --dir ~/ai-wrapped-YEAR`. It checks the copy, builds the self-contained `wrapped.html`, opens it and prints the TL;DR.
   - If it prints `copy.json rejected`, fix each listed field and render again. A "quotes a prompt" rejection means a line repeats the user's own words: rewrite it from numbers.
5. **Reply** with the TL;DR as printed and the path to `wrapped.html`.

## Privacy

Everything stays on the machine: no network calls, no uploads, no installs. Prompt text never leaves the extract script; `stats.json` holds only counts, names of models, repos, tools and slash commands, and single words used in 3+ prompts. If the user asks for a quote of their own prompts, build the Wrapped anyway, take the humor from the counters and top words, and explain that the Wrapped is built to be shared and leaves prompt text out.
