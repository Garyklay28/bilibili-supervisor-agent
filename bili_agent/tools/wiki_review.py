"""LLM Wiki 3단계 · 사람 쪽에서 온 지식 (코드만. 요약은 LLM 이 하고 여기서는 검사·저장만 한다)

  편집 규범 : 기획안 승인에서 사람이 남긴 의견(打回·放弃·批准 附言) → 짧은 규범.  data/wiki/editorial.json / .md
              요약은 7 사람 승인이 판정을 마친 뒤 LLM(effort low) 1회. 모든 게임 또는 그 게임에만 적용.
  복盘 경험 : 기획안대로 올린 영상의 실제 반응(6 성과 기록) → 그 게임 페이지의 「上传复盘经验」
              요약은 6 성과 기록(LLM)이 제출할 때 함께 낸다(추가 호출 없음).

규칙
- 의견 원문과 승인자 이름은 저장하지 않는다(공개 저장소). 근거로는 review_id·날짜·게임·판정만 남긴다.
- 이번에 받은 의견 하나하나가 규범의 근거가 되었거나, 이유를 달고 건너뛰었는지 코드가 확인한다(빠뜨림 없음).
  처리한 의견(review_id)은 기록해 두고 다시 처리하지 않는다.
- 같은 규범인지는 LLM 이 same_as 로 기존 번호를 대고, 코드가 번호를 확인해 합친다. 기존 규범의 글은 고치지 않는다.
- 규범은 사람이 내릴 수 있다(main.py wiki --retire-rule r003). 내린 규범은 기획안에 주지 않는다.
- 복盘 경험은 성과 기록이 있는 등록 업로드만 근거로 받는다. 한 경험의 근거는 한 게임. 숫자는 성과 데이터에 있는 것만,
  조회수 예측 표현은 받지 않는다. 같은 업로드는 두 번 세지 않는다.
"""
import json
from pathlib import Path
from typing import Dict, List, Optional

from .. import config
from . import plan_rules, wiki
from .playbook import _NUM, TOPICS

MAX_RULE = 120
ACTION_ZH = {"rewrite": "打回重写", "stop": "放弃", "approve": "批准时附言"}
SCOPE_ZH = {"all": "所有游戏"}


# ── 편집 규범 ────────────────────────────────────────────
def _epath(ext: str) -> Path:
    return Path(config.WIKI_DIR) / ("editorial.%s" % ext)


def load_editorial() -> Dict:
    p = _epath("json")
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"rules": [], "done_reviews": [], "updated": None}


def _active(r: Dict) -> bool:
    return not r.get("retired")


def existing_rules() -> List[Dict]:
    """요약 담당에게: 지금 쓰는 규범과 번호."""
    return [{"id": r["id"], "rule_zh": r["rule_zh"], "scope": r["scope"], "times": len(r["sources"])}
            for r in load_editorial()["rules"] if _active(r)]


def editorial_for(game_id: Optional[str], limit: Optional[int] = None) -> List[Dict]:
    """기획안 작성·评审 담당에게: 이 게임에 쓰는 규범. 여러 번 나온 것 먼저."""
    rules = [r for r in load_editorial()["rules"] if _active(r) and r["scope"] in ("all", game_id)]
    rules.sort(key=lambda r: (-len(r["sources"]), r["id"]))
    return [{"id": r["id"], "rule_zh": r["rule_zh"], "scope": SCOPE_ZH.get(r["scope"], "只限这个游戏"), "times": len(r["sources"])}
            for r in rules[:limit or config.WIKI_RULES_LIMIT]]


def pending_comments(reviews: List[Dict]) -> List[Dict]:
    """판정이 끝난 기획안 승인 중 의견이 있고 아직 규범으로 정리하지 않은 것. 짧은 번호(k1…)를 붙인다."""
    done = set(load_editorial()["done_reviews"])
    rows = [r for r in reviews if r.get("stage") == "plan" and r.get("status") == "decided" and (r.get("comment") or "").strip()
            and r["review_id"] not in done]
    return [{"key": "k%d" % i, "review_id": r["review_id"], "decision": ACTION_ZH.get(r.get("action"), r.get("action")),
             "round": r.get("round"), "comment": r["comment"].strip(), "decided_at": (r.get("decided_at") or "")[:10]}
            for i, r in enumerate(rows, 1)]


