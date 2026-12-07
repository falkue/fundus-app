"""Research registry module (0.3.1 WP-3): the MCP tools fundus_hypothesis / fundus_finding / fundus_research_search /
fundus_research_series with their implementation functions and the portal REST API /api/research. Moved from
fundus/mcp_server.py unchanged in behaviour; the helpers come from fundus.mcp_server (`srv`)."""
from __future__ import annotations

from fundus import mcp_server as srv

from typing import Any

from fundus.i18n import UserError, UserLookupError
from fundus.modules import Module, Route
from fundus.store import Store


# ---------------------------------------------------------------- research registry (fundus/research.py)
def hypothesis_tool(st: Store, action: str = "get", ref: str | None = None, series: str | None = None,
                    statement: str | None = None, code: str | None = None, kind: str | None = None, title: str | None = None,
                    direction: str | None = None, theory_refs: list[str] | None = None, project: str | None = None,
                    tags: dict | None = None, visibility: str | None = None, prereg: dict | None = None,
                    field: str | None = None, before: str | None = None, after: str | None = None,
                    reason: str | None = None, timing: str | None = None, result: dict | None = None,
                    interpretation: dict | None = None, result_id: int | None = None, to: str | None = None,
                    relation: str | None = None, note: str | None = None, changes: dict | None = None) -> Any:
    from fundus import research as rs
    a = (action or "get").lower()
    if a == "create":
        return rs.create_hypothesis(st, statement or "", code=code, series=series, kind=kind or "quantitative", title=title,
                                    direction=direction, theory_refs=theory_refs, project=project, tags=tags,
                                    visibility=visibility or "internal", prereg=prereg, actor=srv._actor())
    if not ref:
        raise UserError("mod_research.hypothesis_needs_ref", action=a)
    if a == "get":
        return rs.get_hypothesis(st, ref, series=series)     # research is internal by default: sessions see it
    if a == "prereg":
        return rs.preregister(st, ref, prereg or {}, actor=srv._actor(), series=series)
    if a == "draft":
        rs.save_prereg_draft(st, rs.hyp_row(st, ref, series)["id"], prereg or {})
        return rs.get_hypothesis(st, ref, series=series)
    if a == "start":
        return rs.start(st, rs.hyp_row(st, ref, series)["id"], actor=srv._actor())
    if a == "deviate":
        return rs.add_deviation(st, rs.hyp_row(st, ref, series)["id"], field or "", after, reason or "", timing or "",
                                before=before, actor=srv._actor())
    if a == "result":
        r = dict(result or {})
        if "verdict" not in r:
            raise UserError("mod_research.result_format")
        return rs.add_result(st, rs.hyp_row(st, ref, series)["id"], r.pop("verdict"), actor=srv._actor(),
                             interpretation=interpretation, **r)
    if a == "interpret":
        h = rs.hyp_row(st, ref, series)
        rid = result_id or (rs._current_result(st, h["id"]) or {"id": None})["id"]
        if not rid:
            raise UserError("mod_research.no_result_yet", item=h['code'])
        out = rs.set_interpretation(st, "result", rid, interpretation or {}, author=srv._actor())
        return {**out, "hypothesis": rs.get_hypothesis(st, h["id"])["interpretation_state"]}
    if a == "withdraw":
        return rs.withdraw(st, "hypothesis", rs.hyp_row(st, ref, series)["id"], reason or "", actor=srv._actor())
    if a == "revise":
        kw = {k: v for k, v in {"title": title, "kind": kind, "direction": direction, "theory_refs": theory_refs,
                                "tags": tags, "prereg": prereg}.items() if v is not None}
        return rs.revise(st, rs.hyp_row(st, ref, series)["id"], statement=statement, reason=reason, actor=srv._actor(), **kw)
    if a == "link":
        if not to or not relation:
            raise UserError("mod_research.hypothesis_link_format")
        return rs.link(st, f"hypothesis:{rs.hyp_row(st, ref, series)['id']}", to, relation, note=note, actor=srv._actor())
    if a == "derive":                        # a follow-up hypothesis derived from this one's result (linked 'extends')
        h = rs.hyp_row(st, ref, series)
        new = rs.create_hypothesis(st, statement or "", series=series or h["series_id"], kind=kind or h["kind"], title=title,
                                   direction=direction, theory_refs=theory_refs or rs._l(h["theory_refs"]),
                                   project=project or h["project"], tags=tags, prereg=prereg, actor=srv._actor())
        rs.link(st, new["ref"], f"hypothesis:{h['id']}", relation or "extends", note=note, actor=srv._actor())
        return rs.get_hypothesis(st, new["id"])
    if a == "update":
        return rs.update_hypothesis(st, rs.hyp_row(st, ref, series)["id"], changes or {}, actor=srv._actor())
    raise UserError("mod_research.hypothesis_actions")


