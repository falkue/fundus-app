"""0.3 repairs (docs/v0.3/PLAN.md part A): visible search fallback and health, clean start/stop, sessions never verify,
session attribution, duplicate check at write time, usage measurement without polling/noise, aging feedback with bulk
'as proposed', model texts from the settings."""
import asyncio
import json
import logging
import re
import socket
from pathlib import Path

import pytest

from fundus import health
from fundus import mcp_server as m
from fundus import reviews as rv
from test_exhibits import page, png_bytes, reg, write, projects as projects_root  # noqa: F401  (fixture)
from test_reviews import call as api_call

DOC = {"title": "Dealer AI survey 2024", "url": "https://cdk.example/2024", "publisher": "CDK Global", "published": "2024-11"}
TAGS = {"industry": ["automotive-retail"], "topic": ["ai-adoption"]}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "mcp.sqlite"
    m.configure(path)
    yield path
    m.configure(m.DEFAULT_DB)


def call(fn, *a, **kw):
    return json.loads(fn(*a, **kw))


# ------------------------------------------------------------------ 1 search fallback and health
def test_fallback_reasons_in_plain_words():
    assert health.classify(None) is None
    assert health.classify("timeout") == "timeout"
    assert health.classify("error: <urlopen error [Errno 111] Connection refused>") == "unreachable"
    assert health.classify("error: HTTP Error 404: Not Found") == "not_found"
    assert health.classify("error: language model switched off (llm_enabled = false)") == "switched_off"
    assert health.classify("no_embeddings") == "no_embeddings"
    assert "full-text" in health.describe_fallback("timeout")
    assert "Volltext" in health.describe_fallback("error: boom", "de")


def test_search_answer_says_full_text_only(db):
    call(m.fundus_add, "quote", {"text": "AI changes the dealer business", "speaker": "Jane"}, document=DOC, tags=TAGS)
    r = call(m.fundus_search, "dealer business")
    assert r["fallback"] == "no_embeddings" and "full-text" in r["fallback_note"] and r["count"] == 1
    assert call(m.fundus_search, "dealer business", mode="lexical").get("fallback") is None


def test_fallback_stats_and_health(store, monkeypatch, tmp_path):
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"llm_url": "http://127.0.0.1:9", "llm_api": "openai"}))   # closed local port
    monkeypatch.setenv("FUNDUS_CONFIG", str(cfg))
    for fb in (None, None, "timeout", "error: <urlopen error [Errno 111] Connection refused>"):
        store.db.execute("INSERT INTO search_log(actor, query, mode, fallback) VALUES ('mcp', 'x', 'hybrid', ?)", (fb,))
    store.db.execute("INSERT INTO search_log(ts, actor, query, mode, fallback) VALUES ('2020-01-01 00:00:00', 'mcp', 'x', "
                     "'hybrid', 'timeout')")
    store.db.commit()
    s = health.fallback_stats(store)
    assert s["searches"] == 4 and s["fallbacks"] == 2 and s["share"] == 0.5
    assert s["by_reason"] == {"timeout": 1, "unreachable": 1} and s["last_fallback"]["class"] == "unreachable"
    health.forget()
    h = health.health(store, force=True)
    assert h["embedding"]["state"] == "unreachable" and h["search"]["state"] == "down" and not h["ok"]
    assert h["llm"]["enabled"] and h["search"]["fallbacks"] == 2
    assert health.embedding_check(store)["cached"]                       # second call within 60 s: cache
    cfg.write_text(json.dumps({"llm_enabled": False}))
    h = health.health(store)
    assert h["embedding"]["state"] == "off" and h["search"]["state"] == "off" and h["ok"]


def test_health_probe_ok_against_fake_endpoint(store, monkeypatch, tmp_path):
    from fundus import llm
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"llm_url": "http://fake:1", "llm_api": "openai", "llm_model_embed": "emb"}))
    monkeypatch.setenv("FUNDUS_CONFIG", str(cfg))
    monkeypatch.setattr(llm, "get", lambda url, timeout, s=None: {"data": [{"id": "emb"}]})
    health.forget()
    assert health.embedding_check(store, force=True)["state"] == "ok"
    monkeypatch.setattr(llm, "get", lambda url, timeout, s=None: {"data": [{"id": "other"}]})
    assert health.embedding_check(store, force=True)["state"] == "model_missing"
    health.forget()


def test_health_api(db):
    code, h = api_call(m, m.health_api, path="/api/health")
    assert code == 200 and {"search", "llm", "embedding", "ok"} <= set(h)
    assert {"searches", "fallbacks", "share", "last_fallback", "state", "label"} <= set(h["search"])
    # 0.3.6: the portal's "Was ist neu" tour compares this version with what the browser has seen
    assert h["version"] == m._fundus_version() and re.fullmatch(r"\d+\.\d+\.\d+(\.\d+)?", h["version"])


