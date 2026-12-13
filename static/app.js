"use strict";

const $ = (sel) => document.querySelector(sel);

const STATUS_LABEL = { liked: "Liked", disliked: "Disliked", unrated: "Unrated" };

// FastAPI validation errors put a list of {loc, msg, type} objects in `detail`;
// other errors use a plain string. Normalize to something readable.
function errText(detail, fallback) {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length > 0 && detail[0].msg) return detail[0].msg;
  return fallback;
}

const state = {
  movies: [],
  counts: { all: 0, liked: 0, disliked: 0, unrated: 0 },
  status: "all",
  q: "",
  sort: "newest",
  editingId: null, // null => adding a new movie
  tmdb: { tmdb_id: null, poster: null },
};

// ---------------------------------------------------------------- data

let moviesCtrl = null;

async function loadMovies() {
  moviesCtrl?.abort(); // cancel in-flight request so stale responses can't win
  moviesCtrl = new AbortController();
  const params = new URLSearchParams({ status: state.status, sort: state.sort });
  if (state.q) params.set("q", state.q);
  try {
    const res = await fetch("/api/movies?" + params, { signal: moviesCtrl.signal });
    if (!res.ok) throw new Error("server returned " + res.status);
    const data = await res.json();
    state.movies = data.movies;
    state.counts = data.counts;
    render();
  } catch (err) {
    if (err.name === "AbortError") return;
    toast("Could not load movies: " + err.message, true);
  }
}

// ---------------------------------------------------------------- rendering

function initials(title) {
  const words = title.split(/\s+/).filter(Boolean);
  if (words.length === 0) return "?";
  return words.slice(0, 2).map((w) => w[0].toUpperCase()).join("");
}

function placeholderEl(movie) {
  const div = document.createElement("div");
  div.className = "poster placeholder";
  div.textContent = initials(movie.title);
  return div;
}

function posterEl(movie) {
  if (!movie.poster) return placeholderEl(movie);
  const img = document.createElement("img");
  img.className = "poster";
  img.src = "/api/poster/" + encodeURIComponent(movie.poster);
  img.alt = "";
  img.loading = "lazy";
  img.onerror = () => img.replaceWith(placeholderEl(movie));
  return img;
}

function starsEl(rating) {
  const wrap = document.createElement("div");
  wrap.className = "stars";
  wrap.title = rating + "/10";
  for (let i = 1; i <= 10; i++) {
    const s = document.createElement("span");
    s.textContent = "★";
    if (i > rating) s.className = "off";
    wrap.appendChild(s);
  }
  return wrap;
}

function movieCard(movie) {
  const card = document.createElement("article");
  card.className = "card";
  card.appendChild(posterEl(movie));

  const body = document.createElement("div");
  body.className = "card-body";

  const head = document.createElement("div");
  head.className = "card-head";
  const title = document.createElement("h3");
  title.textContent = movie.title;
  title.title = movie.title;
  const badge = document.createElement("span");
  badge.className = "badge " + movie.status;
  badge.textContent = STATUS_LABEL[movie.status];
  head.append(title, badge);
  body.appendChild(head);

  const metaParts = [
    movie.year,
    movie.director,
    movie.genre,
    movie.date_watched ? "watched " + movie.date_watched : null,
  ].filter(Boolean);
  const meta = document.createElement("p");
  meta.className = "meta";
  meta.textContent = metaParts.join(" · ") || "—";
  body.appendChild(meta);

  if (movie.rating != null) body.appendChild(starsEl(movie.rating));

  if (movie.notes) {
    const notes = document.createElement("p");
    notes.className = "notes";
    notes.textContent = movie.notes;
    notes.title = movie.notes;
    body.appendChild(notes);
  }

  const actions = document.createElement("div");
  actions.className = "card-actions";
  const editBtn = document.createElement("button");
  editBtn.textContent = "Edit";
  editBtn.addEventListener("click", () => openModal(movie));
  const delBtn = document.createElement("button");
  delBtn.textContent = "Delete";
  delBtn.className = "danger";
  delBtn.addEventListener("click", () => removeMovie(movie));
  actions.append(editBtn, delBtn);
  body.appendChild(actions);

  card.appendChild(body);
  return card;
}

