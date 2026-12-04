"""LLM Wiki 검사 (코드만, LLM 없음): data/wiki 가 규칙대로인지 확인한다. 고치지는 않는다.

  python main.py wiki --lint      (오류가 있으면 종료 코드 1 → 커밋 전에, 테스트에서 돌린다)

오류(error): 규칙을 어긴 것. 번호 중복·없는 번호 참조·근거 없는 결론·짝이 안 맞는 二选一·긴 인용·저장하면 안 되는 필드
            (숫자·의견 원문·승인자·자막)·예측 표현·날짜 순서.
경고(warning): 지금은 괜찮지만 볼 것. 过期 결론·사실, 어느 결론에도 쓰이지 않는 영상, json 과 다른 페이지(--rebuild 로 해결).
"""
import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import config
from . import plan_rules, wiki, wiki_review
from .playbook import TOPICS

# 저장하면 안 되는 필드 (숫자는 DB 몫, 의견 원문·승인자·자막은 공개 저장소에 두지 않는다)
FORBIDDEN_KEYS = {"metrics", "view", "views", "like", "coin", "favorite", "reply", "danmaku", "comment", "comments", "reviewer",
                  "subtitle", "subtitles", "transcript", "form_url"}
ID = {"conclusions": re.compile(r"^c\d{3,}$"), "facts": re.compile(r"^f\d{3,}$"), "lessons": re.compile(r"^l\d{3,}$"),
      "rules": re.compile(r"^r\d{3,}$")}


def _date_ok(s: Any) -> bool:
    try:
        date.fromisoformat(str(s)[:10])
        return True
    except ValueError:
        return False


