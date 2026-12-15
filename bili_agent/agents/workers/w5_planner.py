"""에이전트 5 · 기획안 (기획안 12장 '5 기획안')

작성(plan_writer, LLM) → 硬标准(코드, plan_standards) → 评审(plan_evaluator, LLM) → 다시 쓸지 판단(코드) → 사람 → 批准 되면 分镜(storyboard, LLM).
이 반복은 agents/plan_graph.py 의 LangGraph 가 돌린다. 이 파일은 작성에 필요한 것(근거·규격·조립·검사·부분 수정)을 담는다.
策划案 본문은 간체 중국어(빌리빌리 주 시청자), 내부 요약은 한국어.
DB(13장): plans (plan-v2 jsonb, status)
"""
import copy
import json
import re
from typing import Dict, List, Optional, Tuple

from ... import config
from ...tools import metrics, plan_rules, plan_standards, playbook, wiki, wiki_review
from ...workspace import Workspace
from ..base import GAME_ID_PROP, STR_LIST, WorkerSpec, submit, tool
from .w5_researcher import FACTUAL, FOUND, facts_for
from .w4_analyst import LOOKUP_EVIDENCE, h_get_top_titles, h_lookup_evidence


HAS_LENGTH = re.compile(r"(?:[\d一二两三四五六七八九十半]+\s*(?:多|来|几|个半|个)?\s*(?:分钟|分鐘|秒|min|分半)|\d+\s*(?:분|초))", re.I)


def approved_game(ws: Workspace) -> Optional[str]:
    """사람이 정한 게임: 작업에서 직접 골랐거나(task.game) 주제 확인에서 고른 것. 있으면 기획안은 이 게임으로만 쓴다."""
    if ws.requested_game:
        return ws.requested_game["game_id"]
    return next((r["game_id"] for r in ws.cache.get("human_reviews") or []
                 if r["stage"] == "topic" and r["status"] == "decided" and r["action"] == "approve"), None)


def _target_game(ws: Workspace, game_id: Optional[str]) -> Optional[Dict]:
    game_id = approved_game(ws) or game_id
    if game_id:
        return ws.alias.resolve_id(game_id)
    scores = ws.cache.get("game_scores") or []
    return ws.alias.resolve_id(scores[0]["game_id"]) if scores else None


def playbook_for(ws: Workspace, game_id: Optional[str]) -> Optional[Dict]:
    pb = ws.cache.get("playbook")
    return pb if pb and pb["game"]["game_id"] == game_id else None


def wiki_view(game_id: Optional[str]) -> Optional[Dict]:
    """wiki 에 쌓인 이 게임의 做法 共性 (过期 제외). 꺼져 있거나 없으면 None."""
    return wiki.for_planner(game_id) if config.WIKI and game_id else None


def editorial_rules(game_id: Optional[str]) -> List[Dict]:
    """사람의 打回 의견에서 정리한 편집 규범 (모든 게임 + 이 게임). 꺼져 있으면 빈 목록."""
    return wiki_review.editorial_for(game_id) if config.WIKI else []


def official_activities(ws: Workspace, game_id: Optional[str]) -> List[Dict]:
    """이 게임의 공식 활동. 태그에 여러 게임이 섞인 영상은 제목에 이 게임이 있을 때만 근거로 친다
    (2026-12-03 실측: 原神 태그가 섞인 星穹铁道 영상의 활동이 原神 활동으로 잡힘)."""
    def own(v: Dict) -> bool:
        titled = [g["game_id"] for g in ws.alias.find_in_text(v["title"])]
        return game_id in titled or (not titled and (v.get("game_ids") or []) == [game_id])
    return [e for e in metrics.event_signals([v for v in ws.videos if own(v)], ws.alias) if e["game_id"] == game_id]


def evidence(ws: Workspace, game_id: Optional[str]) -> Dict[str, Dict]:
    return plan_standards.evidence_index(ws.videos, official_activities(ws, game_id), ws.keywords, playbook_for(ws, game_id),
                                         facts_for(ws, game_id))


def research_view(ws: Workspace, game_id: Optional[str]) -> Optional[Dict]:
    r = facts_for(ws, game_id)
    if not r:
        return None
    out = {"topic_zh": r["topic_zh"], "angle_zh": r["angle_zh"],
           "facts": [{k: f[k] for k in ("id", "question_id", "claim_zh", "quote", "title", "url", "corrects_zh") if f.get(k)} for f in r["facts"]]}
    if r.get("questions"):
        out["questions"] = questions_view(r)
    return out


