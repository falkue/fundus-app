"""Server texts in the language of the request (0.3.8 WP-S1, fundus/i18n.py; PLAN 8): language order header → cookie →
Accept-Language, one language per concurrent request, coded errors as {error, code}, the settings schema in both
languages, the iPhone app API (header only, codes unchanged), MCP tools and the CLI unchanged, catalogue consistency."""
import asyncio
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fundus import admin, i18n
from fundus import mcp_server as m
from fundus.i18n import UserError, UserLookupError, UserPermissionError
from test_admin import files  # noqa: F401  (fixture)
from test_app_api import app  # noqa: F401  (fixture)
from test_exhibits import projects as projects_root  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent


class Req:
    """The two attributes lang_from_request reads."""

    def __init__(self, headers=None, cookies=None):
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.cookies = cookies or {}


def request(method="GET", path="/", body=None, headers=None, path_params=None):
    from starlette.requests import Request
    raw = json.dumps(body).encode() if body is not None else b""
    hdr = [(b"host", b"127.0.0.1:8010"), (b"content-type", b"application/json")]
    hdr += [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": path, "path_params": path_params or {}, "query_string": b"",
             "headers": hdr}
    sent = []

    async def receive():
        if sent:
            return {"type": "http.disconnect"}
        sent.append(1)
        return {"type": "http.request", "body": raw, "more_body": False}
    return Request(scope, receive)


def answer(resp):
    return resp.status_code, json.loads(resp.body)


# ---------------------------------------------------------------- language of a request
@pytest.mark.parametrize("headers, cookies, want", [
    ({"X-Fundus-Lang": "en"}, {"fundus_lang": "de"}, "en"),                    # header beats cookie
    ({"X-Fundus-Lang": "de", "Accept-Language": "en"}, {"fundus_lang": "en"}, "de"),
    ({"Accept-Language": "de"}, {"fundus_lang": "en"}, "en"),                  # cookie beats Accept-Language
    ({"Accept-Language": "en-GB,en;q=0.9"}, {}, "en"),
    ({"Accept-Language": "fr-CH, fr;q=0.9, en;q=0.8, de;q=0.7"}, {}, "en"),   # first known by weight
    ({"Accept-Language": "de;q=0.5, en;q=0.9"}, {}, "en"),
    ({"Accept-Language": "en;q=0"}, {}, "de"),                                 # q=0 = not acceptable
    ({"Accept-Language": "fr"}, {}, "de"),                                     # unknown → German
    ({}, {}, "de"),
    ({"X-Fundus-Lang": "xx"}, {"fundus_lang": "en"}, "en"),                    # invalid header falls through
    ({"X-Fundus-Lang": "EN-gb"}, {}, "en"),
    ({}, {"fundus_lang": "klingon"}, "de"),
])
def test_lang_from_request_order(headers, cookies, want):
    assert i18n.lang_from_request(Req(headers, cookies)) == want


def test_header_only_ignores_cookie_and_accept_language():
    r = Req({"Accept-Language": "en"}, {"fundus_lang": "en"})
    assert i18n.lang_from_request(r, header_only=True) == "de"
    assert i18n.lang_from_request(Req({"X-Fundus-Lang": "en"}), header_only=True) == "en"


def test_use_lang_restores_and_nests():
    assert i18n.request_lang() is None and i18n.current_lang() == "de"
    with i18n.use_lang("en"):
        assert i18n.current_lang() == "en"
        with i18n.use_lang("de"):
            assert i18n.current_lang() == "de"
        assert i18n.current_lang() == "en"
    assert i18n.request_lang() is None


def test_concurrent_requests_keep_their_language():
    """Two requests interleave on one event loop and hop into worker threads: each sees only its own language."""
    from starlette.concurrency import run_in_threadpool
    seen = []

    async def handler(request):
        first = i18n.current_lang()
        await asyncio.sleep(0.01)                                   # the other request runs here
        in_thread = await run_in_threadpool(i18n.current_lang)
        await asyncio.sleep(0.01)
        seen.append((request.headers["x-fundus-lang"], first, in_thread, i18n.current_lang()))
        return i18n.tr("admin.no_changes")
    wrapped = m._lang_route(handler)

    async def both():
        return await asyncio.gather(*(wrapped(Req({"X-Fundus-Lang": lang})) for lang in ("en", "de") * 5))
    texts = asyncio.run(both())
    assert texts == ["no changes", "keine Änderungen"] * 5
    assert all(want == a == b == c for want, a, b, c in seen) and len(seen) == 10
    assert i18n.request_lang() is None