def editorial_problems(inp: Dict, keys: List[str]) -> Optional[str]:
    """요약 제출 검사. 문제가 있으면 이유(제출 거부 → 고쳐 다시 낸다)."""
    ids, have = set(keys), {r["id"] for r in load_editorial()["rules"] if _active(r)}
    used, probs = set(), []
    for i, r in enumerate(inp.get("rules") or [], 1):
        src = [k for k in r.get("from_keys") or []]
        bad = [k for k in src if k not in ids]
        text = (r.get("rule_zh") or "").strip()
        if not src:
            probs.append("第 %d 条规范没有写来自哪条意见（from_keys）" % i)
        if bad:
            probs.append("第 %d 条规范的意见编号不存在：%s" % (i, "、".join(bad)))
        if not text:
            probs.append("第 %d 条规范是空的" % i)
        elif len(text) > MAX_RULE:
            probs.append("第 %d 条规范太长（%d 字，最多 %d 字）" % (i, len(text), MAX_RULE))
        if r.get("same_as") and r["same_as"] not in have:
            probs.append("第 %d 条规范的 same_as 编号不存在：%s" % (i, r["same_as"]))
        if r.get("scope") not in ("all", "game"):
            probs.append("第 %d 条规范的 scope 只能是 all 或 game" % i)
        used |= set(src)
    for s in inp.get("skipped") or []:
        if s.get("key") not in ids:
            probs.append("跳过的意见编号不存在：%s" % s.get("key"))
        elif not (s.get("reason_zh") or "").strip():
            probs.append("跳过 %s 要写理由" % s["key"])
        used.add(s.get("key"))
    missing = sorted(ids - used)
    if missing:
        probs.append("这些意见既没有变成规范也没有写跳过理由：%s" % "、".join(missing))
    return "；".join(probs) or None


def ingest_editorial(inp: Dict, comments: List[Dict], game: Optional[Dict], run_id: str = "", today: Optional[str] = None) -> Dict:
    """검사를 통과한 요약을 규범으로 쌓는다. {new[], confirmed[], skipped[{key, reason_zh}]}"""
    day = wiki._today(today)
    data = load_editorial()
    by_key = {c["key"]: c for c in comments}
    gid = (game or {}).get("game_id")
    out = {"new": [], "confirmed": [], "skipped": [{"key": s["key"], "reason_zh": s["reason_zh"]} for s in inp.get("skipped") or []]}
    by_id = {r["id"]: r for r in data["rules"]}
    for item in inp.get("rules") or []:
        scope = gid if item.get("scope") == "game" and gid else "all"
        src = [{"review_id": by_key[k]["review_id"], "game_id": gid, "decision": by_key[k]["decision"],
                "date": by_key[k]["decided_at"] or day} for k in dict.fromkeys(item["from_keys"])]
        target = by_id.get(item.get("same_as") or "")
        if target is None:  # 글이 완전히 같으면 같은 규범
            target = next((r for r in data["rules"] if _active(r) and wiki._norm(r["rule_zh"]) == wiki._norm(item["rule_zh"])), None)
        if target is None:
            n = max([int(r["id"][1:]) for r in data["rules"]] or [0]) + 1
            target = {"id": "r%03d" % n, "rule_zh": item["rule_zh"].strip(), "scope": scope, "sources": [], "first_seen": day,
                      "last_seen": day}
            data["rules"].append(target)
            by_id[target["id"]] = target
            out["new"].append(target["id"])
        had = {s["review_id"] for s in target["sources"]}
        add = [s for s in src if s["review_id"] not in had]
        if add:
            target["sources"] += add
            target["last_seen"] = max(target["last_seen"], day)
            if target["scope"] != "all" and target["scope"] != scope:  # 다른 게임에서도 나왔다 → 모든 게임
                target["scope"] = "all"
            if target["id"] not in out["new"]:
                out["confirmed"].append(target["id"])
    data["done_reviews"] += [c["review_id"] for c in comments if c["review_id"] not in data["done_reviews"]]
    data["updated"] = day
    _save_editorial(data, today)
    wiki._log("%s｜编辑规范（%s%s）：意见 %d 条 → 新增 %d，再次出现 %d，跳过 %d" % (
        day, run_id or "-", "，%s" % game["zh"] if game else "", len(comments), len(out["new"]), len(out["confirmed"]), len(out["skipped"])))
    return out