def questions_view(r: Dict) -> List[Dict]:
    """방향을 나눈 질문과 그 답을 받치는 사실 번호. answer_zh 는 넣지 않는다: 코드가 원문과 대조하지 못한 글이라
    그대로 기획안에 들어가면 안 된다(2026-12-13 실측: 원문과 반대로 요약한 문장이 있었다). 못 찾은 질문은 무엇이 없는지만 알려 준다."""
    return [dict({k: q[k] for k in ("id", "question_zh", "status", "facts", "sites")}, **({"缺什么": q.get("missing_zh") or ""} if q["status"] != FOUND else {}),
                 **({"没有定论": "只讲这些事实都一致的部分，不一致的不讲"} if q.get("unsettled") else {}))
            for q in r["questions"]]


def settled(ws: Workspace) -> bool:
    """H17 을 볼 것인가. 창작자의 방향이 논쟁·소문 자체를 다루면 보지 않는다."""
    return not plan_standards.DEBATE.search(ws.task.topic or "")


def research_brief(ws: Workspace, game: Dict, instruction: str) -> Dict:
    """资料 담당에게 줄 것: 手册·분석 요약만 (사용자 정보는 넣지 않는다 — 검색어로 밖에 나갈 수 있다)."""
    if ws.task.topic:  # 창작자가 방향을 정했다 → 인기 영상·분석·슈퍼바이저 지시는 주지 않는다(선제를 그쪽으로 끌고 간다, 2026-12-13 GTA6 실측)
        return {"游戏": dict({k: game[k] for k in ("zh", "en")}, 别名=game.get("aliases") or []), "创作者定的方向(原话)": ws.task.topic}
    gid, pb, analyst = game["game_id"], playbook_for(ws, game["game_id"]), ws.findings.get("analyst", {})
    return {"游戏": {k: game[k] for k in ("zh", "en")}, "指示": instruction, "分析": analyst.get("summary_ko"),
            "官方活动": official_activities(ws, gid)[:3],
            "手册": {"conclusions": [{k: c.get(k) for k in ("topic", "statement_zh", "level")} for c in pb["conclusions"]],
                   "videos": [{"title": v["title"], "hook": v.get("hook"), "why_it_works": v.get("why_it_works")} for v in pb["videos"]]} if pb
            else {"wiki_conclusions": [{k: c[k] for k in ("topic", "statement_zh", "level")} for c in (wiki_view(gid) or {}).get("conclusions", [])],
                  "top_titles": h_get_top_titles(ws, n=8, game_id=gid)["titles"]}}


def research_game(ws: Workspace, instruction: str) -> Optional[Dict]:
    m = re.search(r"game_id\s*[=:：]\s*([a-z0-9_]+)", instruction or "")
    return _target_game(ws, m.group(1) if m else None)