def test_concurrent_threads_get_their_settings_schema(files):  # noqa: F811
    """Real route, parallel threads (as uvicorn's worker threads): the settings schema per request language."""
    handler = m._lang_route(m.admin_api)
    barrier = threading.Barrier(4)

    def one(lang):
        barrier.wait()
        code, v = answer(asyncio.run(handler(request(path="/api/admin/settings", path_params={"sub": "settings"},
                                                     headers={"Cookie": f"fundus_lang={lang}"}))))
        return lang, code, v["groups"][0]["title"], v["groups"][1]["fields"][0]["label"]
    with ThreadPoolExecutor(4) as pool:
        out = list(pool.map(one, ["en", "de", "en", "de"]))
    for lang, code, title, label in out:
        assert code == 200
        assert (title, label) == (("General", "Use a language model") if lang == "en" else ("Allgemein", "Sprachmodell verwenden"))


# ---------------------------------------------------------------- errors
def test_user_error_classes():
    e = UserError("admin.unknown_setting", key="nope")
    assert isinstance(e, ValueError) and e.code == "admin.unknown_setting" and e.vars == {"key": "nope"}
    assert str(e) == "unbekannte Einstellung „nope“" == e.args[0]          # German without a request
    with i18n.use_lang("en"):
        assert str(e) == "unknown setting “nope”"                           # read in English …
        late = UserError("admin.no_changes")
    assert late.args[0] == "no changes" and str(late) == "keine Änderungen"  # … args keep the language of the raise
    assert isinstance(UserLookupError("admin.no_changes"), LookupError)
    assert isinstance(UserPermissionError("admin.no_changes"), PermissionError)
    with pytest.raises(ValueError, match="keine Änderungen"):                # existing `except ValueError` still works
        admin.save({})


@pytest.mark.parametrize("exc, status", [(UserError, 400), (UserLookupError, 404), (UserPermissionError, 403)])
def test_api_call_answers_error_and_code(store, exc, status):
    m.configure(store.path)

    def fail(st):
        raise exc("admin.unknown_setting", key="x")
    code, body = answer(m._api_call(request(headers={"X-Fundus-Lang": "en"}), fail))
    assert (code, body) == (status, {"error": "unknown setting “x”", "code": "admin.unknown_setting"})
    code, body = answer(m._api_call(request(), fail))
    assert (code, body) == (status, {"error": "unbekannte Einstellung „x“", "code": "admin.unknown_setting"})
    code, body = answer(m._api_call(request(headers={"Cookie": "fundus_lang=en"}),
                                    lambda st: (_ for _ in ()).throw(ValueError("plain text"))))
    assert (code, body) == (400, {"error": "plain text"})                    # uncoded errors: as before, no code
    code, body = answer(m._api_call(request(), lambda st: (_ for _ in ()).throw(KeyError("gone"))))
    assert (code, body) == (404, {"error": "gone"})
    m.configure(m.DEFAULT_DB)


def test_api_error_rerenders_and_api_fail():
    with i18n.use_lang("de"):
        e = UserError("admin.no_changes")                                    # raised while German was active
    code, body = answer(m._api_error(request(headers={"X-Fundus-Lang": "en"}), e, 400, status="x"))
    assert (code, body) == (400, {"error": "no changes", "code": "admin.no_changes", "status": "x"})
    code, body = answer(m._api_fail(request(headers={"Accept-Language": "en-GB"}), "admin.unknown_setting", 400, key="k"))
    assert body == {"error": "unknown setting “k”", "code": "admin.unknown_setting"}


def test_lazy_label_inside_an_error_follows_the_request(files, store):  # noqa: F811
    m.configure(store.path)
    body = {"changes": {"llm_url": "ftp://x"}}
    for lang, want in (("en", "Server (chat and images): address starting with http:// or https:// expected"),
                       ("de", "Server (Chat und Bilder): Adresse mit http:// oder https:// erwartet")):
        req = request("POST", "/api/admin/settings", body=body, path_params={"sub": "settings"},
                      headers={"Cookie": f"fundus_lang={lang}"})
        code, out = answer(asyncio.run(m._lang_route(m.admin_api)(req)))
        assert (code, out) == (400, {"error": want, "code": "admin.url_expected"})
    m.configure(m.DEFAULT_DB)


# ---------------------------------------------------------------- the settings schema over the real routes
def _all_texts(v):
    for g in v["groups"]:
        yield g["title"]
        yield g["lede"]
        for f in g["fields"]:
            for k in ("label", "help", "warn", "placeholder"):
                if k in f:
                    yield f[k]
            for o in f.get("options", []):
                yield o["label"]


