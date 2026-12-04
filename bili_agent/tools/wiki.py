"""LLM Wiki · 장기 기억 (코드만, LLM 없음). 실행이 바뀌어도 남는 것을 게임별 페이지에 쌓는다.
  1단계: 做法手册 의 共性·单例 (8 영상 해부)
  2단계: 원문과 대조한 게임 사실 (5 기획안 · 资料 조사) → 다음 조사는 이것을 먼저 보고 모자란 것만 찾는다
  3단계: 사람 쪽에서 온 지식 — 打回 의견 → 편집 규범(editorial.*), 올린 영상의 실제 반응 → 이 페이지의 「上传复盘经验」
         검사·저장 규칙은 wiki_review.py. 여기서는 페이지에 보여 주고 기획안에 넘기기만 한다.

data/wiki/                    (git 으로 관리 → 지식이 어떻게 바뀌었는지 이력이 남는다)
  index.md                    게임 페이지 목록 (자동 생성)
  log.md                      쌓은 기록 (자동, 뒤에 덧붙임)
  games/<game_id>.json        원본. 코드만 쓴다
  games/<game_id>.md          사람과 LLM 이 읽는 페이지 (json 에서 생성, 손으로 고치지 않는다)

규칙
- 받는 것은 코드 검사를 통과한 결론뿐이다(playbook.check_conclusions 의 kept, 표본이 충분한 手册).
- 결론마다 근거 영상(bvid)과 확인 날짜가 있다. 같은 영상은 두 번 세지 않는다(같은 手册 를 다시 넣어도 그대로).
- 같은 결론인지는 playbook_writer 가 same_as 로 기존 번호를 대고, 코드가 (번호가 있고 주제가 같은지) 확인해 합친다.
  기존 결론의 글은 고치지 않는다(실행마다 말이 바뀌어 뜻이 흘러가지 않게).
- 근거 영상이 다시 인기 목록에 있으면(다시 해부하지 않아도) 그 결론의 '최근 확인' 을 새로 한다. 근거 영상 수는 늘리지 않는다.
- 같은 주제에서 서로 다른 방향인 做法(예: 표지에 큰 글씨 / 글씨 없음)은 '둘 중 하나' 로 묶는다(alternative_to, 또는 사람이 CLI 로).
  기획안이 둘을 함께 인용하면 H15 로 반려한다.
- 근거 영상 2개 이상 = 共性, 1개 = 单例. STALE_DAYS 동안 새 영상으로 확인되지 않으면 过期 → 기획안에 기본으로 주지 않는다.
  过期 결론도 새 영상이 같은 것을 보이면 다시 살아난다.
- 숫자(조회수·반응률)와 자막 원문은 저장하지 않는다. 숫자는 코드·DB 몫이고, 저장소는 공개다.
- 게임 사실은 읽은 페이지에서 인용을 코드가 확인한 것만 받는다(인용은 MAX_QUOTE 자까지). 버전이 자주 바뀌므로
  FACT_STALE_DAYS 동안 다시 확인되지 않으면 过期 → 조사 담당에게 '이미 아는 것' 으로 주지 않는다(다시 찾아야 한다).
  다른 실행이 wiki 사실을 그대로 가져다 쓴 것은 다시 확인한 것으로 치지 않는다.
- 결론은 '인기 영상에서 자주 보이는 것' 이다. 이렇게 하면 뜬다는 뜻이 아니다(예측 표현은 check_conclusions 가 막는다).
"""
import json
import re
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

from .. import config
from .alias_store import TEMP_PREFIX
from .playbook import TOPICS

REF = re.compile(r"\[做法#(c\d{3,})\]")
LREF = re.compile(r"\[经验#(l\d{3,})\]")
MAX_QUOTE = 200  # 저장하는 인용 글자 수 (공개 저장소: 짧게)


def _dir() -> Path:
    return Path(config.WIKI_DIR)