function render() {
  $("#counts").textContent =
    `${state.counts.all} movies · ${state.counts.liked} liked · ` +
    `${state.counts.disliked} disliked · ${state.counts.unrated} unrated`;

  for (const btn of document.querySelectorAll(".tab")) {
    const active = btn.dataset.status === state.status;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
    const count = btn.querySelector(".count");
    if (count) count.textContent = state.counts[btn.dataset.status] ?? 0;
  }

  const grid = $("#grid");
  grid.textContent = "";
  for (const movie of state.movies) grid.appendChild(movieCard(movie));

  const empty = $("#empty");
  if (state.movies.length === 0) {
    empty.classList.remove("hidden");
    if (state.q) empty.textContent = `No movies match “${state.q}”.`;
    else if (state.status === "all")
      empty.textContent = "Your library is empty — add your first movie!";
    else empty.textContent = `No ${STATUS_LABEL[state.status].toLowerCase()} movies yet.`;
  } else {
    empty.classList.add("hidden");
  }
}

// ---------------------------------------------------------------- modal (add / edit)

const modal = $("#modal");
const form = $("#movie-form");

function setLinked(text) {
  const el = $("#tmdb-linked");
  el.textContent = text || "";
  el.classList.toggle("hidden", !text);
}

function resetTmdbBox() {
  $("#tmdb-q").value = "";
  $("#tmdb-results").textContent = "";
  $("#tmdb-hint").classList.add("hidden");
  setLinked(null);
  state.tmdb = { tmdb_id: null, poster: null };
}

function openModal(movie) {
  state.editingId = movie ? movie.id : null;
  $("#modal-title").textContent = movie ? "Edit movie" : "Add movie";
  form.reset();
  resetTmdbBox();

  $("#f-title").value = movie?.title ?? "";
  $("#f-status").value = movie?.status ?? "unrated";
  $("#f-rating").value = movie?.rating ?? "";
  $("#f-year").value = movie?.year ?? "";
  $("#f-watched").value = movie?.date_watched ?? "";
  $("#f-genre").value = movie?.genre ?? "";
  $("#f-director").value = movie?.director ?? "";
  $("#f-notes").value = movie?.notes ?? "";

  if (movie?.tmdb_id) {
    state.tmdb = { tmdb_id: movie.tmdb_id, poster: movie.poster };
    setLinked("Linked to TMDB — search again to change the link.");
  }

  modal.showModal();
  $("#f-title").focus();
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    title: $("#f-title").value.trim(),
    status: $("#f-status").value,
    rating: $("#f-rating").value ? Number($("#f-rating").value) : null,
    genre: $("#f-genre").value.trim() || null,
    director: $("#f-director").value.trim() || null,
    year: $("#f-year").value ? Number($("#f-year").value) : null,
    notes: $("#f-notes").value.trim() || null,
    date_watched: $("#f-watched").value || null,
    tmdb_id: state.tmdb.tmdb_id,
    poster: state.tmdb.poster,
  };
  if (!payload.title) {
    toast("Title is required", true);
    return;
  }
  try {
    const res = await fetch(
      state.editingId ? "/api/movies/" + state.editingId : "/api/movies",
      {
        method: state.editingId ? "PUT" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    if (!res.ok) {
      const detail = await res.json().catch(() => ({}));
      throw new Error(errText(detail.detail, "save failed (" + res.status + ")"));
    }
    modal.close();
    toast(state.editingId ? "Movie updated" : "Movie added");
    loadMovies();
  } catch (err) {
    toast("Could not save: " + err.message, true);
  }
});

$("#cancel-btn").addEventListener("click", () => modal.close());
modal.addEventListener("click", (e) => {
  if (e.target === modal) modal.close(); // click on backdrop
});

// ---------------------------------------------------------------- TMDB auto-fill

let tmdbCtrl = null;

