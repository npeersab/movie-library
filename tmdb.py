"""Thin TMDB (api.themoviedb.org) client — no SDK needed.

Authentication uses a TMDB API key (free):
  1. Create an account at https://www.themoviedb.org/
  2. Request a key at https://www.themoviedb.org/settings/api
  3. Put the "API Key (v3 auth)" value in .env as TMDB_API_KEY

Unlike IGDB there is no OAuth dance — the key rides along as a query
parameter on every request.
"""

import os

import httpx
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("TMDB_API_KEY", "").strip()

BASE_URL = "https://api.themoviedb.org/3"
IMAGE_URL = "https://image.tmdb.org/t/p/w500/{filename}"

_TIMEOUT = 15

# Snapshot of TMDB's official movie genre ids (the source of truth is
# GET /genre/movie/list — search results carry ids, not names). Refresh this
# map if a genre ever shows up unmapped.
GENRES = {
    28: "Action",
    12: "Adventure",
    16: "Animation",
    35: "Comedy",
    80: "Crime",
    99: "Documentary",
    18: "Drama",
    10751: "Family",
    14: "Fantasy",
    36: "History",
    27: "Horror",
    10402: "Music",
    9648: "Mystery",
    10749: "Romance",
    878: "Science Fiction",
    10770: "TV Movie",
    53: "Thriller",
    10752: "War",
    37: "Western",
}


class NotConfigured(Exception):
    """The TMDB API key is missing from the environment."""


class TmdbError(Exception):
    """A TMDB request failed."""


class TmdbNotFound(TmdbError):
    """TMDB answered 404 — the resource doesn't exist (callers may degrade)."""


def is_configured() -> bool:
    return bool(API_KEY)


def _get(path: str, params: dict) -> dict:
    """One GET against the TMDB v3 API; returns the parsed JSON body."""
    if not is_configured():
        raise NotConfigured("TMDB_API_KEY is not set")
    try:
        resp = httpx.get(
            BASE_URL + path,
            params={"api_key": API_KEY, **params},
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise TmdbError(f"could not reach TMDB ({exc.__class__.__name__})") from exc
    if resp.status_code == 404:
        raise TmdbNotFound("not found on TMDB")
    if resp.status_code != 200:
        raise TmdbError(f"TMDB request failed (HTTP {resp.status_code})")
    try:
        return resp.json()
    except ValueError:
        raise TmdbError("invalid response from TMDB") from None


def poster_filename(poster_path) -> str | None:
    """'/pB8BM7pdSp6B6Ih7QZ4DrQ3PmJK.jpg' -> 'pB8BM7pdSp6B6Ih7QZ4DrQ3PmJK.jpg'.

    We store/serve the bare filename: it is what the poster proxy validates,
    and it keeps full TMDB paths (with slashes) out of our own URLs.
    """
    if not isinstance(poster_path, str):
        return None
    name = poster_path.lstrip("/")
    return name or None


def _year(release_date) -> int | None:
    if not isinstance(release_date, str) or len(release_date) < 4:
        return None
    try:
        return int(release_date[:4])
    except ValueError:
        return None


def _genre_names_from_ids(genre_ids) -> str | None:
    if not isinstance(genre_ids, list):
        return None
    joined = ", ".join(GENRES[i] for i in genre_ids if i in GENRES)
    return joined or None


def search_movies(query: str, limit: int = 8) -> list[dict]:
    """Search TMDB for movies matching `query` (title search endpoint)."""
    data = _get("/search/movie", {
        "query": query,
        "include_adult": "false",
        "language": "en-US",
        "page": 1,
    })
    results = []
    for movie in data.get("results", [])[:limit]:
        if not isinstance(movie, dict):
            continue
        title = movie.get("title") or movie.get("original_title")
        if not title:
            continue  # a result we can't name is useless downstream
        vote = movie.get("vote_average")
        results.append({
            "tmdb_id": movie.get("id"),
            "title": title,
            "year": _year(movie.get("release_date")),
            "genre": _genre_names_from_ids(movie.get("genre_ids")),
            "overview": movie.get("overview"),
            "vote_average": round(vote, 1) if isinstance(vote, (int, float)) else None,
            "poster": poster_filename(movie.get("poster_path")),
        })
    return results


def get_details(movie_id: int) -> dict | None:
    """Full metadata for one movie — genre names, director, poster, year.

    Search results only carry genre *ids* and no director, so anything that
    needs those (form prefill, suggestion enrichment) goes through here.
    Returns None when TMDB doesn't know the id.
    """
    try:
        data = _get(f"/movie/{int(movie_id)}", {
            "append_to_response": "credits",
            "language": "en-US",
        })
    except TmdbNotFound:
        return None
    director = None
    credits = data.get("credits")
    if isinstance(credits, dict):
        for person in credits.get("crew") or []:
            if isinstance(person, dict) and person.get("job") == "Director":
                director = person.get("name")
                break
    genre = None
    genres = data.get("genres")
    if isinstance(genres, list):
        joined = ", ".join(
            g["name"] for g in genres if isinstance(g, dict) and g.get("name")
        )
        genre = joined or None
    return {
        "tmdb_id": data.get("id"),
        "title": data.get("title") or data.get("original_title"),
        "year": _year(data.get("release_date")),
        "genre": genre,
        "director": director,
        "overview": data.get("overview"),
        "poster": poster_filename(data.get("poster_path")),
    }


def poster_url(filename: str) -> str:
    return IMAGE_URL.format(filename=filename)