def _path(game_id: str, ext: str) -> Path:
    return _dir() / "games" / ("%s.%s" % (game_id, ext))


def _today(today: Optional[str]) -> str:
    return today or date.today().isoformat()


def _norm(s: str) -> str:
    return re.sub(r"[^\w]", "", s or "").lower()


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days


# ── 읽기 ──────────────────────────────────────────────────
def load(game_id: str) -> Optional[Dict]:
    p = _path(game_id, "json")
    if not p.exists():
        return None
    page = json.loads(p.read_text(encoding="utf-8"))
    page.setdefault("facts", [])  # 1단계에 만든 페이지
    page.setdefault("lessons", [])  # 3단계 전에 만든 페이지
    return page


def _blank(g: Dict) -> Dict:
    return {"game": {k: g.get(k) for k in ("game_id", "zh", "ko")}, "conclusions": [], "facts": [], "lessons": [], "videos": {}, "ingests": []}


def level(c: Dict) -> str:
    return "共性" if len(c["support"]) >= 2 else "单例"


def stale(c: Dict, today: Optional[str] = None) -> bool:
    return _days(c["last_confirmed"], _today(today)) > config.WIKI_STALE_DAYS


def existing_for_writer(game_id: str, today: Optional[str] = None) -> List[Dict]:
    """手册 작성 담당에게: 이미 쌓인 결론과 번호 (过期 포함 — 다시 확인되면 살아난다)."""
    page = load(game_id)
    return [{"id": c["id"], "topic": c["topic"], "statement_zh": c["statement_zh"], "level": level(c),
             "support": len(c["support"]), **({"stale": True} if stale(c, today) else {}),
             **({"alternatives": c["alternatives"]} if c.get("alternatives") else {})} for c in (page or {}).get("conclusions", [])]


def for_planner(game_id: str, today: Optional[str] = None, limit: Optional[int] = None) -> Optional[Dict]:
    """기획안 작성 담당에게: 过期 이 아닌 결론(共性 먼저, 근거 영상이 많은 순)과 업로드 복盘 경험."""
    page = load(game_id)
    if not page:
        return None
    live = [c for c in page["conclusions"] if not stale(c, today)]
    live.sort(key=lambda c: (level(c) != "共性", -len(c["support"]), TOPICS.index(c["topic"]) if c["topic"] in TOPICS else 9))
    return {"updated": page["updated"], "stale_days": config.WIKI_STALE_DAYS, "stale_count": len(page["conclusions"]) - len(live),
            "conclusions": [{"id": c["id"], "topic": c["topic"], "level": level(c), "statement_zh": c["statement_zh"],
                             "how_to_use_zh": c["how_to_use_zh"], "support": len(c["support"]), "last_confirmed": c["last_confirmed"],
                             "example_bvids": [s["bvid"] for s in c["support"][-3:]],
                             **({"alternatives(二选一，不要同时用)": c["alternatives"]} if c.get("alternatives") else {})}
                            for c in live[:limit or config.WIKI_PLANNER_LIMIT]],
            "lessons": [{"id": x["id"], "topic": x["topic"], "lesson_zh": x["lesson_zh"], "uploads": len(x["uploads"]),
                         "last_confirmed": x["last_confirmed"]}
                        for x in sorted(page["lessons"], key=lambda x: (-len(x["uploads"]), x["id"]))[:config.WIKI_PLANNER_LIMIT]]}