def fundus_hypothesis(action: str = "get", ref: str | None = None, series: str | None = None, statement: str | None = None,
                      code: str | None = None, kind: str | None = None, title: str | None = None, direction: str | None = None,
                      theory_refs: list[str] | None = None, project: str | None = None, tags: dict[str, Any] | None = None,
                      visibility: str | None = None, prereg: dict[str, Any] | None = None, field: str | None = None,
                      before: str | None = None, after: str | None = None, reason: str | None = None,
                      timing: str | None = None, result: dict[str, Any] | None = None,
                      interpretation: dict[str, Any] | None = None, result_id: int | None = None, to: str | None = None,
                      relation: str | None = None, note: str | None = None, changes: dict[str, Any] | None = None) -> str:
    """Hypotheses in the research registry – strictly pre-registered; search first with fundus_research_search.
    action='create': statement (falsifiable), series, code, kind, title, direction, theory_refs, project, tags,
    prereg (draft) – record AS SOON AS it is stated; internal unless Falk asks to publish. action='prereg' (ref):
    FREEZE before any estimation or analysis (then sha256). Rules: a frozen plan changes only via 'deviate'; record
    EVERY result ('result': verdict + estimate, ci, n …), then its seven-part 'interpret'. Also 'draft' · 'start' ·
    'withdraw' · 'revise' · 'link' · 'derive' · 'update' · 'get'. Details: fundus_help('research')"""
    return srv._run(hypothesis_tool, action=action, ref=ref, series=series, statement=statement, code=code, kind=kind, title=title,
                direction=direction, theory_refs=theory_refs, project=project, tags=tags, visibility=visibility, prereg=prereg,
                field=field, before=before, after=after, reason=reason, timing=timing, result=result,
                interpretation=interpretation, result_id=result_id, to=to, relation=relation, note=note, changes=changes)


def finding_tool(st: Store, action: str = "get", ref: str | None = None, series: str | None = None,
                 statement: str | None = None, code: str | None = None, kind: str | None = None, title: str | None = None,
                 strength: str | None = None, context: dict | None = None, method: str | None = None,
                 theory_refs: list[str] | None = None, project: str | None = None, tags: dict | None = None,
                 visibility: str | None = None, evidence: list[dict] | None = None, interpretation: dict | None = None,
                 to: str | None = None, relation: str | None = None, note: str | None = None, reason: str | None = None,
                 hypothesis: dict | None = None, changes: dict | None = None) -> Any:
    from fundus import research as rs
    a = (action or "get").lower()
    if a == "create":
        return rs.create_finding(st, statement or "", code=code, series=series, kind=kind or "qualitative", title=title,
                                 strength=strength, context=context, method=method, theory_refs=theory_refs, project=project,
                                 tags=tags, visibility=visibility or "internal", evidence=evidence, actor=srv._actor())
    if not ref:
        raise UserError("mod_research.finding_needs_ref", action=a)
    f = rs.finding_row(st, ref, series)
    if a == "get":
        return rs.get_finding(st, f["id"])
    if a == "evidence":
        if not evidence:
            raise UserError("mod_research.evidence_format")
        out = [rs.add_evidence(st, f"finding:{f['id']}", actor=srv._actor(), **e) for e in evidence]
        return {"added": out, "finding": rs.get_finding(st, f["id"])["evidence"]}
    if a == "interpret":
        return rs.set_interpretation(st, "finding", f["id"], interpretation or {}, author=srv._actor())
    if a == "link":
        if not to or not relation:
            raise UserError("mod_research.finding_link_format")
        return rs.link(st, f"finding:{f['id']}", to, relation, note=note, actor=srv._actor())
    if a in ("derive_hypothesis", "derive"):
        hy = dict(hypothesis or {})
        stmt = hy.pop("statement", None) or statement
        if not stmt:
            raise UserError("mod_research.derive_needs_statement")
        return rs.derive_hypothesis(st, f["id"], stmt, actor=srv._actor(), **hy)
    if a == "withdraw":
        return rs.withdraw(st, "finding", f["id"], reason or "", actor=srv._actor())
    if a == "update":
        return rs.update_finding(st, f["id"], changes or {}, actor=srv._actor())
    raise UserError("mod_research.finding_actions")