# ------------------------------------------------------------------ 2 start and stop
def test_wait_for_address():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.listen()
    try:
        assert m.wait_for_address("127.0.0.1", port, timeout=0.3, step=0.1) is False      # port in use
    finally:
        s.close()
    assert m.wait_for_address("127.0.0.1", port, timeout=0.3, step=0.1) is True
    assert m.wait_for_address("192.0.2.77", port, timeout=0.3, step=0.1) is False         # address not assigned


def test_unit_template_has_stop_and_restart_limits():
    unit = (Path(__file__).resolve().parent.parent / "deploy" / "fundus-mcp.service").read_text()
    assert "TimeoutStopSec=" in unit and "RestartSec=" in unit and "StartLimitIntervalSec=0" in unit


def test_polling_requests_left_out_of_access_log():
    assert m.is_polling("GET", "/api/exhibits") and m.is_polling("GET", "/api/research?stats=1")
    assert not m.is_polling("GET", "/api/exhibits/contoso/x") and not m.is_polling("POST", "/api/collections")
    m._quiet_polling_access_log()
    log = logging.getLogger("uvicorn.access")
    rec = lambda path, code=200: logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',  # noqa: E731
                                                   ("1.2.3.4:5", "GET", path, "1.1", code), None)
    assert log.filters and not all(f.filter(rec("/api/trash")) for f in log.filters)
    assert all(f.filter(rec("/api/datasets/3")) for f in log.filters)
    assert all(f.filter(rec("/api/trash", 500)) for f in log.filters)          # errors stay visible


# ------------------------------------------------------------------ 3 sessions never verify; list session verifications
def test_session_verified_listing(store):
    from fundus import verify
    a = store.add("observation", {"metric": "A", "value": 1, "period": "2024"})
    b = store.add("observation", {"metric": "B", "value": 2, "period": "2024"})
    c = store.add("observation", {"metric": "C", "value": 3, "period": "2024"})
    for iid, actor in ((a, "mcp"), (b, "mcp:SPARK CLIENT X"), (c, "gemini")):
        with store.batch(actor):
            store.update("observation", iid, {"status": "verified"})
            store.log("observation", iid, "verify", {"note": "n"})
    with store.batch("gemini"):
        store.log("observation", b, "verify", {"note": "independent"})
    store.db.commit()
    out = verify.session_verified(store)
    refs = {i["ref"]: i for i in out["items"]}
    assert set(refs) == {f"observation:{a}", f"observation:{b}"} and out["total"] == 2
    assert refs[f"observation:{b}"]["also_independent"] == "gemini" and refs[f"observation:{a}"]["also_independent"] is None
    assert out["by_actor"] == {"mcp": 1, "mcp:SPARK CLIENT X": 1}
    assert store.db.execute("SELECT status FROM observation WHERE id = ?", (a,)).fetchone()[0] == "verified"   # unchanged


# ------------------------------------------------------------------ 4 session attribution
def test_actor_from_header_query_and_client():
    assert m.actor_for({"x-fundus-session": "SPARK CLIENT Fabrikam"}) == "mcp:SPARK CLIENT Fabrikam"
    assert m.actor_for({}, {"session": "SPARK RES  AOM"}) == "mcp:SPARK RES AOM"
    assert m.actor_for(None, None, "claude-code") == "mcp:claude-code"
    assert m.actor_for(None) == "mcp"
    assert m.session_label("x\n\x00y" + "z" * 200) == "x y" + "z" * 77


def test_context_actor_reads_request_and_client_info():
    class O:
        def __init__(self, **kw):
            self.__dict__.update(kw)
    ctx = O(request_context=O(request=O(headers={"x-fundus-session": "SPARK SW Fundus"}, query_params={}),
                              session=O(client_params=O(clientInfo=O(name="claude-code")))))
    assert m._context_actor(ctx) == "mcp:SPARK SW Fundus"
    ctx.request_context.request.headers = {}
    assert m._context_actor(ctx) == "mcp:claude-code"
    assert m._context_actor(None) == "mcp"


def test_writes_record_the_session(db, monkeypatch):
    monkeypatch.setattr(m, "_context_actor", lambda ctx: "mcp:SPARK CLIENT Northwind")
    server = m.build_server()
    asyncio.run(server.call_tool("fundus_add", {"kind": "quote", "fields": {"text": "Q1", "speaker": "S"}, "document": DOC,
                                                "tags": TAGS}))
    actors = {a for (a,) in m._store().db.execute("SELECT DISTINCT actor FROM changelog WHERE item_kind = 'quote'")}
    assert actors == {"mcp:SPARK CLIENT Northwind"}
    call(m.fundus_add, "quote", {"text": "Q2", "speaker": "S"}, document=DOC, tags=TAGS)        # direct call: plain 'mcp'
    assert m._store().db.execute("SELECT actor FROM changelog WHERE item_kind = 'quote' ORDER BY id DESC").fetchone()[0] == "mcp"