def ref_problems(text: str, game_id: str, today: Optional[str] = None) -> List[Dict]:
    """기획안에 적은 [做法#c003]·[经验#l001] 이 이 게임 wiki 에 있고 (做法 은) 过期 이 아닌지."""
    page = load(game_id) or {}
    by_id = {c["id"]: c for c in page.get("conclusions", [])}
    lessons = {x["id"] for x in page.get("lessons", [])}
    out, refs = [], list(dict.fromkeys(REF.findall(text or "")))
    for a in refs:  # 둘 중 하나인 做法 을 함께 쓰면 안 된다
        for b in (by_id.get(a) or {}).get("alternatives", []):
            if b in refs and a < b:
                out.append({"ref": "%s+%s" % (a, b), "problem": "[做法#%s] 和 [做法#%s] 是二选一的做法，只能用一个" % (a, b)})
    for ref in refs:
        c = by_id.get(ref)
        if not c:
            out.append({"ref": ref, "problem": "wiki 里没有这个做法编号"})
        elif stale(c, today):
            out.append({"ref": ref, "problem": "这个做法已经 %d 天没有被新视频证实（过期）" % _days(c["last_confirmed"], _today(today))})
    for ref in dict.fromkeys(LREF.findall(text or "")):
        if ref not in lessons:
            out.append({"ref": ref, "problem": "wiki 里没有这条复盘经验"})
    return out


# ── 쓰기 ──────────────────────────────────────────────────
def _new_id(page: Dict) -> str:
    n = max([int(c["id"][1:]) for c in page["conclusions"]] or [0]) + 1
    return "c%03d" % n


def _merge(page: Dict, new: Dict, seen: str, today: Optional[str], out: Dict) -> Optional[Dict]:
    """결론 하나를 페이지에 합치고 대상 결론을 돌려준다."""
    by_id = {c["id"]: c for c in page["conclusions"]}
    target, same = None, new.get("same_as")
    if same:
        c = by_id.get(same)
        if c and c["topic"] == new["topic"]:
            target = c
        else:
            out["ignored_same_as"].append({"same_as": same, "statement_zh": new["statement_zh"],
                                           "reason": "没有这个编号" if not c else "主题不同（%s ≠ %s）" % (c["topic"], new["topic"])})
    if not target:  # 글이 완전히 같으면 같은 결론
        target = next((c for c in page["conclusions"] if c["topic"] == new["topic"] and _norm(c["statement_zh"]) == _norm(new["statement_zh"])), None)
    if not target:
        target = {"id": _new_id(page), "topic": new["topic"], "statement_zh": new["statement_zh"],
                  "how_to_use_zh": new.get("how_to_use_zh") or "", "support": [], "first_seen": seen, "last_confirmed": seen}
        page["conclusions"].append(target)
        out["new"].append(target["id"])
    was_level, was_stale, had = level(target) if target["support"] else None, stale(target, today), {s["bvid"] for s in target["support"]}
    added = [b for b in new["support_bvids"] if b not in had]
    if added:
        target["support"] += [{"bvid": b, "seen": seen} for b in added]
        target["last_confirmed"] = max(target["last_confirmed"], seen)
        target["how_to_use_zh"] = target["how_to_use_zh"] or new.get("how_to_use_zh") or ""
        if target["id"] not in out["new"]:
            out["confirmed"].append(target["id"])
            if was_level == "单例" and level(target) == "共性":
                out["upgraded"].append(target["id"])
            if was_stale and not stale(target, today):
                out["revived"].append(target["id"])
    return target


def _link(page: Dict, a_id: str, b_id: str) -> Optional[str]:
    """두 결론을 '둘 중 하나' 로 묶는다. 문제가 있으면 이유."""
    by_id = {c["id"]: c for c in page["conclusions"]}
    a, b = by_id.get(a_id), by_id.get(b_id)
    if not a or not b:
        return "没有这个编号"
    if a_id == b_id:
        return "不能和自己二选一"
    if a["topic"] != b["topic"]:
        return "主题不同（%s ≠ %s）" % (a["topic"], b["topic"])
    if b_id in a.get("alternatives", []):
        return None
    a.setdefault("alternatives", []).append(b_id)
    b.setdefault("alternatives", []).append(a_id)
    return None


