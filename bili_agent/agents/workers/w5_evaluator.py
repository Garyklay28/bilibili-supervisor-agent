"""에이전트 5 · 기획안 — 评审(평가) 담당: 기획안을 7개 항목 1–5점으로 채점한다.

작성 담당과 따로 돌고, 작성 담당의 설명(rationale_zh·summary)은 보지 않는다. 점수마다 기획안 원문 인용이 있어야 하고,
인용이 실제로 있는지는 코드가 확인한다. 인용이 틀린 점수는 무효(통과로 치지 않음)이다.
점수는 '다시 쓸지' 를 정하는 데만 쓴다. 조회수 예측이 아니다.
"""
import copy
import json
import re
from typing import Dict, List, Optional

from ... import config
from ...tools import playbook, plan_standards, wiki_review
from ...workspace import Workspace
from ..base import submit

PASS_SCORE = 4
STRICT = ("evidence",)  # ⑦ 은 미해결 문제가 하나라도 있으면 불합격
# key: (이름, 1점, 3점, 5점). 2026-12-03 사용자: 分镜 이 아니라 内容企划 관점에서 본다. 校准 뒤 조정한다.
RUBRIC = {
    "appeal": ("① 选题价值", "没人关心或太空泛", "有受众，但点开的理由一般", "切中玩家在意、争论或好奇的具体问题，一句话说得清为什么要点开"),
    "substance": ("② 内容含量", "空话为主，看完没收获", "有几个具体的点", "主线结论清楚，每一段都有具体的新内容，看完真的懂了或被逗乐了"),
    "differentiation": ("③ 差异化", "照搬热点视频", "换了角度但核心内容相同", "核心内容和参考视频不同，说得清为什么值得再看一个"),
    "structure": ("④ 内容推进", "想到哪说到哪", "顺序通顺但平", "开头抛出结果或矛盾，中间层层推进，结尾回应开头"),
    "packaging": ("⑤ 标题和封面", "和内容不符，或平淡", "说清了内容但不吸引人", "具体、有好奇点，和内容完全一致"),
    "tone": ("⑥ 社区感", "像广告或新闻稿", "有社区用语但生硬", "像 UP 主在和玩家聊，梗用得对，话题能让玩家想讨论"),
    "evidence": ("⑦ 依据和风险", "有无出处的断言", "关键事实有出处", "关键事实有出处且对得上，主要的版权和事实风险写清楚"),
}
# 작성 담당의 설명과 촬영 세부는 보여 주지 않는다
HIDDEN = ("rationale_zh", "score_reference", "data_sources", "plan_id", "schema", "status", "shots", "assets_needed", "ai_use")

# 점수와 상관없이 사람도 批准 할 수 없는 문제. 방향에서 벗어났거나 이미 지난 내용은 점수가 높아도 쓸모가 없다(2026-12-13 실측)
CANNOT_APPROVE = ("blocking", "direction", "expired")

SUBMIT = submit({
    "scores": {"type": "array", "description": "7 个评分项各一条", "items": {"type": "object", "properties": {
        "key": {"type": "string", "enum": list(RUBRIC)}, "score": {"type": "integer", "minimum": 1, "maximum": 5},
        "quote_zh": {"type": "string", "description": "策划案原文，逐字引用"}, "reason_zh": {"type": "string"},
        "fix_hint_zh": {"type": "string", "description": "低于 4 分时：改哪里、怎么改"},
        "unresolved": {"type": "array", "items": {"type": "string"},
                       "description": "⑦ 才填：内容不实、没有依据或侵权。没有独立来源、细节不全不算。没有就空数组"}},
        "required": ["key", "score", "quote_zh", "reason_zh"]}},
    "blocking_issues": {"type": "array", "description": "不论分数都不能发布的问题，没有就空数组", "items": {"type": "object", "properties": {
        "location": {"type": "string"}, "problem_zh": {"type": "string"}, "fix_hint_zh": {"type": "string"}},
        "required": ["location", "problem_zh"]}},
    "topic_check": {"type": "object", "description": "选题限制", "properties": {
        "audience_is_players": {"type": "boolean", "description": "内容是给玩游戏、看游戏的人看的（不是教 UP 主怎么做视频）"},
        "needs_offline_shoot": {"type": "boolean", "description": "需要线下实拍（外出、街访、活动现场、真人实景等）才能做"},
        "expired": {"type": "boolean", "description": "按「今天」看，主要内容已经过时：讲的是已经过去的发售时间、倒计时、预下载、已结束的活动等，今天发出来没有用"},
        "follows_direction": {"type": "boolean", "description": "只有给了「创作者定的方向」才填：标题、开头、正文讲的都是这个方向，方向里的条件（章节、人物、对象、时长、语气）也照做了。换了题、只沾边、只用一小段带过都是 false"},
        "reason_zh": {"type": "string", "description": "哪一项不合格，就写清楚原因和对应的原文"}},
        "required": ["audience_is_players", "needs_offline_shoot", "expired", "reason_zh"]},
    "minor": {"type": "array", "items": {"type": "string"}, "description": "不影响内容质量的小细节（镜头、字号、音效、动效等），只给人参考，没有就空数组"},
}, ["scores", "blocking_issues", "topic_check", "minor"])
# (항목, 합격 값, 문제 코드, 문제, 고치는 법, 창작자가 방향을 정했을 때 고치는 법)
KEEP = "保留创作者定的方向，"
TOPIC_RULES = (("audience_is_players", True, "topic", "面向的不是游戏玩家/观众（像在教 UP 主做视频）", "换成讲游戏本身、玩家看完有收获或有乐趣的方向", KEEP + "改成讲给玩家听"),
               ("needs_offline_shoot", False, "topic", "需要线下实拍", "换成用网上找得到的游戏画面、官方素材、图示就能完成的方向", KEEP + "改成用网上找得到的游戏画面、官方素材、图示就能完成的做法"),
               ("expired", False, "expired", "内容已经过时", "换成今天发布仍然有用的内容", KEEP + "把已经过去的时间点换成现在还成立的内容"))
