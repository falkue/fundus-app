"""Portal i18n in the normal suite (0.3.8 WP-I0, PLAN §3/§8): the guard and the unit tests run with Node, so a German
text that slips past the dictionaries turns the run red before a commit. Without Node the tests are skipped."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NVM_NODE = Path.home() / ".nvm" / "versions" / "node" / "v24.22.1" / "bin" / "node"


def _node() -> str | None:
    if NVM_NODE.exists():
        return str(NVM_NODE)
    return shutil.which("node")


NODE = _node()
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js not found (~/.nvm/versions/node/v24.22.1 or node in PATH)")


def run(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "TZ": "Europe/Zurich"}
    return subprocess.run([NODE, *args], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def test_guard_is_green():
    """Strict since WP-T: every file reachable from main.js is marked done and every de key has an en value."""
    r = run("tests/js/i18n_guard_test.mjs", "--strict")
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("lang", ["de", "en"])
def test_tour(lang):
    """The "What's new" tour follows the portal language (tour.* keys, step texts from whatsnew/<version>.json)."""
    r = run("tests/js/tour_test.mjs", "--lang", lang)
    assert r.returncode == 0, r.stdout + r.stderr


def test_guard_catches_a_smuggled_german_text():
    """Counter-check (WP-I0): a marked file with 'Neue Folie' in it makes the guard red."""
    r = run("tests/js/i18n_guard_test.mjs", "--files", "tests/js/fixtures/i18n_smuggled.js")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "Neue Folie" in r.stderr
    assert "i18n-ignore without a reason" in r.stderr
    assert "fixed locale" in r.stderr and "language switch" in r.stderr
    assert "key fixture.missing.key not in de" in r.stderr
    assert "shadows the translator" in r.stderr
    # the line with a reasoned exception and the translated line are not reported
    assert "Serverwert offen" not in r.stderr and "nav.view.heute" not in r.stderr


def test_guard_until_limits_the_lines():
    r = run("tests/js/i18n_guard_test.mjs", "--files", "tests/js/fixtures/i18n_smuggled.js", "--until", "// ---- cut")
    assert r.returncode == 1
    assert "Neue Folie" in r.stderr and "Nach dem Schnitt" not in r.stderr


@pytest.mark.parametrize("lang", ["de", "en"])
def test_i18n_units(lang):
    r = run("tests/js/i18n_test.mjs", "--lang", lang)
    assert r.returncode == 0, r.stdout + r.stderr


def test_status_tool_runs():
    r = run("tools/i18n-status.mjs")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "en" in r.stdout and "%" in r.stdout


def test_guard_lexer_handles_regex_in_template_holes():
    """WP-T: a regex literal like /[{}'"`]/ inside ${…} used to make the lexer report garbage up to the end of the file."""
    r = run("tests/js/i18n_guard_test.mjs", "--files", "tests/js/fixtures/i18n_regex_hole.js")
    assert r.returncode == 1, r.stdout + r.stderr
    assert 'i18n_regex_hole.js:4: German UI text "Neue Folie"' in r.stderr, r.stderr
    assert "1 problem(s)" in r.stderr, r.stderr
