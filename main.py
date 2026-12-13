"""Movie Library — FastAPI backend.

Run with:  uvicorn main:app --port 8001
Then open: http://localhost:8001  (or the tailnet bind — see README/AGENTS.md)
"""

import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

import db
import llm
import tmdb

BASE_DIR = Path(__file__).resolve().parent
POSTER_DIR = BASE_DIR / "posters"
POSTER_CACHE_SECONDS = 7 * 24 * 3600  # posters rarely change
# \Z, not $: Python's $ also matches before a single trailing newline, which
# would let "abc.jpg\n" through and blow up URL building downstream.
SAFE_POSTER = re.compile(r"^[A-Za-z0-9]{1,64}\.(jpg|png)\Z")

Status = Literal["liked", "disliked", "unrated"]


def _poster_or_raise(v: Optional[str]) -> Optional[str]:
    """Shared poster check for both models: TMDB image filename, or None
    (an explicit null clears the link)."""
    if v is not None and not SAFE_POSTER.match(v):
        raise ValueError(
            "poster must be a TMDB image filename (letters/digits, .jpg or .png)"
        )
    return v


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Movie Library", lifespan=lifespan)


class MovieIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    status: Status = "unrated"
    rating: Optional[int] = Field(None, ge=1, le=10)
    genre: Optional[str] = Field(None, max_length=200)
    director: Optional[str] = Field(None, max_length=200)
    year: Optional[int] = Field(None, ge=1900, le=2100)
    notes: Optional[str] = Field(None, max_length=5000)
    date_watched: Optional[str] = Field(None, max_length=10)
    tmdb_id: Optional[int] = None
    poster: Optional[str] = Field(None, max_length=64)

    @field_validator("poster")
    @classmethod
    def _poster_is_tmdb_filename(cls, v):
        return _poster_or_raise(v)


class MovieUpdate(BaseModel):
    """All fields optional; explicitly-sent nulls clear the value
    (except status — see api_update_movie)."""

    title: Optional[str] = Field(None, min_length=1, max_length=300)
    status: Optional[Status] = None
    rating: Optional[int] = Field(None, ge=1, le=10)
    genre: Optional[str] = Field(None, max_length=200)
    director: Optional[str] = Field(None, max_length=200)
    year: Optional[int] = Field(None, ge=1900, le=2100)
    notes: Optional[str] = Field(None, max_length=5000)
    date_watched: Optional[str] = Field(None, max_length=10)
    tmdb_id: Optional[int] = None
    poster: Optional[str] = Field(None, max_length=64)

    @field_validator("poster")
    @classmethod
    def _poster_is_tmdb_filename(cls, v):
        return _poster_or_raise(v)


# ---------------------------------------------------------------- movies API

@app.get("/api/movies")
def api_list_movies(
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None, max_length=200),
    sort: str = Query("newest"),
):
    if status not in ("liked", "disliked", "unrated", "all", None):
        status = None
    if sort not in db.SORTS:
        sort = "newest"
    return {
        "movies": db.list_movies(status=status, q=q, sort=sort),
        "counts": db.status_counts(),
    }


@app.post("/api/movies", status_code=201)
def api_create_movie(movie: MovieIn):
    data = movie.model_dump()
    data["title"] = data["title"].strip()
    if not data["title"]:
        raise HTTPException(422, "title must not be empty")
    try:
        return db.create_movie(data)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/api/movies/{movie_id}")
def api_get_movie(movie_id: int):
    movie = db.get_movie(movie_id)
    if movie is None:
        raise HTTPException(404, "movie not found")
    return movie


@app.put("/api/movies/{movie_id}")
def api_update_movie(movie_id: int, movie: MovieUpdate):
    if db.get_movie(movie_id) is None:
        raise HTTPException(404, "movie not found")
    data = movie.model_dump(exclude_unset=True)
    if "status" in data and data["status"] is None:
        # status is NOT NULL in the schema — an explicit null is a client
        # error; reject it instead of letting SQLite raise (→ 500).
        raise HTTPException(422, "status cannot be cleared")
    return db.update_movie(movie_id, data)


@app.delete("/api/movies/{movie_id}")
def api_delete_movie(movie_id: int):
    if not db.delete_movie(movie_id):
        raise HTTPException(404, "movie not found")
    return {"deleted": movie_id}


# ---------------------------------------------------------------- TMDB API

