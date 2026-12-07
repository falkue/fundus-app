"""Server texts of WP-S3 (slides, reviews, portal core, status line, Today, statistics) in the language of the request
(0.3.8, docs/v0.3.8/WP-S-server.md): every message is bilingual, the original stays byte-identical in its source language
(MCP, CLI, timers), English in an English request, German in a German one."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from fundus import gemini, health, i18n, locks, reviews as rv, stats_export, today
from fundus import mcp_server as m
from fundus.i18n import UserError, UserLookupError
from test_i18n_server import answer, request

ROOT = Path(__file__).resolve().parent.parent
S3 = ("mcp_server", "reviews", "exhibits", "decks", "locks", "trash", "archive", "favorites", "projects", "slide_search",
      "self_review", "review_loop", "gemini", "review_sync", "verify", "overlay", "pptx_export", "image_tiers", "render",
      "relocate", "health", "today", "stats_export", "metrics", "layout")


# ---------------------------------------------------------------- errors: source language, English, German
def test_english_original_stays_english_without_a_request():
    e = UserError("reviews.no_slides")
    assert str(e) == "no slides to review" == e.args[0]                    # MCP, CLI: as written before 0.3.8
    assert isinstance(e, ValueError) and e.code == "reviews.no_slides"
    with i18n.use_lang("de"):
        assert str(e) == "keine Folien zu prüfen"
    with i18n.use_lang("en"):
        assert str(e) == "no slides to review"


def test_german_original_gets_english():
    e = UserError("reviews.own_open_only")
    assert str(e) == "Nur eigene, offene Punkte lassen sich ändern."       # byte-identical without a request
    with i18n.use_lang("en"):
        assert str(e) == "Only your own open items can be changed."
    assert str(UserError("decks.short_label_too_long", max=24)) == "short_label: höchstens 24 Zeichen"
    with i18n.use_lang("en"):
        assert str(UserError("decks.short_label_too_long", max=24)) == "short_label: at most 24 characters"


def test_placeholders_keep_their_values():
    e = UserLookupError("reviews.feedback_list_not_found", items="F-1, F-2")
    assert str(e) == "feedback F-1, F-2 not found" and isinstance(e, LookupError)
    with i18n.use_lang("de"):
        assert str(e) == "Punkte F-1, F-2 nicht gefunden"
    # literal braces of the original f-string survive the catalogue
    assert str(UserError("mcp.series_missing", series_id="x")) == "series 'x' does not exist – pass `series` {id, name, …} to create it"


def test_raise_sites_in_modules(store):
    with pytest.raises(ValueError) as ei:
        rv.create(store, "proj")
    assert str(ei.value) == "choose who checks: people (names) and/or gemini=true"
    with i18n.use_lang("en"):
        with pytest.raises(ValueError, match="mode must be 'external' or 'self'"):
            rv.create(store, "proj", slides=[1], mode="other")
    with pytest.raises(ValueError, match="mode muss 'external' oder 'self' sein"):
        rv.create(store, "proj", slides=[1], mode="other")


def test_locked_error_with_lazy_parts():
    def err():
        return locks.LockedError("locks.set_archived", project="p", slug="s", since="2026-12-01",
                                 what=i18n.lazy("locks.what.renaming_deck", name="v4"), hint=locks.UNLOCK_HINT)
    e = err()
    assert isinstance(e, locks.Locked) and isinstance(e, PermissionError)
    assert str(e) == ("slide set p/s is archived (locked since 2026-12-01): renaming the deck 'v4' refused – only Falk can "
                      "unlock (portal, with confirmation); to work on it, copy it: fundus_exhibit_manage(action='copy', "
                      "refs=[exhibit], to=set) or fundus_exhibit_manage(action='copy', target='set', refs=[set], title=…, folder=…)")
    with i18n.use_lang("de"):
        assert str(e).startswith("Foliensatz p/s ist archiviert (gesperrt seit 2026-12-01): Umbenennen des Decks 'v4' "
                                 "abgelehnt – nur Falk kann entsperren")


# ---------------------------------------------------------------- labels the portal shows
def test_stage_labels():
    assert rv.stage_label("checked") == "geprüft" and rv.stage_label(None) is None
    with i18n.use_lang("en"):
        assert [rv.stage_label(s) for s in ("checked", "changed", "open")] == ["checked", "changed since review", "open items"]
        assert i18n.tr("reviews.stage.checked_at", origin="Anna") == "checked at Anna"
    assert i18n.tr("reviews.scope.marked", n=1) == "1 markierte Folie"
    assert i18n.tr("reviews.scope.marked", n=3) == "3 markierte Folien"
    with i18n.use_lang("en"):
        assert i18n.tr("reviews.scope.marked", n=1) == "1 marked slide"
        assert i18n.tr("reviews.conflict", n=2, names="A, B") == "2 reviewers consider the source correct: A, B"


def test_health_texts():
    assert health.describe_fallback("timeout") == \
        "the embedding server did not answer in time (busy?) – this is a full-text result only"   # sessions: English
    assert health.describe_fallback("timeout", short=True) == "Embedding-Server hat nicht rechtzeitig geantwortet – nur Volltextsuche"
    assert health.describe_fallback(None) is None
    with i18n.use_lang("en"):
        assert health.describe_fallback("timeout", short=True) == "Embedding server did not answer in time – full-text search only"
    with i18n.use_lang("de"):
        assert "Volltext" in health.describe_fallback("error: boom")


def test_today_and_stats_labels():
    assert today._actor_label("portal") == ("Portal (du)", "portal")
    assert today._actor_label("mcp") == ("Claude-Sessions (ohne Namen)", "session")
    with i18n.use_lang("en"):
        assert today._actor_label("portal") == ("Portal (you)", "portal")
        assert today._actor_label("review-app") == ("Review by people", "other")
        assert str(today.KIND_LABEL["exhibit_set"]) == "slide sets"   # lower case after a count ("5 slide sets", WP-T)
    assert today._actor_label("gemini") == ("Gemini", "other")
    m_ = {"health": {"mcp": {"ok": False}, "units": [], "snapshot": {}, "lastImportJob": {}}}
    assert stats_export.app_entry(m_)["stateReason"].startswith("MCP-Server nicht erreichbar (keine Antwort)")
    with i18n.use_lang("en"):
        assert stats_export.app_entry(m_)["stateReason"].startswith("MCP server not reachable (no answer)")


def test_gemini_model_notes():
    notes = {x["id"]: x["note"] for x in gemini.models()["models"]}
    if "gemini-3.5-flash" in notes:                                         # built-in list (no FUNDUS_GEMINI_MODELS)
        assert notes["gemini-3.5-flash"] == "älteres Flash-Modell"
        with i18n.use_lang("en"):
            assert {x["id"]: x["note"] for x in gemini.models()["models"]}["gemini-3.5-flash"] == "older Flash model"
    json.dumps(gemini.models())                                             # no lazy objects in the answer


# ---------------------------------------------------------------- REST answers and MCP answers
def test_route_literal_follows_the_request():
    for headers, want in (({"X-Fundus-Lang": "en"}, "cross-origin write refused"),
                          ({"Accept-Language": "de-CH,de;q=0.9"}, "Schreibzugriff von fremder Herkunft abgelehnt"),
                          ({}, "cross-origin write refused")):      # no language at all (scripts, curl): as written
        req = request("POST", "/api/decks/1", body={}, path_params={"did": "1"},
                      headers={"Origin": "https://evil.example", **headers})
        code, body = answer(asyncio.run(m._lang_route(m.deck_api)(req)))
        assert (code, body) == (403, {"error": want, "code": "api.cross_origin"})


def test_api_call_renders_module_errors(store):
    m.configure(store.path)
    try:
        code, body = answer(m._api_call(request(headers={"Cookie": "fundus_lang=en"}), lambda st: rv.create(st, "p")))
        assert (code, body) == (400, {"error": "choose who checks: people (names) and/or gemini=true",
                                      "code": "reviews.choose_checkers"})
        code, body = answer(m._api_call(request(headers={"Cookie": "fundus_lang=de"}), lambda st: rv.create(st, "p")))
        assert body == {"error": "wählen, wer prüft: Personen (Namen) und/oder gemini=true", "code": "reviews.choose_checkers"}
        code, body = answer(m._api_call(request(), lambda st: rv.create(st, "p")))     # no language signal: as written
        assert body == {"error": "choose who checks: people (names) and/or gemini=true", "code": "reviews.choose_checkers"}
    finally:
        m.configure(m.DEFAULT_DB)


def test_mcp_answers_stay_as_written(store):
    m.configure(store.path)
    try:
        assert json.loads(m._run(lambda st: rv.create(st, "p"))) == {"error": "choose who checks: people (names) and/or gemini=true"}
        assert json.loads(m._run(lambda st: rv.create(st, "p", slides=[1], mode="x"))) == \
            {"error": "mode muss 'external' oder 'self' sein"}
        assert i18n.request_lang() is None
    finally:
        m.configure(m.DEFAULT_DB)


# ---------------------------------------------------------------- catalogue
def test_s3_modules_have_no_open_messages():
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "server-messages.py"), "--list", ".py"], capture_output=True,
                         text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0
    open_ = [l for l in out.stdout.splitlines()
             if l.split(":")[0].removeprefix("fundus/").removesuffix(".py") in S3 and l.split("\t")[1] in ("raise", "payload", "branch")]
    assert open_ == [], "\n".join(open_)


def test_s3_english_originals_are_listed_as_source():
    en = json.loads((ROOT / "fundus" / "locales" / "en.json").read_text(encoding="utf-8"))
    src = set(en["@source"])
    for code in ("reviews.no_slides", "locks.slide_archived", "api.cross_origin", "mcp.bad_kind", "health.fallback.error"):
        assert code in src and i18n.source_lang(code) == "en"
    for code in ("reviews.own_open_only", "reviews.stage.checked", "today.actor.portal", "api.no_overlay"):
        assert code not in src and i18n.source_lang(code) == "de"