def h_get_plan_context(ws: Workspace, game_id: Optional[str] = None) -> Dict:
    g = _target_game(ws, game_id)
    if not g:
        raise ValueError("기획 대상 게임을 정할 수 없습니다. game_id 를 지정하세요.")
    gid = g["game_id"]
    scores = ws.cache.get("game_scores") or []
    analyst = ws.findings.get("analyst", {})
    topic = ws.task.topic
    ctx = {
        **({"direction(창작자가 정한 방향, 원문. 이 영상의 주제는 이것뿐이다)": topic} if topic else {}),
        "today(중국 시간)": ws.today,
        "game": {"game_id": gid, "zh": g["zh"], "ko": g["ko"], "en": g["en"]},
        "score": next((s for s in scores if s["game_id"] == gid), None),
        "official_activities": official_activities(ws, gid)[:3],
        "aside_official_topics": [e for e in ws.aside_events if any(x["game_id"] == gid for x in ws.alias.find_in_text(e["name"]))][:5],
        "duration_distribution": metrics.duration_and_type_distribution(ws.videos_for(gid))["duration_buckets"],
        "content_type_map(분석 유형→기획 유형, null=가장 가까운 것)": plan_rules.CONTENT_TYPE_MAP,
        "title_benchmark": metrics.title_benchmark(ws.videos_for(gid)),
        "top_titles": h_get_top_titles(ws, n=8, game_id=gid)["titles"],
        "analysis": {k: analyst.get(k) for k in ("summary_ko", "duration_advice", "title_review", "claims")},
        "constraints": {"content_type": plan_rules.CONTENT_TYPES, "hook_types": plan_rules.HOOK_TYPES,
                        "sections_in_order": plan_rules.SECTIONS, "copyright_must_cover": list(plan_rules.COPYRIGHT_REQUIRED)},
    }
    if topic:  # 데이터는 길이·제목·开场 에만 쓴다. 다른 선제로 끌고 갈 만한 것(점수·추천·활동 이야깃거리)은 아예 주지 않는다
        for k in ("score", "aside_official_topics", "content_type_map(분석 유형→기획 유형, null=가장 가까운 것)"):
            ctx.pop(k)
        ctx["analysis"] = {k: analyst.get(k) for k in ("duration_advice", "title_review")}
    pb, ev = playbook_for(ws, gid), evidence(ws, gid)
    ctx["hard_standards(코드가 검사, 하나라도 어기면 반려)"] = plan_standards.STANDARDS_ZH
    ctx["fact_sources(facts.source_ref 에 쓸 수 있는 값)"] = {
        "video": "%stop_titles 의 bvid, 또는 lookup_evidence 로 찾은 bvid" % ("playbook.videos 와 " if pb else ""), "activity": list(ev["activity"]),
        "web": list(ev["web"]), "stat": list(ev["stat"]), "hot_keyword": [] if topic else list(ev["hot_keyword"])[:60]}
    ctx["game_research(选题方向和核对过原文的游戏事实)"] = research_view(ws, gid)
    if pb:
        ctx["playbook(이 게임 최근 인기 영상의 做法手册, 실시간 수집)"] = {
            "fetched_at": pb["fetched_at"], "days": pb["days"], "enough_samples": pb["enough"], "stats": pb["stats"],
            "conclusions": pb["conclusions"],
            "videos": [dict(playbook.compact(v), metrics=v["metrics"]) for v in pb["videos"]]}
    wv = wiki_view(gid)
    if wv and (wv["conclusions"] or wv["lessons"]):
        ctx["wiki(이 게임에서 쌓인 做法 共性 [做法#c001] 과 우리 업로드의 复盘经验 [经验#l001])"] = wv
    rules = editorial_rules(gid)
    if rules:
        ctx["editorial_rules(사람이 이전 기획안을 打回·放弃 할 때 쓴 의견을 정리한 编辑规范, 반드시 지킨다)"] = rules
    return ctx


def assemble_plan(ws: Workspace) -> Optional[Dict]:
    p = ws.cache.get("plan_draft")
    if not p:
        return None
    g = ws.alias.resolve_id(p.get("game_id", "")) or _target_game(ws, None) or {}
    s = next((x for x in ws.cache.get("game_scores") or [] if x["game_id"] == g.get("game_id")), None)
    plan = {k: p.get(k) for k in ("content_type", "target_duration_sec", "hooks", "selected_hook", "script_sections",
                                  "titles", "thumbnail_brief", "copyright_checklist", "rationale_zh", "platform_extras") +
            tuple(plan_standards.NEW_FIELDS)}
    web = {f["id"]: f for f in (facts_for(ws, g.get("game_id")) or {}).get("facts") or []}
    plan["facts"] = [dict(f, url=web[f["source_ref"]]["url"], quote=web[f["source_ref"]]["quote"])
                     if f.get("source_kind") == "web" and f.get("source_ref") in web else f for f in p.get("facts") or []]
    plan.update({"schema": plan_rules.PLAN_SCHEMA_VERSION,
                 "plan_id": "bili-%s-%s-v%d" % (ws.run_id, g.get("game_id", "unknown"), ws.cache.get("plan_version", 1)),
                 "platform": "bilibili", "language": "zh", "game": g.get("zh"), "game_id": g.get("game_id"),
                 "score_reference": {"score": s and s["score"], "components": s and s["components"],
                                     "note": plan_rules.SCORE_DISCLAIMER},
                 "data_sources": ws.data_sources})
    return plan


