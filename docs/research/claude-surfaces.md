# Claude surfaces for an unattended daily pipeline

Accessed: 2026-11-28. Host: macOS 26.5, MacBook Pro M4 Pro (travels), Claude Code CLI 2.1.332, claude.ai login ("Claude Ultra account"), no `ANTHROPIC_API_KEY`. Claude Desktop 7.37095.0 is installed.

Labels: **[verified]** means I ran it on this Mac today. **[documented]** means an official page says it, linked inline. **[inference]** means I reasoned it out and have not tested it.

## Recommendation

1. **Scheduler: a launchd LaunchAgent with `StartCalendarInterval`.** Build this one fully. It is the only option that runs without an app open, reads local files, and catches up after sleep (one coalesced run on wake). Desktop scheduled tasks are the fallback, but they need the app running. Cloud scheduled tasks can't read local files.
2. **Generation: `claude -p` using the existing claude.ai subscription login.** Use `--output-format json --json-schema`, `--model sonnet` (or `haiku` for cheap steps), `--max-turns`, `--tools` and `--allowedTools` limited to what the step needs, `--permission-prompts none`, and `--no-session-persistence`. Pass `--strict-mcp-config` unless a step needs connectors. The weak spot is the login's lifetime (see section 1).
3. **Consumer (primary: Desktop and Cowork):** a **Cowork project** that attaches the `rm-daily` output folder, with a project Instruction to read `current-context.md` first (section 5). That needs no install and no config edit. Add a local `uv` stdio MCP server in `claude_desktop_config.json` only if Desktop *chat* also has to read the folder.
4. **Sources:** Gmail works in `-p` now. **Google Calendar shows `needs-auth` and has no tools in `-p`, so reconnect it at claude.ai/customize/connectors.**
5. **Hook, for Claude Code sessions only:** a project-level SessionStart hook that prints a compact `current-context.md`. The exact config is in section 4.

## 1. Headless `claude -p`

