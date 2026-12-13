"""SQLite storage for the movie library."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "movies.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS movies (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'unrated'
                 CHECK (status IN ('liked', 'disliked', 'unrated')),
    rating       INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 10),
    genre        TEXT,
    director     TEXT,
    year         INTEGER,
    notes        TEXT,
    date_watched TEXT,
    tmdb_id      INTEGER,
    poster       TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_movies_status ON movies (status);
CREATE INDEX IF NOT EXISTS idx_movies_title  ON movies (title);
"""

# Columns the client may set (everything except id / timestamps).
EDITABLE = (
    "title", "status", "rating", "genre", "director",
    "year", "notes", "date_watched", "tmdb_id", "poster",
)

SORTS = {
    "newest":      "created_at DESC, id DESC",
    "title_asc":   "title COLLATE NOCASE ASC",
    "title_desc":  "title COLLATE NOCASE DESC",
    "rating_desc": "rating IS NULL, rating DESC, title COLLATE NOCASE ASC",
    "year_desc":   "year IS NULL, year DESC, title COLLATE NOCASE ASC",
    "year_asc":    "year IS NULL, year ASC, title COLLATE NOCASE ASC",
}


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def list_movies(status: str | None = None, q: str | None = None,
               sort: str = "newest") -> list[dict]:
    sql = "SELECT * FROM movies"
    where: list[str] = []
    params: list = []
    if status and status != "all":
        where.append("status = ?")
        params.append(status)
    if q:
        # Escape LIKE wildcards so % and _ in the query match literally.
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(
            r"(title LIKE ? ESCAPE '\' OR genre LIKE ? ESCAPE '\'"
            r" OR director LIKE ? ESCAPE '\')"
        )
        params.extend([f"%{esc}%"] * 3)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + SORTS.get(sort, SORTS["newest"])
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_movie(movie_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM movies WHERE id = ?", (movie_id,)
        ).fetchone()
    return dict(row) if row else None


def create_movie(data: dict) -> dict:
    cols = [k for k in EDITABLE if data.get(k) is not None]
    if "title" not in cols or not str(data["title"]).strip():
        raise ValueError("title is required")
    sql = "INSERT INTO movies ({}) VALUES ({})".format(
        ", ".join(cols), ", ".join("?" for _ in cols)
    )
    with connect() as conn:
        cur = conn.execute(sql, [data[k] for k in cols])
        # Read back on the SAME connection — the insert isn't committed yet.
        row = conn.execute(
            "SELECT * FROM movies WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return dict(row)


def update_movie(movie_id: int, data: dict) -> dict | None:
    """Partial update. Keys present in `data` are applied, including None
    (which clears the column) — except title, which must stay non-empty."""
    fields = {k: v for k, v in data.items() if k in EDITABLE}
    if "title" in fields:
        stripped = (fields["title"] or "").strip()
        if not stripped:
            fields.pop("title")
        else:
            fields["title"] = stripped
    if not fields:
        return get_movie(movie_id)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    sql = (
        f"UPDATE movies SET {assignments}, "
        f"updated_at = datetime('now') WHERE id = ?"
    )
    with connect() as conn:
        cur = conn.execute(sql, [*fields.values(), movie_id])
        if cur.rowcount == 0:
            return None
    return get_movie(movie_id)


def delete_movie(movie_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        return cur.rowcount > 0


def status_counts() -> dict:
    with connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM movies GROUP BY status"
        ).fetchall()
    counts = {"all": 0, "liked": 0, "disliked": 0, "unrated": 0}
    for row in rows:
        counts[row["status"]] = row["n"]
        counts["all"] += row["n"]
    return counts