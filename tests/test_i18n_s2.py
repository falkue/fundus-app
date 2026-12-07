"""Server texts of WP-S2 in both languages (0.3.8, docs/v0.3.8/WP-S-server.md): Fundus Cloud, shared projects, slide and
media packages, media library, devices and the app API. Each module group: one text in English (request language), the
text as written without a request (MCP, CLI, timers: byte-identical to before 0.3.8) and the exception classes callers
catch (own classes keep their coded variants: CloudUserError, TeamUserError, CryptoUserError)."""
import asyncio
import json

import pytest

from fundus import i18n
from fundus import mcp_server as m
from test_i18n_server import answer, request


# ---------------------------------------------------------------- crypto (cloud_crypto, pq_crypto, team_crypto)
def test_crypto_messages():
    from fundus import cloud_crypto as cc, pq_crypto as pq, team_crypto as tc
    with pytest.raises(ValueError) as e:
        cc.norm_email("nope")
    assert str(e.value) == "keine gültige E-Mail-Adresse: 'nope'" == e.value.args[0]
    with i18n.use_lang("en"):
        assert str(e.value) == "not a valid email address: 'nope'"
    with pytest.raises(cc.CryptoError) as e:                       # callers catch CryptoError as before
        pq.open_sealed({}, {}, b"ctx")
    assert isinstance(e.value, cc.CryptoUserError) and e.value.code == "pq_crypto.seal_format"
    assert str(e.value) == "unbekanntes oder herabgestuftes Siegel-Format"
    with i18n.use_lang("en"):
        assert str(e.value) == "unknown or downgraded seal format"
        with pytest.raises(ValueError, match="^Project key: 32 bytes expected$"):
            tc.seal_project_key(b"short", {"uid": "u", "box_pk": "a", "kem_pk": "b"}, "t", 1)


# ---------------------------------------------------------------- Fundus Cloud (cloud.py, modules/cloud.py)
def test_cloud_messages(tmp_path):
    from fundus import cloud
    with pytest.raises(cloud.CloudError) as e:
        cloud._require(tmp_path)
    assert isinstance(e.value, cloud.CloudUserError)
    assert str(e.value) == "nicht mit Fundus Cloud verbunden – im Portal unter Verwaltung verbinden"
    with i18n.use_lang("en"):
        assert str(e.value) == "not connected to Fundus Cloud – connect in the portal under Settings"
        with pytest.raises(LookupError, match="^no contact a@example.org$"):
            cloud.set_contact(tmp_path, "a@example.org", "confirm")
    with pytest.raises(LookupError, match="^kein Kontakt a@example.org$"):
        cloud.set_contact(tmp_path, "a@example.org", "confirm")


def test_cloud_routes_and_tools(store):
    from fundus.modules import cloud as mc
    m.configure(store.path)
    try:
        req = request(path_params={"sub": "members"}, headers={"X-Fundus-Lang": "en"})
        assert answer(asyncio.run(m._lang_route(mc.team_api)(req))) == (400, {"error": "team missing",
                                                                            "code": "mod_cloud.team_missing"})
        req = request(path_params={"sub": "members"})
        assert answer(asyncio.run(m._lang_route(mc.team_api)(req))) == (400, {"error": "team fehlt",
                                                                            "code": "mod_cloud.team_missing"})
        # MCP tools: texts as written (English developer message, German message)
        assert json.loads(mc.fundus_cloud(action="bogus")) == {"error": "action: status | share | inbox"}
        assert json.loads(mc.fundus_team(action="members", project="nope")) == \
            {"error": "Projekt nope wird nicht gemeinsam bearbeitet"}
        # a share job runs in the language of the portal request that started it
        for lang, want in ((None, "nicht mit Fundus Cloud verbunden"), ("en", "not connected to Fundus Cloud")):
            job = {}
            mc._cloud_share_job(job, ["project:x"], ["a@example.org"], False, lang)
            assert job["state"] == "error" and job["error"].startswith(want), job
    finally:
        m.configure(m.DEFAULT_DB)