| Need | Flag | Status |
|---|---|---|
| JSON result with usage and cost | `--output-format json` (`result`, `session_id`, `usage`, `total_cost_usd`, `modelUsage`) | [verified] |
| Event stream | `--output-format stream-json --verbose`. The `system/init` event lists `mcp_servers` with a status for each | [verified] |
| Structured output | `--json-schema '<schema>'`. The parsed object is in `structured_output`. The field is absent if the run fails, so check for it | [verified]: returned `{"color":"blue"}` |
| Tools and permissions | `--tools "Read"` (which tools exist), `--allowedTools "Read,Bash(git log *)"` (which run without asking), `--permission-mode dontAsk\|acceptEdits\|auto`, `--permission-prompts none` (deny anything that would prompt). With no mode set, `-p` starts in Manual mode on v2.1.302+ | [documented] [headless](https://code.claude.com/docs/en/headless) |
| MCP | `--mcp-config <file-or-json>` and `--strict-mcp-config` | [verified]: `--strict-mcp-config` also removes the claude.ai connectors (`mcp_servers: []`) |
| Model and limits | `--model sonnet\|haiku\|opus`, `--max-turns N` (works, although `--help` doesn't list it), `--max-budget-usd`, `--fallback-model` | [verified] model and max-turns |
| Prompt additions | `--append-system-prompt`, `--append-system-prompt-file` | [documented] |
| Images | The Read tool can open a PNG in `-p` | [verified]: Haiku read a 32x32 PNG and answered "blue" in 4 turns, $0.0018 estimated |
| Stdin | Piped text is read and capped at 10 MB. I found no documentation for piping image bytes, so pass a file path for the Read tool instead | [documented] / not tested |
| `--bare` | Skips hooks, CLAUDE.md, and MCP, but **never reads OAuth or the Keychain**. It needs `ANTHROPIC_API_KEY`, so it doesn't fit this setup | [documented] [headless](https://code.claude.com/docs/en/headless#start-faster-with-bare-mode) |

**Billing.** `claude -p` with a claude.ai login draws on the subscription's usage limits, which are shared with claude.ai chat (5-hour and weekly windows). It doesn't use API credits unless `ANTHROPIC_API_KEY` is set ([support 11145838](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-or-max-plan), [authentication precedence](https://code.claude.com/docs/en/authentication#authentication-precedence)). [verified] `apiKeySource: "none"`. `total_cost_usd` is a client-side list-price estimate (`costBasis: "list"`), not a charge. The default model here is Opus 5.5, and a one-turn run cost an estimated $0.19, so set `--model` explicitly.

**Unattended auth, which is the main risk.**
- On macOS, credentials live in the Keychain, with a fallback to `~/.claude/.credentials.json` when the Keychain rejects a write ([authentication](https://code.claude.com/docs/en/authentication#credential-management)). [documented]
- **The login has a fixed end date, and using Claude Code doesn't extend it.** `claude auth status --text` shows `Sign-in ends: between 2026-12-05 and 2026-12-08` [verified]. After that, runs fail with "Login expired" until someone runs `/login` again. For text output, `-p` prints a warning to stderr once fewer than 10 days remain. The JSON result also carries `credential_expires_at` [verified], so the pipeline should watch that field and alert.
- `claude setup-token` creates a 1-year `CLAUDE_CODE_OAUTH_TOKEN` that bills the subscription, but **it can't fetch claude.ai connectors** ([authentication](https://code.claude.com/docs/en/authentication#generate-a-long-lived-token), [mcp](https://code.claude.com/docs/en/mcp)). [documented]
- Keychain access from a LaunchAgent: a LaunchAgent runs in the logged-in user's GUI session, where the login keychain is normally unlocked, so it should work. [inference, not tested] It won't run before login after a reboot. To test without a recurring schedule, load a one-off agent once with `launchctl bootstrap gui/$(id -u) <plist>` and check its log for `apiKeySource` and `is_error`.

## 2. claude.ai connectors inside `claude -p`

[verified] I ran `claude -p "List the names of MCP tools ... Calendar or Microsoft_365. Do not call any tools." --output-format json --max-turns 1`:
- exit 0, `subtype: success`, `num_turns: 1`, `is_error: false`, `permission_denials: []`
- model `claude-opus-5-5`, input 2, cache_creation 19,353, cache_read 11,837, output 1,484 tokens, `total_cost_usd` 0.187 (estimate)
- The result listed 50 `mcp__claude_ai_Microsoft_365__*` tools, including `outlook_calendar_search`. **No Google Calendar tools were listed.**
- The `system/init` statuses from a separate Haiku run were: Claude Docs, Microsoft 365, Spotify, Google Drive, and Gmail `connected`, and **Google Calendar `needs-auth`**. (The local GitHub and Playwright plugin servers showed `failed`.)

**The two sources the pipeline needs, checked in a second Haiku run's `system/init` tool list [verified]:**
- **Gmail: `connected`, 31 tools exposed.** They include read tools (`search_threads`, `get_thread`, `get_message`, `list_labels`) and write tools (`send_message`, `reply`, `forward`, `trash_*`, `create_draft`). The pipeline should allow only the read tools: `--allowedTools "mcp__claude_ai_Gmail__search_threads,mcp__claude_ai_Gmail__get_thread,mcp__claude_ai_Gmail__get_message"`. Adding `--disallowedTools` for the write tools is a cheap extra guard.
- **Google Calendar: `needs-auth`, zero tools exposed in `-p`.** Even `authenticate` is missing headless. **You need to reconnect it at claude.ai/customize/connectors** (Disconnect, then Connect) and then re-run the check. If it stays broken, Microsoft 365 `outlook_calendar_search` works now, but only if your calendar lives there.

So connectors do load in `-p`, because Claude Code fetches them when the claude.ai login is the active credential ([mcp: How connectors reach Claude Code](https://code.claude.com/docs/en/mcp)). Google Calendar has to be reconnected at claude.ai/customize/connectors. The docs say it can't be authorized locally from Claude Code ("Anthropic-hosted ... doesn't support local OAuth"). Connectors disappear under `--strict-mcp-config` [verified], with `ENABLE_CLAUDEAI_MCP_SERVERS=false` [documented], and with `setup-token` or API-key auth [documented]. Connector tools that need permission must be in `--allowedTools`, or `-p` denies them. Tools an organization sets to `ask` are always denied in `-p`.

## 3. Scheduling options

| Option | Runs on | Needs Mac awake | Needs app or session open | Local files | Missed run |
|---|---|---|---|---|---|
| `/loop` and session cron ([scheduled-tasks](https://code.claude.com/docs/en/scheduled-tasks)) | this Mac | yes | yes, an open CLI session; recurring tasks expire after 30 days | yes | no catch-up |
| Desktop local scheduled task ([desktop-scheduled-tasks](https://code.claude.com/docs/en/desktop-scheduled-tasks)) | this Mac | yes ("closing the lid still puts it to sleep") | Desktop app running | yes | one catch-up run on app start or wake for the latest miss within 7 days |
| Cloud scheduled task, formerly routines ([routines](https://code.claude.com/docs/en/routines)) | Anthropic cloud | no | no | **no**, only a fresh clone of a GitHub repo | not applicable; minimum interval 1 h; counts against subscription usage |
| Cowork scheduled tasks ([support 13345190](https://support.claude.com/en/articles/13345190-get-started-with-claude-cowork)) | Anthropic cloud | no | no, but local folders are reachable only while Desktop is open and connected | only connected folders, and only with the app open | not documented |
| **launchd LaunchAgent, `StartCalendarInterval`** | this Mac | no catch-up only if the Mac is **off** | none | yes | **runs on wake**; several missed intervals are coalesced into one run |

Apple: "if the computer is asleep when the job should have run, your job will run when the computer wakes up. However, if the machine is off ... the job does not execute until the next designated time" ([Apple, Scheduling Timed Jobs](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html)). The local `man launchd.plist` adds: "If multiple intervals transpire before the computer is woken, those events will be coalesced into one event upon wake from sleep." [verified locally]

`pmset schedule wake` / `pmset repeat wakeorpoweron` needs root, which is outside your no-sudo rule. On a closed laptop it also gives an unreliable dark wake. Skip it. Treat run-on-wake as the design and make the pipeline idempotent per date: skip if today's output exists, and use the date of the run, not the scheduled time.

## 4. Hooks: inject `current-context.md`

[documented] [hooks](https://code.claude.com/docs/en/hooks):
- SessionStart matchers are `startup`, `resume`, `clear`, `compact`, and `fork`. The hook runs again on resume.
- On exit 0, **plain stdout is added as context** for SessionStart and UserPromptSubmit. The JSON form is `{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"..."}}`.
- Each `additionalContext` string is capped at **10,000 characters**. Over the cap, Claude gets a file path plus a 2,000-character preview. Write factual statements, not commands, because imperative text can trip prompt-injection defenses.
- UserPromptSubmit has no matcher. It fires on every prompt with a 30 s default timeout. It isn't needed here.

Config to use, in `~/rm-daily/.claude/settings.json` (project scope; nothing changed in `~/.claude`):

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume|clear|compact",
        "hooks": [
          {
            "type": "command",
            "command": "f=\"$CLAUDE_PROJECT_DIR/memory/current-context.md\"; [ -f \"$f\" ] && head -c 9000 \"$f\"; exit 0",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Notes: keep the file under about 9 KB so it never hits the 10,000-character cap. To apply the hook in every project, the same block would go in `~/.claude/settings.json` with an absolute path. That is your call; I made no change there. `claude -p` runs also fire this hook (`--bare` would skip it but can't use OAuth), so pipeline calls should run from a directory without it, or pass `--setting-sources user`.

## 5. Claude Desktop and Cowork, the primary consumer surface

**Local state [verified, read-only]:** `/Applications/Claude.app` is version 7.37095.0. `~/Library/Application Support/Claude/claude_desktop_config.json` exists (mode 0600). Its top-level keys are only `coworkUserFilesPath` and `preferences`, so **no `mcpServers` are configured** and there is no `Claude Extensions` folder. Preference key names (I didn't read the values) include `coworkScheduledTasksEnabled`, `ccdScheduledTasksEnabled`, `keepAwakeEnabled`, `localAgentModeTrustedFolders`, and `remoteSessionFolderGrants`. `~/Library/Logs/Claude/` holds `cowork_vm_*.log`, which suggests a local Cowork VM mode exists on this Mac. uv is at `/opt/homebrew/bin/uv` (0.12.11).

**Option A, recommended: a Cowork project with the rm-daily output folder attached.** [documented] [Cowork projects](https://claude.com/docs/cowork/guide/projects)
- A Cowork project holds folders ("one or more local folders Claude can read and write"), standing **Instructions**, links, linked claude.ai projects, and its own memory. "Projects live on your computer. They aren't synced to the cloud."
- To set it up: Projects, then **+**, then **Use an existing folder**, pick `rm-daily/` (or its output subfolder), and add an Instruction such as "At the start of each session, read `current-context.md` in the project folder." Attached folders are mounted, so Claude reads the files in place and sees the latest daily file. Files you drag in individually are copied instead. Each file can be up to 50 MB.
- Cowork **doesn't read `~/.claude`** (CLAUDE.md, skills, hooks), and the Code-CLI SessionStart hook doesn't apply there ([Cowork overview](https://claude.com/docs/cowork/overview)). The project Instruction is the supported way to load context. Whether Cowork reads a `CLAUDE.md` in the folder isn't documented.
- Runtime: "Claude's work runs on Anthropic's servers ... Local file access ... requires the Desktop app to be open and connected" ([support 13345190](https://support.claude.com/en/articles/13345190-get-started-with-claude-cowork)). There is also a "Cowork (local mode)" ([HIPAA page](https://claude.com/docs/cowork/hipaa-setup.md)), and the local VM logs fit that. Either way, **the Desktop app must be running for folder access.**
- Folders that are renamed or moved can be reconnected on macOS ([renamed folders](https://claude.com/docs/cowork/guide/renamed-folders.md)). A symlinked folder that points outside another mounted folder isn't mounted, so attach the real path.

**Option B: a local MCP server for Desktop chat (and Cowork).**
- In `claude_desktop_config.json` the format is `{"mcpServers": {"<name>": {"command": "<absolute path>", "args": [...], "env": {...}}}}`. Quit and restart Desktop fully afterwards. Logs go to `~/Library/Logs/Claude/mcp*.log`. Use absolute paths ([MCP: connect local servers](https://modelcontextprotocol.io/docs/2026-07-28/develop/connect-local-servers.md)). [documented]
- A Python stdio server through uv should work as a plain stdio command. Desktop doesn't inherit your shell PATH, so give the absolute uv path. [inference, not tested; I didn't edit the config]
  ```json
  {"mcpServers": {"rm-daily": {"command": "/opt/homebrew/bin/uv",
    "args": ["run", "--directory", "~/rm-daily", "python", "-m", "rm_daily.mcp_server"]}}}
  ```
  The same server could be read-only and expose `get_current_context` / `get_day(date)`. Adding the entry would mean merging it into the existing file (which holds `preferences`), not replacing the file.
- The packaged alternative is an MCPB desktop extension, installed from Settings > Extensions. Anthropic "strongly recommends" Node for these because Desktop bundles Node ([MCPB](https://claude.com/docs/connectors/building/mcpb.md)). A Python MCPB relies on the user's own runtime.
- Where local MCP servers load: for plugin-bundled local servers, Chat shows **Ignored** and Cowork shows "**Loads when the Cowork session runs on your computer**" ([plugin platform support](https://claude.com/docs/plugins/platform-support.md)). Servers in `claude_desktop_config.json` are documented for Desktop chat ([support 10949351](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop)). I found no documentation saying they also reach Cowork. Unverified.

**Desktop scheduled tasks exist in two kinds.** The **Code tab's local scheduled tasks** run on this Mac with folder access, only while the app is open and the Mac awake, with one catch-up run on wake ([desktop-scheduled-tasks](https://code.claude.com/docs/en/desktop-scheduled-tasks)). **Cowork scheduled tasks** "run in the cloud, so they don't need your computer to be awake or the desktop app open" ([support 13345190](https://support.claude.com/en/articles/13345190-get-started-with-claude-cowork)), which means they can reach local folders only while Desktop is connected. Neither beats launchd for generation, but both can read what launchd writes.

**Desktop Code tab:** local sessions read the folder directly and get connectors in-process. [documented]

**claude.ai web chat and claude.ai Projects:** no local-folder access. A claude.ai Project "Holds local folders: No" ([Cowork projects](https://claude.com/docs/cowork/guide/projects)). Your options are uploading, or Google Drive sync into Project knowledge (Google Docs, private projects only) ([support 10166901](https://support.claude.com/en/articles/10166901-using-the-google-drive-integration)). To reach web chat or mobile too, the pipeline would also have to write `current-context.md` to Drive. That is optional.

## 6. Local session records and exports

- `~/.claude/projects/<cwd-with-non-alphanumerics-as-dashes>/<session-id>.jsonl` is **documented as a location, but the entry format is "internal ... changes between versions"**. Default retention is 30 days (`cleanupPeriodDays`) ([sessions](https://code.claude.com/docs/en/sessions#where-transcripts-are-stored)). Supported alternatives are `/export`, `claude -p --resume <id> --output-format json "summarize ..."`, and the `transcript_path` field that hooks receive. A SessionEnd hook can archive each transcript.
- Least-risky way to read the previous day's sessions: read-only, select files by mtime, and parse defensively, keeping only `type` user/assistant text and skipping unknown shapes. Don't `--resume` real sessions, because that appends to them. If a summary from Claude is needed, `--resume <id> --fork-session` leaves the original untouched. [inference from docs]
- Local state [verified]: 7 project dirs before my test, now 6 again. Four hold `.jsonl` files (6 sessions in total). My test runs created one empty dir, which I removed.
- **claude.ai export:** Settings > Privacy > Export data, on web or Desktop. The emailed link expires after 24 h ([support 9450526](https://support.claude.com/en/articles/9450526-export-your-claude-data)). It's manual, so it doesn't fit a daily job.
- **ChatGPT export:** Settings > Data controls > Export. The ZIP contains `conversations.json` and an HTML viewer, can take up to 7 days to arrive, and the link expires after 24 h ([OpenAI 7260999](https://help.openai.com/en/articles/7260999-how-do-i-export-my-chatgpt-history-and-data)).

## Not verified

- Keychain access from a real LaunchAgent. No schedule was created.
- Behavior when the login expires mid-pipeline. The login ends 2026-12-05 to 2026-12-08, so you'll need to run `/login` before then.
- Piping image bytes on stdin.
- A `uv run` Python MCP server in `claude_desktop_config.json`. I didn't edit the config or restart Desktop.
- Whether `claude_desktop_config.json` servers reach Cowork sessions, and whether Cowork reads a `CLAUDE.md` in an attached folder.
- Google Calendar after you reconnect it.

Cost of the checks in this doc (client-side estimates, drawn from subscription usage): one Opus run $0.19 and four Haiku runs under $0.01 in total.
