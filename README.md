# 🎬 Movie Library

A personal movie library, functionally a sibling of the game-library
app: save movies you watched, mark them
**liked / disliked / unrated**, rate them 1–10, and ask a local LLM agent for
suggestions grounded in the real TMDB catalog.

FastAPI + SQLite backend, vanilla-JS frontend (no build step).

## Features

- **Library** — title, status, rating (1–10), genre, director, year,
  date watched, notes
- **TMDB auto-fill** — search a movie; poster, year, genre, and director are
  filled in for you (needs a free TMDB API key)
- **Poster proxy + cache** — posters are served through the app and cached on
  disk
- **Filter / sort / search** — liked / disliked / unrated tabs with counts,
  sorts by title / rating / year, free-text search
- **✨ AI suggestions** — a local LLM agent explores TMDB against your
  taste (what you liked, disliked, and rated) and streams its progress live;
  one click prefills a suggestion into the add-movie form

## Setup

Requires Python 3.11+ (developed on 3.14).

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Optional: TMDB auto-fill & AI suggestions

Copy `.env.example` to `.env` and fill in:

- `TMDB_API_KEY` — free: create an account at
  [themoviedb.org](https://www.themoviedb.org/), request a key at
  [themoviedb.org/settings/api](https://www.themoviedb.org/settings/api)
  (any purpose — "Developer" is fine), and copy the **"API Key (v3 auth)"**
  value. New keys can take a little while to activate.
- `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY` — for AI suggestions. Defaults
  to a local OpenAI-compatible server at `http://localhost:8182/v1`; override
  to point at any other OpenAI-compatible endpoint.

The app works fully without a TMDB key — you just lose auto-fill, posters,
and AI suggestions.

## Run

```bash
.venv/bin/uvicorn main:app --port 8001 --host "$(tailscale ip -4)"
```

Then open `http://<tailnet-ip>:8001`. If Tailscale is down, use
`--host 127.0.0.1` for local-only access.

Interactive API docs: `http://<host>:8001/docs`

## Notes

- `movies.db` is your live library — gitignored, and tests only ever create →
  verify → delete their own rows.
- `posters/` is a best-effort image cache — safe to delete at any time.
- No test suite — verify changes with `curl` and the browser (see AGENTS.md).