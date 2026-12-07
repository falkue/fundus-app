"""Health of the optional language model and of semantic search (0.3).

Semantic search falls back to full-text search when the query cannot be embedded (endpoint gone, server down, timeout,
model switched off). Until 0.3 that happened silently – 394 of 1,437 searches between 4 Nov and 2 Dec 2026. This module
makes it visible:

* ``embedding_check(store)`` – a cheap probe of the embedding endpoint (model list only, no GPU work), cached for
  ``CACHE_SECONDS`` so the portal can poll it.
* ``fallback_stats(store)`` – fallbacks of the last 24 h from ``search_log`` (last one with reason, count by reason).
* ``describe_fallback(reason)`` – the reason in plain words (English for MCP answers, German for the portal).
* ``health(store)`` – everything together for ``GET /api/health`` (see docs/v0.3/API.md).
"""
from __future__ import annotations

import socket
import sqlite3
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone

from fundus import i18n, llm

CACHE_SECONDS = 60
PROBE_TIMEOUT = 2.0
_cache: dict[tuple, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


# ------------------------------------------------------------------ reasons in plain words
def classify(reason: str | None) -> str | None:
    """A short class for a search_log.fallback value: no_embeddings | timeout | switched_off | unreachable | not_found |
    error (None for no fallback)."""
    if not reason:
        return None
    r = reason.lower()
    if r == "no_embeddings":
        return "no_embeddings"
    if r == "timeout" or "timed out" in r:
        return "timeout"
    if "switched off" in r or "llm_enabled" in r:
        return "switched_off"
    if "404" in r or "not found" in r:
        return "not_found"
    if any(w in r for w in ("refused", "not reachable", "unreachable", "name or service", "no route", "urlopen error",
                            "connection reset", "network is unreachable")):
        return "unreachable"
    return "error"


# class → (sentence for search answers – written in English, so MCP answers stay English –, short label of the portal's
# status line – written in German); texts in fundus/locales/<lang>.json
_WORDS = {
    "no_embeddings": ("health.fallback.no_embeddings", "health.fallback_short.no_embeddings"),
    "timeout": ("health.fallback.timeout", "health.fallback_short.timeout"),
    "switched_off": ("health.fallback.switched_off", "health.fallback_short.switched_off"),
    "not_found": ("health.fallback.not_found", "health.fallback_short.not_found"),
    "unreachable": ("health.fallback.unreachable", "health.fallback_short.unreachable"),
    "error": ("health.fallback.error", "health.fallback_short.error"),
}


def describe_fallback(reason: str | None, lang: str | None = None, short: bool = False) -> str | None:
    """The fallback reason in plain words (`short`: the label of the portal's status line); None when there was no
    fallback. Language: `lang`, else the request's; without a request the language the text was written in."""
    c = classify(reason)
    if c is None:
        return None
    return i18n.tr(_WORDS[c][1 if short else 0], lang=lang)


# ------------------------------------------------------------------ endpoint probe
def _embed_model(store=None) -> str:
    """The model semantic search embeds queries with: the active space's model, else the configured one."""
    if store is not None:
        try:
            from fundus import embed
            sp = embed.active_space(store)
            if sp is not None:
                return sp.model
        except (sqlite3.Error, ValueError):
            pass
    return llm.settings()["model_embed"]


def embedding_check(store=None, force: bool = False, timeout: float = PROBE_TIMEOUT) -> dict:
    """Probe the embedding endpoint: does it answer and does it serve the model? Only the model list is fetched
    (/v1/models or /api/tags), never an embedding – cheap enough to poll. Cached for CACHE_SECONDS unless `force`.
    state: ok | model_missing | unreachable | error | off."""
    s = llm.settings()
    model = _embed_model(store)
    url = s.get("embed_url") or s["url"]
    if not s["enabled"]:
        return {"state": "off", "model": model, "url": url, "detail": "language model switched off (llm_enabled = false)"}
    key = (s["api"], url, model)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and not force and now - hit[0] < CACHE_SECONDS:
            return dict(hit[1], cached=True)
    t0 = time.monotonic()
    out = {"model": model, "url": url}
    try:
        if s["api"] == "openai":
            data = llm.get(llm.openai_base(url) + "/models", timeout, s)
            available = [m.get("id") for m in data.get("data") or []]
        else:
            data = llm.get(url + "/api/tags", timeout, s)
            available = [m.get("name") or m.get("model") for m in data.get("models") or []]
        if llm._have(model, [a for a in available if a]):
            out["state"] = "ok"
        else:
            out.update(state="model_missing", detail=f"endpoint answers but does not serve {model}")
    except urllib.error.HTTPError as e:
        out.update(state="error" if e.code != 404 else "unreachable", detail=f"HTTP {e.code}")
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        out.update(state="unreachable", detail=str(getattr(e, "reason", e))[:200])
    except ValueError as e:                # not JSON
        out.update(state="error", detail=f"invalid answer: {e}"[:200])
    out["ms"] = round((time.monotonic() - t0) * 1000)
    out["checked_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _cache_lock:
        _cache[key] = (now, out)
    return dict(out)


def forget() -> None:
    """Drop the cached probe (a search just fell back with a connection error: the next health call probes again)."""
    with _cache_lock:
        _cache.clear()


# ------------------------------------------------------------------ fallbacks from search_log
def fallback_stats(store, hours: int = 24) -> dict:
    """Searches and semantic fallbacks of the last `hours` (search_log, UTC timestamps): counts, share, by reason class,
    and the last fallback ever with its reason in words."""
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        total, n = store.db.execute(
            "SELECT count(*), sum(fallback IS NOT NULL) FROM search_log WHERE ts >= ? AND mode IN ('hybrid', 'semantic')",
            (since,)).fetchone()
        by: dict[str, int] = {}
        for reason, c in store.db.execute("SELECT fallback, count(*) FROM search_log WHERE ts >= ? AND fallback IS NOT NULL "
                                          "GROUP BY fallback", (since,)):
            k = classify(reason) or "error"
            by[k] = by.get(k, 0) + c
        last = store.db.execute("SELECT ts, fallback, actor FROM search_log WHERE fallback IS NOT NULL "
                                "ORDER BY ts DESC, id DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return {"hours": hours, "searches": 0, "fallbacks": 0, "share": 0.0, "by_reason": {}, "last_fallback": None}
    n = n or 0
    out = {"hours": hours, "searches": total or 0, "fallbacks": n, "share": round(n / total, 3) if total else 0.0,
           "by_reason": by, "last_fallback": None}
    if last:
        out["last_fallback"] = {"ts": last[0], "reason": last[1], "class": classify(last[1]),
                                "label": describe_fallback(last[1], short=True), "actor": last[2]}
    return out


def semantic_ready(store) -> bool:
    """An active embedding space with vectors exists."""
    try:
        from fundus import embed
        sp = embed.active_space(store)
        return bool(sp and store.db.execute("SELECT 1 FROM embedding WHERE model = ? AND dim = ? AND quant = ? LIMIT 1",
                                            (sp.model, sp.dim, sp.quant)).fetchone())
    except (sqlite3.Error, ValueError):
        return False


def health(store, force: bool = False) -> dict:
    """Status for the portal (GET /api/health): language model settings, embedding probe, fallbacks of the last 24 h.
    `ok` is false when semantic search cannot work right now (probe not ok while the model is switched on) or more than
    a quarter of the searches of the last 24 h fell back."""
    s = llm.settings()
    emb = embedding_check(store, force=force)
    fb = fallback_stats(store)
    ready = semantic_ready(store)
    if not s["enabled"]:
        state = "off"
    elif emb["state"] != "ok" or not ready:
        state = "down"
    elif fb["searches"] >= 4 and fb["share"] > 0.25:
        state = "degraded"
    else:
        state = "ok"
    labels = {"ok": i18n.tr("health.search.ok"), "off": i18n.tr("health.search.off"), "down": i18n.tr("health.search.down"),
              "degraded": i18n.tr("health.search.degraded")}
    return {
        "ok": state in ("ok", "off"),
        "search": {"state": state, "label": labels[state], "semantic_ready": ready, **fb},
        "llm": {"enabled": s["enabled"], "api": s["api"], "model_text": s["model_text"], "model_vision": s["model_vision"],
                "model_embed": s["model_embed"]},
        "embedding": emb,
    }
