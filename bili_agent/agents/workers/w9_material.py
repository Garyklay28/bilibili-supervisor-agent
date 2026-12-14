"""에이전트 9 · 素材 — 자동成片 1단계: 완성된 分镜 을 받아 镜头 마다 쓸 실제 게임 화면을 웹에서 찾는다.

  分镜 ─(코드) 근거 페이지의 그림 설명 모으기 ─(찾기 담당 ⇄ 코드) 필요한 화면·더 볼 페이지 → 열어 보고 빠진 것을 알려 줌
       ─(코드) 글로 추려 내려받기·중복 제거 ─(고르기 담당) 그림을 보고 镜头 에 배정 ─(코드) 검사 → material.json + img/

왜 이렇게 나눴나:
- 기획안의 사실마다 공략 페이지 주소가 있고, 그 페이지에는 바로 그 내용을 찍은 화면이 들어 있다(2026-12-14 실측: 근거 7쪽이 모두 열리고
  돈 봉투·금속 상자·낚싯대가 다 있었다). 그래서 검색보다 근거 페이지를 먼저 본다.
- 그림을 보는 것은 비싸므로, 글(설명·파일 이름)로 먼저 추리고 남은 것만 작은 크기로 한 번에 보여 준다.

코드가 지키는 것: 검색 결과에 나온 주소만 연다 / 받은 그림에서만 고른다 / 같은 그림은 MAX_USE 번까지 / 맞는 그림이 없으면 비워 둔다.
"""
import base64
import json
from collections import Counter
from math import log
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote, urlparse

from ... import config
from ...tools import web_images as wi
from ...workspace import Workspace
from ..base import STR_LIST, submit
from .w5_researcher import _get, url_key

EXACT, NEAR, BACK = "正好", "接近", "背景"
CARD = "图示"
MAX_USE, MAX_PICKS, PER_NEED = 3, 3, 8
NAMED, COVERED = 0.5, 0.45               # 설명의 낱말이 이만큼 맞으면 그 화면은 있는 것으로 본다
SEND_BACK, WIKI_GUESSES = 4, 28
UI_LANGS, OTHER_UI = ["没有文字", "英文", "中文", "其他语言"], "其他语言"
MARKS = ["无", "左上", "右上", "左下", "右下"]
# 로그인이 필요하거나 동영상 썸네일뿐인 곳
NO_IMAGES = ["youtube.com", "bilibili.com", "reddit.com", "x.com", "twitter.com", "facebook.com", "instagram.com", "pinterest.com", "tiktok.com"]

SUBMIT_NEEDS = submit({
    "needs": {"type": "array", "items": {"type": "object", "required": ["shot", "want_zh", "keywords_en"], "properties": {
        "shot": {"type": "integer"}, "want_zh": {"type": "string", "description": "画面里必须看得见什么"},
        "keywords_en": STR_LIST, "keywords_zh": STR_LIST}}},
    "pages": {"type": "array", "items": {"type": "object", "required": ["url", "why_zh"], "properties": {
        "url": {"type": "string", "description": "搜索结果里出现过的地址"}, "why_zh": {"type": "string"}}}},
}, ["needs", "pages"])

SUBMIT_PICKS = submit({
    "shots": {"type": "array", "items": {"type": "object", "required": ["no", "when_zh", "picks", "missing_zh"], "properties": {
        "no": {"type": "integer"},
        "when_zh": {"type": "string", "description": "台词说的是什么时候、什么状态，例如：第二章，房子已经烧毁"},
        "picks": {"type": "array", "description": "按台词顺序，0–3 张", "items": {"type": "object", "required": ["image", "shows_zh", "clash_zh", "ui", "fit", "focus", "mark"], "properties": {
            "image": {"type": "string", "description": "图的编号，例如 I07"}, "fit": {"type": "string", "enum": [EXACT, NEAR, BACK]},
            "shows_zh": {"type": "string"},
            "clash_zh": {"type": "string", "description": "图里的时间、状态、人物、菜单和 when_zh 或台词哪里矛盾；不矛盾就写空字符串"},
            "ui": {"type": "string", "enum": UI_LANGS, "description": "游戏菜单和提示的语言"}, "focus": {"type": "array", "items": {"type": "number"}, "description": "[左, 上, 宽, 高]，0–1"},
            "mark": {"type": "string", "enum": MARKS, "description": "角上有没有网站标志"}}}},
        "missing_zh": {"type": "string", "description": "还缺什么画面；不缺就写空字符串"}}}},
    "bad": {"type": "array", "items": {"type": "object", "required": ["image", "why_zh"], "properties": {
        "image": {"type": "string"}, "why_zh": {"type": "string"}}}},
}, ["shots", "bad"])