def _keys(obj: Any, path: str = ""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path + k, k
            yield from _keys(v, path + k + ".")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _keys(v, "%s%d." % (path, i))


class _Report:
    def __init__(self):
        self.errors: List[str] = []
        self.warnings: List[str] = []

    def err(self, where: str, msg: str) -> None:
        self.errors.append("%s：%s" % (where, msg))

    def warn(self, where: str, msg: str) -> None:
        self.warnings.append("%s：%s" % (where, msg))


def _ids(rep: _Report, where: str, kind: str, items: List[Dict]) -> Dict[str, Dict]:
    seen: Dict[str, Dict] = {}
    for x in items:
        i = str(x.get("id"))
        if not ID[kind].match(i):
            rep.err(where, "编号格式不对：%s" % i)
        if i in seen:
            rep.err(where, "编号重复：%s" % i)
        seen[i] = x
    return seen


def _dates(rep: _Report, where: str, first: Any, last: Any) -> None:
    if not (_date_ok(first) and _date_ok(last)):
        rep.err(where, "日期格式不对（%s / %s）" % (first, last))
    elif str(first)[:10] > str(last)[:10]:
        rep.err(where, "首次日期晚于最近日期（%s > %s）" % (first, last))


def _no_prediction(rep: _Report, where: str, text: str) -> None:
    hit = plan_rules.find_prediction_phrases(text or "")
    if hit:
        rep.err(where, "出现了播放量预测：%s" % "、".join(hit))


def _page(rep: _Report, p: Path, today: str) -> Optional[Dict]:
    name = "games/%s" % p.name
    try:
        page = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        rep.err(name, "json 读不出来（%s）" % exc)
        return None
    for path, k in _keys(page):
        if k in FORBIDDEN_KEYS:
            rep.err(name, "不该存的字段：%s" % path)
    gid = (page.get("game") or {}).get("game_id")
    if gid != p.stem:
        rep.err(name, "文件名和 game_id 不一致（%s）" % gid)
    videos = page.get("videos") or {}
    cs = _ids(rep, name, "conclusions", page.get("conclusions") or [])
    used = set()
    for cid, c in cs.items():
        w = "%s [做法#%s]" % (name, cid)
        if c.get("topic") not in TOPICS:
            rep.err(w, "主题不对：%s" % c.get("topic"))
        if not (c.get("statement_zh") or "").strip():
            rep.err(w, "结论是空的")
        _no_prediction(rep, w, c.get("statement_zh", "") + c.get("how_to_use_zh", ""))
        sup = [s.get("bvid") for s in c.get("support") or []]
        if not sup:
            rep.err(w, "没有依据视频")
        if len(sup) != len(set(sup)):
            rep.err(w, "同一条视频算了两次")
        for b in sup:
            if b not in videos:
                rep.err(w, "依据视频不在「依据视频」里：%s" % b)
        used |= set(sup)
        _dates(rep, w, c.get("first_seen"), c.get("last_confirmed"))
        for a in c.get("alternatives") or []:
            o = cs.get(a)
            if not o:
                rep.err(w, "二选一的另一条不存在：%s" % a)
            elif a == cid:
                rep.err(w, "和自己二选一")
            elif o.get("topic") != c.get("topic"):
                rep.err(w, "二选一的两条主题不同：%s" % a)
            elif cid not in (o.get("alternatives") or []):
                rep.err(w, "二选一只标了一边：%s" % a)
    for b in sorted(set(videos) - used):
        rep.warn(name, "视频 %s 没有被任何结论用到" % b)
    n_stale = sum(1 for c in cs.values() if _date_ok(c.get("last_confirmed")) and wiki.stale(c, today))
    if n_stale:
        rep.warn(name, "%d 条做法已过期（%d 天没有被新视频证实），策划案不会用到" % (n_stale, config.WIKI_STALE_DAYS))
    fs = _ids(rep, name, "facts", page.get("facts") or [])
    for fid, f in fs.items():
        w = "%s [事实#%s]" % (name, fid)
        if len(str(f.get("quote") or "")) > wiki.MAX_QUOTE + 1:
            rep.err(w, "原文超过 %d 字" % wiki.MAX_QUOTE)
        if not str(f.get("quote") or "").strip() or not (f.get("claim_zh") or "").strip():
            rep.err(w, "事实或原文是空的")
        if not re.match(r"^https?://", str(f.get("url") or "")):
            rep.err(w, "出处不是网址")
        _dates(rep, w, f.get("first_seen"), f.get("last_confirmed"))
    n_stale = sum(1 for f in fs.values() if _date_ok(f.get("last_confirmed")) and wiki.fact_stale(f, today))
    if n_stale:
        rep.warn(name, "%d 条事实已过期（%d 天没有再次核对），资料调查会重新去查" % (n_stale, config.WIKI_FACT_STALE_DAYS))
    for lid, x in _ids(rep, name, "lessons", page.get("lessons") or []).items():
        w = "%s [经验#%s]" % (name, lid)
        if x.get("topic") not in TOPICS:
            rep.err(w, "主题不对：%s" % x.get("topic"))
        ups = [u.get("bvid") for u in x.get("uploads") or []]
        if not ups:
            rep.err(w, "没有依据上传")
        if len(ups) != len(set(ups)):
            rep.err(w, "同一个上传算了两次")
        _no_prediction(rep, w, x.get("lesson_zh", ""))
        _dates(rep, w, x.get("first_seen"), x.get("last_confirmed"))
    return page


def _editorial(rep: _Report, games: set) -> None:
    p = wiki_review._epath("json")
    if not p.exists():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        rep.err("editorial.json", "json 读不出来（%s）" % exc)
        return
    for path, k in _keys(data):
        if k in FORBIDDEN_KEYS:
            rep.err("editorial.json", "不该存的字段：%s" % path)
    done = data.get("done_reviews") or []
    if len(done) != len(set(done)):
        rep.err("editorial.json", "处理过的意见有重复")
    for rid, r in _ids(rep, "editorial.json", "rules", data.get("rules") or []).items():
        w = "editorial.json [规范#%s]" % rid
        text = (r.get("rule_zh") or "").strip()
        if not text or len(text) > wiki_review.MAX_RULE:
            rep.err(w, "规范是空的或超过 %d 字" % wiki_review.MAX_RULE)
        _no_prediction(rep, w, text)
        if r.get("scope") != "all" and r.get("scope") not in games:
            rep.err(w, "适用范围不是 all 也不是已有的游戏：%s" % r.get("scope"))
        src = [s.get("review_id") for s in r.get("sources") or []]
        if not src:
            rep.err(w, "没有来自哪条意见")
        for s in src:
            if s not in done:
                rep.err(w, "来源意见不在处理记录里：%s" % s)
        _dates(rep, w, r.get("first_seen"), r.get("last_seen"))


def lint(today: Optional[str] = None) -> Dict:
    """{ok, errors[], warnings[], games, conclusions, facts, lessons, rules}"""
    day = wiki._today(today)
    rep, root = _Report(), Path(config.WIKI_DIR)
    pages = {}
    for p in sorted((root / "games").glob("*.json")):
        page = _page(rep, p, day)
        if page is not None:
            pages[p.stem] = page
            md = p.with_suffix(".md")
            if not md.exists() or md.read_text(encoding="utf-8") != wiki.to_markdown(wiki.load(p.stem), day):
                rep.warn("games/%s.md" % p.stem, "和 json 不一致（python main.py wiki --rebuild）")
    _editorial(rep, set(pages))
    if pages and not (root / "index.md").exists():
        rep.err("index.md", "没有目录页（python main.py wiki --rebuild）")
    elif pages:
        rows = (root / "index.md").read_text(encoding="utf-8")
        for gid in pages:
            if "(games/%s.md)" % gid not in rows:
                rep.warn("index.md", "目录里没有 %s（python main.py wiki --rebuild）" % gid)
    rules = wiki_review.load_editorial()["rules"] if wiki_review._epath("json").exists() and not any(
        e.startswith("editorial.json：json") for e in rep.errors) else []
    return {"ok": not rep.errors, "errors": rep.errors, "warnings": rep.warnings, "games": len(pages),
            "conclusions": sum(len(p.get("conclusions") or []) for p in pages.values()),
            "facts": sum(len(p.get("facts") or []) for p in pages.values()),
            "lessons": sum(len(p.get("lessons") or []) for p in pages.values()), "rules": len(rules)}
