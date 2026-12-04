"""「游戏做法手册」: 영상별 해부 결과를 게임 하나의 작법으로 모은다.

숫자(길이·반응률·제목 기호 비율·개수)는 여기서 계산하고, 문장(무엇이 공통인가)은 8 해부 에이전트가 쓴다.
문장마다 근거 영상이 있어야 하고, 근거가 2개 미만이면 '单例' 로 표시한다.
"""
import json
import re
from collections import Counter
from statistics import median, quantiles
from typing import Dict, List, Optional

from . import metrics, plan_rules

TOPICS = ["选题", "开场", "结构节奏", "互动", "标题", "封面"]
MIN_SUPPORT = 2
TIER_ZH = {"A": "有字幕", "B": "无字幕"}


def _q(xs: List[float], nd: int = 0) -> Optional[Dict]:
    if not xs:
        return None
    q = quantiles(xs, n=4, method="inclusive") if len(xs) > 1 else [xs[0]] * 3
    r = [round(x, nd) if nd else int(round(x)) for x in q]
    return {"p25": r[0], "median": r[1], "p75": r[2]}


def stats(videos: List[Dict], dissections: List[Dict]) -> Dict:
    """videos: 상세(통계 포함), dissections: 같은 영상의 해부 결과."""
    titles = [v["title"] for v in videos]
    n = len(videos)
    share = lambda f: round(sum(1 for t in titles if f(t)) / n, 2) if n else None  # noqa: E731
    first = [min(p["at"] for p in d["interaction_points"]) for d in dissections if d["interaction_points"]]
    return {
        "videos": n, "tiers": dict(Counter(d["tier"] for d in dissections)),
        "duration_sec": _q([v["duration_sec"] for v in videos if v["duration_sec"]]),
        "duration_buckets": metrics.duration_and_type_distribution(videos)["duration_buckets"] if n else [],
        "engagement_rate_pct": _q([100 * metrics.engagement(v)["engagement_rate"] for v in videos], 2),
        "danmaku_per_1k_view": _q([1000 * v["danmaku"] / v["view"] for v in videos if v["view"]], 2),
        "title_len": _q([len(t) for t in titles]),
        "title_share": {"【】": share(lambda t: "【" in t), "《》": share(lambda t: "《" in t),
                        "数字": share(lambda t: bool(re.search(r"\d", t))), "问号": share(lambda t: bool(re.search(r"[？?]", t)))},
        "in_official_activity": sum(1 for v in videos if v.get("mission_id")),
        "video_kinds": dict(Counter(d["video_kind"] for d in dissections).most_common()),
        "hook_types": dict(Counter(d["hook"]["type"] for d in dissections if d.get("hook")).most_common()),
        "videos_with_interaction": len(first),
        "first_interaction_sec": _q(first) if len(first) >= 3 else None,  # 1~2개로 중앙값을 말하지 않는다
    }


_NUM = re.compile(r"\d+(?:\.\d+)?")


def check_conclusions(items: List[Dict], bvids: List[str], source_text: str) -> Dict:
    """결론마다 근거 영상·숫자·예측 표현을 확인한다. {kept[], dropped[]}"""
    known, nums = set(bvids), set(_NUM.findall(source_text))
    kept, dropped = [], []
    for it in items:
        st = (it.get("statement_zh") or "").strip()
        sup = [b for b in dict.fromkeys(it.get("support_bvids") or []) if b in known]
        bad = [x for x in _NUM.findall(st) if x not in nums]
        why = ("没有依据视频" if not sup else "空内容" if not st else
               "出现了数据里没有的数字：%s" % "、".join(bad) if bad else
               "出现了播放量预测" if plan_rules.find_prediction_phrases(st) else None)
        if why:
            dropped.append({"statement_zh": st, "reason": why})
        else:
            kept.append({"topic": it.get("topic"), "statement_zh": st, "how_to_use_zh": (it.get("how_to_use_zh") or "").strip(),
                         "support_bvids": sup, "level": "共性" if len(sup) >= MIN_SUPPORT else "单例",
                         **{k: it[k].strip() for k in ("same_as", "alternative_to") if isinstance(it.get(k), str) and it[k].strip()}})
    kept.sort(key=lambda k: (TOPICS.index(k["topic"]) if k["topic"] in TOPICS else 9, -len(k["support_bvids"])))
    return {"kept": kept, "dropped": dropped}


