"""Thin OpenAI-compatible LLM client with a small agentic loop for movie suggestions.

Works against any OpenAI-compatible server — by default the local "strata"
server on port 8182. Config via .env (read at import time, like tmdb.py):

  LLM_BASE_URL   (default http://localhost:8182/v1)
  LLM_MODEL      (default qwen4-35b-a3b-ud-q4_k_xl)
  LLM_API_KEY    (optional; sent as Bearer when set)

The agent loop gives the model a `tmdb_search` tool and lets it explore the
real TMDB catalog before committing to suggestions, so every pick is a real
movie. Verified quirks of the local model (a reasoning model behind an
OpenAI-compatible API):
  - small max_tokens get fully consumed by reasoning tokens → empty content,
    so per-call budgets are generous (_MAX_TOKENS)
  - tool_calls and multi-round conversations work; the final answer is plain
    content expected to be strict JSON

`stream_suggestions` is an async generator: it yields progress-event dicts
(start / phase / search / search_result / done) as the agent works, so the
API can stream them to the browser (SSE). Client disconnect cancels the
generator mid-await, which truly stops the run — never catch
asyncio.CancelledError around it (it's a BaseException on purpose).
"""

import asyncio
import json
import os
import re
import sys
import time

import httpx
from dotenv import load_dotenv

import tmdb

load_dotenv()

BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:8182/v1").strip().rstrip("/")
MODEL = os.getenv("LLM_MODEL", "qwen4-35b-a3b-ud-q4_k_xl").strip()
API_KEY = os.getenv("LLM_API_KEY", "").strip()

_TIMEOUT = 120        # seconds per LLM call (reasoning models are slow)
_TOTAL_BUDGET = 300   # soft deadline: checked between rounds only, so a round
                      # that already started still runs to completion
_MAX_ROUNDS = 8       # tool-call rounds before a forced final answer
_MAX_TOKENS = 4000    # do NOT lower: reasoning tokens eat small budgets whole
_MAX_TOOL_CALLS_PER_ROUND = 4

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "tmdb_search",
            "description": (
                "Search the TMDB movie database for real movies. TMDB "
                "matches movie TITLES — not plot descriptions, moods, or "
                "'movies like X'. Returns up to 8 matches with title, "
                "year, genres, a plot snippet, and TMDB's community "
                "vote_average. Query with short title-like phrases "
                "(1-4 words); long descriptive sentences return zero "
                "results."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Short title-like query — a title fragment or "
                            "keywords that appear in titles, e.g. 'time "
                            "travel', 'space heist', \"ocean's eleven\". "
                            "Never a full sentence or a plot description."
                        ),
                    },
                },
                "required": ["query"],
            },
        },
    }
]


class LlmError(Exception):
    """The LLM server was unreachable or returned something unusable."""


def norm_title(title: str) -> str:
    """Normalize a title for matching: "Ocean's Eleven" -> "oceanseleven"."""
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())


def _headers() -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    return headers