# ------------------------------------------------------------------ 5 duplicates at write time
def test_add_returns_existing_item_instead_of_duplicate(db):
    r = call(m.fundus_add, "observation", {"metric": "Dealers using AI", "value": 55, "unit": "%", "period": "2024"},
             document=DOC, tags=TAGS)
    assert r["created"]
    d = call(m.fundus_add, "observation", {"metric": "Share of dealers using AI", "value": 55.0, "unit": "percent",
                                           "period": "2024", "geo": None, "locator": "chart 3"},
             document={**DOC, "url": "https://www.cdk.example/2024/"}, tags=TAGS)
    assert not d["created"] and d["exists"] == f"observation:{r['id']}" and "already exists" in d["note"]
    assert "locator" in d["note"]                                                    # missing field filled
    assert call(m.fundus_get, "observation", str(r["id"]))["locator"] == "chart 3"
    other = call(m.fundus_add, "observation", {"metric": "Dealers using AI", "value": 56, "unit": "%", "period": "2024"},
                 document=DOC, tags=TAGS)
    assert other["created"]                                                          # another value: new item
    women = call(m.fundus_add, "observation", {"metric": "Women dealers using AI", "value": 55, "unit": "%", "period": "2024"},
                 document=DOC, tags=TAGS)
    assert women["created"]                                                          # distinguishing word
    q1 = call(m.fundus_add, "quote", {"text": "AI will not replace the advisor.", "speaker": "Jane Doe"}, document=DOC, tags=TAGS)
    q2 = call(m.fundus_add, "quote", {"text": "AI will not replace the advisor", "speaker": "jane doe"}, document=DOC, tags=TAGS)
    assert q2["exists"] == f"quote:{q1['id']}"


def test_duplicate_check_never_reveals_other_projects_internal_items(db):
    secret = call(m.fundus_add, "fact", {"kind": "event", "title": "Client X launches AI desk", "visibility": "internal"},
                  document=DOC, tags=TAGS, project="client-x")
    r = call(m.fundus_add, "fact", {"kind": "event", "title": "Client X launches AI desk!", "visibility": "internal"},
             document=DOC, tags=TAGS, project="client-y")
    assert r["created"] and r["id"] != secret["id"]
    own = call(m.fundus_add, "fact", {"kind": "event", "title": "client x launches ai desk", "visibility": "internal"},
               document=DOC, tags=TAGS, project="client-x")
    assert own["exists"] == f"fact:{secret['id']}"


def test_add_series_reports_existing_definition(db):
    a = call(m.fundus_add_series, "cdk-dealer-ai", "Share of dealers using AI", unit="%", publisher="CDK Global")
    assert a["series_id"] == "cdk-dealer-ai"
    b = call(m.fundus_add_series, "dealer-ai-share", "Share of  dealers using AI", unit="%", publisher="CDK Global")
    assert b["exists"] == "series:cdk-dealer-ai" and not b["created"]
    c = call(m.fundus_add_series, "dealer-ai-eur", "Share of dealers using AI", unit="EUR")
    assert c["series_id"] == "dealer-ai-eur"                                         # other unit: new series


# ------------------------------------------------------------------ 6 measurement
def test_usage_noise_cleanup(store):
    from fundus import dataset_catalog as cat
    st = store
    st.db.execute("PRAGMA foreign_keys = OFF")         # usage rows only; no datasets needed
    for did in (1, 2, 3):        # one burst of the Research-Dashboard timer
        st.db.execute("INSERT INTO dataset_use(ts, dataset_id, tool, actor) VALUES ('2026-12-01 03:10:23', ?, 'show', 'mcp')", (did,))
    st.db.execute("INSERT INTO dataset_use(ts, dataset_id, tool, actor) VALUES ('2026-12-01 09:00:00', 1, 'show', 'mcp')")
    st.db.execute("INSERT INTO dataset_use(ts, dataset_id, tool, actor) VALUES ('2026-12-01 03:10:23', 1, 'show', 'cli')")
    st.db.commit()
    dry = cat.usage_noise(st)
    assert dry["rows"] == 3 and dry["deleted"] == 0 and dry["last_days"] == {"2026-12-01": 3}
    assert st.db.execute("SELECT count(*) FROM dataset_use").fetchone()[0] == 5
    done = cat.usage_noise(st, apply=True)
    assert done["deleted"] == 3 and st.db.execute("SELECT count(*) FROM dataset_use").fetchone()[0] == 2