DIRECTION_RULE = ("follows_direction", True, "direction", "没有按创作者定的方向写", "", "回到创作者的原话，标题、开头、正文都直接回答它；资料里没有的就不写，不要换题")


def topic_rules(direction: str = "") -> tuple:
    return TOPIC_RULES + ((DIRECTION_RULE,) if direction else ())


def submit_tool(direction: str = "") -> Dict:
    """방향이 있으면 follows_direction 을 반드시 채우게 한다."""
    if not direction:
        return SUBMIT
    tool = copy.deepcopy(SUBMIT)
    tool["input_schema"]["properties"]["topic_check"]["required"].insert(0, "follows_direction")
    return tool


def editorial_rules(game_id: Optional[str]) -> List[Dict]:
    """작성 담당과 같은 편집 규범 (작성 담당의 설명은 여전히 보지 않는다)."""
    return [{k: r[k] for k in ("id", "rule_zh")} for r in wiki_review.editorial_for(game_id)] if config.WIKI else []


def _rows(x) -> List[Dict]:
    if isinstance(x, str):
        try:
            x = json.loads(x)
        except ValueError:
            return []
    return [r for r in x if isinstance(r, dict)] if isinstance(x, list) else []


def _quote_ok(quote, hay: str) -> bool:
    """생략표(…)로 이은 인용은 조각마다 확인한다."""
    parts = [plan_standards.norm(p) for p in re.split(r"…+|\.{3,}", str(quote or ""))]
    parts = [p for p in parts if p]
    return bool(parts) and sum(map(len, parts)) >= 4 and all(p in hay for p in parts)


def plan_view(plan: Dict) -> Dict:
    return {k: v for k, v in plan.items() if k not in HIDDEN}


def haystack(plan: Dict) -> str:
    return "|".join(plan_standards.norm(t) for t in plan_standards.texts(plan_view(plan)))


def _topic(inp: Dict, direction: str = "") -> Optional[Dict]:
    t = inp.get("topic_check")
    if isinstance(t, str):
        try:
            t = json.loads(t)
        except ValueError:
            return None
    return t if isinstance(t, dict) and all(isinstance(t.get(k), bool) for k, *_ in topic_rules(direction)) else None


def submission_problems(inp: Dict, hay: str, direction: str = "") -> List[str]:
    rows = {r.get("key"): r for r in _rows(inp.get("scores"))}
    out = ["%s 缺少评分" % RUBRIC[k][0] for k in RUBRIC if k not in rows]
    if _topic(inp, direction) is None:
        out.append("缺少 topic_check（%s 都要填 true 或 false）" % "、".join(k for k, *_ in topic_rules(direction)))
    for k, r in rows.items():
        if k in RUBRIC and (isinstance(r.get("score"), bool) or r.get("score") not in (1, 2, 3, 4, 5)):
            out.append("%s 的分数必须是 1–5 的整数" % RUBRIC[k][0])
        if k in RUBRIC and not _quote_ok(r.get("quote_zh"), hay):
            out.append("%s 的引用「%s」不是策划案原文，请逐字引用（至少 4 个字）" % (RUBRIC[k][0], r.get("quote_zh")))
    return out