def fundus_finding(action: str = "get", ref: str | None = None, series: str | None = None, statement: str | None = None,
                   code: str | None = None, kind: str | None = None, title: str | None = None, strength: str | None = None,
                   context: dict[str, Any] | None = None, method: str | None = None, theory_refs: list[str] | None = None,
                   project: str | None = None, tags: dict[str, Any] | None = None, visibility: str | None = None,
                   evidence: list[dict[str, Any]] | None = None, interpretation: dict[str, Any] | None = None,
                   to: str | None = None, relation: str | None = None, note: str | None = None, reason: str | None = None,
                   hypothesis: dict[str, Any] | None = None, changes: dict[str, Any] | None = None) -> str:
    """Findings: exploratory results WITHOUT a prior hypothesis – always exploratory, never confirmed; search first
    with fundus_research_search. action='create': statement, series, kind, title, strength, context, method,
    theory_refs, project, tags, evidence. 'evidence' (ref): [{kind, ref, quote, speaker_role (role only, never
    private names), note}]. 'interpret' · 'link' · 'derive_hypothesis' · 'withdraw' · 'update' · 'get'. ref:
    finding:N or the code (F8.1). Details: fundus_help('research')"""
    return srv._run(finding_tool, action=action, ref=ref, series=series, statement=statement, code=code, kind=kind, title=title,
                strength=strength, context=context, method=method, theory_refs=theory_refs, project=project, tags=tags,
                visibility=visibility, evidence=evidence, interpretation=interpretation, to=to, relation=relation, note=note,
                reason=reason, hypothesis=hypothesis, changes=changes)


def fundus_research_search(question: str = "", series: str | None = None, kind: str | None = None, status: str | None = None,
                           verdict: str | None = None, theory: str | None = None, dataset: str | None = None,
                           project: str | None = None, include_internal: bool = True, exploratory: bool | None = None,
                           type: str | None = None, flag: str | None = None, limit: int = 30) -> str:
    """Search hypotheses and findings BEFORE stating a new hypothesis or recording a finding: full text over
    statements, pre-registrations, results, interpretations and theory cards. Filters: series, kind, status,
    verdict, theory, dataset, project, type, exploratory, flag, limit. Rejected and inconclusive results are never
    ranked down. Details: fundus_help('research')"""
    from fundus import research as rs
    return srv._run(lambda st: rs.search(st, question, series=series, kind=kind, status=status, verdict=verdict, theory=theory,
                                     dataset=dataset, project=project, include_internal=include_internal,
                                     exploratory=exploratory, type=type, flag=flag, limit=min(int(limit or 30), 200)))


def research_series_tool(st: Store, action: str = "list", ref: str | None = None, slug: str | None = None,
                         title: str | None = None, programme: str | None = None, project: str | None = None,
                         summary: str | None = None, proposal_path: str | None = None, theory_cards: list | None = None,
                         changes: dict | None = None) -> Any:
    from fundus import research as rs
    a = (action or "list").lower()
    if a == "list":
        return {"series": rs.series_list(st), "worklist": rs.worklist(st, limit=20)["counts"], "stats": rs.stats(st)}
    if a == "create":
        return rs.create_series(st, slug or title or "", title or "", programme=programme, project=project, summary=summary,
                                proposal_path=proposal_path, theory_cards=theory_cards, actor=srv._actor())
    if not (ref or slug):
        raise UserError("mod_research.series_needs_ref", action=a)
    if a == "get":
        return rs.series_get(st, ref or slug)
    if a == "update":
        ch = dict(changes or {})
        for k, v in {"title": title, "programme": programme, "project": project, "summary": summary,
                     "proposal_path": proposal_path, "theory_cards": theory_cards}.items():
            if v is not None:
                ch[k] = v
        return rs.update_series(st, ref or slug, ch, actor=srv._actor())
    raise UserError("mod_research.series_actions")


def fundus_research_series(action: str = "list", ref: str | None = None, slug: str | None = None, title: str | None = None,
                           programme: str | None = None, project: str | None = None, summary: str | None = None,
                           proposal_path: str | None = None, theory_cards: list[dict[str, Any]] | None = None,
                           changes: dict[str, Any] | None = None) -> str:
    """Research series/programmes (e.g. 'serie-8'). action='list': all series with status and verdict counts + the
    work list counts. 'get' (ref): the series with its theory cards, hypotheses and findings. 'create': slug, title,
    programme, project, summary, proposal_path, theory_cards [{id: 'T1', name, claim, scholars [{name, works
    [{title, doi}]}]}] (internal by default). 'update' (ref + fields or changes). Details: fundus_help('research')"""
    return srv._run(research_series_tool, action=action, ref=ref, slug=slug, title=title, programme=programme, project=project,
                summary=summary, proposal_path=proposal_path, theory_cards=theory_cards, changes=changes)