def retire_rule(rule_id: str, today: Optional[str] = None) -> Optional[str]:
    """사람이 규범을 내린다(기획안에 더 주지 않음). 문제가 있으면 이유."""
    data = load_editorial()
    r = next((x for x in data["rules"] if x["id"] == rule_id), None)
    if not r:
        return "没有这个编号"
    if r.get("retired"):
        return "已经停用"
    r["retired"] = wiki._today(today)
    data["updated"] = wiki._today(today)
    _save_editorial(data, today)
    wiki._log("%s｜编辑规范｜人工停用 %s" % (wiki._today(today), rule_id))
    return None


def _save_editorial(data: Dict, today: Optional[str] = None) -> None:
    p = _epath("json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _epath("md").write_text(editorial_markdown(data), encoding="utf-8")


def editorial_markdown(data: Dict) -> str:
    names = {}
    for p in (Path(config.WIKI_DIR) / "games").glob("*.json"):
        names[p.stem] = json.loads(p.read_text(encoding="utf-8"))["game"]["zh"]
    out = ["# 编辑规范", "",
           "人工审批策划案时写的意见（打回、放弃、批准时附言），由 AI 归纳成短规范，程序检查后写入。"
           "写策划案和评审都会看到，必须遵守。不存意见原文和审批人。请不要手改（由 `editorial.json` 生成）。", "",
           "停用一条：`python main.py wiki --retire-rule r003`", "",
           "更新 %s｜在用 %d｜停用 %d｜处理过的意见 %d" % (data.get("updated") or "-", sum(_active(r) for r in data["rules"]),
                                               sum(not _active(r) for r in data["rules"]), len(data["done_reviews"])), ""]
    for r in sorted(data["rules"], key=lambda r: (not _active(r), -len(r["sources"]), r["id"])):
        out.append("- **[规范#%s]｜%s｜%d 次%s** %s  \n  首次 %s，最近 %s；来自：%s" % (
            r["id"], SCOPE_ZH.get(r["scope"], names.get(r["scope"], r["scope"])), len(r["sources"]),
            "｜已停用 %s" % r["retired"] if r.get("retired") else "", r["rule_zh"], r["first_seen"], r["last_seen"],
            "、".join("%s %s" % (s["date"], s["decision"]) for s in r["sources"])))
    if not data["rules"]:
        out.append("（还没有）")
    return "\n".join(out) + "\n"


def rebuild_editorial() -> bool:
    if not _epath("json").exists():
        return False
    _epath("md").write_text(editorial_markdown(load_editorial()), encoding="utf-8")
    return True


# ── 업로드 복盘 경험 ──────────────────────────────────────
def lessons_for_performance(game_ids: List[str]) -> Dict[str, List[Dict]]:
    """6 성과 기록 담당에게: 이미 쌓인 경험과 번호(같은 것이면 same_as)."""
    out = {}
    for gid in dict.fromkeys(g for g in game_ids if g):
        ls = (wiki.load(gid) or {}).get("lessons", [])
        if ls:
            out[gid] = [{"id": x["id"], "topic": x["topic"], "lesson_zh": x["lesson_zh"], "uploads": len(x["uploads"])} for x in ls]
    return out


def check_lessons(items: List[Dict], uploads: List[Dict], data_text: str) -> Dict:
    """경험마다 근거 업로드·숫자·예측 표현을 확인한다. {kept[], dropped[]}
    uploads: list_uploads 결과(성과 기록 수 checkpoints 포함). data_text: 성과 데이터(숫자 대조용)."""
    ok = {u["bvid"]: u for u in uploads if u.get("checkpoints") and u.get("game_id")}
    nums = set(_NUM.findall(data_text))
    kept, dropped = [], []
    for it in items or []:
        text = (it.get("lesson_zh") or "").strip()
        bv = [b for b in dict.fromkeys(it.get("bvids") or []) if b in ok]
        games = {ok[b]["game_id"] for b in bv}
        bad = [x for x in _NUM.findall(text) if x not in nums]
        why = ("空内容" if not text else "没有成果数据的上传作依据" if not bv else "依据视频来自不同游戏" if len(games) > 1 else
               "主题不对：%s" % it.get("topic") if it.get("topic") not in TOPICS else
               "出现了数据里没有的数字：%s" % "、".join(bad) if bad else
               "出现了播放量预测" if plan_rules.find_prediction_phrases(text) else None)
        if why:
            dropped.append({"lesson_zh": text, "reason": why})
        else:
            kept.append({"topic": it["topic"], "lesson_zh": text, "bvids": bv, "game_id": games.pop(),
                         "same_as": (it.get("same_as") or "").strip()})
    return {"kept": kept, "dropped": dropped}


def ingest_lessons(kept: List[Dict], uploads: List[Dict], games: Dict[str, Dict], run_id: str = "",
                   today: Optional[str] = None) -> Dict:
    """검사를 통과한 경험을 게임 페이지에 쌓는다. {new[], confirmed[], ignored_same_as[]} (번호는 game_id:l001)"""
    day = wiki._today(today)
    plan_of = {u["bvid"]: u.get("plan_id") for u in uploads}
    out = {"new": [], "confirmed": [], "ignored_same_as": []}
    by_game: Dict[str, List[Dict]] = {}
    for it in kept:
        by_game.setdefault(it["game_id"], []).append(it)
    for gid, items in by_game.items():
        g = games.get(gid) or {"game_id": gid, "zh": gid}
        page = wiki.load(gid) or wiki._blank(g)
        new, confirmed = [], []
        for it in items:
            by_id = {x["id"]: x for x in page["lessons"]}
            target = None
            if it["same_as"]:
                target = by_id.get(it["same_as"])
                if not target:
                    out["ignored_same_as"].append({"same_as": it["same_as"], "lesson_zh": it["lesson_zh"], "reason": "没有这个编号"})
            if target is None:
                target = next((x for x in page["lessons"] if wiki._norm(x["lesson_zh"]) == wiki._norm(it["lesson_zh"])), None)
            if target is None:
                n = max([int(x["id"][1:]) for x in page["lessons"]] or [0]) + 1
                target = {"id": "l%03d" % n, "topic": it["topic"], "lesson_zh": it["lesson_zh"], "uploads": [],
                          "first_seen": day, "last_confirmed": day}
                page["lessons"].append(target)
                new.append(target["id"])
            had = {u["bvid"] for u in target["uploads"]}
            add = [b for b in it["bvids"] if b not in had]
            if add:
                target["uploads"] += [{"bvid": b, "plan_id": plan_of.get(b), "seen": day} for b in add]
                target["last_confirmed"] = day
                if target["id"] not in new:
                    confirmed.append(target["id"])
        if not (new or confirmed):
            continue
        page["ingests"].append({"kind": "复盘", "at": day, "run_id": run_id, "new": len(new), "confirmed": len(confirmed)})
        page["updated"] = day
        wiki._save(page, today)
        wiki._log("%s｜%s｜上传复盘（%s）：新增 %d，再次证实 %d" % (day, g["zh"], run_id or "-", len(new), len(confirmed)))
        out["new"] += ["%s:%s" % (gid, x) for x in new]
        out["confirmed"] += ["%s:%s" % (gid, x) for x in dict.fromkeys(confirmed)]
    return out
