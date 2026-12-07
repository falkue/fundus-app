"""Updates from the portal (0.3.8.3, docs/v0.3.8.3/PLAN.md).

Once a day the server asks the installation's git remote `origin` for release tags (`vMAJOR.MINOR.PATCH[.FIX]`). A tag
higher than the installed version is offered in the portal (Verwaltung → System) with the top section of its
CHANGELOG.md. A click on "Install" starts `fundus update install --to vX` as a process of its own (outside the server's
process group, so it survives the restart): lock → preconditions → database backup → `git merge --ff-only` (or
checkout on a detached HEAD) → `pip install -e` → migrations → restart of the service → health check; a failure after
the checkout rolls the code back to the old commit (the database stays: migrations are additive, the backup is named).

Safety: the client chooses nothing – the server installs only the version its own check found, only tags matching
`TAG_RE`, only fast-forwards of HEAD, only without changes to tracked files. Every command is an argument list with a
time limit. Nothing is installed without a click (or `fundus update install` in a terminal).

State files under `<data dir>/update/`: `state.json` (last check), `status.json` (last install, steps), `install.lock`,
`update-<time>.log`. Messages are i18n codes `update.*` (fundus/locales), rendered in the request's language.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import fundus.log
from fundus import config, i18n

log = fundus.log.get(__name__)

TAG_RE = re.compile(r"^v(\d+)(?:\.(\d+)){1,3}$")
CHECK_EVERY_S = 24 * 3600
FIRST_CHECK_S = 300
GIT_TIMEOUT = 60
PIP_TIMEOUT = 900
HEALTH_TIMEOUT = 90
GEMINI_WAIT_S = 600
CHANGELOG_MAX = 4000
STEPS = ("preconditions", "backup", "fetch", "install", "migrate", "restart", "health")

_check_lock = threading.Lock()


# ---------------------------------------------------------------- small helpers
def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_version(s) -> tuple | None:
    """'v0.3.8.2' / '0.3.8' → (0, 3, 8, 2) / (0, 3, 8, 0); anything else → None. Four parts, so 0.3.8 == 0.3.8.0."""
    s = str(s or "").strip()
    if not s.startswith("v"):
        s = "v" + s
    if not TAG_RE.match(s):
        return None
    parts = [int(x) for x in s[1:].split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def version_text(v: tuple | None) -> str | None:
    if not v:
        return None
    parts = list(v)
    while len(parts) > 3 and parts[-1] == 0:
        parts.pop()
    return ".".join(str(x) for x in parts)


def safe_url(url: str) -> str:
    """The remote URL without credentials (https://user:token@host/… → https://host/…)."""
    return re.sub(r"(?<=//)[^/@\s]+@", "", str(url or "")).strip()


def _scrub(text: str) -> str:
    return re.sub(r"(?<=//)[^/@\s]+@", "", str(text or ""))


def repo_root() -> Path:
    return Path(os.environ.get("FUNDUS_UPDATE_REPO") or config.REPO_ROOT)


def update_dir(data_dir: Path | None = None) -> Path:
    d = Path(data_dir) if data_dir else config.data_dir()
    return d / "update"


def _age_s(iso) -> float:
    """Seconds since an ISO time of _now(); unknown = very old. (A freshly launched updater needs a moment for its lock.)"""
    try:
        t = datetime.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return float("inf")
    return (datetime.now(timezone.utc) - t).total_seconds()


def _read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_json(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def git(repo: Path, *args, timeout: int = GIT_TIMEOUT, check: bool = True) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, env=env)
    if check and r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, ["git", *args], r.stdout, _scrub(r.stderr))
    return r.stdout


def setting_on(key: str, env: str) -> bool:
    v, _ = config._setting(key, (env,), True)
    return config._bool(v)


# ---------------------------------------------------------------- versions
def pyproject_version(repo: Path, ref: str | None = None) -> tuple | None:
    try:
        text = git(repo, "show", f"{ref}:pyproject.toml") if ref else (repo / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'^version = "([^"]+)"', text, re.M)
    return parse_version(m.group(1)) if m else None


