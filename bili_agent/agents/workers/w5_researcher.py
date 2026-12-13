"""에이전트 5 · 기획안 — 资料(자료 조사) 담당: 选题 방향을 정하고, 그 내용을 받쳐 줄 게임 사실을 웹에서 찾는다.

왜: 2026-12-03 실제 실행에서 작성 담당이 쓸 수 있는 것이 인기 영상 통계뿐이라 내용이 비었고(② 2→3→3), 게임 기능을 틀리게 쓴 것을
评审 도 놓쳤다. 그래서 게임 기능·수치·버전 내용은 읽은 페이지의 원문과 함께만 사실로 인정한다.

코드가 지키는 것:
- 검색·읽기는 Claude 의 web_search / web_fetch (요청마다 횟수 한도, 요청은 최대 RESEARCH_MAX_STEPS 번). 읽은 페이지의 글을 코드가 모아 둔다.
- 사실마다 원문 인용이 필요하고, 그 인용이 실제로 읽은 그 페이지에 있는지 코드가 확인한다. 없으면 버린다.
- 사실에 쓴 숫자는 인용에도 있어야 한다.
- 못 찾아도 기획은 계속한다. 다만 게임 사실 없이 쓴다는 것을 경고로 남긴다.
- (wiki 가 켜져 있으면) 전에 원문과 대조해 쌓아 둔 사실(过期 아님)을 먼저 보여 주고, 쓸 것은 wiki_id 로 가져다 쓰게 한다.
  가져다 쓴 사실의 글·인용·출처는 wiki 의 것을 그대로 쓴다(담당이 고쳐 쓰지 못하게). 새로 확인한 사실은 wiki 에 쌓는다.
"""
import json
import re
from typing import Any, Dict, List, Optional

from ... import config
from ...tools import plan_standards, wiki
from ...workspace import Workspace
from ..base import submit

MIN_QUOTE = 6  # 인용 최소 글자 수(문장부호 제외)
_NUM = re.compile(r"\d+(?:\.\d+)?")

SUBMIT = submit({
    "topic_zh": {"type": "string", "description": "选题方向，一句话：玩家在意、争论或好奇的具体问题"},
    "angle_zh": {"type": "string", "description": "核心观点或看点，以及和参考视频的不同"},
    "facts": {"type": "array", "description": "支撑这个选题的游戏事实", "items": {"type": "object", "properties": {
        "claim_zh": {"type": "string", "description": "简体中文，一条只写一个事实"},
        "url": {"type": "string", "description": "读过的页面地址，和 web_fetch 用的地址一致"},
        "quote": {"type": "string", "description": "页面原文，逐字复制，不翻译"},
        "wiki_id": {"type": "string", "description": "直接用「wiki 里核对过的事实」时填它的 wiki_id（如 f003），这时不用填 url 和 quote"}},
        "required": ["claim_zh"]}},
}, ["topic_zh", "angle_zh", "facts"])


def web_tools() -> List[Dict]:
    # allowed_callers=direct: 결과가 코드 실행 안에 숨지 않고 응답에 그대로 와야 원문을 대조할 수 있다
    return [{"type": "web_search_20260209", "name": "web_search", "max_uses": config.RESEARCH_SEARCHES, "allowed_callers": ["direct"]},
            {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": config.RESEARCH_FETCHES, "allowed_callers": ["direct"],
             "max_content_tokens": config.RESEARCH_PAGE_TOKENS}]


def _get(x: Any, *path: str) -> Any:
    for p in path:
        x = x.get(p) if isinstance(x, dict) else getattr(x, p, None)
    return x


def url_key(u: Any) -> str:
    return re.sub(r"^https?://", "", str(u or "").split("#")[0]).rstrip("/").lower()


def collect_pages(resp, pages: Dict[str, Dict]) -> None:
    """응답 안의 web_fetch 결과에서 페이지 글을 모은다."""
    for b in getattr(resp, "content", None) or []:
        if _get(b, "type") != "web_fetch_tool_result" or _get(b, "content", "type") != "web_fetch_result":
            continue
        doc = _get(b, "content", "content")
        text = _get(doc, "source", "data")
        if _get(doc, "source", "type") == "text" and text:
            url = _get(b, "content", "url")
            pages[url_key(url)] = {"url": url, "title": _get(doc, "title") or "", "text": text, "norm": plan_standards.norm(text),
                                   "retrieved_at": _get(b, "content", "retrieved_at")}


def fact_problem(f: Dict, pages: Dict[str, Dict], known: Optional[Dict[str, Dict]] = None) -> Optional[str]:
    """known: 이번에 보여 준 wiki 사실 {wiki_id: 사실}. wiki_id 로 낸 사실은 그 안에 있어야 한다."""
    if str(f.get("wiki_id") or "").strip():
        return None if str(f["wiki_id"]).strip() in (known or {}) else "wiki 里没有这条事实，或已过期：%s" % f["wiki_id"]
    claim, quote = str(f.get("claim_zh") or "").strip(), plan_standards.norm(f.get("quote"))
    page = pages.get(url_key(f.get("url")))
    if not claim:
        return "没写事实内容"
    if page is None:
        return "没有读过这个页面：%s" % f.get("url")
    if len(quote) < MIN_QUOTE or quote not in page["norm"]:
        return "原文里找不到这句引用：「%s」" % str(f.get("quote") or "")[:40]
    extra = set(_NUM.findall(claim)) - set(_NUM.findall(str(f.get("quote"))))
    if extra:
        return "引用里没有这些数字：%s" % "、".join(sorted(extra))
    return None