def search_tool() -> Dict:
    return {"type": "web_search_20260209", "name": "web_search", "max_uses": config.MATERIAL_SEARCHES, "allowed_callers": ["direct"],
            "blocked_domains": NO_IMAGES}


def shot_brief(shots: List[Dict]) -> List[Dict]:
    return [dict({k: s.get(k) for k in ("no", "source", "visual_zh", "line_zh", "screen_text_zh")}, 秒=round(s["end_sec"] - s["start_sec"], 1)) for s in shots]


def cited_pages(plan: Dict) -> Dict[str, set]:
    """근거 페이지 → 그 사실을 쓰는 镜头 번호들. 分镜 에 나오는 순서."""
    urls = {f["id"]: f["url"] for f in plan.get("facts") or [] if f.get("url")}
    out: Dict[str, set] = {}
    for s in plan["shots"]:
        for i in s.get("fact_ids") or []:
            if i in urls:
                out.setdefault(urls[i], set()).add(s["no"])
    for u in urls.values():
        out.setdefault(u, set())
    return out


def needs_from_facts(plan: Dict) -> List[Dict]:
    """찾기 담당 없이(무료 점검) 쓸 낱말: 镜头 가 근거로 삼은 원문 인용과 화면 설명."""
    facts = {f["id"]: f for f in plan.get("facts") or []}
    return [{"shot": s["no"], "want_zh": s.get("visual_zh") or "", "keywords_en": [facts[i].get("quote") or "" for i in s.get("fact_ids") or [] if i in facts],
             "keywords_zh": [s.get("visual_zh") or ""]} for s in plan["shots"]]


# ── 글로 추리기 ───────────────────────────────────────────

def scores(needs: List[Dict], rows: List[Dict], cited: Optional[Dict[str, set]] = None) -> List[List[Tuple[float, int]]]:
    """필요한 화면마다 (점수, 그림 번호) 를 좋은 순서로. 낱말이 모두 설명에 있으면 1 (+ 가산점)."""
    texts = [wi.words(wi.context(r)) for r in rows]
    df = Counter(w for t in texts for w in t)
    weight = lambda w: log(1 + len(rows) / (df[w] or 0.5))  # 어디에나 있는 낱말(게임 이름)은 가볍게  # noqa: E731
    by_page = {url_key(u): nos for u, nos in (cited or {}).items()}
    out = []
    for n in needs:
        q = wi.words(" ".join((n.get("keywords_en") or []) + (n.get("keywords_zh") or [])))
        name = [w for w in (wi.words(k[0]) for k in (n.get("keywords_en"), n.get("keywords_zh")) if k) if w]
        total, line = sum(weight(w) for w in q) or 1, []
        for i, r in enumerate(rows):
            s = sum(weight(w) for w in q & texts[i]) / total
            if s > 0:
                s += NAMED * any(w <= texts[i] for w in name)  # 첫 낱말(그 화면에만 있는 이름)이 있으면 다른 낱말이 여럿 맞는 것보다 낫다
                line.append((s + 0.15 * (n["shot"] in by_page.get(url_key(r["page_url"]), ())) - 0.2 * r["side"], i))
        out.append(sorted(line, key=lambda x: (-x[0], x[1])))
    return out


