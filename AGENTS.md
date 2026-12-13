# AGENTS.md

Movie-library app: FastAPI + SQLite backend, vanilla-JS SPA in `static/` (no build
step), optional TMDB auto-fill, optional LLM-powered suggestions (`llm.py`).
Cloned from the game-library pattern — keep the two in spirit, not in code.
All commands run from the repo root.

## Running & restarting

- Server: `.venv/bin/uvicorn main:app --port 8001 --host "$(tailscale ip -4)"`
  — always use `.venv` (system python has none of the deps).
  The `--host` binds the **tailnet interface only**: reachable from tailnet
  devices at `http://<tailnet-ip>:8001`, **not** from localhost or the LAN.
  If Tailscale is down, `tailscale ip -4` fails and the server won't bind —
  fall back to `--host 127.0.0.1` for local-only work.
- **Port 8001** — the sibling game-library app holds 8000. An instance may
  already be running in the background; check first (`pgrep -af uvicorn`,
  `curl -s "http://<host>:8001/api/movies"`); never start a second one.
- Backend changes need a restart — no auto-reload unless you pass `--reload`.
- `.env` is read **at import time** (module-level constants in `tmdb.py` and
  `llm.py`), so credential/config changes also require a restart.
- `static/` changes need no build or restart — just refresh the browser.

## Data & secrets

- `movies.db` is the user's **real, live library** — never delete rows or the
  file without explicit instruction. For testing: create → verify → delete only
  your own test rows.
- `.env` holds real credentials (gitignored) — never read, print, or commit it.
  `.env.example` is safe.
- If this repo is ever made public: assume everything committed is visible to
  the world.

## API contract quirks

- `PUT /api/movies/{id}` is a partial update (`exclude_unset=True`): omitted
  fields stay unchanged, explicitly-sent `null` clears the value — except
  `status`, which cannot be cleared (422: the column is NOT NULL).
- Graceful degradation without a TMDB key is **intended**, not a bug:
  `/api/search` → `{"configured": false, "results": []}`,
  `/api/suggestions` → an `unconfigured` SSE event,
  `/api/movie-details/{id}` → 503.
- Adding a movie field means touching **4+ places**: `MovieIn` + `MovieUpdate`
  (`main.py`), `db.EDITABLE` (`db.py`), and the form/payload/prefill
  (`static/index.html`, `static/app.js`).
- Backend validation limits (title ≤300, genre/director ≤200, year 1900–2100,
  rating 1–10) are mirrored by clamping in `prefillForm` (`static/app.js`) —
  keep the two in sync. `poster` works differently: its format is enforced
  server-side (`SAFE_POSTER`, in both the Pydantic models and the proxy),
  never clamped client-side.
- `POST /api/suggestions` is **slow by design** (LLM agent loop, typically
  1–3 min) and streams **Server-Sent Events** (`text/event-stream`), one
  `data: {json}` line per event: `start`, `phase` (exploring/picking/
  repairing/budget/enriching), `search` + `search_result` (per TMDB query,
  with match count and top titles), `done` (final suggestions), plus
  `unconfigured` (no TMDB key) and `error` (LLM unreachable / unusable
  output) — there are no HTTP 5xxs from this endpoint; failures are `error`
  events. `llm.stream_suggestions` is an async generator: client disconnect
  cancels the agent run mid-call, so **never swallow `asyncio.CancelledError`**
  around it (it's a `BaseException`, and the endpoint only catches `LlmError`).
  Library **notes are never included** in the LLM prompt — keep it that way.
- The suggestions frontend reads the SSE stream with `fetch` +
  `ReadableStream` — deliberately **not** `EventSource` (GET-only, and its
  auto-reconnect would silently re-run the agent). Keep it that way.

## TMDB quirks

- Auth is the v3 API key as an `api_key` query param — no OAuth (unlike IGDB).
- **`/search/movie` matches TITLES only** — not plots, moods, or "movies
  like X" (verified: descriptive queries → 0 results, `time travel` → 8).
  game-library's IGDB `search` endpoint matches storylines too, which is why
  the original agent prompt worked there. Keep `llm.py`'s tool description /
  system prompt steering the model to short title-like queries, and keep the
  empty-result retry hint in `_tmdb_search_sync`.
- **Description-style search goes through keywords**: `tmdb.find_keyword`
  (`/search/keyword` — the vocabulary is partly user-generated, so spam
  entries with commas/50+ chars are filtered; exact match wins) +
  `tmdb.discover_by_keyword` (`/discover/movie?with_keywords=<id>` with
  vote filters — unfiltered, discover buries good films under one-offs).
  `tmdb.recommendations` (`/movie/{id}/recommendations`) is the good
  "similar to X"; `/similar` is keyword-overlap junk — don't use it. The
  agent exposes these as `tmdb_theme` / `tmdb_recommendations` tools; both
  reuse the `search`/`search_result` SSE events with composed labels
  ("theme: …", "more like: …"), so the frontend needs no changes.
- **Search results carry genre *ids*, not names, and no director.** Genre names
  for search results come from the static `GENRES` map in `tmdb.py` (source of
  truth: `GET /genre/movie/list` — refresh the map if a genre ever shows up
  unmapped); the director comes from `get_details()`
  (`/movie/{id}?append_to_response=credits`, crew entry with
  `job == "Director"`). That's why the frontend fetches
  `/api/movie-details/{id}` after picking a search result — don't "simplify"
  it away. Suggestion enrichment (`llm._enrich`) does the same per pick.
- Posters: store the **bare filename** (`pB8….jpg`, no leading slash),
  validate with `SAFE_POSTER` in `main.py` (models + proxy — `\Z`, not `$`,
  so a trailing newline can't slip through), and build the CDN URL as
  `image.tmdb.org/t/p/w500/{filename}`. The proxy caches to `posters/` with
  atomic tmp+rename publish; `Cache-Control` is 7 days.
- TMDB 404s raise `TmdbNotFound`; `get_details()` maps that to `None` (→ 404
  at the API layer). Other non-200s raise `TmdbError` (→ 502).

## LLM quirks (`llm.py`)

- The default model is a **reasoning model**: small `max_tokens` get fully
  consumed by reasoning tokens and `content` comes back empty
  (`finish_reason: "length"`). Keep `_MAX_TOKENS` generous (4000) — don't
  lower it.
- Tool calling and multi-round conversations are verified working against the
  local strata server; the final answer must be strict JSON
  (`{"suggestions": [...]}`), extracted tolerantly (fences/prose stripped).
- When echoing assistant turns back into the conversation, include
  `tool_calls` but **never** `reasoning_content`.
- Echo back **exactly** the `tool_calls` you answered (id-filtered, capped at
  `_MAX_TOOL_CALLS_PER_ROUND`) — echoing more orphans `tool_call_id`s and
  strict servers reject the next round with a 400.
- The agent loop is capped (`_MAX_ROUNDS`, `_TOTAL_BUDGET`, per-round
  tool-call limit) — don't remove the caps; an unbounded loop means an
  unbounded request.

## Verification — there is no test suite

- No pytest/CI/lint config exists. Verify manually:
  - API via `curl` (interactive docs: `http://<host>:8001/docs`)
  - UI via the Playwright browser tools against the running instance
- Before restarting after Python edits:
  `.venv/bin/python -m py_compile db.py tmdb.py llm.py main.py`