# rm-daily — Plan

Pilot: daily loop (briefing, morning workbook, evening workbook) → reMarkable Paper Pro → handwriting ingestion → structured memory → next generation.

## User decisions (2026-11-28)
- Primary consumer surface: **Claude Desktop / Cowork** (Claude Code also supported as a secondary consumer).
- Generation/extraction backend: **headless `claude -p` on the claude.ai subscription**. No API key. No paid API without asking.
- Sources first: **Google Calendar, Gmail, local Claude Code sessions**.
- Host: **this MacBook Pro**, America/Denver, morning 07:00, evening 20:30. Runs only while awake; catch up on wake.

## Phases / status
| # | Phase | Status |
|---|-------|--------|
| 0 | Environment discovery | done |
| 1 | Feasibility research | done (docs/research) |
| 2 | Core: config, SQLite store, CLI, dashboard | done |
| 3 | Sources | done; Google Calendar blocked on re-auth |
| 4 | Composer + three artifacts | done |
| 5 | Renderer, manifests, previews | done; design choice pending |
| 6 | reMarkable adapter + ingestion | built, fixture-tested; live test blocked on pairing |
| 7 | Memory exports + consumers | built; Cowork setup needs Luis |
| 8 | launchd scheduler | built; launchd env verified; install after round trip |
| 9 | Tests + real round trip | 16 tests pass; round trip blocked on pairing |
| 10 | Architecture note + backlog | todo |

## Open user actions
- Pair reMarkable (one-time code) — requested once adapter is ready.
- Possibly re-authenticate Google Calendar connector.
- Choose design direction from previews.