# ---------------------------------------------------------------- portal REST API (/api/research)
def _research_post(st: Store, sub: str, rid, body: dict) -> Any:
    """Portal writes in the research registry (actor 'portal'). Never edits a frozen pre-registration: changes are deviations."""
    from fundus import research as rs
    a = (body.get("action") or ("create" if rid is None else "")).lower()
    who = "portal"
    author = (body.get("author") or "Falk (Portal)").strip()
    if sub == "series":
        if rid is None:
            return rs.create_series(st, body.get("slug") or body.get("title") or "", body.get("title") or "",
                                    programme=body.get("programme"), project=body.get("project"), summary=body.get("summary"),
                                    theory_cards=body.get("theory_cards"), actor=who)
        return rs.update_series(st, rid, body.get("changes") or {}, actor=who)
    if sub == "hypotheses":
        if rid is None:
            if a != "create":
                raise UserError("mod_research.post_hypotheses")
            return rs.create_hypothesis(st, body.get("statement") or "", code=body.get("code"), series=body.get("series"),
                                        kind=body.get("kind") or "quantitative", title=body.get("title"),
                                        direction=body.get("direction"), theory_refs=body.get("theory_refs"),
                                        project=body.get("project"), tags=body.get("tags"), prereg=body.get("prereg"), actor=who)
        hid = rs.hyp_row(st, rid)["id"]
        if a == "prereg":
            return rs.preregister(st, hid, body.get("prereg") or {}, actor=who)
        if a == "draft":
            rs.save_prereg_draft(st, hid, body.get("prereg") or {})
            return rs.get_hypothesis(st, hid)
        if a == "start":
            return rs.start(st, hid, actor=who)
        if a == "deviate":
            return rs.add_deviation(st, hid, body.get("field") or "", body.get("after"), body.get("reason") or "",
                                    body.get("timing") or "", before=body.get("before"), actor=author)
        if a == "result":
            r = dict(body.get("result") or {})
            return rs.add_result(st, hid, r.pop("verdict", None), actor=author, **r)
        if a == "interpret":
            res = body.get("result_id") or (rs._current_result(st, hid) or {"id": None})["id"]
            if not res:
                raise UserError("mod_research.nothing_to_interpret")
            rs.set_interpretation(st, "result", res, body.get("interpretation") or {}, author=author)
            return rs.get_hypothesis(st, hid)
        if a == "link":
            rs.link(st, f"hypothesis:{hid}", body.get("to") or "", body.get("relation") or "", note=body.get("note"), actor=who)
            return rs.get_hypothesis(st, hid)
        if a == "withdraw":
            return rs.withdraw(st, "hypothesis", hid, body.get("reason") or "", actor=who)
        if a == "revise":
            return rs.revise(st, hid, statement=body.get("statement"), reason=body.get("reason"), actor=who)
        if a == "update":
            return rs.update_hypothesis(st, hid, body.get("changes") or {}, actor=who)
        raise UserError("mod_research.api_hypothesis_actions")
    if sub == "findings":
        if rid is None:
            return rs.create_finding(st, body.get("statement") or "", code=body.get("code"), series=body.get("series"),
                                     kind=body.get("kind") or "qualitative", title=body.get("title"),
                                     strength=body.get("strength"), context=body.get("context"), method=body.get("method"),
                                     theory_refs=body.get("theory_refs"), project=body.get("project"), tags=body.get("tags"),
                                     evidence=body.get("evidence"), actor=who)
        fid = rs.finding_row(st, rid)["id"]
        if a == "evidence":
            for e in body.get("evidence") or ([body["item"]] if body.get("item") else []):
                rs.add_evidence(st, f"finding:{fid}", actor=who, **e)
            return rs.get_finding(st, fid)
        if a == "interpret":
            rs.set_interpretation(st, "finding", fid, body.get("interpretation") or {}, author=author)
            return rs.get_finding(st, fid)
        if a == "link":
            rs.link(st, f"finding:{fid}", body.get("to") or "", body.get("relation") or "", note=body.get("note"), actor=who)
            return rs.get_finding(st, fid)
        if a in ("derive_hypothesis", "derive"):
            hy = dict(body.get("hypothesis") or {})
            return rs.derive_hypothesis(st, fid, hy.pop("statement", None) or body.get("statement") or "", actor=who, **hy)
        if a == "withdraw":
            return rs.withdraw(st, "finding", fid, body.get("reason") or "", actor=who)
        if a == "update":
            return rs.update_finding(st, fid, body.get("changes") or {}, actor=who)
        raise UserError("mod_research.api_finding_actions")
    raise UserLookupError("mod_research.unknown_resource_named", sub=sub)