def ingest_playbook(pb: Dict, run_id: str = "", today: Optional[str] = None) -> Dict:
    """检查를 통과한 手册 결론을 그 게임 페이지에 합친다.

    결론이 없거나 표본이 부족해도, 이번 인기 영상 목록에 아직 있는 근거 영상이 있으면 그 결론의 '최근 확인' 을 새로 한다
    (그 做法 이 지금도 인기 영상에 있다는 뜻). 근거 영상 수는 늘리지 않는다.
    {game_id, new[], confirmed[], refreshed[], upgraded[], revived[], alternatives[], ignored_same_as[], ignored_links[], skipped}
    """
    g = pb["game"]
    out = {"game_id": g["game_id"], "new": [], "confirmed": [], "refreshed": [], "upgraded": [], "revived": [], "alternatives": [],
           "ignored_same_as": [], "ignored_links": [], "skipped": None}
    if g["game_id"].startswith(TEMP_PREFIX):
        out["skipped"] = "别名词典里没有的游戏不存（没有固定编号）"
        _log("%s｜%s｜没有写入：%s" % (_today(today), g["zh"], out["skipped"]))
        return out
    seen = pb["fetched_at"][:10]
    hot = [v["bvid"] for v in pb.get("videos", [])]
    titles = {v["bvid"]: {"title": v["title"], "author": v.get("author")} for v in pb.get("videos", [])}
    page = load(g["game_id"]) or _blank(g)
    if pb.get("no_new_videos"):
        out["skipped"] = "热门视频都拆过，这次没有重新归纳"
    elif not pb.get("enough"):
        out["skipped"] = "样本不足"
    elif not pb.get("conclusions"):
        out["skipped"] = "没有通过检查的结论"
    else:
        for new in pb["conclusions"]:
            target = _merge(page, new, seen, today, out)
            alt = (new.get("alternative_to") or "").strip()
            if alt:
                why = _link(page, target["id"], alt)
                (out["ignored_links"].append({"alternative_to": alt, "statement_zh": new["statement_zh"], "reason": why}) if why
                 else out["alternatives"].append([target["id"], alt]))
            for b in new["support_bvids"]:
                page["videos"].setdefault(b, dict(titles.get(b, {"title": "", "author": None}), first_seen=seen))
    touched = set(out["new"]) | set(out["confirmed"])
    for c in page["conclusions"]:  # 근거 영상이 지금도 인기 목록에 있다
        if c["id"] not in touched and set(hot) & {s["bvid"] for s in c["support"]} and c["last_confirmed"] < seen:
            was_stale = stale(c, today)
            c["last_confirmed"] = seen
            out["refreshed"].append(c["id"])
            if was_stale and not stale(c, today):
                out["revived"].append(c["id"])
    for b in hot:
        if b in page["videos"]:
            page["videos"][b]["last_seen"] = seen
    for k in ("confirmed", "upgraded", "revived"):
        out[k] = list(dict.fromkeys(out[k]))
    if out["new"] or out["confirmed"] or out["refreshed"] or out["alternatives"]:
        page["ingests"].append({"kind": "手册", "at": _today(today), "fetched_at": pb["fetched_at"], "run_id": run_id, "videos": len(hot),
                                "new": len(out["new"]), "confirmed": len(out["confirmed"]), "upgraded": len(out["upgraded"]),
                                "refreshed": len(out["refreshed"])})
        page["updated"] = _today(today)
        _save(page, today)
        _log("%s｜%s｜手册 %s（%s）：新增 %d，再次证实 %d（升为共性 %d，恢复 %d），依据视频仍在热门 %d%s%s" % (
            _today(today), g["zh"], pb["fetched_at"][:16], run_id or "-", len(out["new"]), len(out["confirmed"]), len(out["upgraded"]),
            len(out["revived"]), len(out["refreshed"]), "，二选一 %d 对" % len(out["alternatives"]) if out["alternatives"] else "",
            "，忽略编号 %d" % (len(out["ignored_same_as"]) + len(out["ignored_links"])) if out["ignored_same_as"] or out["ignored_links"] else ""))
    elif out["skipped"] in ("样本不足", "没有通过检查的结论"):
        _log("%s｜%s｜没有写入：%s" % (_today(today), g["zh"], out["skipped"]))
    else:
        out["skipped"] = out["skipped"] or "这些视频已经记过，没有新内容"  # 바뀐 것이 없으므로 log 에도 남기지 않는다
    return out