def rank(needs: List[Dict], rows: List[Dict], cited: Dict[str, set], limit: int) -> List[Dict]:
    """필요한 화면마다 설명이 가장 잘 맞는 그림을 번갈아 뽑는다. 남는 자리에는 근거 페이지에서 설명이 없는 그림만 넣는다
    (설명이 있는데 아무 데도 맞지 않으면 대개 '관련 글' 의 다른 게임이다 — 2026-12-14 실측 53장 중 14장)."""
    lines = [[i for _, i in line[:PER_NEED]] for line in scores(needs, rows, cited)]
    order = [line[k] for k in range(PER_NEED) for line in lines if k < len(line)]
    own = {url_key(u) for u in cited}
    order += [i for i, r in enumerate(rows) if url_key(r["page_url"]) in own and not r["side"] and len(wi.words(r["alt"] + " " + r["caption"])) < 3]
    return [rows[i] for i in list(dict.fromkeys(order))[:limit]]


def gaps(needs: List[Dict], rows: List[Dict]) -> List[Dict]:
    """설명으로 보아 아직 그림이 없는 화면: 첫 낱말(그 화면에만 있는 이름)이 나오는 그림이 없고, 전체로도 잘 맞지 않는다.

    여러 화면이 같은 첫 낱말을 쓰면 그 낱말로는 구별되지 않으므로 다른 낱말도 하나 같이 나와야 있는 것으로 본다
    (2026-12-14 실측: 집 사진을 '집 주변 빨간 경찰 구역' 이 있는 것으로 셌다).
    """
    texts = [wi.words(wi.context(r)) for r in rows]
    lists = lambda n: [k for k in (n["keywords_en"], n["keywords_zh"]) if k]  # noqa: E731
    shared = Counter(k for n in needs for k in {ks[0].lower() for ks in lists(n)})
    out = []
    for n, line in zip(needs, scores(needs, rows)):
        found, common = False, False
        for ks in lists(n):
            first, rest = wi.words(ks[0]), [w for w in map(wi.words, ks[1:]) if w]
            many = shared[ks[0].lower()] >= 3
            common |= many
            found |= any(first and first <= t and (not many or any(w <= t for w in rest)) for t in texts)
        if not found and (not line or line[0][0] - NAMED * common < COVERED):
            out.append(n)
    return out


def wikis(game: Dict, pages: Iterable[Dict]) -> Dict[str, bool]:
    """쓸 수 있는 게임 wiki → 문서 이름이 중국어인가. 정해 둔 곳(config.GAME_WIKI) + 이번에 열린 곳."""
    base, lang = config.GAME_WIKI.get(game.get("game_id") or "", ("", ""))
    out = {base: lang == "zh"} if base else {}
    for p in pages:
        if p.get("wiki"):
            out.setdefault(p["wiki"], any("\u4e00" <= c <= "\u9fff" for c in p["title"]))
    return out


def wiki_guesses(needs: List[Dict], homes: Dict[str, bool]) -> List[str]:
    """화면 이름으로 게임 wiki 의 문서 주소를 만든다(검색 비용 없음. 없는 문서면 404). needs 의 앞이 먼저."""
    names, plain = [], []
    for base, chinese in homes.items():
        for nth in range(3):  # 화면마다 첫 이름부터
            for n in needs:
                k = "".join((n["keywords_zh"] if chinese else n["keywords_en"])[nth:nth + 1]).strip()
                if k:  # 소문자로 적은 보통 낱말은 맨 뒤로. 그래도 'stash' 처럼 문서가 있는 것이 있다
                    (names if chinese or nth == 0 or k[0].isupper() else plain).append(base + quote((k[0].upper() + k[1:]).replace(" ", "_")))
    return list(dict.fromkeys(names + plain))


# ── 두 담당 ───────────────────────────────────────────────

def found_urls(resp, urls: Dict[str, str], searches: List[str]) -> None:
    for b in getattr(resp, "content", None) or []:
        if _get(b, "type") == "server_tool_use" and _get(b, "name") == "web_search":
            searches.append(str(_get(b, "input", "query") or ""))
        if _get(b, "type") == "web_search_tool_result" and isinstance(_get(b, "content"), list):
            for r in _get(b, "content"):
                if _get(r, "url"):
                    urls[url_key(_get(r, "url"))] = _get(r, "url")


