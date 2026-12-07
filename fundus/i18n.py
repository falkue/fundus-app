"""Server texts in the language of the request (0.3.8 WP-S1, docs/v0.3.8/PLAN.md 2.7 and 3.0).

Languages are data: `LANGUAGES` is the only list, the texts live in ``fundus/locales/<id>.json`` (one flat object
``{code: text}``; a text is a string or a plural object ``{"one": …, "other": …}`` with CLDR categories). Adding a
language = one entry in `LANGUAGES` + one JSON file; no code branches on a language id anywhere else.

- The active language is a context variable. The portal routes set it per request (`use_lang(lang_from_request(…))`,
  done once in fundus/mcp_server.py for every route and again in `_api_call`). Without a request (MCP tools, the CLI,
  timers) it is unset: `current_lang()` answers ``"de"``, and `tr()` renders every message in the language it was
  written in (its *source language*) – German texts stay German, the English developer messages stay English, byte for
  byte as before 0.3.8. A code's source language is German unless a locale file lists it under ``"@source"`` (en.json
  lists the codes whose original text is English).
- `lang_from_request(request)`: header ``X-Fundus-Lang`` → cookie ``fundus_lang`` (written by the portal) →
  ``Accept-Language`` (first tag whose primary subtag is a known language) → ``"de"``.
- `tr(code, **vars)`: the text of the active language, falling back active → en → de → the code itself. Placeholders are
  ``{name}``; a missing variable stays visible as ``{name}`` instead of raising. Plural: the category comes from
  ``vars["count"]``, else ``vars["n"]`` (the caller may pass ``n`` already formatted and ``count`` as the number).
- `UserError` / `UserLookupError` / `UserPermissionError`: errors meant for people, with a stable ``code``
  (``<module>.<name>``) and ``vars``. They subclass ValueError / LookupError / PermissionError, so every existing
  ``except ValueError`` keeps working; ``str(e)`` is the text in the language active when it is read (German without a
  request), ``e.args[0]`` the text when it was raised. `error_payload(e)` builds ``{"error": text, "code": code}``.
- `lazy(code, **vars)`: a text resolved only when it is rendered (module-level tables such as the settings schema in
  fundus/admin.py); `resolve(obj)` turns every lazy text in a dict/list into a string of the active language.
- `pick(value)`: content objects with language keys (``{"de": …, "en": …, "fr": …}``) → the active language, then en, de.
"""
from __future__ import annotations

import string

import contextlib
import contextvars
import json
import re
from functools import lru_cache
from pathlib import Path

# The only list of languages. `locale` is the BCP-47 tag for dates and numbers, `dir` the writing direction.
LANGUAGES = [
    {"id": "de", "locale": "de-CH", "name": "Deutsch", "dir": "ltr"},
    {"id": "en", "locale": "en-GB", "name": "English", "dir": "ltr"},
]
LANG_IDS = tuple(x["id"] for x in LANGUAGES)
DEFAULT = "de"                      # without a request: MCP, CLI, timers stay German
FALLBACK = ("en", "de")             # after the active language
LOCALES_DIR = Path(__file__).resolve().parent / "locales"
CODE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
HEADER = "x-fundus-lang"
COOKIE = "fundus_lang"

_lang: contextvars.ContextVar[str | None] = contextvars.ContextVar("fundus_lang", default=None)   # None: no request


# ---------------------------------------------------------------- the active language
def normalize(lang) -> str | None:
    """A known language id for `lang` ('en', 'EN', 'en-GB', 'en_GB' → 'en'), else None."""
    if not lang or not isinstance(lang, str):
        return None
    base = lang.strip().replace("_", "-").split("-")[0].lower()
    return base if base in LANG_IDS else None


def current_lang() -> str:
    """The language of the current request; DEFAULT ('de') outside a request."""
    return _lang.get() or DEFAULT


def request_lang() -> str | None:
    """The language set for the current request, or None outside a request (MCP, CLI, timers)."""
    return _lang.get()


def set_lang(lang) -> contextvars.Token:
    """Set the active language (unknown → DEFAULT; None → back to 'no request'); returns the token for `reset_lang`.
    Prefer `use_lang`."""
    return _lang.set(None if lang is None else normalize(lang) or DEFAULT)


def reset_lang(token: contextvars.Token) -> None:
    _lang.reset(token)


@contextlib.contextmanager
def use_lang(lang):
    """Run a block in `lang` and restore the previous language afterwards (per thread/task: a context variable)."""
    token = set_lang(lang)
    try:
        yield current_lang()
    finally:
        _lang.reset(token)


def _accept_language(raw: str) -> str | None:
    """First known language in an Accept-Language header, by q weight (stable for equal weights); q=0 is skipped."""
    tags = []
    for i, part in enumerate(raw.split(",")):
        tag, _, params = part.strip().partition(";")
        q = 1.0
        for p in params.split(";"):
            k, _, v = p.strip().partition("=")
            if k.strip() == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if tag and q > 0:
            tags.append((-q, i, tag))
    for _, _, tag in sorted(tags):
        lang = normalize(tag)
        if lang:
            return lang
    return None