def _research_filters(qp) -> dict:
    out = {k: (qp.get(k) or None) for k in ("series", "kind", "status", "verdict", "theory", "dataset", "project", "flag")}
    if qp.get("exploratory") in ("1", "true", "0", "false"):
        out["exploratory"] = qp.get("exploratory") in ("1", "true")
    out["limit"] = min(int(qp.get("limit") or 500), 1000)
    return out


async def research_api(request):
    """Research registry for the portal (internal included). GET /api/research – {board, worklist, evidence_map, stats,
    labels}; GET /api/research?stats=1 – only {series, hypotheses, findings, worklist, worklist_counts} for the sidebar. GET /api/research/search?q=&series=&kind=&status=&verdict=&theory=&dataset=&flag=&type= – briefs.
    GET /api/research/series · /series/<slug>. GET /api/research/hypotheses?… · /hypotheses/<id|code>.
    GET /api/research/findings?… · /findings/<id|code>. POST /api/research/hypotheses {statement, …} creates;
    POST /api/research/hypotheses/<id> {action: prereg | draft | start | deviate | result | interpret | link | withdraw |
    revise | update}; POST /api/research/findings[/<id>] likewise (evidence | interpret | link | derive_hypothesis |
    withdraw | update); POST /api/research/series[/<slug>]. A frozen pre-registration is never edited (deviations only)."""
    from fundus import research as rs
    sub, rid = request.path_params.get("sub"), request.path_params.get("rid")
    qp = request.query_params
    if request.method == "POST":
        body, err = await srv._json_body(request)
        if err:
            return err
        if sub not in ("series", "hypotheses", "findings"):
            return srv._api_fail(request, "mod_research.post_usage", 400)
        return srv._api_call(request, lambda st: _research_post(st, sub, rid, body))
    if sub is None and qp.get("stats") in ("1", "true"):
        return srv._api_call(request, lambda st: rs.sidebar_stats(st))     # sidebar badge: small counts only
    if sub is None:
        return srv._api_call(request, lambda st: rs.overview(st))
    if sub == "search":
        return srv._api_call(request, lambda st: rs.search(st, qp.get("q") or "", include_internal=True, type=qp.get("type") or None,
                                                       **_research_filters(qp)))
    if sub == "series":
        return srv._api_call(request, (lambda st: rs.series_get(st, rid)) if rid else (lambda st: {"series": rs.series_list(st)}))
    if sub == "hypotheses":
        return srv._api_call(request, (lambda st: rs.get_hypothesis(st, rid)) if rid else
                         (lambda st: rs.list_hypotheses(st, question=qp.get("q") or "", **_research_filters(qp))))
    if sub == "findings":
        return srv._api_call(request, (lambda st: rs.get_finding(st, rid)) if rid else
                         (lambda st: rs.list_findings(st, question=qp.get("q") or "", **_research_filters(qp))))
    return srv._api_fail(request, "mod_research.unknown_resource", 404)


# ---------------------------------------------------------------- module registration
def _count(store, sql: str) -> int:
    try:
        return int(store.db.execute(sql).fetchone()[0] or 0)
    except Exception:     # noqa: BLE001 – optional tables
        return 0


def _auto(store) -> bool:
    """'auto': a hypothesis or finding exists (the same SQL as admin.modules did in 0.3)."""
    return _count(store, "SELECT count(*) FROM hypothesis") + _count(store, "SELECT count(*) FROM finding") > 0


MODULE = Module(name="research", label="Forschung",
                tools=lambda: [fundus_hypothesis, fundus_finding, fundus_research_search, fundus_research_series],
                routes=lambda: [
                    Route(path="/api/research", methods=("GET",), handler=research_api, name="research_api"),
                    Route(path="/api/research/{sub}", methods=("GET", "POST"), handler=research_api, name="research_sub"),
                    Route(path="/api/research/{sub}/{rid}", methods=("GET", "POST"), handler=research_api, name="research_one"),
                ],
                auto=_auto)