def scout(ws: Workspace, llm, plan: Dict, game: Dict, pages: List[Dict], fetcher) -> Optional[Dict]:
    """필요한 화면과 페이지를 받아 **제출할 때마다 바로 열어 보고**, 그림이 없는 화면이 남으면 무엇이 빠졌는지 알려 주며 돌려보낸다.

    (2026-12-14 실측: 돌려보내지 않았더니 모든 것을 한 문장에 넣어 한 번 검색하고 끝내서 ATM·여관 주인·경찰 구역이 빠졌다.)
    pages 에 새로 연 페이지를 이어 붙인다.
    """
    from ..loop import run_tool_loop, usage_with_cost  # 순환 import 방지
    numbers = {s["no"] for s in plan["shots"]}
    urls: Dict[str, str] = {}
    searches: List[str] = []
    needs: Dict[int, List[Dict]] = {}
    tried = {url_key(p["url"]) for p in pages}
    guesses: List[str] = []
    sent_back: List[int] = []  # 돌려보낼 때마다 그때까지의 검색 횟수
    start = len(pages)

    def rows() -> List[Dict]:
        return [im for p in pages for im in p["images"]]

    def open_new(wanted: Iterable[str], limit: int) -> List[Dict]:
        new = [u for u in dict.fromkeys(wanted) if url_key(u) not in tried][:max(limit, 0)]
        tried.update(url_key(u) for u in new)
        got = wi.read_pages(new, fetcher)
        wi.drop_refused(got, fetcher)
        pages.extend(got)
        return got

    def check(inp: Dict) -> Optional[str]:
        fresh: Dict[int, List[Dict]] = {}
        for n in inp.get("needs") or []:
            if n.get("shot") in numbers:
                fresh.setdefault(n["shot"], []).append(dict(n, keywords_en=[str(k) for k in n.get("keywords_en") or []], keywords_zh=[str(k) for k in n.get("keywords_zh") or []]))
        needs.update(fresh)
        asked = [p.get("url") for p in inp.get("pages") or []]
        got = open_new([urls[url_key(u)] for u in asked if url_key(u) in urls], config.MATERIAL_PAGES - (len(pages) - start - len(guesses)))
        every = [n for no in sorted(needs) for n in needs[no]]
        missing = gaps(every, rows())
        guessed = open_new(wiki_guesses(missing + every, wikis(game, pages)), WIKI_GUESSES - len(guesses))
        guesses.extend(p["url"] for p in guessed)
        got += [p for p in guessed if not p["error"]]
        missing = gaps(every, rows())
        spent = (usage_with_cost(ws).get("by_agent", {}).get("material_scout") or {}).get("estimated_cost_usd") or 0
        lost = sorted(numbers - set(needs))
        idle = bool(sent_back) and not got and len(searches) == sent_back[-1]  # 더 시켜도 새로 찾지 않는다
        if len(sent_back) >= SEND_BACK or not (lost or missing) or (idle and not lost) or (not lost and (len(searches) >= config.MATERIAL_SEARCHES or spent >= config.MATERIAL_BUDGET_USD)):
            return None
        sent_back.append(len(searches))
        told = []
        if lost:
            told.append("这些镜头还没有 needs：%s" % lost)
        unknown = [u for u in asked if url_key(u) not in urls]
        if unknown:
            told.append("这些地址不在搜索结果里，没有打开：%s" % unknown)
        if got:
            told.append("刚打开的网页：" + "；".join("%s %s" % (p["url"], p["error"] or "%d 张图" % len(p["images"])) for p in got))
        if missing:
            told.append("这些画面还没有图：" + "；".join("镜头 %d %s（%s）" % (n["shot"], n["want_zh"], "、".join(n["keywords_en"][:3])) for n in missing))
        if not wikis(game, pages):
            told.append("还没有打开这个游戏的 wiki，先搜一次「游戏名 wiki + 地名或人名」")
        told.append("已经搜过 %d 次，还能搜 %d 次。一个画面搜一次，不要把几样东西塞进一句。已经收下的 needs 不用再写，只交新的或要改的；pages 只放新的网页。实在没有的画面就不用再找" % (
            len(searches), max(config.MATERIAL_SEARCHES - len(searches), 0)))
        return "\n".join(told)

    brief = {"今天": ws.today, "游戏": {k: game.get(k) for k in ("zh", "en") if game.get(k)}, "游戏wiki": "已知" if wikis(game, ()) else "没有", "标题": (plan.get("titles") or [""])[0], "镜头": shot_brief(plan["shots"]),
             "已经有的图": ["%s｜%s" % (urlparse(r["page_url"]).netloc, " / ".join(t for t in (r["alt"], r["caption"], r["name"]) if t)[:160]) for r in rows() if not r["side"]][:150]}
    result, warns = run_tool_loop(llm, ws, "material_scout", (config.PROMPT_DIR / "w9_scout.md").read_text(encoding="utf-8"), [search_tool(), SUBMIT_NEEDS], {},
                                  json.dumps(brief, ensure_ascii=False), "submit_findings", SEND_BACK + 3, terminal_check=check,
                                  on_response=lambda r: found_urls(r, urls, searches), multi_turn=True)
    ws.warnings += warns
    for q in searches:
        ws.log("material_scout", "search", q)
    if result is None and not needs:
        return None  # 중간에 끊겨도 받아 둔 것이 있으면 그것으로 계속한다
    return {"needs": [n for no in sorted(needs) for n in needs[no]], "searches": [s for s in searches if s]}