def test_settings_schema_in_both_languages(files, projects_root, tmp_path):  # noqa: F811
    m.configure(tmp_path / "t.sqlite")
    server = m.build_server()
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.testclient import TestClient
    c = TestClient(server.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1",
                                              transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)))
    de = c.get("/api/admin/settings").json()
    en = c.get("/api/admin/settings", headers={"X-Fundus-Lang": "en"}).json()
    via_cookie = c.get("/api/admin/settings", headers={"Cookie": "fundus_lang=en"}).json()
    via_accept = c.get("/api/admin/settings", headers={"Accept-Language": "en-GB,en;q=0.9"}).json()
    assert en == via_cookie == via_accept
    assert [g["title"] for g in de["groups"]] == ["Allgemein", "Sprachmodell", "Gemini"]
    assert [g["title"] for g in en["groups"]] == ["General", "Language model", "Gemini"]
    f_de = {f["key"]: f for g in de["groups"] for f in g["fields"]}
    f_en = {f["key"]: f for g in en["groups"] for f in g["fields"]}
    assert f_de["module_media"]["options"][1] == {"value": "on", "label": "Immer zeigen"}
    assert f_en["module_media"]["options"][1] == {"value": "on", "label": "Always show"}
    assert f_de["llm_embed_url"]["placeholder"] == "leer = wie oben" and f_en["llm_embed_url"]["placeholder"] == "empty = as above"
    assert f_de["llm_url"]["placeholder"] == f_en["llm_url"]["placeholder"] == "http://127.0.0.1:8001/v1"
    assert set(f_de) == set(f_en) and all(f_de[k]["kind"] == f_en[k]["kind"] for k in f_de)     # data unchanged
    for texts in (list(_all_texts(de)), list(_all_texts(en))):
        assert all(isinstance(t, str) and t and not t.startswith("admin.") for t in texts)
    same = {"Gemini", "Ollama", "Vertex AI Express", "Google AI Studio (Gemini API)", "Region (Vertex AI)", "global",
            "http://127.0.0.1:8001/v1", "gemini-4-argon=Gemini 4; gemini-3.8-flash=Flash"}     # names and examples
    assert set(_all_texts(de)) & set(_all_texts(en)) == same
    setup = c.get("/api/admin/setup", headers={"X-Fundus-Lang": "en"}).json()
    assert [s["label"] for s in setup["steps"]][:2] == ["Installation name", "Connect Claude Code"]
    m.configure(m.DEFAULT_DB)


def test_german_settings_schema_is_byte_identical():
    """The German texts are the pre-0.3.8 literals (snapshot of 6.12.2026, a few samples incl. typography)."""
    v = i18n.resolve(admin.GROUPS)
    f = {x["key"]: x for g in v for x in g["fields"]}
    assert v[1]["lede"].startswith("Sprach-, Bild- und Embedding-Modell für Beschreibungen, Fragen, Verschlagwortung")
    assert f["site_label"]["help"] == "Erscheint in Statistik und MCP-Hinweisen, z. B. „Spark (Hero)“."
    assert f["vertex_models"]["help"] == "„id=Bezeichnung; …“ – das erste ist das Standardmodell. Leer: eingebaute Liste."
    assert f["vertex_auth"]["options"][0] == ("auto", "Automatisch (Dienstkonto → API-Schlüssel → gcloud)")
    assert f["llm_model_embed"]["warn"].endswith("sonst findet die semantische Suche nichts.")


def test_route_wrapping(projects_root, tmp_path):  # noqa: F811
    """Every custom route runs in the request language; the MCP endpoint is not wrapped (tools keep their texts)."""
    m.configure(tmp_path / "t.sqlite")
    server = m.build_server()
    app_ = server.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    routes = [r for r in app_.routes if getattr(r, "path", None)]
    custom = [r for r in routes if r.path != "/mcp"]
    assert custom and all(hasattr(r.endpoint, "__wrapped__") for r in custom), [r.path for r in custom if not hasattr(r.endpoint, "__wrapped__")]
    assert not any(hasattr(getattr(r, "endpoint", None) or getattr(r, "app", None), "__wrapped__") for r in routes if r.path == "/mcp")
    m.configure(m.DEFAULT_DB)


