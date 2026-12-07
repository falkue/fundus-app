"""Server messages of WP-S4 (0.3.8, docs/v0.3.8/WP-S-server.md): evidence, datasets, research and infrastructure modules
answer in the request's language, and outside a request (MCP tools, CLI, timers) every message stays in the language it
was written in – English developer messages English, German texts German, byte for byte as before."""
import json
import sqlite3

import pytest

from fundus import i18n
from fundus.i18n import UserError, UserLookupError, UserPermissionError


def _raise(fn, *a, **kw):
    with pytest.raises(Exception) as e:
        fn(*a, **kw)
    return e.value


def both(fn, *a, exc=Exception, **kw):
    """(text outside a request, text in en, text in de) of the error fn raises; all three raise `exc`."""
    out = []
    for lang in (None, "en", "de"):
        with i18n.use_lang(lang):
            e = _raise(fn, *a, **kw)
            assert isinstance(e, exc), type(e)
            assert isinstance(e, i18n.CodedError) and e.code
            out.append(str(e))
    return out


# ---------------------------------------------------------------- research registry
def test_research_errors(store):
    from fundus import research as rs
    src, en, de = both(rs.norm_verdict, "maybe", exc=ValueError)
    assert src == en == "verdict must be one of supported, partly_supported, not_supported, inconclusive (got 'maybe')"
    assert de == "verdict muss einer dieser Werte sein: supported, partly_supported, not_supported, inconclusive (erhalten: 'maybe')"
    src, en, de = both(rs.get_hypothesis, store, "H99.9", exc=LookupError)
    assert src == en and "not found" in en and "nicht gefunden" in de
    e = _raise(rs.create_series, store, "", "")
    assert isinstance(e, UserError) and e.code == "research.series_needs_slug_title"


def test_research_labels_follow_the_language(store):
    from fundus import research as rs
    rs.create_series(store, "serie-1", "Series")
    h = rs.create_hypothesis(store, "A predicts B", series="serie-1", direction="+")
    assert rs.get_hypothesis(store, h["id"])["status_label"] == "Idee"            # outside a request: German as before
    with i18n.use_lang("en"):
        g = rs.get_hypothesis(store, h["id"])
        assert g["status_label"] == "idea" and g["kind_label"] == "quantitative"
        assert g["labels"]["section"]["summary"] == "What the result says"
        labels = rs.overview(store)["labels"]
        json.dumps(labels)                                                          # resolved: plain strings
        assert labels["verdict"]["partly_supported"] == "partly supported"
    with i18n.use_lang("de"):
        assert rs.overview(store)["labels"]["verdict"]["partly_supported"] == "teilweise gestützt"
    # the stored full-text index keeps the German verdict label whatever the request language
    assert rs._label("verdict", "supported", i18n.DEFAULT) == "gestützt"


def test_research_module_errors(store):
    from fundus import mcp_server  # noqa: F401  (loads the modules in order)
    from fundus.modules import research as mr
    src, en, de = both(mr.hypothesis_tool, store, action="prereg", exc=ValueError)
    assert src == en == "action 'prereg' needs ref (hypothesis:N or the code, e.g. H8.1)"
    assert de == "Aktion 'prereg' braucht ref (hypothesis:N oder den Code, z. B. H8.1)"


def test_research_module_literal_braces():
    # catalogue texts with literal braces ({{ }}) render single braces in both languages
    assert i18n.tr("mod_research.result_format", "en").startswith("result needs {verdict: supported")
    assert i18n.tr("mod_research.result_format", "de").startswith("result braucht {verdict: supported")


def test_research_import_missing_folder(store, tmp_path):
    from fundus import research_import as ri
    src, en, de = both(ri.run, store, tmp_path / "nope", exc=FileNotFoundError)
    assert src == en == f"not a folder: {tmp_path / 'nope'}"
    assert de == f"Kein Ordner: {tmp_path / 'nope'}"


# ---------------------------------------------------------------- datasets
def test_datasets_not_found(store):
    from fundus import datasets as ds
    src, en, de = both(ds.get, store, 999, exc=LookupError)
    assert src == en == "dataset 999 not found"
    assert de == "Datensatz 999 nicht gefunden"