def unusable(p: Dict) -> str:
    """담당이 스스로 적은 내용으로 보아 쓰면 안 되는 이유. 없으면 빈 글.

    (2026-12-14 실측: 설명에 '火灾前', '德语界面' 이라고 적어 놓고도 골랐다. 그래서 따로 적게 하고 코드가 막는다.)
    """
    clash = str(p.get("clash_zh") or "").strip()
    return clash if clash not in ("", "无", "没有", "不矛盾") else "菜单不是中文或英文" if p.get("ui") == OTHER_UI else ""


def usable_picks(rows: List[Dict], ids: set) -> Dict[int, List[Dict]]:
    """镜头 번호 → 실제로 쓸 그림. 없는 번호·어긋나는 그림·너무 많이 쓴 그림을 뺀다. 한 镜头 의 첫 그림을 먼저 챙긴다."""
    good = {s.get("no"): [p for p in s.get("picks") or [] if p.get("image") in ids and not unusable(p)] for s in rows}
    used, keep = Counter(), {no: [] for no in good}
    for nth in range(max([len(v) for v in good.values()] or [0])):
        for no, picks in good.items():
            if nth < len(picks) and len(keep[no]) < MAX_PICKS and used[picks[nth]["image"]] < MAX_USE and picks[nth]["image"] not in [q["image"] for q in keep[no]]:
                used[picks[nth]["image"]] += 1
                keep[no].append(picks[nth])
    return keep


def pick_problems(inp: Dict, shots: List[Dict], ids: set) -> List[str]:
    """돌려보낼 이유. 코드가 빼기만 하면 되는 것(네 번째로 쓴 그림 등)은 그 때문에 镜头 가 빌 때만 말한다."""
    rows = inp.get("shots") or []
    out, seen, keep = [], Counter(s.get("no") for s in rows), usable_picks(rows, ids)
    for s in rows:
        if not s.get("picks") and not str(s.get("missing_zh") or "").strip() and any(x["no"] == s.get("no") and x["source"] != CARD for x in shots):
            out.append("镜头 %s 没有图，要在 missing_zh 写清楚缺什么" % s.get("no"))
    lost = [s["no"] for s in shots if seen[s["no"]] != 1]
    if lost:
        out.append("每个镜头要正好出现一次，这些不对：%s" % lost)
    unknown = sorted({str(p.get("image")) for s in rows for p in s.get("picks") or [] if p.get("image") not in ids})
    if unknown:
        out.append("没有这些编号的图：%s" % unknown)
    for s in rows:
        why = ["%s %s" % (p.get("image"), unusable(p)) for p in s.get("picks") or [] if unusable(p)]
        if why:
            out.append("镜头 %s 的图不能用（%s），换成不矛盾的" % (s.get("no"), "；".join(why)))
        elif s.get("picks") and not keep[s.get("no")]:
            out.append("镜头 %s 的图在前面已经用满 %d 次，换一张" % (s.get("no"), MAX_USE))
    return out


