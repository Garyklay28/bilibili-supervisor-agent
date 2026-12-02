"""고른 게임의 최근 인기 영상 고르기: 검색 → 관련 없는 영상 빼기 → 영상 상세 (LLM 없음, 결정적 코드).

결과는 outputs/live/ 에 LIVE_CACHE_H 시간 동안 둔다(같은 페이지를 자주 열지 않으려고). git 에는 올라가지 않는다.
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .. import config
from . import aside_live
from .alias_store import AliasStore
from .aside_live import LiveError

OFFICIAL_SUFFIX = ("赛事", "官方", "手游", "电竞")
CLUB = re.compile(r"(俱乐部|战队|电子竞技)$")  # 선수단 공식 계정
MAX_PER_AUTHOR = 2  # 한 UP 주의 습관이 게임 전체의 작법으로 보이지 않게


def _mentions(text: str, game: Dict, alias: AliasStore) -> Tuple[bool, bool]:
    """(이 게임이 나오는가, 다른 게임이 나오는가)"""
    ids = {g["game_id"] for g in alias.find_in_text(text)}
    # '다른 게임' 은 정식 이름만 인정한다. 짧은 별칭은 흔한 말과 겹친다(실측: 롤 '王者' 구간이 王者荣耀 로 잡혀 롤 영상 6개가 빠짐)
    full = {g["game_id"] for g in alias.find_in_text(text) if g["zh"].lower() in text.lower()}
    return game["game_id"] in ids, bool(full - {game["game_id"]})


def is_official(author: str, game: Dict) -> bool:
    a, zh = (author or "").strip(), game["zh"]
    return a == zh or (zh in a and a.endswith(OFFICIAL_SUFFIX)) or bool(CLUB.search(a))


def exclude_reason(v: Dict, game: Dict, alias: AliasStore) -> Optional[str]:
    """빼는 이유(중국어, 사용자에게 보여 줌). None 이면 남긴다. 제목만으로는 거르지 않는다(실측: 제목에 게임 이름이 1/42)."""
    if v["duration_sec"] > config.LIVE_MAX_DURATION_S:
        return "时长超过 %d 分钟（多为直播回放）" % (config.LIVE_MAX_DURATION_S // 60)
    if is_official(v.get("author"), game):
        return "官方账号（宣传片、赛事），不是 UP 主的做法"
    mine, other = _mentions(" \n ".join(v["tags"] + [v["description"], v["title"]]), game, alias)
    if not mine:
        return "标签、简介、标题里都没有这个游戏"
    t_mine, t_other = _mentions(v["title"], game, alias)
    if t_other and not t_mine:
        return "标题写的是别的游戏"
    if other and not t_mine:
        return "标签或简介同时写了别的游戏，标题里没有这个游戏"
    return None


def _path(game: Dict) -> Path:
    return config.LIVE_DIR / ("%s.json" % re.sub(r"[^a-z0-9_]", "_", game["game_id"].lower()))


def _load(game: Dict) -> Optional[Dict]:
    try:
        data = json.loads(_path(game).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    fresh = time.time() - data.get("fetched_ts", 0) < config.LIVE_CACHE_H * 3600
    return data if fresh and data.get("game", {}).get("zh") == game["zh"] else None


def _save(data: Dict) -> None:
    path = _path(data["game"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def find(game: Dict, alias: AliasStore, refresh: bool = False) -> Dict:
    """검색 + 거르기. {game, fetched_at, days, searched, candidates[], excluded[], enough, details{}}"""
    cached = None if refresh else _load(game)
    if cached:
        return dict(cached, from_cache=True)
    kept: List[Dict] = []
    for days in (config.LIVE_DAYS, config.LIVE_WIDE_DAYS):
        try:
            rows = aside_live.search(game["zh"], days)
        except LiveError as exc:
            if exc.kind == "empty" and days != config.LIVE_WIDE_DAYS:
                continue
            raise
        kept, excluded, per_author = [], [], {}
        for v in rows:
            why = exclude_reason(v, game, alias)
            if not why and per_author.get(v["author"], 0) >= MAX_PER_AUTHOR:
                why = "同一个 UP 主已取 %d 条" % MAX_PER_AUTHOR
            if why:
                excluded.append({"bvid": v["bvid"], "title": v["title"], "author": v["author"], "view": v["view"], "reason": why})
            else:
                per_author[v["author"]] = per_author.get(v["author"], 0) + 1
                kept.append(v)
        if len(kept) >= config.LIVE_MIN_VIDEOS:
            break
    data = {"game": game, "fetched_ts": time.time(), "fetched_at": datetime.now().isoformat(timespec="seconds"), "days": days,
            "searched": len(rows), "candidates": kept[:config.LIVE_CANDIDATES], "excluded": excluded,
            "enough": len(kept) >= config.LIVE_MIN_VIDEOS, "details": {}}
    _save(data)
    return dict(data, from_cache=False)


def get_detail(found: Dict, bvid: str) -> Dict:
    """영상 상세(자막·화면). 이미 읽은 것은 다시 열지 않는다."""
    d = found["details"].get(bvid)
    if d is None:
        row = next(c for c in found["candidates"] if c["bvid"] == bvid)
        d = aside_live.detail(bvid)
        d["cover"] = d["cover"] or row["cover"]
        found["details"][bvid] = d
        _save({k: v for k, v in found.items() if k != "from_cache"})
    return d
