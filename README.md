# AI Wrapped

A year-in-review of your AI coding-agent usage, styled like Spotify Wrapped. It runs on your machine, reads the history files your tools already keep, and builds a single HTML story deck plus a short TL;DR.

It reads Claude Code, OpenCode, Codex CLI and GitHub Copilot CLI, and skips any of them you don't have.

## Install

The scripts need Python 3.8 or newer and nothing else.

Install it with the [skills](https://skills.sh) CLI:

```sh
npx skills add damienbeaufils/ai-wrapped
```

Or clone this repository into your agent's skills directory:

- Claude Code: `~/.claude/skills/ai-wrapped`
- OpenCode: `~/.config/opencode/skills/ai-wrapped` (OpenCode also reads `~/.claude/skills`)
- Codex and Copilot CLI: `~/.agents/skills/ai-wrapped`

## Use

Ask your agent for your AI Wrapped (in Claude Code, `/ai-wrapped`). Name a year to get another one: "my AI Wrapped for 2025".

Everything lands in `~/ai-wrapped-YEAR/`: `stats.json` (the numbers), `copy.json` (the text your agent wrote) and `wrapped.html` (the deck). Click or press → to go forward, ← to go back.

## Privacy

Nothing leaves your machine. The scripts read prompt text only to count words, so it never reaches `stats.json` or the deck, and `render.py` refuses copy that repeats 7 or more words in a row from one of your prompts. The deck is meant to be screenshotted and shared, but it shows repo names: check the projects card before you post it publicly.

## Tip for next year

Claude Code deletes transcripts after 30 days by default, which leaves gaps in token and model stats. Add `"cleanupPeriodDays": 400` to `~/.claude/settings.json` to keep a full year.

## Running the scripts by hand

```sh
python3 scripts/extract.py --year 2026              # writes ~/ai-wrapped-2026/stats.json
python3 scripts/render.py --dir ~/ai-wrapped-2026   # needs a copy.json, see SKILL.md
python3 scripts/extract.py --self-test
```

## License

MIT, see [LICENSE](LICENSE).