def judge(inp: Dict, hay: str, direction: str = "") -> Dict:
    """제출된 점수 → 통과 여부와 고칠 항목 (결정적)."""
    rows = {r.get("key"): r for r in _rows(inp.get("scores"))}
    scores, issues, invalid = [], [], []
    for key, (name, *_rest) in RUBRIC.items():
        r = rows.get(key) or {}
        s = r.get("score")
        ok = s in (1, 2, 3, 4, 5) and not isinstance(s, bool) and _quote_ok(r.get("quote_zh"), hay)
        unresolved = [str(u) for u in r.get("unresolved") or [] if str(u).strip()] if isinstance(r.get("unresolved"), list) else []
        scores.append({"key": key, "name": name, "score": s if ok else None, "quote_zh": r.get("quote_zh"),
                       "reason_zh": r.get("reason_zh"), "unresolved": unresolved})
        if not ok:
            invalid.append(key)
        elif s < PASS_SCORE or (key in STRICT and unresolved):
            issues.append({"code": key, "field": key, "location": "原文「%s」" % r.get("quote_zh"),
                           "problem": "%s %d 分：%s%s" % (name, s, r.get("reason_zh") or "", "；未解决：" + "；".join(unresolved) if unresolved else ""),
                           "fix_hint": r.get("fix_hint_zh") or ""})
    blocking = [b for b in _rows(inp.get("blocking_issues")) if str(b.get("problem_zh") or "").strip()]
    issues += [{"code": "blocking", "field": "blocking", "location": str(b.get("location") or ""), "problem": str(b["problem_zh"]),
                "fix_hint": str(b.get("fix_hint_zh") or "")} for b in blocking]
    topic = _topic(inp, direction)
    if topic is None:
        invalid.append("topic_check")
    else:
        issues += [{"code": code, "field": "topic", "location": "选题", "problem": "%s：%s" % (what, topic.get("reason_zh") or ""),
                    "fix_hint": keep if direction else fix}
                   for k, want, code, what, fix, keep in topic_rules(direction) if topic[k] is not want]
    minor = [str(m) for m in inp["minor"] if str(m).strip()] if isinstance(inp.get("minor"), list) else []
    return {"passed": not issues and not invalid, "scores": scores, "issues": issues, "invalid": invalid, "minor": minor,
            "total": sum(x["score"] or 0 for x in scores)}


def _videos_for_review(plan: Dict, pb: Dict) -> List[Dict]:
    """기획안이 기댄 영상은 해부 전체, 나머지는 겹치는지 볼 만큼만(입력 비용)."""
    used = {r.get("bvid") for r in plan.get("reference_videos") or []} | {f.get("source_ref") for f in plan.get("facts") or []}
    return [playbook.compact(v) if v["bvid"] in used else {k: v.get(k) for k in ("bvid", "title", "hook", "title_pattern_zh")} for v in pb["videos"]]


def evaluate(ws: Workspace, llm, plan: Dict, evidence: Dict, pb: Optional[Dict], comments: List[str]) -> Dict:
    from ..loop import run_tool_loop  # 순환 import 방지
    hay, rejected = haystack(plan), []
    direction = ws.task.topic
    found = (ws.cache.get("game_research") or {}) if direction else {}

    def check(inp: Dict) -> Optional[str]:
        probs = submission_problems(inp, hay, direction)
        if probs and not rejected:  # 한 번만 다시 쓰게 하고, 그래도 틀린 항목은 무효로 둔다
            rejected.append(1)
            return "；".join(probs)
        return None

    in_pb = {v["bvid"] for v in pb["videos"]} if pb else set()

    def fact(f: Dict) -> Dict:
        e = evidence.get(f.get("source_kind"), {}).get(str(f.get("source_ref")))
        if f.get("source_ref") in in_pb and isinstance(e, dict):  # 해부 구간은 手册 videos 에 이미 있다
            e = {k: x for k, x in e.items() if k != "segments"}
        return dict(f, evidence=e)
    facts = [fact(f) for f in plan.get("facts") or []]
    msg = {"评分标准": {k: {"名称": v[0], "1分": v[1], "3分": v[2], "5分": v[3]} for k, v in RUBRIC.items()},
           "今天": ws.today,
           **({"创作者定的方向(原话，绝对优先)": direction,
               "按方向查资料的结果": [{k: q[k] for k in ("question_zh", "status")} for q in found.get("questions") or []] or None,
               "查过但不采信的说法(策划案里不该出现)": [f["claim_zh"] for f in found.get("overruled") or []] or None,
               "创作者的说法和资料不一致的地方": [c["text_zh"] for c in found.get("corrections") or []] or None} if direction else {}),
           "策划案": plan_view(plan), "事实和原始数据": facts,
           "手册": {"stats": pb["stats"], "conclusions": pb["conclusions"], "videos": _videos_for_review(plan, pb)} if pb else None,
           "游戏资料(已核对原文，没有就是 null)": [{k: f[k] for k in ("id", "claim_zh", "quote")} for f in evidence.get("web", {}).values()] or None,
           **({} if direction else {"今日热搜": list(evidence.get("hot_keyword", {}))}), "该游戏官方活动": list(evidence.get("activity", {}).values()),
           "人工意见(必须已经改到)": comments,
           "编辑规范(以前人工打回意见的归纳，违反写进 blocking_issues)": editorial_rules(plan.get("game_id")) or None}
    result, warns = run_tool_loop(llm, ws, "plan_evaluator", (config.PROMPT_DIR / "w5_plan_evaluator.md").read_text(encoding="utf-8"),
                                  [submit_tool(direction)], {}, json.dumps(msg, ensure_ascii=False, default=str), "submit_findings", 4, terminal_check=check)
    ws.warnings += warns
    if result is None:
        return {"passed": False, "scores": [], "issues": [], "invalid": list(RUBRIC), "total": 0}
    return judge(result, hay, direction)