async function tmdbSearch() {
  const q = $("#tmdb-q").value.trim();
  if (!q) return;
  tmdbCtrl?.abort();
  const ctrl = new AbortController();
  tmdbCtrl = ctrl;
  const btn = $("#tmdb-btn");
  btn.disabled = true;
  const resultsEl = $("#tmdb-results");
  const hint = $("#tmdb-hint");
  resultsEl.textContent = "";
  hint.classList.add("hidden");

  let data;
  try {
    const res = await fetch("/api/search?q=" + encodeURIComponent(q), { signal: ctrl.signal });
    data = await res.json();
    if (!res.ok) throw new Error(errText(data.detail, "search failed (" + res.status + ")"));
  } catch (err) {
    if (err.name === "AbortError") return;
    toast("TMDB search failed: " + err.message, true);
    return;
  } finally {
    if (tmdbCtrl === ctrl) btn.disabled = false;
  }

  if (!data.configured) {
    hint.textContent =
      "TMDB auto-fill isn't set up yet. Add TMDB_API_KEY to a .env file " +
      "(see README) and restart the app.";
    hint.classList.remove("hidden");
    return;
  }
  if (data.results.length === 0) {
    hint.textContent = `No TMDB matches for “${q}” — you can still fill the fields manually.`;
    hint.classList.remove("hidden");
    return;
  }

  for (const r of data.results) {
    const li = document.createElement("li");
    if (r.poster) {
      const img = document.createElement("img");
      img.src = "/api/poster/" + encodeURIComponent(r.poster);
      img.alt = "";
      img.loading = "lazy";
      img.onerror = () => img.remove();
      li.appendChild(img);
    }
    const info = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = r.title;
    const sub = document.createElement("span");
    const subParts = [r.year, r.genre];
    if (r.vote_average != null) subParts.push(`TMDB ★ ${r.vote_average}`);
    sub.textContent = subParts.filter(Boolean).join(" · ");
    info.append(name);
    if (sub.textContent) info.appendChild(sub);
    li.appendChild(info);

    const pick = document.createElement("button");
    pick.type = "button";
    pick.textContent = "Use";
    pick.addEventListener("click", () => useTmdbResult(r));
    li.appendChild(pick);

    resultsEl.appendChild(li);
  }
}

// Prefill the form from a TMDB movie (search result or suggestion). Search
// results lack the director, so when we have a tmdb_id but no director we
// fetch full details first. Suggestions arrive pre-enriched and skip that.
async function prefillForm(r) {
  let d = r;
  if (!d.director && d.tmdb_id != null) {
    try {
      const res = await fetch("/api/movie-details/" + d.tmdb_id);
      if (res.ok) {
        const details = await res.json();
        // Merge, but never let a missing details field clobber search data.
        d = {
          ...d,
          ...Object.fromEntries(
            Object.entries(details).filter(([, v]) => v != null)
          ),
        };
      }
    } catch {
      // Keep whatever the search result had.
    }
  }
  // Clamp to the same limits the backend enforces, so auto-filled values
  // (long genre lists, out-of-range years, …) can't make the save fail.
  if (d.title) $("#f-title").value = String(d.title).slice(0, 300);
  if (d.year) $("#f-year").value = Math.min(Math.max(Number(d.year), 1900), 2100);
  if (d.genre) $("#f-genre").value = String(d.genre).slice(0, 200);
  if (d.director) $("#f-director").value = String(d.director).slice(0, 200);
  state.tmdb = { tmdb_id: d.tmdb_id ?? null, poster: d.poster ?? null };
  return d;
}

async function useTmdbResult(r) {
  const d = await prefillForm(r);
  $("#tmdb-results").textContent = "";
  setLinked(
    `Auto-filled from TMDB: ${d.title || r.title}` +
    `${state.tmdb.poster ? " (poster linked)" : ""}`
  );
}

$("#tmdb-btn").addEventListener("click", tmdbSearch);
$("#tmdb-q").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    tmdbSearch();
  }
});

// ---------------------------------------------------------------- LLM suggestions

let suggestCtrl = null;
let suggestTimer = null;
let suggestStartedAt = 0;
let suggestPhase = "";
let suggestRound = 0;
let suggestMaxRounds = 0;
const suggestModal = $("#suggest-modal");

const SUGGEST_PHASES = {
  exploring: "Searching TMDB",
  picking: "Picking favorites",
  repairing: "Fixing the reply format",
  budget: "Search budget used — picking",
  enriching: "Fetching posters & metadata",
};

function suggestStatus(msg, isError = false) {
  const el = $("#suggest-status");
  el.textContent = msg || "";
  el.classList.toggle("error", isError);
  el.classList.toggle("hidden", !msg);
}

function stopSuggestTimer() {
  if (suggestTimer) {
    clearInterval(suggestTimer);
    suggestTimer = null;
  }
}

function renderSuggestPhase() {
  const el = $("#suggest-phase");
  el.textContent = "";
  const label = document.createElement("span");
  label.textContent = SUGGEST_PHASES[suggestPhase] || "Working…";
  el.appendChild(label);
  const meta = document.createElement("span");
  meta.className = "elapsed";
  const secs = Math.max(0, Math.round((Date.now() - suggestStartedAt) / 1000));
  const clock = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  const rounds =
    suggestMaxRounds > 0 ? ` · round ${suggestRound} of ${suggestMaxRounds}` : "";
  meta.textContent = `${rounds} · ${clock}`;
  el.appendChild(meta);
}

function suggestFeedLine() {
  const feed = $("#suggest-feed");
  const li = document.createElement("li");
  feed.appendChild(li);
  feed.scrollTop = feed.scrollHeight;
  return li;
}