def spare_pictures(inp: Dict, shots: List[Dict], needs: List[Dict], images: List[Dict]) -> List[str]:
    """빈 镜头 마다 아직 쓸 수 있는 그림을 알려 준다 (2026-12-14 실측: 집 안 사진이 있는데도 21개 중 8개를 비웠다)."""
    keep = usable_picks(inp.get("shots") or [], {r["id"] for r in images})
    empty = [s["no"] for s in shots if not keep.get(s["no"])]
    used = Counter(p["image"] for picks in keep.values() for p in picks)
    refused = {(x.get("no"), p.get("image")) for x in inp.get("shots") or [] for p in x.get("picks") or [] if unusable(p)}
    best: Dict[int, Dict[str, float]] = {}
    for n, line in zip(needs, scores(needs, images)):
        for s, i in line:
            if used[images[i]["id"]] < MAX_USE and (n["shot"], images[i]["id"]) not in refused:
                row = best.setdefault(n["shot"], {})
                row[images[i]["id"]] = max(s - used[images[i]["id"]], row.get(images[i]["id"], -9))  # 아직 안 쓴 그림이 먼저
    lines = ["镜头 %d → %s" % (no, "、".join(sorted(best[no], key=lambda i: -best[no][i])[:5])) for no in empty if best.get(no)]
    return ["这些镜头还空着，再看看这些图能不能用（%s）。同一个地方、同一个人或同一件东西，又不和台词矛盾，就用「接近」或「背景」补上；确实没有才留空" % "；".join(lines)] if lines else []


def _box(v: Any) -> List[float]:
    """잘못 적힌 네모는 그림 전체로."""
    try:
        x, y, w, h = [float(n) for n in v]
    except (TypeError, ValueError):
        return [0, 0, 1, 1]
    x, y = min(max(x, 0), 0.95), min(max(y, 0), 0.95)
    w, h = min(w, 1 - x), min(h, 1 - y)
    return [round(n, 3) for n in (x, y, w, h)] if w >= 0.04 and h >= 0.04 else [0, 0, 1, 1]