def lang_from_request(request, header_only: bool = False) -> str:
    """Language of an HTTP request (Starlette Request or anything with `.headers` and `.cookies`): header
    X-Fundus-Lang → cookie fundus_lang → Accept-Language → DEFAULT. `header_only`: only the explicit header counts
    (the iPhone app API: its texts must not change with the phone's Accept-Language)."""
    headers = getattr(request, "headers", None) or {}
    lang = normalize(headers.get(HEADER))
    if lang or header_only:
        return lang or DEFAULT
    cookies = getattr(request, "cookies", None) or {}
    return normalize(cookies.get(COOKIE)) or _accept_language(headers.get("accept-language") or "") or DEFAULT


def request_language(request, header_only: bool = False) -> str | None:
    """The language for answering `request`: `lang_from_request`, but None when the request names no language at all
    (no X-Fundus-Lang, no cookie, no Accept-Language – scripts, curl, tests). Such a request, like MCP tools and the CLI,
    gets every message in the language it was written in (English developer messages stay English, byte for byte as
    before 0.3.8). Browsers always send Accept-Language and the portal its cookie, so people get their language."""
    headers = getattr(request, "headers", None) or {}
    cookies = getattr(request, "cookies", None) or {}
    named = headers.get(HEADER) if header_only else (headers.get(HEADER) or cookies.get(COOKIE) or headers.get("accept-language"))
    return lang_from_request(request, header_only=header_only) if named else None


# ---------------------------------------------------------------- plural rules (CLDR, cardinal)
def _one(n, i, v):
    return "one" if i == 1 and v == 0 else "other"


def _fr(n, i, v):                      # also pt
    return "one" if i in (0, 1) else "many" if v == 0 and i != 0 and i % 1_000_000 == 0 else "other"


def _east_slavic(n, i, v):             # uk, ru, be
    if v:
        return "other"
    if i % 10 == 1 and i % 100 != 11:
        return "one"
    if 2 <= i % 10 <= 4 and not 12 <= i % 100 <= 14:
        return "few"
    return "many"


def _pl(n, i, v):
    if v:
        return "other"
    if i == 1:
        return "one"
    if 2 <= i % 10 <= 4 and not 12 <= i % 100 <= 14:
        return "few"
    return "many"


def _cs(n, i, v):                      # also sk
    return "many" if v else "one" if i == 1 else "few" if 2 <= i <= 4 else "other"


def _ar(n, i, v):
    if v:
        return "other"
    if i == 0:
        return "zero"
    if i == 1:
        return "one"
    if i == 2:
        return "two"
    if 3 <= i % 100 <= 10:
        return "few"
    if 11 <= i % 100 <= 99:
        return "many"
    return "other"


def _none(n, i, v):                    # ja, zh, ko, …
    return "other"


# Language id → rule. A language without an entry uses the de/en rule ("one" for exactly 1). Add a rule here when a
# language with other categories gets a locale file.
PLURAL_RULES = {"de": _one, "en": _one, "nl": _one, "sv": _one, "it": _one, "es": _one, "fr": _fr, "pt": _fr,
                "uk": _east_slavic, "ru": _east_slavic, "be": _east_slavic, "pl": _pl, "cs": _cs, "sk": _cs,
                "ar": _ar, "ja": _none, "zh": _none, "ko": _none}


def plural_category(n, lang: str | None = None) -> str:
    """CLDR cardinal category of number `n` in `lang`: zero, one, two, few, many or other."""
    try:
        num = float(n)
    except (TypeError, ValueError):
        return "other"
    i = int(abs(num))
    v = 0 if num == int(num) else 1
    return PLURAL_RULES.get(lang or current_lang(), _one)(abs(num), i, v)