def link_alternatives(game_id: str, a: str, b: str, today: Optional[str] = None) -> Optional[str]:
    """사람이 두 做法 을 '둘 중 하나' 로 묶는다. 문제가 있으면 이유."""
    page = load(game_id)
    if not page:
        return "没有这个游戏的页面"
    why = _link(page, a, b)
    if why:
        return why
    page["updated"] = _today(today)
    _save(page, today)
    _log("%s｜%s｜人工标注：[做法#%s] 和 [做法#%s] 二选一" % (_today(today), page["game"]["zh"], a, b))
    return None


# ── 게임 사실 ────────────────────────────────────────────
def _url_key(u: str) -> str:
    return re.sub(r"^https?://", "", str(u or "").split("#")[0]).rstrip("/").lower()


def fact_stale(f: Dict, today: Optional[str] = None) -> bool:
    return _days(f["last_confirmed"], _today(today)) > config.WIKI_FACT_STALE_DAYS


def facts_for_researcher(game_id: str, today: Optional[str] = None, limit: Optional[int] = None) -> List[Dict]:
    """조사 담당에게: 过期 이 아닌 사실. 최근에 확인된 것부터."""
    fresh = [f for f in (load(game_id) or {}).get("facts", []) if not fact_stale(f, today)]
    fresh.sort(key=lambda f: f["last_confirmed"], reverse=True)
    return [{"wiki_id": f["id"], "claim_zh": f["claim_zh"], "title": f["title"], "url": f["url"], "last_confirmed": f["last_confirmed"]}
            for f in fresh[:limit or config.WIKI_RESEARCH_LIMIT]]


def get_fact(game_id: str, wiki_id: str, today: Optional[str] = None) -> Optional[Dict]:
    """过期 이 아닌 사실 하나."""
    f = next((x for x in (load(game_id) or {}).get("facts", []) if x["id"] == str(wiki_id or "").strip()), None)
    return f if f and not fact_stale(f, today) else None


def ingest_facts(game: Dict, facts: List[Dict], run_id: str = "", today: Optional[str] = None) -> Dict:
    """원문 대조를 통과한 사실을 쌓는다. wiki 에서 가져다 쓴 것(wiki_id)은 넣지 않는다. {game_id, new[], confirmed[], skipped}"""
    out = {"game_id": game["game_id"], "new": [], "confirmed": [], "skipped": None}
    facts = [f for f in facts if not f.get("wiki_id")]
    if game["game_id"].startswith(TEMP_PREFIX):
        out["skipped"] = "别名词典里没有的游戏不存（没有固定编号）"
    elif not facts:
        out["skipped"] = "没有新查到的事实"
    if out["skipped"]:
        return out
    day = _today(today)
    page = load(game["game_id"]) or _blank(game)
    have = {(_url_key(f["url"]), _norm(f["quote"])): f for f in page["facts"]}
    for f in facts:
        quote = str(f["quote"]).strip()
        quote = quote if len(quote) <= MAX_QUOTE else quote[:MAX_QUOTE] + "…"
        old = have.get((_url_key(f["url"]), _norm(quote)))
        if old:
            if old["last_confirmed"] < day:
                old["last_confirmed"] = day
                out["confirmed"].append(old["id"])
            continue
        n = max([int(x["id"][1:]) for x in page["facts"]] or [0]) + 1
        new = {"id": "f%03d" % n, "claim_zh": f["claim_zh"].strip(), "quote": quote, "url": f["url"], "title": f.get("title") or "",
               "first_seen": day, "last_confirmed": day}
        page["facts"].append(new)
        have[(_url_key(new["url"]), _norm(quote))] = new
        out["new"].append(new["id"])
    if not (out["new"] or out["confirmed"]):
        out["skipped"] = "这些事实今天已经记过"
        return out
    page["ingests"].append({"kind": "事实", "at": day, "run_id": run_id, "new": len(out["new"]), "confirmed": len(out["confirmed"])})
    page["updated"] = day
    _save(page, today)
    _log("%s｜%s｜游戏事实（%s）：新增 %d，再次核对 %d" % (day, game["zh"], run_id or "-", len(out["new"]), len(out["confirmed"])))
    return out


