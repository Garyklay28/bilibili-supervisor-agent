"""B站 웹사이트의 「今日趋势」를 매일 새 데이터로 바꾼다. LLM 을 쓰지 않으므로 무료.

Aside 크롤러가 새 파일(bilibili_YYYY-MM-DD.json)을 쓰면 1~4단계만 돌려 게임 점수·인기 영상·핫키워드를 만들고
사이트 DB(사이트 저장소 supabase/005_trends.sql)에 날짜별로 올린다. site-worker 가 쉬는 동안 부른다.
"""
import re
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from . import config
from .agents.supervisor import BiliSupervisor
from .contracts import BiliTask
from .tools import aside_import

CHECK_S = 600
POPULAR, TRENDING = "공개 API · 종합 인기(게임)", "공개 API · 실시간 핫서치"  # w1_collector 가 적는 출처 이름
TOP_VIDEOS, KEYWORDS = 3, 30
VIDEO_FIELDS = ("bvid", "title", "author", "view", "like", "coin", "favorite", "reply", "danmaku", "duration_sec")


def build() -> Dict:
    """사이트가 읽는 모양(src/lib/trends.ts 의 Trends).

    공개 API 가 막히면 파이프라인은 저장소에 있는 옛 스냅샷으로 대신한다. 사람이 보는 시험 실행에는 괜찮지만,
    여기서는 옛 데이터가 오늘 날짜로 나가므로 쓰지 않는다: 핫키워드는 크롤러 것만 남기고, 영상이면 멈춘다(다음에 다시).
    """
    sup = BiliSupervisor()
    sup.run_dry(BiliTask(intent="trend_scan"))
    ws = sup.last_ws
    old = {d["name"] for d in ws.data_sources if d.get("origin") == "snapshot"}
    if POPULAR in old:
        raise RuntimeError("B站 공개 API 를 읽지 못해 오늘 영상이 모자랍니다. 10분 뒤 다시 합니다")
    keywords = [k for k in ws.keywords if "aside_is_game" in k] if TRENDING in old else ws.keywords
    by_game: Dict[str, list] = {}
    for v in ws.videos:
        for gid in v.get("game_ids") or []:
            by_game.setdefault(gid, []).append(v)
    games = []
    for s in ws.cache.get("game_scores") or []:
        g = ws.alias.resolve_id(s["game_id"]) or {}
        top = sorted(by_game.get(s["game_id"], []), key=lambda v: v.get("view") or 0, reverse=True)[:TOP_VIDEOS]
        games.append({
            "id": s["game_id"], "zh": s.get("game_zh") or g.get("zh"), "ko": s.get("game_ko") or g.get("ko"), "en": g.get("en"),
            "score": s["score"], "components": s["components"], "videos_in_pool": s["videos_in_pool"],
            "engagement_multiple": s.get("engagement_multiple"),
            "top_videos": [dict({k: v.get(k) for k in VIDEO_FIELDS}, published_at=datetime.fromtimestamp(
                v["pubdate"], timezone.utc).isoformat() if v.get("pubdate") else None) for v in top]})
    snap = (ws.cache.get("raw_snapshots") or [{}])[0]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(), "source": snap.get("source"), "source_file": snap.get("file"),
        "videos_collected": len(ws.raw_videos), "videos_matched": sum(1 for v in ws.videos if v.get("game_ids")),
        "games": sorted(games, key=lambda x: -x["score"]),
        "keywords": [dict(k, game_ids=[g["game_id"] for g in ws.alias.find_in_text(k["keyword"])]) for k in keywords[:KEYWORDS]]}


def newest() -> Optional[Tuple]:
    """지금 쓸 크롤러 파일의 표시. 이것이 바뀌면 새 데이터다. 쓰는 중이거나 깨진 파일은 건너뛴다."""
    found = aside_import._read_latest_json()
    if not found:
        return None
    st = found[0].stat()
    return found[0].name, st.st_mtime_ns, st.st_size


def open_pages() -> None:
    """사이트는 누가 열어야 페이지를 새로 그리고, 그 첫 사람은 어제 화면을 본다. 작업자가 먼저 열어 둔다."""
    for path in ("/", "/trends"):
        try:
            with urllib.request.urlopen(config.SITE_URL + path, timeout=15) as r:
                r.read()
        except Exception:
            pass  # 못 열어도 다음에 여는 사람이 대신한다


class Trends:
    def __init__(self):
        self.sent: Any = None
        self.opens = 0  # 올린 뒤 페이지를 몇 번 더 열까
        self.due = 0.0
        self.said = ""

    def _say(self, text: str) -> None:
        if text != self.said:  # 같은 문제를 10분마다 되풀이해 적지 않는다
            print(text, flush=True)
        self.said = text

    def tick(self, db) -> bool:
        """새 데이터가 있으면 올린다. 무엇이 잘못돼도 기획안 작업을 막지 않는다."""
        if time.time() < self.due:
            return False
        self.due = time.time() + CHECK_S
        if self.opens:  # 올리기 직전에 그린 페이지는 10분이 지나야 다시 그린다 → 다음 차례에 한 번 더
            self.opens -= 1
            open_pages()
        try:
            mark = newest()
            if mark is None or mark == self.sent:
                return False
            data = build()
            day = re.search(r"\d{4}-\d{2}-\d{2}", data["source_file"] or "")
            if not day or not data["games"]:  # 파일이 오래돼 공개 API 로 대신했거나 게임을 하나도 못 찾음 → 있던 데이터를 둔다
                self.sent = mark
                self._say("! 오늘의 트렌드를 바꾸지 않았습니다: 쓸 수 있는 크롤러 파일이 없습니다 (%s)" % mark[0])
                return False
            db.rpc("put_trends", p_day=day.group(0), p_data=data)
            self.sent, self.opens = mark, 1
            open_pages()
            self._say("오늘의 트렌드를 올렸습니다: %s · 게임 %d개" % (day.group(0), len(data["games"])))
            return True
        except Exception as exc:
            self._say("! 오늘의 트렌드 올리기 실패: %s" % ("005_trends.sql 을 아직 적용하지 않았습니다" if "HTTP 404" in str(exc) else exc))
            return False