def test_dataset_storage_origin_and_reasons():
    from fundus import dataset_storage as st
    src, en, de = both(st.check_origin, "bogus", exc=ValueError)
    assert src == en == "origin: downloaded | derived | own (or empty = inferred)"
    assert de.startswith("Erlaubte Werte für origin:")
    # German original (stored nowhere, shown in the portal): German outside a request, English on request
    assert i18n.tr("dataset_storage.why.already_evicted") == "bereits ausgelagert"
    with i18n.use_lang("en"):
        assert i18n.tr("dataset_storage.why.already_evicted") == "already evicted"
        assert str(st.NOTICE).startswith("EVICTED: the raw data")
    assert str(st.NOTICE).startswith("AUSGELAGERT: die Rohdaten")


def test_dataset_texts_and_catalog():
    from fundus import dataset_catalog as cat
    from fundus import dataset_texts as tx
    src, en, de = both(tx._day, "2026-13-01", "valid_from", exc=ValueError)
    assert src == en == "valid_from: ISO date, e.g. 2026-07-27"
    assert de == "valid_from: ISO-Datum, z. B. 2026-07-27"
    assert str(tx.LABELS["law"]) == "Gesetz"
    with i18n.use_lang("en"):
        assert str(tx.LABELS["law"]) == "Law" and str(cat.LABELS["holding"]["evicted"]) == "evicted (can be requested)"


def test_dataset_ask_and_project_data(store):
    from fundus import dataset_ask, project_data
    src, en, de = both(dataset_ask._ask, store, "x", exc=ValueError)
    assert src == en and src.startswith("question: a free-text question") and de.startswith("question: eine Frage")
    src, en, de = both(project_data._project, "", exc=ValueError)
    assert src == en == "project: give a project slug, e.g. 'acme-dealerships'"
    assert de.startswith("project: einen Projekt-Slug angeben")


# ---------------------------------------------------------------- evidence and search
def test_query_and_evidence_api(store):
    from fundus import evidence_api as eva
    from fundus import query
    src, en, de = both(query.get, store, "bogus", 1, exc=ValueError)
    assert src == en == "unknown kind 'bogus'" and de == "Unbekannte Art 'bogus'"
    src, en, de = both(eva.parse_filters, {"kind": "bogus"}, exc=ValueError)
    assert src == en and src.startswith("unknown kind 'bogus' (one of ") and de.startswith("Unbekannte Art 'bogus' (eine von ")
    assert eva.citation({}) == "ohne Quelle"
    with i18n.use_lang("en"):
        assert eva.citation({}) == "no source"
        assert eva.copy_text({"kind": "quote", "text": "Hi", "speaker": "Jo"}) == "“Hi” – Jo. Source: no source"
    assert eva.copy_text({"kind": "quote", "text": "Hi", "speaker": "Jo"}) == "„Hi“ – Jo. Quelle: ohne Quelle"


def test_forecasts_and_entities(store):
    from fundus import entities, forecasts
    src, en, de = both(forecasts._row, store, 999, exc=LookupError)
    assert src == en == "forecast 999 not found" and de == "Prognose 999 nicht gefunden"
    src, en, de = both(entities.merge, store, 1, 1, exc=ValueError)
    assert src == en == "cannot merge an entity into itself"
    assert de == "Eine Entität lässt sich nicht mit sich selbst zusammenführen"


def test_eval_search_load(tmp_path):
    from fundus import eval_search
    p = tmp_path / "q.json"
    p.write_text("{}")
    src, en, de = both(eval_search.load, p, exc=ValueError)
    assert src == en == f'{p}: expected {{"queries": [...]}}'
    assert de == f'{p}: erwartet {{"queries": [...]}}'


# ---------------------------------------------------------------- infrastructure
def test_store_and_embed(store):
    from fundus.embed import Space
    src, en, de = both(store.tag, "observation", 1, colour=["x"], exc=ValueError)
    assert src == en == "unknown facet colour" and de == "Unbekannte Facette colour"
    src, en, de = both(Space, "m", 12, exc=ValueError)
    assert src == en == "dim must be a positive multiple of 8"