function suggestSearchParts(ev) {
  const r = document.createElement("span");
  r.className = "round";
  r.textContent = `r${ev.round}`;
  const q = document.createElement("span");
  q.className = "q";
  q.textContent = `"${ev.query || ""}"`;
  return [r, q];
}

function handleSuggestEvent(ev, pending) {
  if (ev.event === "start") {
    suggestMaxRounds = ev.max_rounds || 0;
    renderSuggestPhase();
  } else if (ev.event === "phase") {
    suggestPhase = ev.phase || "";
    if (ev.round != null) suggestRound = ev.round;
    renderSuggestPhase();
  } else if (ev.event === "search") {
    // The round counter only moves on search events during exploration —
    // phase events don't carry a round until the run is nearly over.
    suggestRound = ev.round;
    renderSuggestPhase();
    const li = suggestFeedLine();
    li.className = "pending";
    const dots = document.createElement("span");
    dots.className = "dots";
    li.append(...suggestSearchParts(ev), dots);
    pending.set(ev.round + ":" + (ev.query || ""), li);
  } else if (ev.event === "search_result") {
    const key = ev.round + ":" + (ev.query || "");
    const li = pending.get(key) || suggestFeedLine();
    pending.delete(key);
    li.classList.remove("pending");
    li.textContent = "";
    const res = document.createElement("span");
    res.className = "res";
    if (ev.error) {
      res.textContent = "→ search failed";
      res.classList.add("failed");
    } else if (ev.count === 0) {
      res.textContent = "→ no matches";
    } else {
      res.textContent =
        `→ ${ev.count} match${ev.count === 1 ? "" : "es"}: ` +
        (ev.top || []).join(", ");
    }
    li.append(...suggestSearchParts(ev), res);
  }
}

async function runSuggestions() {
  suggestCtrl?.abort(); // stale runs can't overwrite newer results
  const ctrl = new AbortController();
  suggestCtrl = ctrl;
  const pending = new Map(); // "round:query" -> feed line awaiting its result

  $("#suggest-list").textContent = "";
  $("#suggest-regen-btn").classList.add("hidden");
  $("#suggest-feed").textContent = "";
  $("#suggest-progress").classList.remove("hidden");
  suggestPhase = "exploring";
  suggestRound = 0;
  suggestMaxRounds = 0;
  suggestStartedAt = Date.now();
  renderSuggestPhase();
  stopSuggestTimer();
  suggestTimer = setInterval(renderSuggestPhase, 1000);
  suggestStatus(
    "The AI agent is exploring TMDB and picking favorites — this can take 1–3 minutes…"
  );

  const stopRun = () => {
    stopSuggestTimer();
    $("#suggest-progress").classList.add("hidden");
  };

  let res;
  try {
    res = await fetch("/api/suggestions", { method: "POST", signal: ctrl.signal });
  } catch (err) {
    stopRun();
    if (err.name === "AbortError") return;
    suggestStatus("Could not get suggestions: " + err.message, true);
    $("#suggest-regen-btn").classList.remove("hidden");
    return;
  }

  if (!res.ok) {
    stopRun();
    const data = await res.json().catch(() => ({}));
    suggestStatus(errText(data.detail, "suggestions failed (" + res.status + ")"), true);
    $("#suggest-regen-btn").classList.remove("hidden");
    return;
  }

  // Read the SSE stream manually: EventSource is GET-only and its
  // auto-reconnect would silently re-run the agent on a dropped connection.
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let sep;
      while ((sep = buf.indexOf("\n\n")) !== -1) {
        const chunk = buf.slice(0, sep);
        buf = buf.slice(sep + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.event === "done") {
          stopRun();
          renderSuggestions(ev.suggestions, ev);
        } else if (ev.event === "error") {
          stopRun();
          suggestStatus("Could not get suggestions: " + (ev.message || "unknown error"), true);
          $("#suggest-regen-btn").classList.remove("hidden");
        } else if (ev.event === "unconfigured") {
          stopRun();
          suggestStatus(ev.reason || "Suggestions aren't set up yet (see README).");
        } else {
          handleSuggestEvent(ev, pending);
        }
      }
    }
  } catch (err) {
    if (suggestCtrl !== ctrl) return; // a newer run replaced this one — don't touch its UI
    stopRun();
    if (err.name === "AbortError") {
      // Only reachable when the user stopped a run in an open modal
      // (closing the modal also aborts, but then it's closed).
      if (suggestModal.open) {
        suggestStatus("Stopped.");
        $("#suggest-regen-btn").classList.remove("hidden");
      }
      return;
    }
    suggestStatus("Could not get suggestions: " + err.message, true);
    $("#suggest-regen-btn").classList.remove("hidden");
  }
}