# ---------------------------------------------------------------- catalogue and texts
@lru_cache(maxsize=None)
def _file(lang: str) -> dict:
    try:
        return json.loads((LOCALES_DIR / f"{lang}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


@lru_cache(maxsize=None)
def catalog(lang: str) -> dict:
    """The texts of one language from fundus/locales/<lang>.json ({} when the file is missing). Keys starting with '@'
    are metadata ("@language", "@source")."""
    return {k: v for k, v in _file(lang).items() if not k.startswith("@")}


@lru_cache(maxsize=None)
def _sources() -> dict:
    return {code: lid for lid in LANG_IDS for code in _file(lid).get("@source", [])}


def source_lang(code: str) -> str:
    """The language a message was written in (what MCP tools and the CLI show): DEFAULT unless a locale file lists the
    code under "@source"."""
    return _sources().get(code, DEFAULT)


def reload() -> None:
    """Forget the loaded catalogues (tests, after editing a locale file)."""
    for fn in (_file, catalog, _sources):
        fn.cache_clear()


class _Vars(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _chain(lang: str | None, code: str | None = None):
    first = normalize(lang) or request_lang() or (source_lang(code) if code else DEFAULT)
    return dict.fromkeys((first, *FALLBACK))


def _lookup(code: str, lang: str | None):
    for lid in _chain(lang, code):
        val = catalog(lid).get(code)
        if val is not None and val != "":
            return lid, val
    return None, None


class _SafeFormatter(string.Formatter):
    """str.format restricted to plain {name} fields (security review 0.3.8, N2): a catalogue text with {error.__init__…}
    or {x[0]} cannot reach attributes or items of the values (exceptions are passed as values); such a field stays as
    written."""

    def get_field(self, field_name, args, kwargs):
        if not field_name.isidentifier():
            return "{" + field_name + "}", field_name
        return self.get_value(field_name, args, kwargs), field_name


_FMT = _SafeFormatter()


def tr(code: str, lang: str | None = None, **vars) -> str:
    """The text for `code` in `lang` (default: the request's language; outside a request the code's source language)
    with {placeholders} filled from `vars`."""
    lid, val = _lookup(code, lang)
    if val is None:
        return code
    if isinstance(val, dict):
        num = vars.get("count", vars.get("n"))
        val = val.get(plural_category(num, lid)) or val.get("other") or next(iter(val.values()), code)
    try:
        return _FMT.vformat(str(val), (), _Vars(vars))
    except (ValueError, IndexError, AttributeError, KeyError):   # a stray brace in a text: show it unfilled rather than fail
        return str(val)


def has(code: str, lang: str) -> bool:
    return code in catalog(lang)


class LazyText:
    """A text resolved when it is rendered: `str()`, `format()` and `resolve()` use the language active at that moment."""
    __slots__ = ("code", "vars")

    def __init__(self, code: str, **vars):
        self.code, self.vars = code, vars

    def __str__(self) -> str:
        return tr(self.code, **self.vars)

    def __format__(self, spec: str) -> str:
        return format(str(self), spec)

    def __repr__(self) -> str:
        return f"lazy({self.code!r})"

    def __eq__(self, other):
        return isinstance(other, LazyText) and (self.code, self.vars) == (other.code, other.vars)

    def __hash__(self):
        return hash(self.code)


def lazy(code: str, **vars) -> LazyText:
    return LazyText(code, **vars)


def resolve(obj, lang: str | None = None):
    """Copy of `obj` (dict / list / tuple, nested) with every LazyText rendered in `lang` (default: active language)."""
    if isinstance(obj, LazyText):
        return tr(obj.code, lang, **{k: resolve(v, lang) for k, v in obj.vars.items()})
    if isinstance(obj, dict):
        return {k: resolve(v, lang) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve(v, lang) for v in obj]
    if isinstance(obj, tuple):
        return tuple(resolve(v, lang) for v in obj)
    return obj


def pick(value, lang: str | None = None):
    """A content object with language keys → the text of `lang`/the active language, then en, then de; anything else is
    returned unchanged."""
    if not isinstance(value, dict):
        return value
    for lid in _chain(lang):
        if value.get(lid) not in (None, ""):
            return value[lid]
    return next((v for v in value.values() if v not in (None, "")), "")


# ---------------------------------------------------------------- errors for people
class CodedError(Exception):
    """Mixin: an error with a stable code and its variables; the text comes from the catalogue."""
    code: str
    vars: dict

    def _init_coded(self, code: str, vars: dict) -> None:
        self.code, self.vars = code, vars

    def text(self, lang: str | None = None) -> str:
        return tr(self.code, lang, **{k: resolve(v, lang) for k, v in self.vars.items()})

    def __str__(self) -> str:
        return self.text()


class UserError(CodedError, ValueError):
    """A ValueError for people: ``raise UserError("admin.not_an_integer", label=…)``. HTTP 400 in the portal API."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        ValueError.__init__(self, self.text())


class UserLookupError(CodedError, LookupError):
    """Not found, for people (HTTP 404)."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        LookupError.__init__(self, self.text())


class UserPermissionError(CodedError, PermissionError):
    """Not allowed, for people (HTTP 403)."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        PermissionError.__init__(self, self.text())


class UserRuntimeError(CodedError, RuntimeError):
    """A RuntimeError with a code (a tool or the environment failed: ffmpeg, a damaged word list …)."""

    def __init__(self, code: str, **vars):
        self._init_coded(code, vars)
        RuntimeError.__init__(self, self.text())


def error_text(e: BaseException, lang: str | None = None) -> str:
    """The message of an exception for an API answer: a coded error in `lang`/the active language; otherwise the text as
    before 0.3.8 (LookupError: its first argument or 'not found'; others: the single argument or str(e))."""
    if isinstance(e, CodedError):
        return e.text(lang)
    if isinstance(e, LookupError):
        return str(e.args[0]) if e.args else "not found"
    return str(e.args[0]) if len(e.args) == 1 else str(e)


def error_payload(e: BaseException, lang: str | None = None, **extra) -> dict:
    """{"error": text, "code": code} for a coded error, {"error": text} otherwise (the portal reads `error`)."""
    out = {"error": error_text(e, lang)}
    if isinstance(e, CodedError):
        out["code"] = e.code
    out.update(extra)
    return out


def message_payload(code: str, lang: str | None = None, **vars) -> dict:
    """{"error": text, "code": code} for a literal error of a route (no exception raised)."""
    return {"error": tr(code, lang, **vars), "code": code}
