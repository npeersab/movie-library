# Code Review — initial implementation

**Date:** 2026-12-13 (review, fixes, and verification all same evening)
**Reviewer:** dedicated review subagent (read-only), cross-referenced against the
sibling `game-library` app and live-tested against the running instance.
**Scope:** all 12 files (`db.py`, `tmdb.py`, `llm.py`, `main.py`, `static/*`,
`requirements.txt`, `.env.example`, `.gitignore`, `README.md`, `AGENTS.md`).
**Result:** 6 findings (1 medium, 1 low, 4 nits) — **all fixed and verified**.
Everything else the reviewer probed came back clean (details in "Checked clean" below).

---

## Findings & fixes

### 1. MEDIUM — `PUT /api/movies/{id}` with `{"status": null}` returned 500

`MovieUpdate.status` was `Optional`, so an explicit null passed Pydantic and hit
the `NOT NULL` column → unhandled `sqlite3.IntegrityError` → 500.
(Identical latent bug in game-library's `GameUpdate`.)

**Fix:** `api_update_movie` now rejects an explicitly-sent null status with
**422 "status cannot be cleared"** before touching the DB. Documented in
AGENTS.md (partial-PUT bullet).

**Verified:** `PUT {"status":null}` → `422 {"detail":"status cannot be cleared"}`.

### 2. LOW — poster filename regex `$` loophole → 500

`SAFE_POSTER` ended with `$`, which in Python also matches before a single
trailing newline: `GET /api/poster/a.jpg%0A` passed validation, then
`httpx.get` raised `httpx.InvalidURL` — **not** an `httpx.HTTPError` subclass —
which the proxy's `except` didn't catch → 500 + traceback.
(`llm._achat` already caught `InvalidURL`; the two files hardened inconsistently.
game-library's `api_cover` has the same latent flaw.)

**Fix:** `SAFE_POSTER` now uses `\Z` (rejects trailing newline), and the proxy
catches `(httpx.HTTPError, httpx.InvalidURL)`.

**Verified:** `/api/poster/a.jpg%0A` → **400**; `%0A%0A` → 400.

### 3. NIT — stale-run cleanup order in `runSuggestions` (app.js)

The catch block called `stopRun()` *before* the `suggestCtrl !== ctrl`
staleness guard, so in theory an aborted run could hide a newer run's progress
panel. Not practically triggerable (microtask ordering), fixed for hygiene.

**Fix:** staleness guard moved above `stopRun()`.

### 4. NIT — explicit-null LLM suggestion fields rendered as `"None"`

`str(item.get("title", ""))` only defaults when the key is *missing*;
`{"title": null}` became the literal string `"None"`.

**Fix:** `str(item.get("title") or "")` (same for `reason`).

### 5. NIT — `poster` was the only DB-bound field without format validation

Only `max_length=64` was enforced, so a direct API call could store `"a/b.jpg"`
or `"x.GIF"` (benign — the proxy rejects them at render time — but the
AGENTS.md "mirrored limits" claim overstated the frontend's role).

**Fix:** `SAFE_POSTER` is now enforced in **both** Pydantic models via a shared
`_poster_or_raise` validator (422 on bad format; explicit `null` still clears).
AGENTS.md clamp bullet corrected: poster is server-enforced, never client-clamped.

**Verified:** `poster:"a/b.jpg"` → 422, `"abc.JPG"` → 422, valid filename → 201,
`null` → clears.

### 6. NIT — dead code & doc copy

- `tmdb.get_details` returned `runtime` that nothing consumed → **dropped**
  (was never a confirmed feature; re-add if runtime tracking is wanted).
- `tmdb.search_movies` could emit a result with `title: null` (renders "null"
  in the suggestion feed) → results without a title are now **skipped**.
- README: "one click adds a suggestion" → corrected to "one click prefills a
  suggestion into the add-movie form"; broken relative `../game-library` link
  removed (404s if published standalone).

---

## Post-fix verification

- `.venv/bin/python -m py_compile db.py tmdb.py llm.py main.py` + `node --check static/app.js` — clean.
- Server restarted on the tailnet bind (port 8001); curl battery re-run:
  - `PUT status=null` → 422 · `poster/…%0A` → 400 · poster format 422s · valid poster accepted · null clears · full CRUD/filter cycle · 404s · validation limits — all pass.
- **End-to-end with TMDB configured** (key added to `.env` mid-review-cycle), 12/12 headless-browser checks:
  - search dropdown: `2014 · Adventure, Drama, Science Fiction · TMDB ★ 8.5`
  - "Use" → details fetch prefills director (*Christopher Nolan*) + year + genre names
  - save → card poster loads through the proxy (real 500×750 JPEG, disk-cached in `posters/`)
  - `/api/movie-details/949` → director *Michael Mann* (credits extraction works)
  - **live AI agent run:** 8 search rounds, 21 progress-feed lines, 6 fully-enriched suggestions (e.g. *2001: A Space Odyssey* — 1968 · Stanley Kubrick · poster · reason tied to the library's Interstellar 10/10); "+ Add to library" prefills title/director/year
  - zero JS errors
- All test rows deleted; `movies.db` back to 0 rows.

## Checked clean (reviewer's evidence, abridged)

- **SQL injection:** all values parameterized; `SORTS`/`EDITABLE` whitelists; LIKE wildcards escaped (live: `q=%`, `q=' OR 1=1--`, `q=100\` all behave correctly).
- **Partial-PUT semantics:** no-op on `{}`, nulls clear every nullable field except title (silent no-op) and status (now 422); unknown fields ignored; `created_at` unclammable.
- **SSE/cancellation:** `stream()` catches only `LlmError`; no path swallows `CancelledError`; tool-call echo rules (id-filtered, capped, no `reasoning_content`) match AGENTS.md; client disconnect truly cancels the agent.
- **Poster proxy attack battery:** `..%2F` traversal, double-encoding, NUL, unicode, subpaths, 65-char names, `-abc.jpg` → all 400/404; URL host pinned to `image.tmdb.org`; no cache file written on CDN miss; atomic tmp+rename publish.
- **XSS:** zero `innerHTML`/`eval`/`srcdoc` in `static/`; every dynamic render path (DB, TMDB, LLM strings) uses `textContent`/`createElement`; poster URLs pass through `encodeURIComponent`.
- **Secrets & prompt hygiene:** `.env` never leaked into errors/logs; **notes never enter the LLM prompt** (verified with marker probe).
- **TMDB parsing:** `_year`/`poster_filename`/genre-id mapping/unit-probed against nulls, wrong types, malformed dates; 404→`TmdbNotFound`→`None`→404 and other non-200→`TmdbError`→502 traced end-to-end.
- **Contract:** frontend payload keys == Pydantic models == `db.EDITABLE` == columns; all SSE event names/phases handled; HTML maxlengths match backend limits.

## Known inherited issues (NOT fixed — game-library is a separate live app)

- `PUT /api/games/{id}` with `{"status": null}` → 500 (same root cause as finding 1).
- `/api/cover/{image_id}` has the same `$`-regex trailing-newline loophole (finding 2).

Both are two-line fixes in game-library if ever wanted.

---

## Post-review fix (found in real use, 2026-12-14)

**Symptom:** AI suggestions ran 8 rounds of searches, nearly all returning
"no matches", and the model often gave up or picked weakly.

**Root cause:** TMDB's `/search/movie` endpoint matches **movie titles
only** — not plots, moods, or "movies like X" (verified: descriptive
queries → 0 results; `time travel` → 8). The agent's tool description and
system prompt were inherited verbatim from game-library, where IGDB's
`search` endpoint *does* match storylines/keywords — so the prompt actively
taught the model to send descriptive phrases (the tool's own example query
was "mind-bending sci-fi like Interstellar", which returns 0).

**Fix (`llm.py` + `AGENTS.md`):**
- Tool description + query-parameter example now state title-match
  semantics and give title-like examples ("time travel", "space heist").
- System prompt: never send descriptions; search keywords that appear in
  titles or exact titles of known movies (searching a title confirms it
  exists and yields metadata), then check plot snippets before picking.
- `_tmdb_search_sync`: an empty result now returns a retry hint instead of
  a bare `[]`, so the model self-corrects in-context instead of burning
  rounds.

**Verified live** (against the real library — Guardians of the Galaxy,
Deadpool, Thor: Ragnarok, Jailer, Iron Man): 4 searches / **0 empty**
(previously all empty), finished in **1 round** instead of 8, and produced
4 fully-enriched suggestions (The Suicide Squad, Free Guy, Bullet Train,
Shazam!) with directors and posters.