def direction_problems(ws: Workspace, plan: Dict) -> List[Dict]:
    """H16: 창작자가 정한 방향으로 조사한 사실을 실제로 썼는가. 방향이 묻는 것(Q1)에 답하는 사실이 빠지면 안 된다."""
    r = facts_for(ws, plan["game_id"]) or {}
    qs, ids = r.get("questions") or [], {f["id"] for f in r.get("facts") or []}
    if r.get("kind") != FACTUAL or not qs:
        return []
    used = {str(f.get("source_ref")) for f in plan["facts"] if f.get("source_kind") == "web"} & ids
    need, core, out = min(config.TOPIC_MIN_USED, len(ids)), qs[0]["facts"], []
    if core and not used & set(core):
        out.append({"problem": "没有用上直接回答创作者方向的事实（%s %s）" % (qs[0]["id"], qs[0]["question_zh"]), "fix_hint": "把 %s 写进要点和 facts" % "、".join(core[:6])})
    if len(used) < need:
        out.append({"problem": "只用了 %d 条按方向查到的事实，至少 %d 条" % (len(used), need), "fix_hint": "从 game_research 里再选能让观众照着做的事实，写进要点和 facts"})
    return [dict(e, code="H16", field="facts", location="facts") for e in out]


def rule_check(ws: Workspace) -> Dict:
    """硬标准 + 사람이 정한 게임인지."""
    plan = assemble_plan(ws)
    has_activity = bool(official_activities(ws, plan["game_id"]))
    result = plan_standards.check(plan, evidence(ws, plan["game_id"]), playbook_for(ws, plan["game_id"]), has_activity, settled(ws))
    want = approved_game(ws)
    if want and plan["game_id"] != want:
        result = dict(result, passed=False, errors=result["errors"] + [
            {"code": "GAME", "field": "game_id", "location": "game_id", "fix_hint": "改成 %s" % want,
             "problem": "人工确认的选题是 %s，不能换成 %s" % (want, plan["game_id"])}])
    if ws.task.topic:
        more = direction_problems(ws, plan)
        if HAS_LENGTH.search(ws.task.topic):  # 창작자가 길이를 말했으면 인기 영상의 길이에 맞추라고 하지 않는다
            result = dict(result, errors=[e for e in result["errors"] if e["code"] != "H6"])
        result = dict(result, errors=result["errors"] + more, passed=not (result["errors"] + more))
    refs = wiki.ref_problems(json.dumps(plan, ensure_ascii=False), plan["game_id"]) if config.WIKI else []
    if refs:
        result = dict(result, passed=False, errors=result["errors"] + [
            {"code": "H15", "field": "rationale_zh", "location": "[做法#%s]" % r["ref"], "problem": r["problem"],
             "fix_hint": "只引用 wiki 里列出的编号，或删掉这个引用"} for r in refs])
    return result


PLAN_PROPS = {
    "game_id": {"type": "string"},
    "content_type": {"type": "string", "enum": plan_rules.CONTENT_TYPES},
    "target_duration_sec": {"type": "integer"},
    "hooks": {"type": "array", "items": {"type": "object", "properties": {
        "type": {"type": "string", "enum": plan_rules.HOOK_TYPES}, "line_zh": {"type": "string"}}, "required": ["type", "line_zh"]}},
    "selected_hook": {"type": "string", "enum": plan_rules.HOOK_TYPES},
    "script_sections": {"type": "array", "items": {"type": "object", "properties": {
        "section": {"type": "string", "enum": plan_rules.SECTIONS}, "start_sec": {"type": "integer"},
        "end_sec": {"type": "integer"}, "points_zh": {"type": "string"}}, "required": ["section", "start_sec", "end_sec", "points_zh"]}},
    "titles": STR_LIST,
    "thumbnail_brief": {"type": "object", "properties": {"aspect_ratio": {"type": "string"}, "text_zh": {"type": "string"},
                                                         "style_zh": {"type": "string"},
                                                         "image_prompt_zh": {"type": "string", "description": "创作者直接粘贴到生图模型的中文提示词"}},
                        "required": ["aspect_ratio", "text_zh", "style_zh", "image_prompt_zh"]},
    "copyright_checklist": STR_LIST,
    "rationale_zh": {"type": "string"},
    "platform_extras": {"type": "object", "properties": {"activity_mission_id": {"type": "integer"}, "tags_zh": STR_LIST}},
    # ── plan-v2 ──
    "audience_promise_zh": {"type": "string", "description": "给谁看、看完得到什么，一句话"},
    "reference_videos": {"type": "array", "items": {"type": "object", "properties": {
        "bvid": {"type": "string"}, "learned_zh": {"type": "string"}, "not_copied_zh": {"type": "string"}},
        "required": ["bvid", "learned_zh", "not_copied_zh"]}},
    "facts": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"}, "claim_zh": {"type": "string"}, "source_kind": {"type": "string", "enum": plan_standards.FACT_KINDS},
        "source_ref": {"type": "string"}}, "required": ["id", "claim_zh", "source_kind", "source_ref"]}},
    "shots": {"type": "array", "items": {"type": "object", "properties": {
        "no": {"type": "integer"}, "start_sec": {"type": "number"}, "end_sec": {"type": "number"},
        "visual_zh": {"type": "string", "description": "画面里看得到什么，一张截图就能看懂"}, "framing_zh": {"type": "string", "description": "重点看画面的哪里"},
        "line_zh": {"type": "string", "description": "台词原文"}, "screen_text_zh": {"type": "string"}, "audio_zh": {"type": "string", "description": "音效/BGM"},
        "source": {"type": "string", "enum": plan_standards.SOURCES}, "license_zh": {"type": "string"}, "fact_ids": STR_LIST},
        "required": ["no", "start_sec", "end_sec", "visual_zh", "framing_zh", "source"]}},
    "interaction_points": {"type": "array", "items": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["口播提问", "评论区置顶", "B站投票功能"]}, "line_zh": {"type": "string"}},
        "required": ["kind", "line_zh"]}},
    "assets_needed": {"type": "array", "items": {"type": "object", "properties": {
        "asset_zh": {"type": "string"}, "source": {"type": "string", "enum": plan_standards.ASSET_SOURCES}, "how_to_get_zh": {"type": "string"},
        "license_zh": {"type": "string"}}, "required": ["asset_zh", "source", "how_to_get_zh"]}},
    "ai_use": {"type": "object", "properties": {"voice": {"type": "boolean"}, "visuals": {"type": "boolean"},
                                                "disclosure_zh": {"type": "string"}}, "required": ["voice", "visuals"]},
}
CONTENT_PROPS = {k: v for k, v in PLAN_PROPS.items() if k not in plan_standards.SHOT_FIELDS}
SHOT_PROPS = {k: PLAN_PROPS[k] for k in plan_standards.SHOT_FIELDS}