async def _achat(messages: list, with_tools: bool = False) -> dict:
    """One chat-completions call; returns the assistant message dict."""
    payload = {"model": MODEL, "messages": messages, "max_tokens": _MAX_TOKENS}
    if with_tools:
        payload["tools"] = TOOLS
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                f"{BASE_URL}/chat/completions",
                headers=_headers(),
                json=payload,
            )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        # Keep the configured URL out of the client-facing error (it could
        # embed credentials); the server console still records it.
        print(
            f"[llm] request to {BASE_URL} failed: {exc.__class__.__name__}",
            file=sys.stderr,
        )
        raise LlmError(
            "could not reach the LLM server — check LLM_BASE_URL in .env "
            "and that the server is running"
        ) from exc
    if resp.status_code != 200:
        raise LlmError(f"LLM request failed (HTTP {resp.status_code})")
    try:
        data = resp.json()
        return data["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise LlmError("invalid response from the LLM server") from None


def _extract_json(text):
    """Pull the first JSON object out of model output — tolerates fences and prose."""
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Scan each top-level brace group (respecting strings/escapes) until one
    # parses — tolerates stray braces like {x} before the real object.
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        end = -1
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end == -1:
            return None  # unbalanced braces — nothing more to try
        try:
            return json.loads(text[start : end + 1])
        except ValueError:
            start = text.find("{", end + 1)
    return None


def _tmdb_search_sync(query: str, candidates: dict) -> tuple[str, list[dict], str | None]:
    """Execute one tmdb_search tool call (runs in a worker thread). Records
    full candidates (incl. tmdb_id) for later enrichment; returns
    (compact JSON result for the model, compact movies for the event feed,
    error message or None)."""
    safe = query.replace('"', "").replace("\\", "").strip()[:200]
    if not safe:
        return json.dumps({"error": "empty query"}), [], "empty query"
    try:
        movies = tmdb.search_movies(safe, limit=8)
    except (tmdb.TmdbError, tmdb.NotConfigured) as exc:
        return json.dumps({"error": str(exc)}), [], str(exc)
    if not movies:
        # A bare [] reads as "this movie doesn't exist" — say why and how
        # to retry so the model self-corrects within the run instead of
        # burning rounds on descriptive queries.
        return json.dumps({
            "results": [],
            "note": (
                "No matches. TMDB search matches movie TITLES, not plot "
                "descriptions — retry with a shorter title-like query: "
                "keywords that appear in titles (e.g. 'time travel'), a "
                "title fragment, or the exact title of a movie you know."
            ),
        }), [], None
    compact = []
    for m in movies:
        candidates.setdefault(norm_title(m["title"] or ""), m)
        compact.append({
            "title": m["title"],
            "year": m["year"],
            "genres": m["genre"],
            "tmdb_rating": m["vote_average"],
            "summary": (m["overview"] or "")[:280],
        })
    return json.dumps(compact), compact, None


_SYSTEM_TEMPLATE = (
    "You are a personal movie recommendation assistant.\n"
    "The user's watched list (title | status | rating/10 | genres | "
    "director | year):\n"
    "{library}\n\n"
    "Task: suggest {count} movies the user has NOT seen that fit their "
    "tastes.\n"
    "Use the tmdb_search tool to explore the real catalog. tmdb_search "
    "matches movie TITLES only — never send plot descriptions, moods, or "
    "'movies like X' sentences; they return zero results. Query with "
    "short title-like phrases: keywords that appear in titles ('time "
    "travel', 'space heist', 'whodunit'), or exact titles of real movies "
    "you believe fit (searching a title you know confirms it exists and "
    "returns its metadata). Try several angles: keywords from themes "
    "they liked, acclaimed films from eras or directors they enjoy "
    "(search those titles), and keyword discovery for something new but "
    "related. Read the plot snippets in the results before committing to "
    "a pick. Never suggest a movie already in the library, and only "
    "suggest real movies you found via tmdb_search.\n"
    "When you have your picks, STOP searching and reply with ONLY this JSON:\n"
    '{{"suggestions": [{{"title": "<exact title from the search results>", '
    '"reason": "<1-2 sentences tying the pick to their library>"}}]}}'
)


_REPAIR_ASK = (
    "Your reply was not valid JSON. Reply with ONLY the JSON object: "
    '{"suggestions": [{"title": "...", "reason": "..."}]}'
)

_BUDGET_ASK = (
    "You've used your search budget. Based on the search results so far, "
    'reply with ONLY the JSON object: {"suggestions": [{"title": "...", '
    '"reason": "..."}]}'
)

_NO_ID_ASK = (
    "Those tool calls were missing ids and could not be run. Stop searching "
    'and reply with ONLY the JSON object: {"suggestions": [{"title": "...", '
    '"reason": "..."}]}'
)


async def _parse_or_repair(messages: list, msg: dict) -> tuple[list[dict], list[dict]]:
    """Parse the model's latest message as suggestions; on failure, append it
    plus one repair ask and retry (no tools). Raises LlmError if still bad.
    Returns (suggestions, progress events to emit before the retry)."""
    suggestions = _parse_suggestions(msg.get("content"))
    if suggestions is not None:
        return suggestions, []
    events = [{"event": "phase", "phase": "repairing"}]
    messages.append({"role": "assistant", "content": msg.get("content") or ""})
    messages.append({"role": "user", "content": _REPAIR_ASK})
    retry = await _achat(messages)
    suggestions = _parse_suggestions(retry.get("content"))
    if suggestions is None:
        raise LlmError("the LLM did not return valid suggestions")
    return suggestions, events


async def _final_exchange(messages: list, ask: str) -> tuple[list[dict], list[dict]]:
    """Push a user turn asking for the final answer, then parse/repair it.
    Returns (suggestions, progress events to emit)."""
    messages.append({"role": "user", "content": ask})
    return await _parse_or_repair(messages, await _achat(messages))


def _done_event(suggestions: list[dict], rounds: int) -> dict:
    return {"event": "done", "suggestions": suggestions, "rounds": rounds, "model": MODEL}


async def stream_suggestions(library_text: str, count: int = 6):
    """Run the agent loop, yielding progress-event dicts as it goes.

    Events: start, phase, search, search_result, done (exactly one `done`,
    then the generator returns). Raises LlmError when the server is
    unreachable or never returns usable JSON; propagates
    asyncio.CancelledError when the consumer goes away (client disconnect) —
    that is the intended cancellation path, don't swallow it.

    Each suggestion: {"title", "reason", and TMDB metadata when matched}.
    """
    yield {"event": "start", "model": MODEL, "count": count, "max_rounds": _MAX_ROUNDS}
    messages = [
        {
            "role": "system",
            "content": _SYSTEM_TEMPLATE.format(library=library_text, count=count),
        },
        {"role": "user", "content": "What should I watch next?"},
    ]
    candidates: dict[str, dict] = {}
    deadline = time.time() + _TOTAL_BUDGET
    rounds = 0
    yield {"event": "phase", "phase": "exploring"}

    while rounds < _MAX_ROUNDS and time.time() < deadline:
        msg = await _achat(messages, with_tools=True)
        tool_calls = msg.get("tool_calls")

        if not tool_calls:
            # Final answer (no tool calls) — expect strict JSON.
            yield {"event": "phase", "phase": "picking", "round": rounds}
            suggestions, events = await _parse_or_repair(messages, msg)
            for e in events:
                yield e
            yield {"event": "phase", "phase": "enriching", "round": rounds}
            suggestions = await _enrich(suggestions[:count], candidates)
            yield _done_event(suggestions, rounds)
            return

        # Only answer calls we can actually respond to: echoing more tool_calls
        # than we answer would orphan tool_call_ids, which strict
        # OpenAI-compatible servers reject (HTTP 400) on the next round.
        # Calls without an id can't be answered at all, so drop those too.
        calls = [tc for tc in tool_calls if (tc.get("id") or "").strip()][
            :_MAX_TOOL_CALLS_PER_ROUND
        ]
        if not calls:
            # Model wants tools but none are answerable — steer straight to
            # the final answer instead of looping on the same misbehavior.
            suggestions, events = await _final_exchange(messages, _NO_ID_ASK)
            for e in events:
                yield e
            yield {"event": "phase", "phase": "enriching", "round": rounds}
            suggestions = await _enrich(suggestions[:count], candidates)
            yield _done_event(suggestions, rounds)
            return

        rounds += 1
        # Echo the assistant turn (tool_calls only — never reasoning_content).
        messages.append({
            "role": "assistant",
            "content": msg.get("content") or None,
            "tool_calls": calls,
        })
        for tc in calls:
            fn = tc.get("function") or {}
            if fn.get("name") != "tmdb_search":
                result = json.dumps({"error": "unknown tool"})
            else:
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                if not isinstance(args, dict):
                    args = {}  # valid JSON but not an object (e.g. "null", "[]")
                query = str(args.get("query", ""))
                yield {"event": "search", "round": rounds, "query": query}
                result, compact, err = await asyncio.to_thread(
                    _tmdb_search_sync, query, candidates
                )
                yield {
                    "event": "search_result",
                    "round": rounds,
                    "query": query,
                    "count": len(compact),
                    "top": [m["title"] for m in compact[:3]],
                    **({"error": err} if err else {}),
                }
                await asyncio.sleep(0.2)  # TMDB rate-limit courtesy
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": result,
            })

    # Round cap or time budget hit — force a final answer without tools.
    yield {"event": "phase", "phase": "budget", "round": rounds}
    suggestions, events = await _final_exchange(messages, _BUDGET_ASK)
    for e in events:
        yield e
    yield {"event": "phase", "phase": "enriching", "round": rounds}
    suggestions = await _enrich(suggestions[:count], candidates)
    yield _done_event(suggestions, rounds)