def test_portal_views_counted_apart_from_tool_calls(db):
    from fundus import metrics
    code, _ = api_call(m, m.usage_api, "POST", "/api/usage", body={"view": "daten"})
    assert code == 200
    assert api_call(m, m.usage_api, "POST", "/api/usage", body={"view": "../x"})[0] == 400
    m.record_usage("fundus_search")
    st = m._store()
    assert {t for (t,) in st.db.execute("SELECT tool FROM usage")} == {"portal:daten", "fundus_search"}
    import datetime as dt
    act = metrics._activity(st, dt.date.today())
    assert act["portalViews30d"] == [{"view": "daten", "views": 1}]
    assert [x["tool"] for x in act["toolCalls30d"]] == ["fundus_search"]


# ------------------------------------------------------------------ 7 aging feedback, bulk 'as proposed'
def _slides(store, root, n=2):
    return [reg(store, write(root, f"Contoso/exhibits/s-{i}", page(f"S {i}"), png=png_bytes(rgb=(10 * i, 20, 30))))["exhibit_id"]
            for i in range(n)]


def test_feedback_age_and_stale(store, projects_root):
    e1, _ = _slides(store, projects_root)
    old = rv.add(store, e1, "Quelle fehlt", source="ai")
    new = rv.add(store, e1, "Titel kürzen", source="ai")
    store.db.execute("UPDATE feedback SET created_at = datetime('now', '-20 days') WHERE id = ?", (rv.fid(old["ref"]),))
    store.db.commit()
    inbox = rv.inbox(store, project="contoso")
    items = {d["ref"]: d for s in inbox["slides"] for d in s["items"]}
    assert items[old["ref"]]["age_days"] == 20 and items[old["ref"]]["stale"]
    assert items[new["ref"]]["age_days"] == 0 and "stale" not in items[new["ref"]]
    assert inbox["stale"] == 1 and inbox["stale_days"] == 14
    c = rv.open_counts(store, "contoso")
    assert c["stale"] == 1 and c["exhibits"][e1]["stale"] == 1


def test_accept_and_resolve_as_proposed(store, projects_root):
    e1, e2 = _slides(store, projects_root)
    a = rv.add(store, e1, "Quelle fehlt", source="ai", note="https://bfs.admin.ch/x")
    b = rv.add(store, e2, "Zahl prüfen", source="ai")
    c = rv.add(store, e2, "Farbe", source="ai")
    rv.resolve(store, [b["ref"]], "decision", "BFS oder OECD? Vorschlag: BFS-Zahl nehmen")
    rv.resolve(store, [c["ref"]], "rejected", "passt so")
    out = rv.accept_as_proposed(store, [a["ref"], b["ref"], c["ref"]], actor="portal")
    assert out["accepted"] == [a["ref"], b["ref"]] and out["skipped"][0]["id"] == c["ref"]
    rows = {r["id"]: r for r in store.db.execute("SELECT * FROM feedback")}
    assert rows[rv.fid(b["ref"])]["status"] == "open" and "BFS-Zahl nehmen" in rows[rv.fid(b["ref"])]["instruction"]
    assert "bfs.admin.ch" in rows[rv.fid(a["ref"])]["instruction"]
    # a session: resolve several points as proposed – only slides with a newer version
    reg(store, write(projects_root, "Contoso/exhibits/s-0", page("S 0 neu"), png=png_bytes(rgb=(1, 2, 3))))
    res = rv.resolve(store, [a["ref"], b["ref"]], "as_proposed", "")
    assert res["resolved"] == [a["ref"]] and res["skipped"][0]["id"] == b["ref"]
    row = store.db.execute("SELECT status, resolution FROM feedback WHERE id = ?", (rv.fid(a["ref"]),)).fetchone()
    assert row[0] == "incorporated" and row[1].startswith("wie vorgeschlagen umgesetzt: Quelle fehlt")


def test_feedback_api_bulk_actions(db, projects_root):
    st = m._store()
    e1, _ = _slides(st, projects_root)
    a = rv.add(st, e1, "Quelle fehlt", source="ai")
    b = rv.add(st, e1, "Achse beschriften", source="ai")
    code, out = api_call(m, m.feedback_api, "POST", "/api/feedback", body={"action": "accept", "ids": [a["ref"]]})
    assert code == 200 and out["accepted"] == [a["ref"]]
    code, out = api_call(m, m.feedback_api, "POST", "/api/feedback",
                         body={"action": "resolve", "ids": [b["ref"]], "outcome": "answered", "note": "Achse ist beschriftet"})
    assert code == 200 and out["resolved"] == [b["ref"]]
    code, g = api_call(m, m.feedback_api, path="/api/feedback")
    assert code == 200 and all("age_days" in d for s in g["slides"] for d in s["items"])


# ------------------------------------------------------------------ 8 model texts from the settings
def test_no_fixed_model_names_in_portal_texts():
    js = (Path(__file__).resolve().parent.parent / "portal" / "js" / "views" / "daten-katalog.js").read_text()
    assert "Gemma" not in js and "/api/health" in js