def picker(ws: Workspace, llm, plan: Dict, needs: List[Dict], images: List[Dict], folder: Path) -> Optional[Dict]:
    from ..loop import run_tool_loop  # 순환 import 방지
    shots, ids, sent_back, asked = plan["shots"], {r["id"] for r in images}, [], []

    def check(inp: Dict) -> Optional[str]:
        bad = pick_problems(inp, shots, ids)
        spare = [] if asked else spare_pictures(inp, shots, needs, images)  # 빈 자리는 한 번만 묻는다
        asked.extend(spare)
        told = bad + spare
        if not told or len(sent_back) >= 2:
            return None
        sent_back.append(1)
        return "；".join(told)

    want: Dict[int, List[str]] = {}
    for n in needs:
        want.setdefault(n["shot"], []).append(n["want_zh"])
    brief = [dict(s, 要看到=want.get(s["no"], [])) for s in shot_brief(shots)]
    content: List[Dict] = [{"type": "text", "text": json.dumps({"标题": (plan.get("titles") or [""])[0], "镜头": brief}, ensure_ascii=False)}]
    for r in images:
        told = " / ".join(t for t in (r["alt"], r["caption"], r["name"], r["page_title"]) if t)[:260]
        content += [{"type": "text", "text": "图 %s（%d×%d）网页上的说明：%s" % (r["id"], r["w"], r["h"], told)},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(wi.thumb(folder / r["file"], config.MATERIAL_LOOK_W)).decode()}}]
    result, warns = run_tool_loop(llm, ws, "material_picker", (config.PROMPT_DIR / "w9_picker.md").read_text(encoding="utf-8"), [SUBMIT_PICKS], {},
                                  content, "submit_findings", 4, terminal_check=check, multi_turn=True)
    ws.warnings += warns
    if result is None:
        return None
    by_no = {s.get("no"): s for s in result.get("shots") or []}
    keep, rows = usable_picks(list(by_no.values()), ids), []
    for s in shots:
        got = by_no.get(s["no"]) or {}
        picks = [{"image": p["image"], "fit": p.get("fit") if p.get("fit") in (EXACT, NEAR, BACK) else BACK, "shows_zh": str(p.get("shows_zh") or "").strip(),
                  "focus": _box(p.get("focus")), "mark": p.get("mark") if p.get("mark") in MARKS else MARKS[0]} for p in keep.get(s["no"]) or []]
        rows.append({"no": s["no"], "picks": picks, "missing_zh": str(got.get("missing_zh") or "").strip() or ("" if picks or s["source"] == CARD else "没有合适的图")})
    return {"shots": rows, "bad": [b for b in result.get("bad") or [] if b.get("image") in ids]}


# ── 전체 ─────────────────────────────────────────────────

def find(ws: Workspace, llm, plan: Dict, game: Dict, folder: Path, fetcher: Optional[wi.Fetcher] = None) -> Optional[Dict]:
    """分镜 이 든 기획안 → 镜头 별 그림. 결과와 그림은 folder 에 남긴다. 담당이 실패하면 None (이유는 ws.warnings).

    llm=None 이면 무료 점검: 근거 페이지의 그림만 글로 추려 내려받고, 镜头 에 배정하지 않는다.
    """
    fetcher = fetcher or wi.Fetcher()
    cited = cited_pages(plan)
    pages = wi.read_pages(cited, fetcher)
    wi.drop_refused(pages, fetcher)
    ws.log("material", "cited_pages", "%d쪽에서 그림 %d장" % (len(pages), sum(len(p["images"]) for p in pages)))
    plan_needs = scout(ws, llm, plan, game, pages, fetcher) if llm else {"needs": needs_from_facts(plan), "searches": []}
    if plan_needs is None:
        return None
    pages = pages[:len(cited)] + [p for p in pages[len(cited):] if p["images"] or p["error"] != "HTTP 404"]  # 추측해 본 wiki 주소 가운데 없던 것
    seen: Dict[str, Dict] = {}
    for im in [im for p in pages for im in p["images"]]:
        seen.setdefault(wi.image_key(im["urls"][0]), im)
    ranked = rank(plan_needs["needs"], list(seen.values()), cited, config.MATERIAL_DOWNLOADS)
    images = wi.download(ranked, folder / "img", fetcher)[:config.MATERIAL_LOOK]
    ws.log("material", "download", "찾은 그림 %d, 추린 것 %d, 쓸 수 있는 크기 %d" % (len(seen), len(ranked), len(images)))
    if not images:
        ws.warnings.append("没有找到能用的图片")
        return None
    chosen = picker(ws, llm, plan, plan_needs["needs"], images, folder / "img") if llm else {"shots": [], "bad": []}
    if chosen is None:
        return None
    result = {"plan_id": plan.get("plan_id"), "game": game.get("zh"), "made_at": ws.run_id, "searches": plan_needs["searches"], "needs": plan_needs["needs"],
              "pages": [{"url": p["url"], "title": p["title"], "images": len(p["images"]), "error": p["error"], "cited": i < len(cited)} for i, p in enumerate(pages)],
              "found": len(seen), "images": [{k: r.get(k) for k in ("id", "file", "w", "h", "alt", "caption", "url", "page_url", "page_title", "also")} for r in images], **chosen}
    (folder / "material.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result