def _parse_suggestions(content):
    """Validate + normalize the model's final JSON. Returns a list or None."""
    parsed = _extract_json(content)
    if not isinstance(parsed, dict):
        return None
    raw = parsed.get("suggestions")
    if not isinstance(raw, list):
        return None
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:300]
        if not title or norm_title(title) in seen:
            continue
        seen.add(norm_title(title))
        out.append({
            "title": title,
            "reason": str(item.get("reason") or "").strip()[:600],
        })
    return out or None


async def _enrich(suggestions: list[dict], candidates: dict) -> list[dict]:
    """Attach TMDB metadata (poster, year, genre, director, ids) to each
    suggestion. TMDB search results carry no director and only genre ids, so
    every matched pick goes through get_details() for the full picture —
    first resolving the movie id from what the agent searched, else a
    best-effort direct title lookup."""
    for s in suggestions:
        meta = candidates.get(norm_title(s["title"]))
        tmdb_id = meta.get("tmdb_id") if meta else None
        if tmdb_id is None and tmdb.is_configured():
            await asyncio.sleep(0.2)  # TMDB rate-limit courtesy
            try:
                found = await asyncio.to_thread(tmdb.search_movies, s["title"], 1)
                tmdb_id = found[0].get("tmdb_id") if found else None
            except (tmdb.TmdbError, tmdb.NotConfigured):
                tmdb_id = None
        if tmdb_id is None:
            continue
        await asyncio.sleep(0.2)  # TMDB rate-limit courtesy
        try:
            details = await asyncio.to_thread(tmdb.get_details, tmdb_id)
        except (tmdb.TmdbError, tmdb.NotConfigured):
            details = None
        if details:
            s["tmdb_id"] = details.get("tmdb_id")
            s["poster"] = details.get("poster")
            s["year"] = details.get("year")
            s["genre"] = details.get("genre")
            s["director"] = details.get("director")
    return suggestions