def _save(page: Dict, today: Optional[str]) -> None:
    p = _path(page["game"]["game_id"], "json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(page, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _path(page["game"]["game_id"], "md").write_text(to_markdown(page, today), encoding="utf-8")
    rebuild_index(today)


def _log(line: str) -> None:
    p = _dir() / "log.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text("# Wiki 记录\n\n每次写入或检查都在这里加一行（程序自动写）。\n\n", encoding="utf-8")
    with p.open("a", encoding="utf-8") as f:
        f.write("- %s\n" % line)


# ── 페이지 ────────────────────────────────────────────────
def _vlink(b: str) -> str:
    return "[%s](https://www.bilibili.com/video/%s/)" % (b, b)


def to_markdown(page: Dict, today: Optional[str] = None) -> str:
    g, cs = page["game"], page["conclusions"]
    n_common = sum(level(c) == "共性" and not stale(c, today) for c in cs)
    out = ["# %s" % g["zh"], "",
           "程序从每次「视频拆解」和「资料调查」通过检查的结果里累积生成，请不要手改（改 `%s.json` 也会被下次写入覆盖）。" % g["game_id"], "",
           "## 做法共性", "",
           "结论是热门视频里常见的做法，不代表这样做一定会火。≥2 条视频支持为共性，1 条为单例，"
           "%d 天没有被新视频证实为过期。" % config.WIKI_STALE_DAYS, "",
           "更新 %s｜共性 %d｜单例 %d｜过期 %d｜累计 %d 条视频" % (
               page.get("updated", "-"), n_common, sum(level(c) == "单例" and not stale(c, today) for c in cs),
               sum(stale(c, today) for c in cs), len(page["videos"])), ""]
    for t in TOPICS + sorted({c["topic"] for c in cs} - set(TOPICS)):
        group = sorted([c for c in cs if c["topic"] == t], key=lambda c: (stale(c, today), -len(c["support"])))
        if not group:
            continue
        out += ["### %s" % t, ""]
        for c in group:
            tag = "过期" if stale(c, today) else level(c)
            out.append("- **[做法#%s]｜%s｜%d 条视频** %s" % (c["id"], tag, len(c["support"]), c["statement_zh"]))
            if c["how_to_use_zh"]:
                out.append("  怎么用：%s" % c["how_to_use_zh"])
            if c.get("alternatives"):
                out.append("  另一种做法：%s（二选一）" % "、".join("[做法#%s]" % x for x in c["alternatives"]))
            out.append("  首次 %s，最近证实 %s；依据：%s" % (c["first_seen"], c["last_confirmed"], "、".join(_vlink(s["bvid"]) for s in c["support"])))
        out.append("")
    if not cs:
        out += ["（还没有）", ""]
    fs = page.get("facts", [])
    out += ["## 游戏事实", "",
            "资料调查读过的网页里核对过原文的事实。%d 天没有再次核对为过期，资料调查会重新去查。" % config.WIKI_FACT_STALE_DAYS, ""]
    for f in sorted(fs, key=lambda f: (fact_stale(f, today), f["id"])):
        out.append("- **[事实#%s]%s** %s  \n  原文「%s」——[%s](%s)，首次 %s，最近核对 %s" % (
            f["id"], "｜过期" if fact_stale(f, today) else "", f["claim_zh"], f["quote"], f["title"] or f["url"], f["url"],
            f["first_seen"], f["last_confirmed"]))
    out += ([] if fs else ["（还没有）"]) + [""]
    ls = page.get("lessons", [])
    out += ["## 上传复盘经验", "",
            "按策划案拍好、上传后，从自己视频的真实反应里总结的经验（6 成果记录）。只说明这几条视频的情况，不预测以后。", ""]
    for x in sorted(ls, key=lambda x: (-len(x["uploads"]), x["id"])):
        out.append("- **[经验#%s]｜%s｜%d 条上传** %s  \n  依据：%s；首次 %s，最近证实 %s" % (
            x["id"], x["topic"], len(x["uploads"]), x["lesson_zh"],
            "、".join("%s（策划案 %s）" % (_vlink(u["bvid"]), u.get("plan_id") or "-") for u in x["uploads"]),
            x["first_seen"], x["last_confirmed"]))
    out += ([] if ls else ["（还没有）"]) + [""]
    out += ["## 依据视频", ""] + ["- %s %s%s（%s 首次记录）" % (_vlink(b), v["title"], " · %s" % v["author"] if v.get("author") else "", v["first_seen"])
                                for b, v in sorted(page["videos"].items(), key=lambda kv: kv[1]["first_seen"])]
    out += ["", "## 写入记录", ""] + [
        "- %s｜手册 %s｜%d 条视频｜新增 %d，再次证实 %d，升为共性 %d，依据视频仍在热门 %d" % (
            i["at"], i["fetched_at"][:16], i["videos"], i["new"], i["confirmed"], i["upgraded"], i.get("refreshed", 0))
        if i.get("kind", "手册") == "手册" else "- %s｜%s｜新增 %d，再次%s %d" % (
            i["at"], "游戏事实" if i["kind"] == "事实" else "上传复盘", i["new"], "核对" if i["kind"] == "事实" else "证实", i["confirmed"])
        for i in page["ingests"]]
    return "\n".join(out) + "\n"


def rebuild_pages(today: Optional[str] = None) -> int:
    """json 에서 모든 페이지와 목차를 다시 만든다(내용은 바꾸지 않는다. 过期 표시와 페이지 형식만 새로)."""
    n = 0
    for p in sorted((_dir() / "games").glob("*.json")):
        page = load(p.stem)
        p.with_suffix(".md").write_text(to_markdown(page, today), encoding="utf-8")
        n += 1
    if n:
        rebuild_index(today)
    return n


def rebuild_index(today: Optional[str] = None) -> None:
    rows = []
    for p in sorted((_dir() / "games").glob("*.json")):
        page = json.loads(p.read_text(encoding="utf-8"))
        cs = page["conclusions"]
        fs = page.get("facts", [])
        rows.append("| [%s](games/%s.md) | %d | %d | %d | %d | %d | %d | %s |" % (
            page["game"]["zh"], page["game"]["game_id"], sum(level(c) == "共性" and not stale(c, today) for c in cs),
            sum(level(c) == "单例" and not stale(c, today) for c in cs), sum(stale(c, today) for c in cs), len(page["videos"]),
            sum(not fact_stale(f, today) for f in fs), len(page.get("lessons", [])), page.get("updated", "-")))
    text = ["# 长期记忆 Wiki", "",
            "智能体跨次运行积累的知识。现在有：各游戏热门视频的做法共性（来自 8 视频拆解）、核对过原文的游戏事实（来自 5 资料调查）、"
            "上传后的复盘经验（来自 6 成果记录），以及所有游戏共用的[编辑规范](editorial.md)（人工审批时打回的意见归纳）。",
            "页面由程序生成，规则见 [README.md](README.md)，写入记录见 [log.md](log.md)。", "",
            "| 游戏 | 共性 | 单例 | 过期做法 | 依据视频 | 有效事实 | 复盘经验 | 更新 |", "|---|---|---|---|---|---|---|---|"] + rows
    (_dir() / "index.md").write_text("\n".join(text) + "\n", encoding="utf-8")

