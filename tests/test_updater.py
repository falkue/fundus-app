"""Updates from the portal (0.3.8.3, fundus/updater.py): version check against a local bare repository as `origin`,
offer, preconditions, the install run (pip, migrations, restart and health replaced) with rollback, REST guards.
No network: origin is a directory."""
import asyncio
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from fundus import i18n, updater
from test_i18n_server import answer, request


def sh(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def release(work: Path, version: str, note: str):
    (work / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
    old = (work / "CHANGELOG.md").read_text() if (work / "CHANGELOG.md").exists() else "# Changes\n"
    head, _, rest = old.partition("\n")
    (work / "CHANGELOG.md").write_text(f"{head}\n\n## {version} – {note}\n\n- {note} details\n{rest}")
    sh(work, "add", "-A")
    sh(work, "commit", "-qm", f"release {version}")
    sh(work, "tag", "-a", f"v{version}", "-m", f"v{version}")
    sh(work, "push", "-q", "origin", "HEAD:main", f"v{version}")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """upstream work repo → bare origin → the installation (a clone at v0.1.0)."""
    origin, work, inst = tmp_path / "origin.git", tmp_path / "work", tmp_path / "inst"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    for r in (work,):
        sh(r, "config", "user.email", "t@example.org")
        sh(r, "config", "user.name", "T")
        sh(r, "remote", "add", "origin", str(origin))
    release(work, "0.1.0", "first")
    subprocess.run(["git", "clone", "-q", str(origin), str(inst)], check=True)
    sh(inst, "config", "user.email", "t@example.org")
    sh(inst, "config", "user.name", "T")
    monkeypatch.setenv("FUNDUS_UPDATE_REPO", str(inst))
    monkeypatch.setenv("FUNDUS_UPDATE_INSTALL", "1")
    monkeypatch.setenv("FUNDUS_UPDATE_CHECK", "1")
    data = tmp_path / "data"
    data.mkdir()
    db = data / "fundus.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE review (id INTEGER PRIMARY KEY, gemini_state TEXT)")
    con.commit()
    con.close()
    monkeypatch.setenv("FUNDUS_DB", str(db))           # never the live data/update/
    return {"origin": origin, "work": work, "inst": inst, "data": data, "db": db}


class FakeInstaller(updater.Installer):
    """Real git steps; pip, migrations, restart and health replaced."""
    healthy = True

    def pip_install(self):
        self.calls = getattr(self, "calls", []) + ["pip"]

    def migrate(self):
        self.calls = getattr(self, "calls", []) + ["migrate"]


def installer(r, tag, healthy=True, restart="systemd", **kw):
    inst = FakeInstaller(tag, str(r["db"]), r["data"], repo=r["inst"], restart=restart, health_url="http://x",
                         restarter=lambda mode: mode != "none", health=lambda want: healthy, **kw)
    return inst


# ---------------------------------------------------------------- versions
def test_parse_and_compare_versions():
    assert updater.parse_version("v0.3.8.2") == (0, 3, 8, 2)
    assert updater.parse_version("0.3.8") == (0, 3, 8, 0) < updater.parse_version("0.3.8.1")
    assert updater.parse_version("v0.3.10") > updater.parse_version("v0.3.9.9")
    for bad in ("v1", "latest", "v0.3.8-rc1", "v0.3.8.2.1", "", None, "v0.3;rm"):
        assert updater.parse_version(bad) is None
    assert updater.version_text((0, 3, 8, 0)) == "0.3.8" and updater.version_text((0, 3, 8, 3)) == "0.3.8.3"


def test_safe_url_drops_credentials():
    assert updater.safe_url("https://user:secret@example.org/a/b.git") == "https://example.org/a/b.git"
    assert updater.safe_url("https://github.com/a/b.git") == "https://github.com/a/b.git"


def test_changelog_section():
    text = "# Changes\n\nintro\n\n## 0.2.0 – new\n\n- one\n- two\n\n## 0.1.0 – old\n- x\n"
    assert updater.changelog_section(text) == "0.2.0 – new\n\n- one\n- two"
    assert updater.changelog_section("no sections") == ""
    assert len(updater.changelog_section("## v\n" + "x" * 9000)) <= updater.CHANGELOG_MAX + 2


def test_installed_version_takes_tags_into_account(repos):
    inst = repos["inst"]
    assert updater.installed_version(inst) == (0, 1, 0, 0)
    sh(inst, "tag", "v0.1.0.5")                                # a release tag without a pyproject bump (like 0.3.8.2)
    assert updater.installed_version(inst) == (0, 1, 0, 5)


# ---------------------------------------------------------------- check
def test_check_up_to_date(repos):
    st = updater.check(repos["data"], repos["inst"])
    assert st["available"] is False and st["installed"] == "0.1.0" and st["error"] is None
    assert st["source"] == str(repos["origin"])
    assert json.loads((repos["data"] / "update" / "state.json").read_text())["installed"] == "0.1.0"


def test_check_offers_newest_with_changelog(repos):
    release(repos["work"], "0.2.0", "second")
    release(repos["work"], "0.2.1", "third")
    st = updater.check(repos["data"], repos["inst"])
    assert st["available"] and st["latest"] == "0.2.1" and st["tag"] == "v0.2.1"
    assert st["changelog"].startswith("0.2.1 – third") and "0.2.0" not in st["changelog"]
    assert st["blocked"] == []
    assert updater.installed_version(repos["inst"]) == (0, 1, 0, 0)      # fetching the tag changed nothing installed


def test_check_ignores_other_tags_and_reports_blockers(repos, monkeypatch):
    sh(repos["work"], "tag", "nightly")
    sh(repos["work"], "push", "-q", "origin", "nightly")
    release(repos["work"], "0.2.0", "second")
    (repos["inst"] / "pyproject.toml").write_text("changed")
    st = updater.check(repos["data"], repos["inst"])
    assert st["tag"] == "v0.2.0" and st["blocked"] == ["update.modified"]
    sh(repos["inst"], "checkout", "-q", "pyproject.toml")
    (repos["inst"] / "own.txt").write_text("x")
    sh(repos["inst"], "add", "own.txt")
    sh(repos["inst"], "commit", "-qm", "own work")
    assert updater.check(repos["data"], repos["inst"])["blocked"] == ["update.diverged"]
    monkeypatch.setenv("FUNDUS_UPDATE_INSTALL", "0")
    assert "update.install_off" in updater.check(repos["data"], repos["inst"])["blocked"]


def test_check_without_git_and_unreachable_origin(repos, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    st = updater.check(repos["data"], plain)
    assert st["blocked"] == ["update.not_git"] and not st["available"]
    sh(repos["inst"], "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    st = updater.check(repos["data"], repos["inst"])
    assert st["error"] == "update.check_failed" and not st["available"]


def test_render_texts_follow_the_language(repos):
    (repos["inst"] / "pyproject.toml").write_text("changed")
    release(repos["work"], "0.2.0", "second")
    updater.check(repos["data"], repos["inst"])
    view = {"check": json.loads((repos["data"] / "update" / "state.json").read_text()), "install": {}}
    with i18n.use_lang("en"):
        assert updater.render(view)["check"]["blocked_text"][0].startswith("Tracked files were changed")
    with i18n.use_lang("de"):
        assert updater.render(view)["check"]["blocked_text"][0].startswith("Versionierte Dateien")


# ---------------------------------------------------------------- install
def test_install_success(repos):
    release(repos["work"], "0.2.0", "second")
    updater.check(repos["data"], repos["inst"])
    inst = installer(repos, "v0.2.0")
    res = inst.run()
    assert res["state"] == "done", res
    assert [s["state"] for s in res["steps"]] == ["done"] * 7
    assert inst.calls == ["pip", "migrate"]
    assert updater.installed_version(repos["inst"]) == (0, 2, 0, 0)
    assert sh(repos["inst"], "rev-parse", "HEAD") == sh(repos["inst"], "rev-parse", "v0.2.0^{commit}")
    assert Path(res["backup"]).exists() and sqlite3.connect(res["backup"]).execute("select count(*) from review").fetchone() == (0,)
    assert not (repos["data"] / "update" / "install.lock").exists()
    assert json.loads((repos["data"] / "update" / "state.json").read_text())["available"] is False   # offer gone
    assert "v0.2.0" in Path(res["log"]).read_text()


def test_install_without_service_asks_for_restart(repos):
    release(repos["work"], "0.2.0", "second")
    res = installer(repos, "v0.2.0", restart="none").run()
    assert res["state"] == "restart_needed", (res.get("error"), res["steps"])
    assert {s["id"]: s["state"] for s in res["steps"]}["restart"] == "skipped"


def test_install_rolls_back_when_health_fails(repos):
    old = sh(repos["inst"], "rev-parse", "HEAD")
    release(repos["work"], "0.2.0", "second")
    res = installer(repos, "v0.2.0", healthy=False).run()
    assert res["state"] == "rolled_back" and res["error"]["code"] == "update.health_failed"
    assert sh(repos["inst"], "rev-parse", "HEAD") == old and res["rolled_back_to"] == old[:12]
    assert sh(repos["inst"], "symbolic-ref", "--short", "HEAD") == "main"


def test_install_refuses_local_changes_and_divergence(repos):
    release(repos["work"], "0.2.0", "second")
    (repos["inst"] / "pyproject.toml").write_text("changed")
    res = installer(repos, "v0.2.0").run()
    assert res["state"] == "failed" and res["error"]["code"] == "update.modified"
    assert (repos["inst"] / "pyproject.toml").read_text() == "changed"          # nothing touched
    assert {s["id"]: s["state"] for s in res["steps"]}["backup"] == "pending"


def test_install_refuses_unknown_or_bad_tag(repos):
    res = installer(repos, "v9.9.9").run()
    assert res["error"]["code"] == "update.tag_missing"
    with pytest.raises(i18n.UserError):
        installer(repos, "main")
    with pytest.raises(i18n.UserError):
        installer(repos, "v1.0;rm -rf x")


def test_install_waits_for_gemini_then_gives_up(repos):
    release(repos["work"], "0.2.0", "second")
    con = sqlite3.connect(repos["db"])
    con.execute("INSERT INTO review (gemini_state) VALUES ('running')")
    con.commit()
    con.close()
    res = installer(repos, "v0.2.0", gemini_wait_s=0).run()
    assert res["error"]["code"] == "update.gemini_running"
    assert updater.installed_version(repos["inst"]) == (0, 1, 0, 0)


def test_install_lock(repos):
    release(repos["work"], "0.2.0", "second")
    lock = repos["data"] / "update" / "install.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(f"{__import__('os').getpid()} v0.2.0\n")              # alive: this very process
    with pytest.raises(i18n.UserError, match="läuft bereits|already running"):
        installer(repos, "v0.2.0").run()
    lock.write_text("999999999 v0.2.0\n")                                   # stale
    assert installer(repos, "v0.2.0").run()["state"] == "done"


def test_install_on_detached_head(repos):
    sh(repos["inst"], "checkout", "-q", "v0.1.0")
    release(repos["work"], "0.2.0", "second")
    res = installer(repos, "v0.2.0").run()
    assert res["state"] == "done"
    assert sh(repos["inst"], "rev-parse", "HEAD") == sh(repos["inst"], "rev-parse", "v0.2.0^{commit}")


# ---------------------------------------------------------------- starting from the server
def test_start_install_checks_against_the_offer(repos):
    launched = []
    with pytest.raises(i18n.UserError):
        updater.start_install("0.2.0", str(repos["db"]), "http://x", repos["data"], launcher=lambda *a: launched.append(a))
    release(repos["work"], "0.2.0", "second")
    updater.check(repos["data"], repos["inst"])
    with pytest.raises(i18n.UserError, match="0.2.0"):
        updater.start_install("0.3.0", str(repos["db"]), "http://x", repos["data"], launcher=lambda *a: launched.append(a))
    res = updater.start_install("0.2.0", str(repos["db"]), "http://x", repos["data"], launcher=lambda *a: launched.append(a))
    assert res["started"] and launched
    args = launched[0][0]
    assert args[args.index("--to") + 1] == "v0.2.0" and "--yes" in args
    status = json.loads((repos["data"] / "update" / "status.json").read_text())
    assert status["state"] == "running" and status["target"] == "0.2.0"


def test_state_marks_dead_updater(repos):
    d = repos["data"] / "update"
    d.mkdir(parents=True, exist_ok=True)
    (d / "status.json").write_text(json.dumps({"state": "running", "steps": [], "started_at": updater._now()}))
    assert updater.state(repos["data"])["install"]["state"] == "running"        # just launched: give it a moment
    (d / "status.json").write_text(json.dumps({"state": "running", "steps": [], "started_at": "2026-01-01T00:00:00Z"}))
    st = updater.state(repos["data"])
    assert st["install"]["state"] == "failed" and st["install"]["error"]["code"] == "update.updater_died"


def test_local_url():
    assert updater.local_url("0.0.0.0", 8010) == "http://127.0.0.1:8010"
    assert updater.local_url("192.0.2.10", 8010) == "http://192.0.2.10:8010"
    assert updater.local_url("::", 8010) == "http://[::1]:8010"


# ---------------------------------------------------------------- REST
def test_rest_install_needs_portal_origin_and_switch(repos, monkeypatch):
    from fundus import mcp_server as m
    started = []
    monkeypatch.setattr(updater, "start_install", lambda *a, **k: started.append(a) or {"started": True, "target": "0.2.0",
                                                                                      "restart_mode": "none"})
    body = {"action": "install", "version": "0.2.0"}
    req = request("POST", "/api/admin/update", body=body, path_params={"sub": "update"})
    code, out = answer(asyncio.run(m.admin_api(req)))
    assert code == 403 and out["code"] == "api.update_portal_only" and not started
    req = request("POST", "/api/admin/update", body=body, path_params={"sub": "update"},
                  headers={"Origin": "https://evil.example"})
    assert answer(asyncio.run(m.admin_api(req)))[0] == 403 and not started
    monkeypatch.setenv("FUNDUS_UPDATE_INSTALL", "0")
    req = request("POST", "/api/admin/update", body=body, path_params={"sub": "update"},
                  headers={"Origin": "http://127.0.0.1:8010"})
    code, out = answer(asyncio.run(m.admin_api(req)))
    assert code == 403 and out["code"] == "update.install_off" and not started
    monkeypatch.setenv("FUNDUS_UPDATE_INSTALL", "1")
    code, out = answer(asyncio.run(m.admin_api(request("POST", "/api/admin/update", body=body, path_params={"sub": "update"},
                                                       headers={"Origin": "http://127.0.0.1:8010"}))))
    assert code == 200 and out["started"] and started[0][0] == "0.2.0"
    code, out = answer(asyncio.run(m.admin_api(request("POST", "/api/admin/update", body={"action": "x"},
                                                       path_params={"sub": "update"}))))
    assert code == 400


def test_rest_install_error_is_rendered(repos, monkeypatch):
    from fundus import mcp_server as m
    req = request("POST", "/api/admin/update", body={"action": "install", "version": "0.2.0"}, path_params={"sub": "update"},
                  headers={"Origin": "http://127.0.0.1:8010", "X-Fundus-Lang": "en"})
    code, out = answer(asyncio.run(m._lang_route(m.admin_api)(req)))
    assert code == 400 and out["code"] == "update.nothing_to_install" and out["error"].startswith("There is no update")


def test_settings_have_update_switches():
    from fundus import admin
    assert admin.FIELDS["update_check"]["kind"] == "bool" and admin._default("update_install") is True


def test_second_click_is_refused_and_check_is_throttled(repos):
    release(repos["work"], "0.2.0", "second")
    updater.check(repos["data"], repos["inst"])
    updater.start_install("0.2.0", str(repos["db"]), "http://x", repos["data"], launcher=lambda *a: None)
    with pytest.raises(i18n.UserError, match="läuft bereits|already running"):
        updater.start_install("0.2.0", str(repos["db"]), "http://x", repos["data"], launcher=lambda *a: None)
    first = updater.check_throttled(repos["data"])
    release(repos["work"], "0.2.1", "third")
    assert updater.check_throttled(repos["data"])["checked_at"] == first["checked_at"]     # no new question within 30 s
    assert updater.check_throttled(repos["data"], min_gap_s=0)["latest"] == "0.2.1"