# ---------------------------------------------------------------- shared projects (team, team_db, team_media)
def test_team_messages():
    from fundus import team, team_db
    e = team.LockedByTeam("s1", "a@example.org", "2026-12-06T09:00:00+00:00", "2026-12-06T09:30:00+00:00")
    assert isinstance(e, team.TeamError) and e.email == "a@example.org"
    since, until = team._hm(e.since), team._hm(e.expires)
    assert str(e) == f"gesperrt von a@example.org seit {since} (läuft ab {until})"
    with i18n.use_lang("en"):
        assert str(e) == f"locked by a@example.org since {since} (expires {until})"
        assert str(team.LockedByTeam("s1", None, None, None)).startswith("locked by a member since")
    assert str(team.LockedByTeam("s1", "", None, None)).startswith("gesperrt von einem Mitglied seit")
    with pytest.raises(ValueError, match="^Ungültige Rolle: 'x' – erlaubt: a, b$"):
        team_db._check_kind("x", ("a", "b"), "Rolle")


# ---------------------------------------------------------------- packages (package, media_share)
def test_package_messages(store):
    from fundus import media_share as ms, package as pk
    with pytest.raises(LookupError) as e:
        pk.received_file(store, 5, "x.png")
    assert str(e.value) == "no received package 5"                   # English original stays English without a request
    with i18n.use_lang("de"):
        assert str(e.value) == "kein erhaltenes Paket 5"
    assert str(pk.CASE_LABELS["conflict"]) == "beide geändert"
    assert str(ms.RESTRICT_LABELS["usage_teaching"]) == "nur für die Lehre freigegeben"
    with i18n.use_lang("en"):
        assert str(pk.CASE_LABELS["conflict"]) == "both changed"
        assert str(pk.REASON_LABELS["licence"]) == "dataset with licence restrictions"
        assert str(ms.RESTRICT_LABELS["usage_teaching"]) == "released for teaching only"


# ---------------------------------------------------------------- media library (photos, videos, modules/media)
def test_media_messages(store):
    from fundus import photos
    from fundus.modules import media as mm
    with pytest.raises(ValueError) as e:
        photos._tag_pairs(["bad"])
    assert str(e.value) == "tag 'bad': give {dim, value} or 'dim:value'"
    with i18n.use_lang("de"):
        assert str(e.value) == "Schlagwort 'bad': {dim, value} oder 'dim:value' angeben"
    d = photos.dims(store)
    assert d["setting"]["label"] == "Umgebung" and d["keyword"]["label"] == "Schlagworte"
    office = next(v for v in d["setting"]["values"] if v["value"] == "office")
    assert (office["label"], office["en"]) == ("Büro", "office")
    with i18n.use_lang("en"):
        d = photos.dims(store)
        office = next(v for v in d["setting"]["values"] if v["value"] == "office")
        assert (d["setting"]["label"], d["industry"]["label"], office["label"], office["en"]) == \
            ("Setting", "Industry", "office", "office")
        with pytest.raises(ValueError, match="^action: get \\| use \\| dims \\| folders"):
            mm.photo_one(store, "", action="bogus")
    assert photos.label("setting", "office", "en") + " / " + photos.label("setting", "office", "de") == "office / Büro"
    with i18n.use_lang("de"):
        with pytest.raises(ValueError, match="^action: eine von get \\| use \\| dims"):
            mm.photo_one(store, "", action="bogus")
    e = i18n.UserRuntimeError("videos.no_frame_at", t="1.5")
    assert isinstance(e, RuntimeError) and str(e) == "no frame at 1.5s"
    with i18n.use_lang("de"):
        assert str(e) == "kein Bild bei 1.5 s"


# ---------------------------------------------------------------- devices and the app API
def test_device_and_app_messages(store):
    from fundus import app_api, devices
    with pytest.raises(ValueError) as e:
        devices.create(store, "  ")
    assert str(e.value) == "name: a name for the device, e.g. 'Falks iPhone'"
    with i18n.use_lang("de"):
        assert str(e.value) == "name: ein Name für das Gerät, z. B. 'Falks iPhone'"
        with pytest.raises(ValueError, match="^favorite: true oder false$"):
            app_api.set_favorite(store, 1, "yes", "test")
    with pytest.raises(ValueError, match="^favorite: true \\| false$"):
        app_api.set_favorite(store, 1, "yes", "test")