WRITER = WorkerSpec(
    name="plan_writer", stage="5 기획안 · 작성", db_tables=["plans"], prompt_file="w5_plan_writer.md",
    tools=[tool("get_plan_context", "기획 근거(점수·공식 활동·길이 분포·제목 벤치마크·상위 제목·분석 결과·제약)와 이전 검증 실패 내용.",
                GAME_ID_PROP), LOOKUP_EVIDENCE],
    handlers={"get_plan_context": h_get_plan_context, "lookup_evidence": h_lookup_evidence},
    submit_tool=submit(CONTENT_PROPS, [k for k in CONTENT_PROPS if k != "platform_extras"]),
)
_SUBMIT_NOTE = "고친 필드만 제출하고 종료한다. 제출하지 않은 필드는 그대로 유지된다."
# 부분 수정: 근거는 메시지에 요약해 준다
REVISER = WorkerSpec(
    name="plan_writer", stage="5 기획안 · 수정", db_tables=["plans"], prompt_file="w5_plan_writer.md",
    tools=[LOOKUP_EVIDENCE], handlers={"lookup_evidence": h_lookup_evidence}, submit_tool=submit(CONTENT_PROPS, [], _SUBMIT_NOTE),
)
# 사람이 돌려보냈거나 선제(选题)를 바꿔야 할 때: 근거 전체를 다시 볼 수 있다
REWRITER = WorkerSpec(
    name="plan_writer", stage="5 기획안 · 다시 쓰기", db_tables=["plans"], prompt_file="w5_plan_writer.md",
    tools=WRITER.tools, handlers=WRITER.handlers, submit_tool=submit(CONTENT_PROPS, [], _SUBMIT_NOTE),
)
# 사람이 내용을 批准 한 뒤에만 부른다
STORYBOARD = WorkerSpec(
    name="storyboard", stage="5 기획안 · 分镜", db_tables=["plans"], prompt_file="w5_storyboard.md",
    tools=[], handlers={}, submit_tool=submit(SHOT_PROPS, list(SHOT_PROPS)),
)


LEAK = re.compile(r'"\s*,\s*"([a-z][a-z_]{3,})"\s*:\s*"([^"]+)"?\s*\}?\s*$')