def compact(d: Dict) -> Dict:
    """요약 LLM·기획안에 넘길 만큼만."""
    return {k: d[k] for k in ("bvid", "title", "tier", "video_kind", "hook", "segments", "interaction_points", "title_pattern_zh",
                              "cover_notes_zh", "why_it_works") if k in d}


def _t(sec: float) -> str:
    return "%d:%02d" % (int(sec) // 60, int(sec) % 60)


def to_markdown(pb: Dict) -> str:
    g, s = pb["game"], pb["stats"]
    q = lambda x, u="": "—" if not x else "%s（中间一半 %s–%s）%s" % (x["median"], x["p25"], x["p75"], u)  # noqa: E731
    link = lambda b: "[%s](https://www.bilibili.com/video/%s/)" % (b, b)  # noqa: E731
    out = ["# %s · 做法手册" % g["zh"], "",
           "抓取时间 %s｜近 %d 天｜搜索到 %d 条，剖析 %d 条%s" % (
               pb["fetched_at"], pb["days"], pb["searched"], s["videos"], "" if pb["enough"] else "｜**样本不足，仅供参考**"), "",
           "数字由程序计算，结论由 AI 归纳；每条结论后面是依据视频。历史数据，不代表以后的播放量。", "",
           "## 数字", "", "| 项目 | 中位数 |", "|---|---|",
           "| 时长（秒） | %s |" % q(s["duration_sec"]), "| 互动率 %% | %s |" % q(s["engagement_rate_pct"]),
           "| 每千次播放弹幕数 | %s |" % q(s["danmaku_per_1k_view"]), "| 标题字数 | %s |" % q(s["title_len"]),
           "| 首个互动点（秒，%d 条有） | %s |" % (s["videos_with_interaction"], q(s["first_interaction_sec"])), "",
           "- 标题里有：%s" % "、".join("%s %d%%" % (k, round(100 * v)) for k, v in s["title_share"].items() if v is not None),
           "- 参加官方活动：%d / %d" % (s["in_official_activity"], s["videos"]),
           "- 类型：%s" % "、".join("%s %d" % kv for kv in s["video_kinds"].items()),
           "- 开场方式：%s" % "、".join("%s %d" % kv for kv in s["hook_types"].items()),
           "- 依据档次：%s" % "、".join("%s %d" % (TIER_ZH[k], v) for k, v in s["tiers"].items()), "", "## 结论", ""]
    for c in pb["conclusions"]:
        out.append("- **%s｜%s** %s%s  \n  依据：%s" % (c["topic"], c["level"], c["statement_zh"],
                                                    ("  \n  怎么用：" + c["how_to_use_zh"]) if c["how_to_use_zh"] else "",
                                                    "、".join(link(b) for b in c["support_bvids"])))
    if not pb["conclusions"]:
        out.append("（没有通过检查的结论）")
    out += ["", "## 逐条剖析", ""]
    for d in pb["videos"]:
        v = d["metrics"]
        out += ["### %s" % d["title"], "", "%s｜%s｜%s｜%s｜播放 %d｜互动率 %.2f%%" % (
            link(d["bvid"]), d["author"], _t(v["duration_sec"]), TIER_ZH[d["tier"]], v["view"], v["engagement_rate_pct"]), ""]
        if d.get("hook"):
            out.append("- 开场：%s，%s" % (d["hook"]["type"], d["hook"]["what_zh"]))
        out += ["- %s–%s %s：%s%s" % (_t(x["start"]), _t(x["end"]), x["role"], x["what_zh"], "（原话「%s」）" % x["quote_zh"] if x.get("quote_zh") else "")
                for x in d["segments"]]
        out += ["- 互动 %s：%s「%s」" % (_t(x["at"]), x["kind"], x["quote_zh"]) for x in d["interaction_points"]]
        out += ["- 标题：%s" % d["title_pattern_zh"], "- 封面：%s" % d["cover_notes_zh"]]
        out += ["- 为什么有效：%s（依据：%s）" % (x["claim_zh"], x["basis"]) for x in d["why_it_works"]] + [""]
    if pb["skipped"]:
        out += ["## 没有采用的视频", ""] + ["- %s %s：%s" % (link(x["bvid"]), x["title"], x["reason"]) for x in pb["skipped"]]
    return "\n".join(out) + "\n"


# ── 사용자에게 보여 주는 한 화면 요약 (LLM 없음) ──────────────
SUMMARY_TIPS = 4
SUMMARY_VIDEOS = 3


def _first(text: str) -> str:
    """첫 문장만. 문장 중간에서 자르지 않는다."""
    return re.split(r"(?<=[。！？])", (text or "").strip())[0].strip()


def summary(pb: Dict) -> Dict:
    """手册에서 고른 것만: 숫자 3개, 바로 따라 할 수 있는 做法 최대 4개(주제마다 하나), 참고 영상 3개.

    근거 영상이 많은 共性 부터 고르고, 共性 이 3개보다 적을 때만 单例 로 채운다.
    """
    best: List[Dict] = []
    for level in ("共性", "单例"):
        if level == "单例" and len(best) >= 3:
            break
        pool = [c for c in pb["conclusions"] if c["level"] == level and c["topic"] not in {b["topic"] for b in best}]
        for c in sorted(pool, key=lambda c: -len(c["support_bvids"])):
            if c["topic"] not in {b["topic"] for b in best} and len(best) < SUMMARY_TIPS:
                best.append(c)
    best.sort(key=lambda c: TOPICS.index(c["topic"]) if c["topic"] in TOPICS else 9)
    by_id = {v["bvid"]: v for v in pb["videos"]}
    cited = Counter(b for c in best for b in c["support_bvids"] if b in by_id)
    refs, authors = [], set()
    for b in sorted(cited, key=lambda b: (-cited[b], -by_id[b]["metrics"]["view"])):  # 같은 UP 주는 하나만
        if by_id[b]["author"] not in authors and len(refs) < SUMMARY_VIDEOS:
            refs.append(b)
            authors.add(by_id[b]["author"])
    s = pb["stats"]
    return {"game": pb["game"], "fetched_at": pb["fetched_at"], "days": pb["days"], "videos": s["videos"], "enough": pb["enough"],
            "duration_median_sec": (s["duration_sec"] or {}).get("median"),
            "engagement_median_pct": (s["engagement_rate_pct"] or {}).get("median"), "in_official_activity": s["in_official_activity"],
            "tips": [{"topic": c["topic"], "level": c["level"], "tip_zh": _first(c["how_to_use_zh"] or c["statement_zh"]),
                      "support": len(c["support_bvids"])} for c in best],
            "references": [{"bvid": b, "title": by_id[b]["title"], "author": by_id[b]["author"], "view": by_id[b]["metrics"]["view"]}
                           for b in refs]}


def summary_markdown(sm: Dict) -> str:
    d = sm["duration_median_sec"]
    out = ["**%s：最近 %d 天热门视频怎么做**（%s 抓取，剖析 %d 条）" % (sm["game"]["zh"], sm["days"], sm["fetched_at"][:10], sm["videos"]), ""]
    if not sm["enough"]:
        out += ["⚠️ 样本不足，仅供参考", ""]
    out += ["时长中位数 %s｜互动率中位数 %s｜%d/%d 条参加官方活动" % (
        "—" if d is None else ("%d 分 %d 秒" % (d // 60, d % 60) if d >= 60 else "%d 秒" % d),
        "—" if sm["engagement_median_pct"] is None else "%.1f%%" % sm["engagement_median_pct"], sm["in_official_activity"], sm["videos"]), ""]
    out += ["%d. **%s**：%s%s" % (i, t["topic"], t["tip_zh"], "（只有 1 条视频这样做）" if t["level"] == "单例" else "")
            for i, t in enumerate(sm["tips"], 1)] or ["（没有通过检查的结论）"]
    if sm["references"]:
        out += ["", "参考视频："] + ["- [%s](https://www.bilibili.com/video/%s/) · %s · 播放 %.0f 万" % (
            re.sub(r"[\[\]]", "", r["title"]), r["bvid"], r["author"], r["view"] / 10000) for r in sm["references"]]
    return "\n".join(out + ["", "数字由程序计算，做法由 AI 从过去的视频归纳，不代表以后的播放量。"]) + "\n"


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False)
