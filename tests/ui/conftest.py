"""Fixtures of the portal UI tests (0.3.8 WP-I0): `portal_server` (own seeded Fundus server, see portal_ui.py) and
`ui_browser` (headless Chromium). Older modules keep their own `server` fixtures."""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from portal_ui import ROOT, SEED, EXTRA_SEED, PIN_SQL, PINNED_TS, PortalServer, SMOKE_PORT, free_port, slide_html, slide_png


def _serve(tmp_path_factory, name: str, port: int | None, extra: bool = False):
    base_dir = tmp_path_factory.mktemp(name)
    projects = base_dir / "Projects"
    for sub, nums in (("a", range(1, 4)), ("b", range(4, 7))):
        folder = projects / "Contoso" / "exhibits" / sub
        folder.mkdir(parents=True)
        for n in nums:
            (folder / f"slide-{n}.html").write_text(slide_html(n))
            (folder / f"slide-{n}.png").write_bytes(slide_png(n))
    csv = base_dir / "umsatz.csv"
    csv.write_text("region,jahr,umsatz\nNord,2024,120\nSüd,2024,95\nNord,2025,131\nSüd,2025,101\n")
    data = base_dir / "data"
    data.mkdir()
    db = data / "fundus.sqlite"
    cfg = base_dir / "config.json"
    cfg.write_text("{}")
    env = {**os.environ, "FUNDUS_DB": str(db), "FUNDUS_PROJECTS": str(projects), "FUNDUS_CLOUD_DIR": str(base_dir / "cloud"),
           "FUNDUS_CONFIG": str(cfg), "FUNDUS_SECRETS": str(base_dir / "secrets.json"), "FUNDUS_SCHEDULER": "0",
           "FUNDUS_GEMINI_RESUME": "0", "FUNDUS_PHOTO_ANNOTATE": "0", "FUNDUS_CLOUD_POLL": "0", "FUNDUS_NO_NET": "1",
           "FUNDUS_BIND_WAIT": "5", "FUNDUS_LLM_ENABLED": "0"}
    for k in ("FUNDUS_PUBLIC_URL", "FUNDUS_ALLOWED_HOSTS", "FUNDUS_GEMINI_API_KEY", "FUNDUS_VERTEX_AUTH"):
        env.pop(k, None)
    subprocess.run([sys.executable, "-c", SEED, str(projects), str(db), str(csv)], cwd=ROOT, env=env, check=True, timeout=300)
    if extra:
        subprocess.run([sys.executable, "-c", EXTRA_SEED, str(db), str(base_dir)], cwd=ROOT, env=env, check=True, timeout=300)
    subprocess.run([sys.executable, "-c", PIN_SQL, str(db), PINNED_TS], cwd=ROOT, env=env, check=True, timeout=60)
    port = free_port(port)
    assert port != 8010
    log = open(base_dir / "server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "fundus.mcp_server", "--db", str(db), "--host", "127.0.0.1",
                             "--port", str(port), "--scheduler", "off"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    srv = PortalServer(f"http://127.0.0.1:{port}", db)
    try:
        for _ in range(300):
            if proc.poll() is not None:
                raise RuntimeError(f"server ended: {(base_dir / 'server.log').read_text()[-2000:]}")
            try:
                srv.api("/api/health")
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not answer")
        yield srv
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.fixture(scope="session")
def portal_server(tmp_path_factory):
    yield from _serve(tmp_path_factory, "fundus-portal-ui", SMOKE_PORT)


@pytest.fixture(scope="session")
def portal_server_final(tmp_path_factory):
    """Same seed as portal_server, for test_i18n_final: its page views (the dataset profile logs a use) must not change the
    counts the smoke compares with the reference images (Datensatz › Verwendung), whatever order the modules run in."""
    yield from _serve(tmp_path_factory, "fundus-portal-ui-final", None)


@pytest.fixture(scope="session")
def portal_server_extra(tmp_path_factory):
    """Base seed plus a review with people and a received package (EXTRA_SEED); for routes without reference images."""
    yield from _serve(tmp_path_factory, "fundus-portal-ui-extra", None, extra=True)


@pytest.fixture(scope="session")
def ui_browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()




def pytest_collection_modifyitems(config, items):
    """The i18n smoke (≈ 10 min, 21 areas × 2 languages × 4 variants) is opt-in: it runs with `-m ui` or
    FUNDUS_UI_SMOKE=1, so the plain full suite neither starts its server nor its browser."""
    if "ui" in (config.getoption("markexpr") or "") or os.environ.get("FUNDUS_UI_SMOKE") == "1":
        return
    skip = pytest.mark.skip(reason="i18n smoke runs with -m ui or FUNDUS_UI_SMOKE=1")
    for item in items:
        if "test_i18n_smoke.py" in item.nodeid or "test_i18n_final.py" in item.nodeid:
            item.add_marker(skip)