def _facts(inp: Dict) -> List[Dict]:
    x = inp.get("facts")
    if isinstance(x, str):
        try:
            x = json.loads(x)
        except ValueError:
            return []
    return [f for f in x if isinstance(f, dict)] if isinstance(x, list) else []


def facts_for(ws: Workspace, game_id: Optional[str]) -> Optional[Dict]:
    g = ws.cache.get("game_research")
    return g if g and g["game_id"] == game_id else None


def research(ws: Workspace, llm, brief: Dict, game: Dict, comments: List[str]) -> Optional[Dict]:
    """선제 방향 + 확인된 사실. 사람이 돌려보낸 뒤 다시 부르면 앞의 사실에 이어 붙인다(초안이 번호로 가리키므로)."""
    from ..loop import run_tool_loop  # 순환 import 방지
    pages: Dict[str, Dict] = {}
    rejected: List[int] = []
    old = facts_for(ws, game["game_id"])
    shown = wiki.facts_for_researcher(game["game_id"]) if config.WIKI else []  # 过期 아닌 것만
    stored = {f["id"]: f for f in (wiki.load(game["game_id"]) or {}).get("facts", [])} if shown else {}
    known = {f["wiki_id"]: stored[f["wiki_id"]] for f in shown}

    def check(inp: Dict) -> Optional[str]:
        probs = ["%s（%s）" % (f.get("claim_zh"), p) for f in _facts(inp) for p in [fact_problem(f, pages, known)] if p]
        if probs and not rejected:  # 한 번만 고치게 하고, 그래도 확인되지 않는 것은 버린다
            rejected.append(1)
            return "以下事实对不上原文，改正或删掉：" + "；".join(probs)
        return None

    msg = dict(brief, **({"人工意见(选题要照着改)": comments} if comments else {}))
    if old:
        msg["已经查到的事实"] = [{k: f[k] for k in ("id", "claim_zh", "url")} for f in old["facts"]]
    if shown:
        msg["wiki 里核对过的事实(以前读过原文；和选题有关就用 wiki_id 直接引用，不用再查)"] = shown
    result, warns = run_tool_loop(llm, ws, "researcher", (config.PROMPT_DIR / "w5_researcher.md").read_text(encoding="utf-8"),
                                  web_tools() + [SUBMIT], {}, json.dumps(msg, ensure_ascii=False, default=str), "submit_findings",
                                  config.RESEARCH_MAX_STEPS, terminal_check=check, on_response=lambda r: collect_pages(r, pages), multi_turn=True)
    ws.warnings += warns
    if result is None:
        ws.warnings.append("没有查到游戏资料，策划案里的游戏机制只能写成个人看法")
        return old
    facts = list(old["facts"]) if old else []
    seen = {(f["claim_zh"], url_key(f["url"])) for f in facts}
    dropped = []
    for f in _facts(result):
        why = fact_problem(f, pages, known)
        if why:
            dropped.append({"claim_zh": f.get("claim_zh"), "reason": why})
            continue
        w = known.get(str(f.get("wiki_id") or "").strip())
        if w:  # wiki 의 글·인용·출처를 그대로
            new = {"claim_zh": w["claim_zh"], "quote": w["quote"], "url": w["url"], "title": w["title"], "retrieved_at": w["last_confirmed"],
                   "wiki_id": w["id"]}
        else:
            p = pages[url_key(f["url"])]
            new = {"claim_zh": f["claim_zh"].strip(), "quote": str(f["quote"]).strip(), "url": p["url"], "title": p["title"],
                   "retrieved_at": p["retrieved_at"]}
        if (new["claim_zh"], url_key(new["url"])) not in seen:
            seen.add((new["claim_zh"], url_key(new["url"])))
            facts.append(dict(id="G%d" % (len(facts) + 1), **new))
    out = {"game_id": game["game_id"], "topic_zh": str(result.get("topic_zh") or ""), "angle_zh": str(result.get("angle_zh") or ""),
           "facts": facts, "dropped": dropped, "pages_read": len(pages)}
    ws.cache["game_research"] = out
    reused = sum(1 for f in facts if f.get("wiki_id"))
    ws.log("researcher", "facts", "kept=%d (wiki %d) dropped=%d pages=%d" % (len(facts), reused, len(dropped), len(pages)), ok=bool(facts))
    if config.WIKI and config.WIKI_WRITE:
        w = wiki.ingest_facts(game, facts, ws.run_id)
        out["wiki"] = dict(w, reused=reused)
        ws.log("researcher", "wiki", "새 %d · 다시 확인 %d · 가져다 씀 %d%s" % (
            len(w["new"]), len(w["confirmed"]), reused, " (%s)" % w["skipped"] if w["skipped"] else ""))
    if not facts:
        ws.warnings.append("查了游戏资料但没有一条能对上原文，策划案里的游戏机制只能写成个人看法")
    return out
