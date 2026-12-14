"""에이전트 5 · 기획안 — 资料(자료 조사) 담당: 选题 방향을 정하고, 그 내용을 받쳐 줄 게임 사실을 웹에서 찾는다.

왜: 2026-12-03 실제 실행에서 작성 담당이 쓸 수 있는 것이 인기 영상 통계뿐이라 내용이 비었고(② 2→3→3), 게임 기능을 틀리게 쓴 것을
评审 도 놓쳤다. 그래서 게임 기능·수치·버전 내용은 읽은 페이지의 원문과 함께만 사실로 인정한다.

코드가 지키는 것:
- 검색·읽기는 Claude 의 web_search / web_fetch (요청마다 횟수 한도, 요청은 최대 RESEARCH_MAX_STEPS 번). 읽은 페이지의 글을 코드가 모아 둔다.
- 사실마다 원문 인용이 필요하고, 그 인용이 실제로 읽은 그 페이지에 있는지 코드가 확인한다. 없으면 버린다.
- 사실에 쓴 숫자는 인용에도 있어야 한다.
- 자료끼리 어긋나면 담당이 한쪽으로 판정한다(overruled_zh). 믿지 않기로 한 사실은 작성 담당에게 주지 않고, 창작자에게만 이유와 함께 보여 준다.
  (2026-12-14 사용자: 시청자는 정해진 결론을 보러 온다. 확인할 수 없는 논쟁을 영상에서 늘어놓지 않는다.)
- 못 찾아도 기획은 계속한다. 다만 게임 사실 없이 쓴다는 것을 경고로 남긴다.
- **창작자가 방향을 정했으면(task.topic) 선제를 바꾸지 못한다**: 방향을 질문으로 나눠 질문마다 찾고, 충분히 찾지 않고 '없다' 고 하면 돌려보낸다.
  (2026-12-13 실측: 「第三章的杰森露西娅如何去健身」 를 한 번만 검색하고 '근거 없음' 이라며 발매 시간 안내로 바꿔 버렸다. 실제로는 공략이 여럿 있었다.)
- (wiki 가 켜져 있으면) 전에 원문과 대조해 쌓아 둔 사실(过期 아님)을 먼저 보여 주고, 쓸 것은 wiki_id 로 가져다 쓰게 한다.
  가져다 쓴 사실의 글·인용·출처는 wiki 의 것을 그대로 쓴다(담당이 고쳐 쓰지 못하게). 새로 확인한 사실은 wiki 에 쌓는다.
"""
import json
import re
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse

from ... import config
from ...tools import plan_standards, wiki
from ...workspace import Workspace
from ..base import submit