# ---------------------------------------------------------------- iPhone app API: codes unchanged, header only
def test_app_api_message_follows_only_the_header(app):  # noqa: F811
    c, info = app
    r = c.get("/api/app/v1/library", headers={"Accept-Language": "en-GB", "Cookie": "fundus_lang=en"})
    assert r.status_code == 401 and r.json() == {"error": "token_missing", "message": "Kein Geräteschlüssel gesendet."}
    r = c.get("/api/app/v1/library", headers={"X-Fundus-Lang": "en"})
    assert r.status_code == 401 and r.json() == {"error": "token_missing", "message": "No device key sent."}
    h = {"Authorization": f"Bearer {info['token']}"}
    r = c.get("/api/app/v1/sets/999999", headers=h)
    assert r.json() == {"error": "set_not_found", "message": "Foliensatz nicht gefunden."}
    r = c.get("/api/app/v1/sets/999999", headers={**h, "X-Fundus-Lang": "en"})
    assert r.status_code == 404 and r.json() == {"error": "set_not_found", "message": "Slide set not found."}


# ---------------------------------------------------------------- MCP and CLI unchanged
def test_mcp_tools_keep_their_texts(files, store):  # noqa: F811
    m.configure(store.path)
    assert json.loads(m._run(lambda st: admin.save({}))) == {"error": "keine Änderungen"}
    assert i18n.request_lang() is None
    m.configure(m.DEFAULT_DB)


def test_source_language_outside_a_request(tmp_path, monkeypatch):
    """Messages written in English (listed under "@source" in en.json) stay English for MCP and CLI and get their German
    version only in a German request – the rule that lets S2–S4 convert the English developer messages."""
    (tmp_path / "de.json").write_text(json.dumps({"x.dev": "Aktion muss {a} sein", "x.de": "Deutsch"}), encoding="utf-8")
    (tmp_path / "en.json").write_text(json.dumps({"@source": ["x.dev"], "x.dev": "action must be {a}", "x.de": "German"}),
                                      encoding="utf-8")
    monkeypatch.setattr(i18n, "LOCALES_DIR", tmp_path)
    i18n.reload()
    try:
        assert str(UserError("x.dev", a="list")) == "action must be list"       # no request: as written
        assert i18n.tr("x.de") == "Deutsch"
        with i18n.use_lang("de"):
            assert str(UserError("x.dev", a="list")) == "Aktion muss list sein"
        with i18n.use_lang("en"):
            assert i18n.tr("x.de") == "German"
    finally:
        monkeypatch.undo()
        i18n.reload()


def test_cli_process_stays_german():
    env = {**os.environ, "LANG": "en_GB.UTF-8", "LC_ALL": "en_GB.UTF-8", "LANGUAGE": "en"}
    code = ("from fundus import admin, i18n\n"
            "try:\n    admin._clean(admin.FIELDS['llm_embed_dim'], 'x')\nexcept ValueError as e:\n    print(i18n.current_lang(), e)\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, env=env, timeout=60)
    assert out.stdout.strip() == "de Gespeicherte Embedding-Dimension: ganze Zahl erwartet", out.stderr


# ---------------------------------------------------------------- catalogue and plural
def test_catalogue_is_consistent():
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "server-messages.py"), "--check"], capture_output=True,
                         text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr
    assert {x["id"] for x in i18n.LANGUAGES} <= {p.stem for p in i18n.LOCALES_DIR.glob("*.json")}


def test_admin_has_no_literal_texts_left():
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "server-messages.py"), "--list", "admin.py"],
                         capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0 and out.stdout.strip() == "", out.stdout


@pytest.mark.parametrize("lang, n, cat", [("de", 1, "one"), ("de", 0, "other"), ("en", 2, "other"), ("en", 1.5, "other"),
                                          ("uk", 1, "one"), ("uk", 3, "few"), ("uk", 11, "many"), ("uk", 22, "few"),
                                          ("pl", 5, "many"), ("ar", 2, "two"), ("ar", 0, "zero"), ("fr", 0, "one"),
                                          ("ja", 1, "other"), ("xx", 1, "one")])
def test_plural_categories(lang, n, cat):
    assert i18n.plural_category(n, lang) == cat


def test_tr_plural_placeholders_and_fallback():
    with i18n.use_lang("en"):
        assert i18n.tr("admin.test.models_found", n=1, models="a", more="") == "1 model: a"
        assert i18n.tr("admin.test.models_found", n=7, models="a, b", more=" …") == "7 models: a, b …"
        assert i18n.tr("admin.unknown_setting") == "unknown setting “{key}”"   # missing variable stays visible
        assert i18n.tr("no.such.code") == "no.such.code"
    with i18n.use_lang("de"):
        assert i18n.tr("admin.test.models_found", n=1, models="a", more="") == "1 Modell(e): a"
    assert i18n.pick({"de": "Hallo", "en": "Hello"}) == "Hallo"
    with i18n.use_lang("en"):
        assert i18n.pick({"de": "Hallo", "en": "Hello", "fr": "Bonjour"}) == "Hello"
        assert i18n.pick({"de": "Nur Deutsch"}) == "Nur Deutsch"