function suggestionCard(s) {
  const card = document.createElement("div");
  card.className = "suggest-card";
  card.setAttribute("role", "listitem");

  if (s.poster) {
    const img = document.createElement("img");
    img.className = "suggest-cover";
    img.src = "/api/poster/" + encodeURIComponent(s.poster);
    img.alt = "";
    img.loading = "lazy";
    img.onerror = () => img.replaceWith(placeholderEl(s));
    card.appendChild(img);
  } else {
    card.appendChild(placeholderEl(s));
  }

  const body = document.createElement("div");
  body.className = "suggest-body";
  const title = document.createElement("strong");
  title.textContent = s.title;
  body.appendChild(title);

  const metaParts = [s.year, s.director, s.genre].filter(Boolean);
  if (metaParts.length > 0) {
    const meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = metaParts.join(" · ");
    body.appendChild(meta);
  }
  if (s.reason) {
    const reason = document.createElement("p");
    reason.className = "reason";
    reason.textContent = s.reason;
    body.appendChild(reason);
  }
  const add = document.createElement("button");
  add.className = "primary";
  add.textContent = "+ Add to library";
  add.addEventListener("click", () => addSuggestion(s));
  body.appendChild(add);

  card.appendChild(body);
  return card;
}

function renderSuggestions(suggestions, data) {
  const list = $("#suggest-list");
  list.textContent = "";
  if (!Array.isArray(suggestions) || suggestions.length === 0) {
    suggestStatus("The agent came back with no usable suggestions — try regenerating.");
    $("#suggest-regen-btn").classList.remove("hidden");
    return;
  }
  const roundNote =
    data.rounds != null
      ? ` after ${data.rounds} search round${data.rounds === 1 ? "" : "s"}`
      : "";
  suggestStatus(
    `${suggestions.length} suggestion${suggestions.length === 1 ? "" : "s"}${roundNote} — ` +
      `powered by ${data.model || "the local LLM"}.`
  );
  for (const s of suggestions) list.appendChild(suggestionCard(s));
  $("#suggest-regen-btn").classList.remove("hidden");
}

function addSuggestion(s) {
  suggestModal.close();
  openModal(null);
  // Suggestions arrive pre-enriched (tmdb_id, poster, year, genre, director)
  // — prefill without another TMDB round-trip.
  prefillForm(s).then((d) => {
    setLinked(
      `Auto-filled from TMDB: ${d.title || s.title}` +
      `${state.tmdb.poster ? " (poster linked)" : ""}`
    );
  });
}

$("#suggest-btn").addEventListener("click", () => {
  suggestModal.showModal();
  runSuggestions();
});
$("#suggest-regen-btn").addEventListener("click", runSuggestions);
// Stop aborts the fetch, which cancels the server-side agent run for real.
$("#suggest-stop-btn").addEventListener("click", () => suggestCtrl?.abort());
$("#suggest-close-btn").addEventListener("click", () => {
  suggestCtrl?.abort();
  suggestModal.close();
});
suggestModal.addEventListener("click", (e) => {
  if (e.target === suggestModal) {
    suggestCtrl?.abort(); // click on backdrop
    suggestModal.close();
  }
});
// Escape and programmatic close also fire "close" — aborting there covers
// every exit path (double aborts are harmless).
suggestModal.addEventListener("close", () => {
  stopSuggestTimer();
  suggestCtrl?.abort();
});

// ---------------------------------------------------------------- delete + toast

async function removeMovie(movie) {
  if (!confirm(`Delete “${movie.title}” from your library?`)) return;
  try {
    const res = await fetch("/api/movies/" + movie.id, { method: "DELETE" });
    if (!res.ok) throw new Error("delete failed (" + res.status + ")");
    toast(`Deleted “${movie.title}”`);
    loadMovies();
  } catch (err) {
    toast("Could not delete: " + err.message, true);
  }
}

let toastTimer;
function toast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3500);
}

// ---------------------------------------------------------------- toolbar events

$("#tabs").addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (!btn) return;
  state.status = btn.dataset.status;
  loadMovies();
});

let searchTimer;
$("#search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.q = e.target.value.trim();
    loadMovies();
  }, 250);
});

$("#sort").addEventListener("change", (e) => {
  state.sort = e.target.value;
  loadMovies();
});

$("#add-btn").addEventListener("click", () => openModal(null));

// ---------------------------------------------------------------- init

loadMovies();