def test_store_key_error_keeps_keyerror_str():
    from fundus import store as st
    e = st.UserKeyError("store.item_not_found", kind="observation", id=7)
    assert isinstance(e, KeyError) and str(e) == repr("observation 7 not found") and e.args == ("observation 7 not found",)


def test_migrations_german_original():
    from fundus import migrations
    db = sqlite3.connect(":memory:")
    db.execute(f"PRAGMA user_version = {migrations.LATEST + 1}")
    src, en, de = both(migrations.migrate, db, None, exc=RuntimeError)
    assert src == de and src.startswith("Datenbank ist von einer neueren Fundus-Version")
    assert en.startswith("The database is from a newer Fundus version")


def test_cleanup_tidy_llm_service_scheduler(store, tmp_path):
    from fundus import cleanup, llm, scheduler, service, tidy
    src, en, de = both(cleanup.decide, store, [1], "bogus", exc=ValueError)
    assert src == en == "action: merge | delete | dispute | reject | later | reopen"
    assert de.startswith("Erlaubte Werte für action:")
    src, en, de = both(tidy.decide, store, [{"action": "x"}], exc=ValueError)
    assert src == en and src.startswith("each decision needs id and action") and de.startswith("Jede Entscheidung braucht")
    src, en, de = both(llm._json_from_text, "no json", exc=ValueError)
    assert src == en == "answer is not JSON: no json" and de == "Die Antwort ist kein JSON: no json"
    src, en, de = both(service.plan, "bogus", exc=ValueError)
    assert src == en == "action: install | uninstall | status"
    src, en, de = both(scheduler.run_now, "bogus", tmp_path / "x.sqlite", exc=ValueError)
    assert src == en and src.startswith("unknown job 'bogus' – one of ") and de.startswith("Unbekannter Job 'bogus' – einer von ")


def test_llm_unavailable_keeps_class(monkeypatch):
    from fundus import embed, llm
    monkeypatch.setattr(llm, "settings", lambda: {"enabled": False})
    src, en, de = both(llm.require, exc=llm.Unavailable)
    assert src == en == "language model switched off (llm_enabled = false)"
    assert de == "Sprachmodell ausgeschaltet (llm_enabled = false)"
    assert issubclass(embed.EmbedUnavailableUserError, embed.EmbedUnavailable) and issubclass(llm.Unavailable, RuntimeError)


def test_coded_errors_answer_with_code():
    e = UserLookupError("datasets.not_found", ref="dataset:5")
    with i18n.use_lang("en"):
        assert i18n.error_payload(e) == {"error": "dataset dataset:5 not found", "code": "datasets.not_found"}
    with i18n.use_lang("de"):
        assert i18n.error_payload(e) == {"error": "Datensatz dataset:5 nicht gefunden", "code": "datasets.not_found"}
    assert isinstance(UserPermissionError("datasets.internal", ref="x"), PermissionError)


# ---------------------------------------------------------------- a request that names no language
def test_request_without_language_keeps_the_written_language():
    from fundus import mcp_server as m

    class Req:
        def __init__(self, headers=None, cookies=None):
            self.headers, self.cookies = {k.lower(): v for k, v in (headers or {}).items()}, cookies or {}
    assert i18n.request_language(Req()) is None                                   # curl, scripts, tests
    assert i18n.request_language(Req({"Accept-Language": "en-GB"})) == "en"
    assert i18n.request_language(Req(cookies={"fundus_lang": "de"})) == "de"
    assert i18n.request_language(Req({"Accept-Language": "fr"})) == "de"          # a language named, unknown → German
    assert i18n.request_language(Req({"Accept-Language": "en"}), header_only=True) is None
    e = UserError("evidence_api.unknown_kind", kind="x", kinds="a")
    with i18n.use_lang(i18n.request_language(Req())):
        assert str(e) == "unknown kind 'x' (one of a)"                           # English original, as before 0.3.8
        assert i18n.tr("datasets.no_project") == "ohne Projekt"                  # German original
    assert m._api_error(Req(), e, 400).body == json.dumps(
        {"error": "unknown kind 'x' (one of a)", "code": "evidence_api.unknown_kind"}, separators=(",", ":")).encode()