# ── 제출값 정리·부분 수정 (코드) ───────────────────────────
def coerce(inp: Dict) -> Dict:
    """객체·배열을 JSON 글자로 낸 값을 풀고, 모양이 틀린 값은 빈 값으로 바꾼다(검사·화면 코드가 죽지 않고 오류로 남도록)."""
    def load(x):
        if isinstance(x, str):
            try:
                return json.loads(x)
            except ValueError:
                return x
        return x

    out: Dict = {}
    for k, spec in PLAN_PROPS.items():
        if inp.get(k) is None:
            continue
        v, t = inp[k], spec["type"]
        if t == "object":
            v = load(v)
            v = v if isinstance(v, dict) else {}
        elif t == "array":
            v = load(v)
            v = v if isinstance(v, list) else []
            if spec["items"]["type"] == "object":
                v = [x for x in (load(x) for x in v) if isinstance(x, dict)]
            else:
                v = [str(x) for x in v]
        elif t == "string":
            v = str(v)
        out[k] = v
    if inp.get("summary_ko"):
        out["summary_ko"] = str(inp["summary_ko"])
    # 글자 필드 끝에 다음 글자 필드가 JSON 으로 새어 들어온 경우(실제 실행 2번 모두 rationale_zh 에서): 제자리로 돌려놓는다
    for k in [k for k, v in out.items() if isinstance(v, str)]:
        m = LEAK.search(out[k])
        if m and m.group(1) in PLAN_PROPS and PLAN_PROPS[m.group(1)]["type"] == "string" and m.group(1) not in out:
            out[k], out[m.group(1)] = out[k][:m.start()], m.group(2)
        out[k] = out[k].replace("\\n", "\n")
    return out


def number_shots(draft: Dict) -> Dict:
    """镜头号 를 시간 순서대로 매긴다."""
    for i, s in enumerate(draft.get("shots") or []):
        s["no"] = i + 1
    return draft


def content_only(draft: Dict) -> Dict:
    return {k: v for k, v in draft.items() if k not in plan_standards.SHOT_FIELDS}


def merge_revision(old: Dict, new: Dict) -> Tuple[Dict, List[str]]:
    """고친 필드만 합친다. (새 초안, 실제로 바뀐 필드)"""
    out, changed = copy.deepcopy(old), []
    for k in CONTENT_PROPS:
        if k in new and new[k] != old.get(k):
            out[k] = new[k]
            changed.append(k)
    if new.get("summary_ko"):
        out["summary_ko"] = new["summary_ko"]
    return out, changed


def storyboard(ws: Workspace, llm, comments: List[str]) -> Optional[Tuple[Dict, Dict]]:
    """批准 된 내용으로 分镜·素材·AI 声明 을 쓴다. ({필드}, 검사 결과). 내용 필드는 바꾸지 않는다."""
    from ..loop import run_tool_loop  # 순환 import 방지
    plan, rejected = content_only(assemble_plan(ws)), []

    def clean(inp: Dict) -> Dict:
        return number_shots({k: v for k, v in coerce(inp).items() if k in SHOT_PROPS})

    def check(inp: Dict) -> Optional[str]:
        errs = plan_standards.check_shots(dict(plan, **clean(inp)), settled(ws))["errors"]
        if errs and not rejected:  # 한 번만 다시 내게 하고, 그래도 남으면 결과에 표시한다
            rejected.append(1)
            return "；".join("%s：%s（%s）" % (e["location"], e["problem"], e["fix_hint"]) for e in errs)
        return None

    msg = {"已批准的策划案(内容不能改)": {k: v for k, v in plan.items() if k not in ("rationale_zh", "score_reference", "data_sources", "plan_id", "schema")},
           "必须遵守(代码检查)": plan_standards.SHOT_RULES_ZH, "参考": plan_standards.SHOT_NOTES_ZH, "人的意见": comments}
    result, warns = run_tool_loop(llm, ws, STORYBOARD.name, STORYBOARD.system_prompt, STORYBOARD.all_tools, {},
                                  json.dumps(msg, ensure_ascii=False, default=str), "submit_findings", 3, terminal_check=check)
    ws.warnings += warns
    fields = clean(result) if result else {}
    return (fields, plan_standards.check_shots(dict(plan, **fields), settled(ws))) if fields.get("shots") else None


def _sub(ws: Workspace, llm, spec: WorkerSpec, message: str) -> Optional[Dict]:
    from ..loop import run_tool_loop  # 순환 import 방지
    result, warns = run_tool_loop(llm, ws, spec.name, spec.system_prompt, spec.all_tools, spec.handlers,
                                  message, "submit_findings", config.WORKER_MAX_STEPS)
    ws.warnings += warns
    return content_only(coerce(result)) if result is not None else None  # 分镜 은 批准 뒤에만