def installed_version(repo: Path | None = None) -> tuple | None:
    """The highest of pyproject.toml's version and the release tags contained in HEAD."""
    repo = repo or repo_root()
    best = pyproject_version(repo)
    try:
        for t in git(repo, "tag", "--merged", "HEAD", "--list", "v*").split():
            v = parse_version(t)
            if v and (best is None or v > best):
                best = v
    except (OSError, subprocess.SubprocessError):
        pass
    return best


def remote_tags(repo: Path) -> dict[str, str]:
    """{tag: commit} of the release tags on origin (peeled for annotated tags)."""
    out = git(repo, "ls-remote", "--tags", "origin", timeout=GIT_TIMEOUT)
    tags: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        peeled = name.endswith("^{}")
        name = name.removesuffix("^{}")
        if TAG_RE.match(name) and (peeled or name not in tags):
            tags[name] = sha
    return tags


def changelog_section(text: str) -> str:
    """The top `## ` section of a CHANGELOG (without the heading line's '## '), at most CHANGELOG_MAX characters."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("## ")), None)
    if start is None:
        return ""
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    sec = "\n".join([lines[start][3:]] + lines[start + 1:end]).strip()
    return sec if len(sec) <= CHANGELOG_MAX else sec[:CHANGELOG_MAX].rstrip() + " …"


# ---------------------------------------------------------------- check
def blockers(repo: Path, tag_sha: str | None = None) -> list[str]:
    """Reasons why an install is not possible here (i18n codes); empty = can install."""
    if not (repo / ".git").exists():
        return ["update.not_git"]
    out = []
    try:
        if git(repo, "status", "--porcelain", "--untracked-files=no").strip():
            out.append("update.modified")
        known = tag_sha and subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{tag_sha}^{{commit}}"],
                                           capture_output=True, timeout=GIT_TIMEOUT).returncode == 0
        if known and subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", "HEAD", tag_sha],
                                    capture_output=True, timeout=GIT_TIMEOUT).returncode != 0:
            out.append("update.diverged")
    except (OSError, subprocess.SubprocessError):
        out.append("update.not_git")
    if not setting_on("update_install", "FUNDUS_UPDATE_INSTALL"):
        out.append("update.install_off")
    return out


def check_throttled(data_dir: Path | None = None, min_gap_s: int = 30) -> dict:
    """"Check now" from the portal: at most one question to the remote per `min_gap_s` (the stored state otherwise)."""
    st = _read_json(update_dir(data_dir) / "state.json")
    if st and _age_s(st.get("checked_at")) < min_gap_s:
        return st
    return check(data_dir)


def check(data_dir: Path | None = None, repo: Path | None = None) -> dict:
    """Ask origin for release tags, compare with the installed version, store and return the state."""
    repo = repo or repo_root()
    with _check_lock:
        st = {"checked_at": _now(), "installed": version_text(installed_version(repo)), "available": False,
              "latest": None, "tag": None, "changelog": "", "source": None, "blocked": [], "error": None}
        try:
            if not (repo / ".git").exists():
                st["blocked"] = ["update.not_git"]
                raise LookupError
            st["source"] = safe_url(git(repo, "remote", "get-url", "origin").strip())
            tags = remote_tags(repo)
            inst = parse_version(st["installed"]) if st["installed"] else None
            newer = sorted(((parse_version(t), t) for t in tags if inst is None or parse_version(t) > inst), reverse=True)
            if newer:
                v, tag = newer[0]
                st.update(available=True, latest=version_text(v), tag=tag)
                try:
                    git(repo, "fetch", "--no-tags", "--quiet", "origin", f"refs/tags/{tag}:refs/tags/{tag}")
                    st["changelog"] = changelog_section(git(repo, "show", f"{tag}:CHANGELOG.md"))
                except (OSError, subprocess.SubprocessError) as e:
                    log.info("update check: changelog of %s not readable: %s", tag, _scrub(str(e)))
                st["blocked"] = blockers(repo, tags[tag])
        except LookupError:
            pass
        except (OSError, subprocess.SubprocessError) as e:
            st["error"] = "update.check_failed"
            log.warning("update check failed: %s", _scrub(getattr(e, "stderr", "") or str(e))[:300])
        _write_json(update_dir(data_dir) / "state.json", st)
        return st


def state(data_dir: Path | None = None) -> dict:
    d = update_dir(data_dir)
    st = _read_json(d / "state.json")
    status = _read_json(d / "status.json")
    if status.get("state") == "running" and not _lock_alive(d / "install.lock") and _age_s(status.get("started_at")) > 60:
        status["state"] = "failed"                     # the updater died without writing its end
        status.setdefault("error", {"code": "update.updater_died", "vars": {}})
    return {"check": st, "install": status, "check_on": setting_on("update_check", "FUNDUS_UPDATE_CHECK"),
            "install_on": setting_on("update_install", "FUNDUS_UPDATE_INSTALL"),
            "installed": version_text(installed_version())}


def offer(data_dir: Path | None = None) -> dict | None:
    """For the sidebar (GET /api/health): {"latest": "0.3.8.3"} while a newer release is on offer, else None."""
    st = _read_json(update_dir(data_dir) / "state.json")
    if not st.get("available") or not setting_on("update_check", "FUNDUS_UPDATE_CHECK"):
        return None
    inst, latest = installed_version(), parse_version(st.get("latest"))
    return {"latest": st["latest"]} if latest and (inst is None or latest > inst) else None


def render(view: dict) -> dict:
    """Codes → texts in the active language (portal answer)."""
    out = json.loads(json.dumps(view))
    chk = out.get("check") or {}
    chk["blocked_text"] = [i18n.tr(c) for c in chk.get("blocked") or []]
    if chk.get("error"):
        chk["error_text"] = i18n.tr(chk["error"])
    inst = out.get("install") or {}
    err = inst.get("error")
    if isinstance(err, dict) and err.get("code"):
        inst["error_text"] = i18n.tr(err["code"], **(err.get("vars") or {}))
    for s in inst.get("steps") or []:
        s["label"] = i18n.tr(f"update.step.{s['id']}")
    return out


def daily_loop(stopping: threading.Event, data_dir: Path | None = None) -> None:
    """Server thread: first check FIRST_CHECK_S after the start, then every CHECK_EVERY_S (skipped while switched off)."""
    wait = FIRST_CHECK_S
    while not stopping.wait(wait):
        wait = CHECK_EVERY_S
        if not setting_on("update_check", "FUNDUS_UPDATE_CHECK"):
            continue
        try:
            st = check(data_dir)
            if st.get("available"):
                log.info("update available: %s (installed %s)", st["latest"], st["installed"])
        except Exception:
            log.warning("update check crashed", exc_info=True)


# ---------------------------------------------------------------- starting an install (server side)
def _lock_alive(p: Path) -> bool:
    try:
        pid = int(p.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def local_url(host: str, port: int) -> str:
    """Where this machine reaches the server: a wildcard bind address becomes the loopback address."""
    h = "127.0.0.1" if host in ("", "0.0.0.0") else ("[::1]" if host == "::" else (f"[{host}]" if ":" in host else host))
    return f"http://{h}:{port}"


def service_unit() -> str:
    """The systemd user unit of the server (FUNDUS_SERVICE_UNIT, default fundus-mcp)."""
    u = os.environ.get("FUNDUS_SERVICE_UNIT") or "fundus-mcp"
    return u if re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", u) else "fundus-mcp"


# environment of the server that the updater needs too (a systemd-run unit does not inherit the server's environment)
PASS_ENV = ("FUNDUS_CONFIG", "FUNDUS_SECRETS", "FUNDUS_DB", "FUNDUS_SERVICE_UNIT", "FUNDUS_UPDATE_REPO")


def restart_mode() -> str:
    """How the running server was started: systemd (its unit), launchd, schtasks or none (a terminal)."""
    if sys.platform.startswith("linux"):
        try:
            if f"/{service_unit()}.service" in Path("/proc/self/cgroup").read_text():
                return "systemd"
        except OSError:
            pass
        return "none"
    if sys.platform == "darwin":
        return "launchd" if os.environ.get("XPC_SERVICE_NAME") == "org.fundus.serve" else "none"
    if sys.platform == "win32":
        return "schtasks" if "--log-file" in sys.argv else "none"
    return "none"


def start_install(version: str, db_path: str, health_url: str, data_dir: Path | None = None, launcher=None) -> dict:
    """Validate the request against the server's own check and launch the updater process. Raises UserError."""
    d = update_dir(data_dir)
    st = _read_json(d / "state.json")
    if not st.get("available") or not st.get("tag"):
        raise i18n.UserError("update.nothing_to_install")
    if str(version or "").strip().removeprefix("v") != st.get("latest"):
        raise i18n.UserError("update.version_mismatch", version=st.get("latest") or "–")
    prev = _read_json(d / "status.json")
    if _lock_alive(d / "install.lock") or (prev.get("state") == "running" and _age_s(prev.get("started_at")) <= 60):
        raise i18n.UserError("update.busy")         # also a second click before the updater has taken its lock
    repo = repo_root()
    try:
        sha = remote_tags(repo).get(st["tag"])
    except (OSError, subprocess.SubprocessError):
        raise i18n.UserError("update.check_failed") from None
    if not sha:
        raise i18n.UserError("update.nothing_to_install")
    b = blockers(repo, sha)
    if b:
        raise i18n.UserError(b[0])
    mode = restart_mode()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    args = [sys.executable, "-m", "fundus.cli", "--db", str(db_path), "update", "install", "--to", st["tag"], "--yes",
            "--restart", mode, "--health-url", health_url, "--data-dir", str(d.parent)]
    _write_json(d / "status.json", {"state": "running", "target": st["latest"], "from": st.get("installed"),
                                    "started_at": _now(), "steps": [{"id": s, "state": "pending"} for s in STEPS],
                                    "restart_mode": mode})
    (launcher or _launch)(args, mode, stamp, repo)
    return {"started": True, "target": st["latest"], "restart_mode": mode}


