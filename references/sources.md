# Data sources

Where each tool keeps its history and the traps in each format. Read this only to repair `scripts/extract.py` after a format change. Sample a few records of the changed source before patching. Field names drift between versions.

All timestamps are converted to local time. Open SQLite with `file:PATH?mode=ro`; `connect_ro()` falls back to a copy loaded into memory if the db is locked or has a WAL without its `-shm` file; the temp files are deleted before anything else runs.

## Claude Code (`$CLAUDE_CONFIG_DIR` or `~/.claude`)

| File | Use | Traps |
|---|---|---|
| `history.jsonl` | One line per typed prompt: `display`, `project` (path), `timestamp` (ms), `sessionId` | The only Claude Code source that covers the whole year. `display` holds `[Pasted text #N +M lines]` and `[Image #N]` placeholders. A `display` starting with `!` is a bash-mode shell command, not a prompt. `pastedContents` holds pasted text: never read it. `/clear` starts a new sessionId. |
| `projects/*/*.jsonl`, `projects/*/*/subagents/*.jsonl` | Transcripts. `type:"assistant"` lines: `message.model`, `message.usage`, `tool_use` blocks in `message.content` | Deleted after `cleanupPeriodDays` (default 30, counted from file modification time). One response spans several lines with the same `message.id`, and early lines carry partial `output_tokens`: keep the max of each field, deduped across all files (forked sessions repeat ids). Subagent lines carry the parent `sessionId`; older versions logged them in the main file with `isSidechain: true`. Skip model `<synthetic>`. `Skill` tool input: `input.skill`. Edit tools: `input.file_path`. |
| `cost-state` lines (same files) | Cumulative per process: `totalCostUSD`, `totalLinesAdded`, `totalLinesRemoved`, `startTime` | No `timestamp`: filter the year on `startTime`. A resumed session restarts at 0 with a new `startTime`: keep the last line per `(sessionId, startTime)` and sum them. |
| `stats-cache.json` | Written by `/stats`: `dailyActivity` (messages, sessions, tool calls), `dailyModelTokens` | Only used on days without transcripts. `dailyModelTokens` is input+output, with no cache split. `modelUsage` is all-time: never use it for a year. `lastComputedDate` can be later than the last `dailyActivity` day. |

## OpenCode (`$XDG_DATA_HOME/opencode` or `~/.local/share/opencode`)

- `opencode.db`: read only the `session`, `message` and `part` tables. Other tables (`account`, `control_account`, `session_share`) hold tokens and secrets.
  - `session`: `parent_id` set for subagent sessions; `summary_additions/deletions` diff the whole working tree, so pulls and branch switches count: not used. `session.model` is NULL or a JSON string: take the model from `message.data.modelID`.
  - `message.data`: `role`, `providerID`, `modelID`, `cost`, `tokens` (`input`, `output`, `reasoning`, `cache.read`, `cache.write`), `time.created`.
  - `part.data`: `type` = `text` (with `synthetic` or `ignored` flags for injected text), `tool` (`tool`, `state.input`), `subtask` (`command`), `compaction`, `patch`, `step-finish`. Pull fields with `json_extract` in SQL: tool outputs can be megabytes.
  - A prompt is a user message in a root session with a non-synthetic, non-ignored text part, or a `subtask` part. Commands that are not subtasks arrive as expanded template text.
  - The `github-copilot` provider reports `cost` 0.
- `storage/` (older versions): `session/<projectID>/<id>.json`, `message/<sessionID>/<id>.json`, `part/<messageID>/<id>.json`, camelCase fields (`parentID`, `time.created`, `summary.additions`). Dedupe against the db by session id.

## Codex CLI (`$CODEX_HOME` or `~/.codex`)

- `sessions/YYYY/MM/DD/rollout-*.jsonl` (or `.jsonl.zst`, readable only with Python 3.14+ `compression.zstd`; older versions skip them and the count shows in coverage).
- `session_meta.payload`: `id`, `cwd`. `turn_context.payload.model`.
- `event_msg` with `payload.type`: `user_message` is a typed prompt (other user-role items are injected AGENTS.md and environment text). `token_count.info.total_token_usage` is cumulative and each event is written twice: keep the last per file, minus the last total before the year for a rollout open over New Year's Day. Its `input_tokens` already includes `cached_input_tokens`.
- `response_item` with `payload.type` `function_call` or `custom_tool_call` (`name`). `apply_patch` lists `*** Add File:` / `*** Update File:` paths, in `input` for a `custom_tool_call` and inside the JSON string `arguments` for a `function_call`.

## GitHub Copilot CLI (`~/.copilot/session-state/`)

- Newer versions: `<session-id>/events.jsonl`; older ones: `<uuid>.jsonl`. The script reads only `user.message` events (`data.content`, `timestamp`) because no real sample was available when it was written. Sample an `events.jsonl` before adding models or tools. `~/.copilot/logs` is process logging, not usage.