def write(ws: Workspace, llm, instruction: str, context: str) -> Optional[Dict]:
    return _sub(ws, llm, WRITER, context + "\n\n[지시]\n" + instruction)


def _brief_evidence(ws: Workspace, game_id: Optional[str]) -> Dict:
    """부분 수정에 필요한 근거만: 쓸 수 있는 출처, 手册 의 숫자·결론, 硬标准."""
    ctx, pb = h_get_plan_context(ws, game_id), playbook_for(ws, game_id)
    out = {k: v for k, v in ctx.items() if k.startswith(("direction", "today", "hard_standards", "fact_sources", "official_activities", "game_research"))}
    if pb:
        out["手册"] = {"stats": pb["stats"], "conclusions": [{k: c.get(k) for k in ("topic", "statement_zh", "how_to_use_zh", "level")} for c in pb["conclusions"]],
                     "videos": [{"bvid": v["bvid"], "title": v["title"]} for v in pb["videos"]]}
    return out


def revise(ws: Workspace, llm, draft: Dict, problems: List[Dict], comments: List[str], context: str, full: bool = False) -> Optional[Dict]:
    """현재 초안과 '통과하지 못한 것'만 주고 고친 필드만 받는다. full: 근거 전체를 다시 볼 수 있는가(사람의 打回·선제 변경)."""
    msg = {"현재 기획안": {k: v for k, v in draft.items() if k in CONTENT_PROPS},
           "통과하지 못한 항목(이것만 고친다)": problems, "사람이 돌려보낸 의견(반드시 반영, 최신이 마지막)": comments}
    if not full:
        msg["근거 요약"] = _brief_evidence(ws, draft.get("game_id"))
    return _sub(ws, llm, REWRITER if full else REVISER, context + "\n\n[수정 요청] 아래 항목만 고치고, 고친 필드만 제출하세요. 고치지 않은 필드는 내지 않습니다.\n" +
                json.dumps(msg, ensure_ascii=False))


def direction_message(ws: Workspace, game: Optional[Dict]) -> Tuple[str, str]:
    """창작자가 방향을 정한 작업의 (지시, 배경). 슈퍼바이저의 지시와 분석 요약은 넣지 않는다.
    2026-12-13 실측: 슈퍼바이저가 방향을 '참고용, 지시 아님' 으로 바꿔 전하자 작성 담당이 다른 선제로 썼다."""
    return ("game_id=%s. 창작자가 정한 방향 「%s」 으로 기획안을 씁니다. 이 방향 말고 다른 선제는 쓰지 않습니다." % ((game or {}).get("game_id"), ws.task.topic),
            "[작업]\n오늘(중국 시간): %s\n게임: %s\n창작자가 정한 방향(원문): 「%s」" % (ws.today, (game or {}).get("zh"), ws.task.topic))


def run(ws: Workspace, llm, instruction: str, context: str = "") -> Dict:
    """기획안 단계 전체. 사람 승인이 켜져 있으면 사람에게 넘기기 직전에서 멈추고, 이어서 7 사람 승인이 진행한다."""
    from ..plan_graph import PlanLoop  # 순환 import 방지
    loop = PlanLoop(ws, llm)
    if ws.task.topic:
        instruction, context = direction_message(ws, research_game(ws, instruction))
    st = loop.start(instruction, context)
    if ws.cache.get("plan_stopped"):
        return {"ok": False, "reason": st["stop_reason"], "next": "다른 주제로 바꾸거나 다시 부르지 말고 submit_report 하세요."}
    v = ws.cache.get("plan_validation")
    if not st.get("best") or not v:
        return {"ok": False, "reason": st.get("stop_reason") or "plan_writer 가 기획안을 제출하지 못함"}
    return {"ok": True, "plan_id": v["plan_id"], "status": ws.findings["planner"]["status"], "drafts_written": len(st["history"]), "evaluated": sum(bool(h["scores"]) for h in st["history"]),
            "stop_reason": st.get("stop_reason"),
            "remaining_issues": (v["rule_check"]["errors"] + v["reviewer"]["issues"])[:10] if not v["passed"] else []}


SPEC = WorkerSpec(name="planner", stage="5 기획안", db_tables=["plans"], requires="analyst", run_code=run)