MIN_QUOTE = 6  # 인용 최소 글자 수(문장부호 제외)
MIN_FACTS = 3  # 정해진 방향으로 쓰려면 확인된 사실이 이만큼은 있어야 한다
FOUND, PARTLY, MISSING = "查到了", "只查到一部分", "没查到"
UNREAD = "没有读过这个页面"
WAVERS = "只写事实本身，不写谁说的、有没有证实"
USED_UP = "(打开网页的次数已用完)"
FACTUAL, CREATIVE = "事实型", "创作型"
RULES_FROM = "## 사실(`facts`) 규칙"  # 두 프롬프트가 같이 쓰는 부분(w5_researcher.md 의 여기부터)
OPEN_COUNT, TOPIC_COUNT = "- 6–12개.", "- 보통 15–25개."  # 방향이 정해진 작업은 따라 할 수 있을 만큼 자세해야 한다
_NUM = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?")  # PS5·L2 처럼 글자에 붙은 것은 이름이지 수치가 아니다
_MONTH = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?=\s+\d)|(?<=\d)(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", re.I)
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_WORDS = {w: str(i) for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}

SUBMIT = submit({
    "topic_zh": {"type": "string", "description": "选题方向，一句话：玩家在意、争论或好奇的具体问题"},
    "angle_zh": {"type": "string", "description": "核心观点或看点，以及和参考视频的不同"},
    "facts": {"type": "array", "description": "支撑这个选题的游戏事实", "items": {"type": "object", "properties": {
        "claim_zh": {"type": "string", "description": "简体中文，一条只写一个事实"},
        "url": {"type": "string", "description": "读过的页面地址，和 web_fetch 用的地址一致"},
        "quote": {"type": "string", "description": "页面原文，逐字复制，不翻译"},
        "overruled_zh": {"type": "string", "description": "只有这条和别的资料打架、你判断不该采信它时才填：和哪条打架、为什么不信它。填了就不会写进视频"},
        "wiki_id": {"type": "string", "description": "直接用「wiki 里核对过的事实」时填它的 wiki_id（如 f003），这时不用填 url 和 quote"}},
        "required": ["claim_zh"]}},
}, ["topic_zh", "angle_zh", "facts"])

_P = SUBMIT["input_schema"]["properties"]
_F = _P["facts"]["items"]
SUBMIT_TOPIC = submit({
    "kind": {"type": "string", "enum": [FACTUAL, CREATIVE]},
    "topic_zh": {"type": "string", "description": "把创作者的方向说成一个具体的选题，一句话。不能换成别的题"},
    "angle_zh": {"type": "string", "description": "从什么角度讲、主要给出什么结论"},
    "questions": {"type": "array", "description": "把方向拆成的 4–8 个问题，Q1 是方向本身问的事", "items": {"type": "object", "properties": {
        "id": {"type": "string", "description": "Q1、Q2…"}, "question_zh": {"type": "string"},
        "status": {"type": "string", "enum": [FOUND, PARTLY, MISSING]},
        "answer_zh": {"type": "string", "description": "按查到的内容给一个确定的回答。资料打架就先判定信哪边，这里只写判定后的结论"},
        "missing_zh": {"type": "string", "description": "status 不是「查到了」时必填：还缺哪一点，一句话。只写缺什么，不写查到的结论，也不写哪个网站怎么说"}},
        "required": ["id", "question_zh", "status", "answer_zh"]}},
    "facts": dict(_P["facts"], items=dict(_F, properties=dict(
        _F["properties"], question_id={"type": "string", "description": "这条事实回答哪个问题（Q1…）"},
        corrects_zh={"type": "string", "description": "只有创作者的说法和这条事实不一致时才填：哪句话、实际是什么"}), required=["claim_zh", "question_id"])),
    "alternatives_zh": {"type": "array", "items": {"type": "string"}, "description": "Q1 没查到时，用读过的资料能做的相近方向 2–3 个"},
}, ["kind", "topic_zh", "angle_zh", "questions", "facts", "alternatives_zh"])


def system_prompt(topic: bool) -> str:
    base = (config.PROMPT_DIR / "w5_researcher.md").read_text(encoding="utf-8")
    if not topic:
        return base
    return (config.PROMPT_DIR / "w5_researcher_topic.md").read_text(encoding="utf-8") + "\n" + base[base.index(RULES_FROM):].replace(OPEN_COUNT, TOPIC_COUNT)


def web_tools(topic: bool = False) -> List[Dict]:
    # allowed_callers=direct: 결과가 코드 실행 안에 숨지 않고 응답에 그대로 와야 원문을 대조할 수 있다
    return [{"type": "web_search_20260209", "name": "web_search", "max_uses": config.TOPIC_SEARCHES if topic else config.RESEARCH_SEARCHES, "allowed_callers": ["direct"]},
            {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": config.TOPIC_FETCHES if topic else config.RESEARCH_FETCHES, "allowed_callers": ["direct"],
             "max_content_tokens": config.TOPIC_PAGE_TOKENS if topic else config.RESEARCH_PAGE_TOKENS}]


def _get(x: Any, *path: str) -> Any:
    for p in path:
        x = x.get(p) if isinstance(x, dict) else getattr(x, p, None)
    return x


def url_key(u: Any) -> str:
    return re.sub(r"^https?://", "", str(u or "").split("#")[0]).rstrip("/").lower()


def plain(text: Any) -> str:
    """대조용: 문장 가운데 낀 링크·그림 주소를 뺀다. [무제한 이용](https://…) → 무제한 이용"""
    return plan_standards.norm(re.sub(r"!?\[([^\[\]]*)\]\((?:[^()\s]|\([^()]*\))*(?:\s+\"[^\"]*\")?\)", r"\1", str(text or "")))


def collect_pages(resp, pages: Dict[str, Dict], searches: Optional[List[str]] = None, failed: Optional[List[str]] = None) -> None:
    """응답 안의 web_fetch 결과에서 페이지 글을 모은다. searches: 실제로 보낸 검색어, failed: 열지 못한 주소를 여기에 쌓는다."""
    asked: Dict[str, str] = {}
    for b in getattr(resp, "content", None) or []:
        if _get(b, "type") == "server_tool_use":
            if _get(b, "name") == "web_search" and searches is not None and _get(b, "input", "query"):
                searches.append(str(_get(b, "input", "query")))
            elif _get(b, "name") == "web_fetch":
                asked[_get(b, "id")] = _get(b, "input", "url")
            continue
        if _get(b, "type") == "web_fetch_tool_result" and _get(b, "content", "type") != "web_fetch_result" and failed is not None:
            # 횟수를 다 쓴 것은 페이지 탓이 아니다. 둘을 섞으면 열 수 있는 페이지를 '못 여는 주소' 라고 알려 주게 된다(2026-12-13 실측)
            failed.append(USED_UP if _get(b, "content", "error_code") == "max_uses_exceeded" else str(asked.get(_get(b, "tool_use_id")) or ""))
        if _get(b, "type") != "web_fetch_tool_result" or _get(b, "content", "type") != "web_fetch_result":
            continue
        doc = _get(b, "content", "content")
        text = _get(doc, "source", "data")
        if _get(doc, "source", "type") == "text" and text:
            url = _get(b, "content", "url")
            page = {"url": url, "title": _get(doc, "title") or "", "text": text, "norm": plain(text),
                    "retrieved_at": _get(b, "content", "retrieved_at")}
            for u in (url, asked.get(_get(b, "tool_use_id"))):  # 다른 주소로 넘어간 페이지는 요청한 주소로도 찾는다
                if u:
                    pages[url_key(u)] = page


def _quote_numbers(quote: str) -> set:
    """원문에 있는 수치. 1,800 → 1800, 19 November → 11, three → 3 (중국어로 옮기면 숫자가 되는 것들)."""
    q = re.sub(r"(?<=\d),(?=\d{3})", "", quote)
    out = set(re.findall(r"\d+(?:\.\d+)?", q))
    out |= {str(_MONTHS.index((a or b).lower()) + 1) for a, b in _MONTH.findall(q)}
    return out | {_WORDS[w] for w in re.findall(r"[a-z]+", q.lower()) if w in _WORDS}


def extra_numbers(claim: str, quote: str, names: Iterable[str] = ()) -> List[str]:
    """사실에 쓴 숫자 중 인용에 없는 것. names: 게임 이름(GTA 6 의 6 은 수치가 아니다)."""
    for n in sorted(names, key=len, reverse=True):
        claim = re.sub(re.escape(n), " ", claim, flags=re.I)
    claim = re.sub(r"(?<=\d),(?=\d{3})", "", claim)
    have = _quote_numbers(quote)
    return sorted({x for x in _NUM.findall(claim) if x not in have and x.lstrip("0") not in have})


def game_names(game: Dict) -> List[str]:
    return [n for n in [game.get("zh"), game.get("en"), game.get("ko")] + list(game.get("aliases") or []) if n]


def overruled(f: Dict) -> str:
    return str(f.get("overruled_zh") or "").strip()


def fact_problem(f: Dict, pages: Dict[str, Dict], known: Optional[Dict[str, Dict]] = None, names: Iterable[str] = (), settle: bool = True) -> Optional[str]:
    """settle: 엇갈린 자료를 판정해야 하는 작업인가(방향 자체가 논쟁이면 아니다). known: 이번에 보여 준 wiki 사실 {wiki_id: 사실}. wiki_id 로 낸 사실은 그 안에 있어야 한다."""
    if str(f.get("wiki_id") or "").strip():
        return None if str(f["wiki_id"]).strip() in (known or {}) else "wiki 里没有这条事实，或已过期：%s" % f["wiki_id"]
    claim, quote = str(f.get("claim_zh") or "").strip(), plain(f.get("quote"))
    page = pages.get(url_key(f.get("url")))
    if not claim:
        return "没写事实内容"
    if page is None:
        return UNREAD + "：%s" % f.get("url")
    if len(quote) < MIN_QUOTE or quote not in page["norm"]:
        return "原文里找不到这句引用：「%s」" % str(f.get("quote") or "")[:40]
    extra = extra_numbers(claim, str(f.get("quote")), list(names) + [x for x in site_of(f.get("url")).split(".") if len(x) > 3])  # 17173 은 사이트 이름
    if extra:
        return "引用里没有这些数字：%s" % "、".join(extra)
    if settle and not overruled(f) and plan_standards.hedge(claim):
        return "%s：「%s」" % (WAVERS, plan_standards.hedge(claim))
    return None


def _rows(inp: Dict, key: str) -> List[Dict]:
    x = inp.get(key)
    if isinstance(x, str):
        try:  # 배열 뒤에 다른 글자가 붙어 오기도 한다 → 앞의 배열만 읽는다
            x = json.JSONDecoder().raw_decode(x[x.index("["):])[0]
        except ValueError:
            return []
    return [f for f in x if isinstance(f, dict)] if isinstance(x, list) else []


def _facts(inp: Dict) -> List[Dict]:
    return _rows(inp, "facts")


def site_of(url: Any) -> str:
    return re.sub(r"^www\.", "", urlparse(str(url or "")).netloc.lower())


def questions_of(inp: Dict, facts: List[Dict], settle: bool = True) -> List[Dict]:
    """질문 목록. 확인된 사실이 하나도 없는 질문은 모델이 뭐라고 했든 '没查到'. sites: 답을 받치는 서로 다른 사이트 수.
    unsettled: 답이 아직 하나로 정해지지 않았다."""
    out = []
    for i, q in enumerate(_rows(inp, "questions")[:8]):
        qid = str(q.get("id") or "Q%d" % (i + 1)).strip()
        mine = [f for f in facts if f.get("question_id") == qid]
        status = q.get("status") if q.get("status") in (FOUND, PARTLY) else MISSING
        out.append({"id": qid, "question_zh": str(q.get("question_zh") or "").strip(), "status": status if mine else MISSING,
                    "answer_zh": str(q.get("answer_zh") or "").strip(), "missing_zh": str(q.get("missing_zh") or "").strip(), "facts": [f["id"] for f in mine],
                    "sites": len({site_of(f.get("url")) for f in mine}),
                    "unsettled": bool(settle and mine and plan_standards.hedge(q.get("answer_zh")))})
    return out


def not_enough_search(searches: List[str], pages: Dict[str, Dict]) -> List[str]:
    """'없다' 고 말하기 전에 코드가 요구하는 최소한. 빠진 것을 돌려준다."""
    out, read = [], len({id(p) for p in pages.values()})
    if len(searches) < config.TOPIC_MIN_SEARCHES:
        out.append("只搜了 %d 次，至少搜 %d 次" % (len(searches), config.TOPIC_MIN_SEARCHES))
    zh = [q for q in searches if re.search(r"[\u4e00-\u9fff]", q)]
    if not zh or len(zh) == len(searches):
        out.append("中文和英文都要搜")
    if read < config.TOPIC_MIN_PAGES:
        out.append("只读了 %d 个网页，至少读 %d 个" % (read, config.TOPIC_MIN_PAGES))
    return out


def topic_gaps(inp: Dict, kept: List[Dict], bad: List, searches: List[str], pages: Dict[str, Dict], failed: Iterable[str] = (), settle: bool = True) -> List[str]:
    """정해진 방향을 다 조사했는지 코드가 본다. 모자란 것의 목록(없으면 빈 목록). kept: 받아 둔 사실 중 믿기로 한 것."""
    qs = questions_of(inp, [dict(f, id="x") for f in kept], settle)
    judge = []  # 이미 읽은 것으로 판정할 수 있는 것. 페이지를 더 열 수 없어도 시킨다
    if any(q["unsettled"] for q in qs):
        judge.append("这些问题还没有定论，视频里只能给观众一个结论。对着原文判定信哪边（亲手试过并写清步骤的 > 多个网站一致的 > 更新得晚的 > 转述的），"
                     "必要时再搜一次；不信的那条原样再交，并在 overruled_zh 写理由；判不了就两边都填 overruled_zh：" +
                     "；".join("%s %s" % (q["id"], q["question_zh"]) for q in qs if q["unsettled"]))
    wavers = [(f, p) for f, p in bad if p.startswith(WAVERS)]
    if wavers:
        judge.append("这些事实%s。可信就直接写成事实，不可信就填 overruled_zh：%s" % (WAVERS, "；".join(str(f.get("claim_zh")) for f, _ in wavers)))
    if USED_UP in failed:  # 더 열 수 없으니 시켜도 새로 나올 것이 없다
        return judge
    missing = [q for q in qs if q["status"] == MISSING]
    factual = inp.get("kind") != CREATIVE
    out = list(judge)
    unread: Dict[str, List[str]] = {}
    for f, p in bad:
        if p.startswith(UNREAD):
            unread.setdefault(str(f.get("url")), []).append(str(f.get("claim_zh")))
    if unread and factual:
        out.append("这些网页你只在搜索结果里看过，没有打开，不能当原文。用 web_fetch 打开最有用的（这次最多 %d 个），读完再交对应的事实；打不开就换别的网站：%s" % (
            4, "；".join("%s（%s）" % (u, "、".join(c[:40] for c in cs)) for u, cs in unread.items())))
    if factual and 0 < len(kept) < config.TOPIC_MIN_FACTS:
        out.append("能用的事实只有 %d 条，观众还不能照着做。把打开过的网页里和方向有关的具体内容（地点、价格、按键、次数、条件、屏幕提示、例外）逐条补上" % len(kept))
    if factual and qs and 0 < qs[0]["sites"] < config.TOPIC_MIN_SITES:
        out.append("%s 只有 %d 个网站的说法，再找不同的网站核对" % (qs[0]["id"], qs[0]["sites"]))
    if len(qs) < 3:
        out.append("questions 没有交或格式不对：要交一个数组，至少 3 个问题，每个有 id、question_zh、status、answer_zh")
    if factual and qs and qs[0]["status"] == PARTLY:  # 창작자가 직접 물은 것이다. 곁가지만 채우고 끝내지 않는다
        out.append("%s 是创作者直接问的，现在只查到一部分。把还缺的那一点单独拿出来换词搜，打开别的网站确认：%s" % (qs[0]["id"], (qs[0]["missing_zh"] or qs[0]["answer_zh"])[:200]))
    if missing or len(kept) < MIN_FACTS or (qs and qs[0]["status"] != FOUND):
        lack = not_enough_search(searches, pages)
        if lack:
            out.append("还没查够，不能先下结论：" + "；".join(lack))
        if missing and (lack or out):
            out.append("这些问题还没有对得上原文的事实，换个说法再搜：" + "；".join("%s %s" % (q["id"], q["question_zh"]) for q in missing))
    if out and failed:
        out.append("这些网址打不开，别再试：" + "、".join(sorted(set(u for u in failed if u))))
    if out:  # 이것만으로는 돌려보내지 않는다(버리면 된다). 어차피 다시 낼 때 같이 고치게 한다
        rest = ["%s（%s）" % (f.get("claim_zh"), p) for f, p in bad if not p.startswith((UNREAD, WAVERS))]
        if rest:
            out.append("这些事实对不上原文，改正或放弃：" + "；".join(rest))
    return out


def facts_for(ws: Workspace, game_id: Optional[str]) -> Optional[Dict]:
    g = ws.cache.get("game_research")
    return g if g and g["game_id"] == game_id else None


def research(ws: Workspace, llm, brief: Dict, game: Dict, comments: List[str]) -> Optional[Dict]:
    """선제 방향 + 확인된 사실. 사람이 돌려보낸 뒤 다시 부르면 앞의 사실에 이어 붙인다(초안이 번호로 가리키므로).

    창작자가 방향을 정했으면(ws.task.topic) 결과에 direction·questions·enough 가 더 있다. enough=False 는 '찾아봤지만 이 방향을 받칠 자료가 없다'.
    """
    from ..loop import run_tool_loop, usage_with_cost  # 순환 import 방지
    direction, names = ws.task.topic, game_names(game)
    settle = not plan_standards.DEBATE.search(direction or "")
    pages: Dict[str, Dict] = {}
    searches: List[str] = []
    failed: List[str] = []
    rejected: List[int] = []
    sent_back: List[int] = []        # 돌려보낼 때마다 그때까지 받은 사실 수
    kept: List[Dict] = []            # 방향이 정해진 작업: 대조를 통과한 사실은 바로 받아 둔다 → 돌려보낼 때 다시 쓰지 않는다
    wrong: Dict[str, str] = {}       # 아직 받지 못한 사실 {주장: 이유}
    last: Dict = {}
    old = facts_for(ws, game["game_id"])
    shown = wiki.facts_for_researcher(game["game_id"]) if config.WIKI else []  # 过期 아닌 것만
    stored = {f["id"]: f for f in (wiki.load(game["game_id"]) or {}).get("facts", [])} if shown else {}
    known = {f["wiki_id"]: stored[f["wiki_id"]] for f in shown}

    def reject_once(bad: List) -> Optional[str]:
        if bad and not rejected:  # 한 번만 고치게 하고, 그래도 확인되지 않는 것은 버린다
            rejected.append(1)
            return "以下事实对不上原文，改正或删掉：" + "；".join("%s（%s）" % (f.get("claim_zh"), p) for f, p in bad)
        return None

    def check(inp: Dict) -> Optional[str]:
        bad = []
        for f in _facts(inp):
            p = fact_problem(f, pages, known, names, settle)
            if p:
                bad.append((f, p))
                wrong[str(f.get("claim_zh") or "").strip()] = p
            elif direction:
                claim = str(f.get("claim_zh") or "").strip()
                wrong.pop(claim, None)
                same = [k for k in kept if url_key(k.get("url")) == url_key(f.get("url")) and (
                    str(k.get("claim_zh") or "").strip() == claim or (overruled(f) and plain(k.get("quote")) == plain(f.get("quote"))))]
                for k in same:  # 받아 둔 사실을 나중에 믿지 않기로 했다
                    k.update({"overruled_zh": overruled(f)} if overruled(f) else {})
                if not same:
                    kept.append(dict(f))
        if not direction:
            return reject_once(bad)
        last.clear()
        last.update(inp)
        if old:
            return reject_once(bad)
        spent = (usage_with_cost(ws).get("by_agent", {}).get("researcher") or {}).get("estimated_cost_usd") or 0
        if len(sent_back) >= config.TOPIC_RETRIES or spent >= config.TOPIC_BUDGET_USD:
            return None
        gaps = topic_gaps(inp, [f for f in kept if not overruled(f)], bad, searches, pages, failed, settle)
        stuck = sent_back and len(kept) == sent_back[-1] and not not_enough_search(searches, pages)  # 더 시켜도 새로 나온 것이 없다
        if not gaps or stuck:
            return None
        sent_back.append(len(kept))
        return "已经收下 %d 条事实，不用再交。还差这些：\n%s\n补完后再提交一次：facts 只放新的、改正过的和要推翻的（原样再交，填 overruled_zh），questions 交完整的（编号不变）。" % (
            len(kept), "\n".join("%d. %s" % (i, g) for i, g in enumerate(gaps, 1)))

    msg = dict({"今天": ws.today}, **brief, **({"人工意见(最新的在最后，要照着改)" if direction else "人工意见(选题要照着改)": comments} if comments else {}))
    if old:
        msg["已经查到的事实"] = [{k: f[k] for k in ("id", "claim_zh", "url")} for f in old["facts"]]
        if old.get("questions"):
            msg["上次拆的问题(编号接着用)"] = [{k: q[k] for k in ("id", "question_zh", "status")} for q in old["questions"]]
    if shown:
        msg["wiki 里核对过的事实(以前读过原文；和选题有关就用 wiki_id 直接引用，不用再查)"] = shown
    result, warns = run_tool_loop(llm, ws, "researcher", system_prompt(bool(direction)),
                                  web_tools(bool(direction)) + [SUBMIT_TOPIC if direction else SUBMIT], {},
                                  json.dumps(msg, ensure_ascii=False, default=str), "submit_findings",
                                  config.TOPIC_MAX_STEPS if direction else config.RESEARCH_MAX_STEPS, terminal_check=check,
                                  on_response=lambda r: collect_pages(r, pages, searches, failed), multi_turn=True)
    ws.warnings += warns
    for q in searches:
        ws.log("researcher", "search", q)
    for u in failed:
        ws.log("researcher", "fetch_failed", u, ok=False)
    if result is None and kept:  # 다시 찾다가 끊겨도 받아 둔 사실은 쓴다
        result = last
    if result is None:
        ws.warnings.append("没有查到游戏资料，策划案里的游戏机制只能写成个人看法")
        return old
    facts = list(old["facts"]) if old else []
    out_of_use = [f for f in (kept if direction else _facts(result)) if overruled(f) and not fact_problem(f, pages, known, names, settle)]
    gone = {(url_key(f.get("url")), plain(f.get("quote"))) for f in out_of_use}
    facts = [f for f in facts if (url_key(f["url"]), plain(f["quote"])) not in gone]  # 앞에서 받은 사실도 뒤집을 수 있다
    seen = {(f["claim_zh"], url_key(f["url"])) for f in facts}
    number = max([int(f["id"][1:]) for f in (old or {}).get("facts", [])] or [0])  # 뺀 번호를 다시 쓰지 않는다(초안이 번호로 가리킨다)
    dropped = []
    for f in kept if direction else _facts(result):
        if overruled(f):
            continue
        why = fact_problem(f, pages, known, names, settle)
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
        new.update({k: str(f[k]).strip() for k in ("question_id", "corrects_zh") if direction and str(f.get(k) or "").strip()})
        if (new["claim_zh"], url_key(new["url"])) not in seen:
            seen.add((new["claim_zh"], url_key(new["url"])))
            number += 1
            facts.append(dict(id="G%d" % number, **new))
    if direction:
        dropped = [{"claim_zh": c, "reason": why} for c, why in wrong.items()]
    read = list({id(p): {"title": p["title"], "url": p["url"]} for p in pages.values()}.values())
    out = {"game_id": game["game_id"], "topic_zh": str(result.get("topic_zh") or ""), "angle_zh": str(result.get("angle_zh") or ""),
           "facts": facts, "overruled": (old or {}).get("overruled", []) + [
               {"claim_zh": str(f.get("claim_zh") or "").strip(), "url": str(f.get("url") or ""), "quote": str(f.get("quote") or "").strip(), "why_zh": overruled(f)} for f in out_of_use],
           "dropped": dropped, "pages_read": len(read), "searches": (old or {}).get("searches", []) + searches,
           "pages": (old or {}).get("pages", []) + [p for p in read if p not in (old or {}).get("pages", [])]}
    if direction:
        qs = questions_of(result, facts, settle)
        kind = CREATIVE if result.get("kind") == CREATIVE else FACTUAL
        out.update(direction=direction, kind=kind, questions=qs,
                   enough=kind == CREATIVE or bool(qs and qs[0]["status"] != MISSING and len(facts) >= MIN_FACTS),
                   corrections=[{"fact": f["id"], "text_zh": f["corrects_zh"]} for f in facts if f.get("corrects_zh")],
                   alternatives_zh=[str(x) for x in result.get("alternatives_zh") or [] if str(x).strip()][:3] if isinstance(result.get("alternatives_zh"), list) else [])
    ws.cache["game_research"] = out
    reused = sum(1 for f in facts if f.get("wiki_id"))
    ws.log("researcher", "facts", "kept=%d (wiki %d) overruled=%d dropped=%d pages=%d searches=%d" % (len(facts), reused, len(out["overruled"]), len(dropped), len(read), len(searches)), ok=bool(facts))
    if config.WIKI and config.WIKI_WRITE:
        w = wiki.ingest_facts(game, facts, ws.run_id)
        out["wiki"] = dict(w, reused=reused)
        ws.log("researcher", "wiki", "새 %d · 다시 확인 %d · 가져다 씀 %d%s" % (
            len(w["new"]), len(w["confirmed"]), reused, " (%s)" % w["skipped"] if w["skipped"] else ""))
    if not facts:
        ws.warnings.append("查了游戏资料但没有一条能对上原文，策划案里的游戏机制只能写成个人看法")
    return out