def _launch(args: list[str], mode: str, stamp: str, repo: Path) -> None:
    if mode == "systemd":
        env = [f"--setenv={k}={os.environ[k]}" for k in PASS_ENV if os.environ.get(k)]
        cmd = ["systemd-run", "--user", "--collect", "--quiet", f"--unit=fundus-update-{stamp}",
               f"--working-directory={repo}", *env, *args]
        subprocess.run(cmd, check=True, timeout=30, capture_output=True)
        return
    kw: dict = {"cwd": str(repo), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen(args, **kw)


# ---------------------------------------------------------------- the updater process
class Failed(Exception):
    def __init__(self, code: str, **vars):
        super().__init__(code)
        self.code, self.vars = code, vars


class Installer:
    """One install run. `runner`, `restarter` and `health` are replaceable for tests."""

    def __init__(self, tag: str, db_path: str, data_dir: Path, repo: Path | None = None, restart: str = "none",
                 health_url: str | None = None, runner=None, restarter=None, health=None, gemini_wait_s: int = GEMINI_WAIT_S):
        if not TAG_RE.match(tag or ""):
            raise i18n.UserError("update.bad_tag", tag=str(tag)[:40])
        self.tag, self.db_path, self.repo = tag, db_path, repo or repo_root()
        self.dir = update_dir(data_dir)
        self.restart, self.health_url = restart, health_url
        self.run_cmd = runner or self._run
        self.restarter = restarter or self._restart
        self.health = health or self._health
        self.gemini_wait_s = gemini_wait_s
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.log_path = self.dir / f"update-{stamp}.log"
        self.status = {"state": "running", "target": version_text(parse_version(tag)),
                       "from": version_text(installed_version(self.repo)), "started_at": _now(),
                       "steps": [{"id": s, "state": "pending"} for s in STEPS], "log": str(self.log_path),
                       "restart_mode": restart}
        self.old_commit: str | None = None
        self.old_branch: str | None = None

    # -- bookkeeping
    def _log(self, msg: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(f"{_now()} {_scrub(msg)}\n")

    def _save(self) -> None:
        _write_json(self.dir / "status.json", self.status)

    def _step(self, sid: str, state: str, note: str | None = None) -> None:
        for s in self.status["steps"]:
            if s["id"] == sid:
                s["state"], s["at"] = state, _now()
                if note:
                    s["note"] = _scrub(note)[:300]
        self._save()
        self._log(f"step {sid}: {state}" + (f" – {note}" if note else ""))

    def _run(self, cmd: list[str], timeout: int) -> str:
        self._log("$ " + " ".join(cmd))
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(self.repo), env=env)
        tail = (r.stdout[-2000:] + r.stderr[-2000:]).strip()
        if tail:
            self._log(tail)
        if r.returncode != 0:
            raise Failed("update.command_failed", cmd=cmd[0] if cmd[0] != sys.executable else "python",
                         detail=_scrub(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else str(r.returncode))[:200])
        return r.stdout

    # -- steps
    def _gemini_running(self) -> int:
        try:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=10)
            try:
                return con.execute("SELECT count(*) FROM review WHERE gemini_state IN ('running','queued','pending')").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error:
            return 0

    def preconditions(self) -> str:
        sha = remote_tags(self.repo).get(self.tag)
        if not sha:
            raise Failed("update.tag_missing", tag=self.tag)
        # objects only (no file changes): needed to see whether the tag fast-forwards HEAD
        self.run_cmd(["git", "fetch", "--no-tags", "origin", f"+refs/tags/{self.tag}:refs/tags/{self.tag}"], GIT_TIMEOUT * 5)
        b = [c for c in blockers(self.repo, sha) if c != "update.install_off"]
        if b:
            raise Failed(b[0])
        waited = 0
        while self._gemini_running():
            if waited >= self.gemini_wait_s:
                raise Failed("update.gemini_running")
            self._step("preconditions", "running", "waiting for Gemini reviews to finish")
            time.sleep(15)
            waited += 15
        self.old_commit = git(self.repo, "rev-parse", "HEAD").strip()
        br = git(self.repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).strip()
        self.old_branch = br or None
        return sha

    def backup(self) -> str:
        dst = self.dir / f"backup-before-{self.tag}-{datetime.now().strftime('%Y%m%d-%H%M')}.sqlite"
        dst.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=30)
        try:
            out = sqlite3.connect(dst)
            with out:
                src.backup(out)
            out.close()
        finally:
            src.close()
        self.status["backup"] = str(dst)
        return str(dst)

    def fetch(self, sha: str) -> None:
        got = git(self.repo, "rev-parse", f"{self.tag}^{{commit}}").strip()
        if got != sha:
            raise Failed("update.tag_moved", tag=self.tag)
        if self.old_branch:
            self.run_cmd(["git", "merge", "--ff-only", self.tag], GIT_TIMEOUT)
        else:
            self.run_cmd(["git", "checkout", "--quiet", self.tag], GIT_TIMEOUT)

    def pip_install(self) -> None:
        import importlib.util
        # keep the optional extras this installation already has (their packages are importable)
        extras = [x for x, mod in (("render", "playwright"), ("pptx", "pptx")) if importlib.util.find_spec(mod)]
        target = str(self.repo) + (f"[{','.join(extras)}]" if extras else "")
        self.run_cmd([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-e", target], PIP_TIMEOUT)

    def migrate(self) -> None:
        self.run_cmd([sys.executable, "-m", "fundus.cli", "--db", str(self.db_path), "stats"], 600)

    def _restart(self, mode: str) -> bool:
        if mode == "systemd":
            self.run_cmd(["systemctl", "--user", "restart", service_unit()], 120)
        elif mode == "launchd":
            self.run_cmd(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/org.fundus.serve"], 120)
        elif mode == "schtasks":
            subprocess.run(["schtasks", "/End", "/TN", "Fundus"], capture_output=True, timeout=60)
            time.sleep(3)
            self.run_cmd(["schtasks", "/Run", "/TN", "Fundus"], 60)
        else:
            return False
        return True

    def _health(self, want: tuple | None) -> bool:
        if not self.health_url:
            return True
        deadline = time.monotonic() + HEALTH_TIMEOUT
        time.sleep(3)
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(self.health_url.rstrip("/") + "/api/health", timeout=10) as r:
                    got = parse_version(json.loads(r.read().decode()).get("version"))
                    if r.status == 200 and (want is None or got == want):
                        return True
            except (OSError, ValueError):
                pass
            time.sleep(3)
        return False

    def rollback(self) -> None:
        if not self.old_commit:
            return
        self._log(f"rolling back to {self.old_commit}")
        try:
            if self.old_branch:
                self.run_cmd(["git", "reset", "--keep", self.old_commit], GIT_TIMEOUT)
            else:
                self.run_cmd(["git", "checkout", "--quiet", self.old_commit], GIT_TIMEOUT)
            self.pip_install()
            if self.restarter(self.restart):
                self.health(pyproject_version(self.repo))
            self.status["rolled_back_to"] = self.old_commit[:12]
        except Exception as e:              # report, never raise from the rollback
            self._log(f"rollback failed: {e}")
            self.status["rollback_failed"] = True

    # -- the run
    def run(self) -> dict:
        lock = self.dir / "install.lock"
        self.dir.mkdir(parents=True, exist_ok=True)
        if _lock_alive(lock):
            raise i18n.UserError("update.busy")
        lock.write_text(f"{os.getpid()} {self.tag}\n")
        self._save()
        changed = False
        current = "preconditions"
        try:
            self._step(current, "running")
            sha = self.preconditions()
            self._step(current, "done")
            current = "backup"
            self._step(current, "running")
            self._step(current, "done", self.backup())
            current = "fetch"
            self._step(current, "running")
            changed = True
            self.fetch(sha)
            self._step(current, "done")
            current = "install"
            self._step(current, "running")
            self.pip_install()
            self._step(current, "done")
            current = "migrate"
            self._step(current, "running")
            self.migrate()
            self._step(current, "done")
            current = "restart"
            self._step(current, "running")
            # the updater runs outside the server's unit/process group, so restarting the server does not stop it
            restarted = self.restarter(self.restart)
            self._step(current, "done" if restarted else "skipped")
            current = "health"
            if restarted:
                self._step(current, "running")
                if not self.health(pyproject_version(self.repo)):
                    raise Failed("update.health_failed")
                self._step(current, "done")
                self.status["state"] = "done"
            else:
                self._step(current, "skipped")
                self.status["state"] = "restart_needed"
        except Failed as e:
            self._step(current, "failed", i18n.tr(e.code, **e.vars))
            self.status.update(state="failed", error={"code": e.code, "vars": e.vars})
            if changed:
                self.rollback()
                self.status["state"] = "rolled_back"
        except Exception as e:
            self._step(current, "failed", f"{type(e).__name__}: {e}")
            self.status.update(state="failed", error={"code": "update.unexpected", "vars": {"detail": _scrub(str(e))[:200]}})
            if changed:
                self.rollback()
                self.status["state"] = "rolled_back"
        finally:
            self.status["finished_at"] = _now()
            self._save()
            try:
                lock.unlink()
            except OSError:
                pass
        if self.status["state"] in ("done", "restart_needed"):
            try:                                   # the offer is gone now
                check(self.dir.parent, self.repo)
            except Exception:
                pass
        return self.status