@app.get("/api/search")
def api_search(q: str = Query(min_length=1, max_length=200)):
    """Search TMDB for auto-fill. Degrades gracefully without an API key."""
    if not tmdb.is_configured():
        return {"configured": False, "results": []}
    try:
        results = tmdb.search_movies(q)
    except tmdb.TmdbError as exc:
        raise HTTPException(502, str(exc))
    return {"configured": True, "results": results}


@app.get("/api/movie-details/{tmdb_id}")
def api_movie_details(tmdb_id: int):
    """Full TMDB metadata for one movie (director, genre names, poster).

    Search results carry genre ids and no director, so the frontend calls
    this after picking a search result to prefill the form completely."""
    if not tmdb.is_configured():
        raise HTTPException(503, "TMDB is not configured")
    try:
        details = tmdb.get_details(tmdb_id)
    except tmdb.TmdbError as exc:
        raise HTTPException(502, str(exc))
    if details is None:
        raise HTTPException(404, "movie not found on TMDB")
    return details


@app.get("/api/poster/{filename}")
def api_poster(filename: str):
    """Proxy + disk-cache TMDB poster images (cache is best-effort)."""
    if not SAFE_POSTER.match(filename):
        raise HTTPException(400, "invalid poster filename")
    path = POSTER_DIR / filename
    content = None
    if path.exists():
        try:
            content = path.read_bytes()
        except OSError:
            content = None
    if content is None:
        try:
            resp = httpx.get(tmdb.poster_url(filename), timeout=20, follow_redirects=True)
        except (httpx.HTTPError, httpx.InvalidURL):
            # InvalidURL is not an HTTPError subclass — catch it explicitly
            # (same hardening as llm._achat).
            raise HTTPException(502, "could not reach the image CDN")
        if resp.status_code != 200 or not resp.content:
            raise HTTPException(404, "poster not found")
        content = resp.content
        try:
            POSTER_DIR.mkdir(exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(content)
            tmp.replace(path)  # atomic publish — never leave a truncated cache file
        except OSError:
            pass  # caching is best-effort; serve the bytes anyway
    media_type = "image/png" if content[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": f"public, max-age={POSTER_CACHE_SECONDS}",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------------------------------------------------------------- AI suggestions

def _library_digest(movies: list[dict]) -> str:
    """Compact per-movie summary for the LLM prompt. Notes are deliberately
    excluded — they're the most personal field and shouldn't leave the process."""
    if not movies:
        return "(the library is empty — suggest broadly appealing, highly-rated movies)"
    lines = []
    for m in movies:
        parts = [m["title"], m["status"]]
        if m.get("rating") is not None:
            parts.append(f"{m['rating']}/10")
        for key, cap in (("genre", 100), ("director", 80)):
            if m.get(key):
                parts.append(str(m[key])[:cap])
        if m.get("year"):
            parts.append(str(m["year"]))
        lines.append(" | ".join(p for p in parts if p))
    return "\n".join(lines)


_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",  # don't let a reverse proxy batch the events
    "Connection": "keep-alive",
}


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


@app.post("/api/suggestions")
async def api_suggestions(count: int = Query(6, ge=1, le=12)):
    """Agentic LLM suggestions, streamed as Server-Sent Events so the
    frontend can show live progress (see AGENTS.md for the event contract).

    Slow by design (minutes). The agent loop is cancelled for real when the
    client disconnects — closing the Suggest modal or pressing Stop kills the
    run. Errors surface as an `error` event (only LlmError; cancellation
    propagates untouched)."""
    if not tmdb.is_configured():
        async def unconfigured():
            yield _sse({
                "event": "unconfigured",
                "reason": "TMDB credentials are not set up — suggestions search "
                          "the TMDB catalog (see README).",
            })
        return StreamingResponse(unconfigured(), media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    movies = db.list_movies()
    owned = {llm.norm_title(m["title"]) for m in movies}

    async def stream():
        try:
            async for event in llm.stream_suggestions(_library_digest(movies), count=count):
                if event["event"] == "done":
                    # Backstop: the prompt says not to, but never return a
                    # movie they own.
                    event["suggestions"] = [
                        s for s in event["suggestions"]
                        if llm.norm_title(s["title"]) not in owned
                    ]
                yield _sse(event)
        except llm.LlmError as exc:
            yield _sse({"event": "error", "message": str(exc)})

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers=_SSE_HEADERS)


# ---------------------------------------------------------------- frontend

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(BASE_DIR / "static" / "index.html")