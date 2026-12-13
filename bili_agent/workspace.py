"""공유 작업 공간(블랙보드).

원시 데이터(수백 개 영상)는 LLM 대화에 그대로 넣지 않고 여기에 보관한다.
각 에이전트는 도구를 통해 필요한 요약만 꺼내 본다 → 토큰 절약 + 숫자 환각 방지.
에이전트 사이의 결과 전달도 이 작업 공간을 거친다(수직 구조: 에이전트끼리 직접 대화하지 않음).
"""
import json
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from .contracts import BiliTask
from .tools.alias_store import AliasStore


class Workspace:
    def __init__(self, task: BiliTask, alias_store: AliasStore):
        self.task = task
        self.alias = alias_store
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.requested_game: Optional[Dict] = None
        if task.game and task.game.strip():
            self.requested_game, self.alias = alias_store.pick(task.game)
        # 1 수집 결과
        self.raw_videos: List[Dict] = []
        self.keywords: List[Dict] = []
        self.aside_events: List[Dict] = []
        # 2 정규화 결과 (게임 영상만, game_ids 부착)
        self.videos: List[Dict] = []
        self.normalized = False
        self.data_sources: List[Dict] = []
        self.warnings: List[str] = []
        self.findings: Dict[str, Dict] = {}  # 에이전트 이름 → 제출 결과
        self.cache: Dict[str, Any] = {}  # 결정적 계산 결과(보고서·DB 행 조립용)
        self.trace: List[Dict] = []
        self._t0 = time.time()

    @property
    def today(self) -> str:
        """B站 시청자의 오늘(상하이). 모델은 날짜를 모르므로 자료·작성·评审 에 알려 준다. 저장해 두었다 이어 하면 그날 날짜."""
        return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()

    # ── 데이터 ──
    @property
    def collected(self) -> bool:
        return bool(self.raw_videos)

    def add_raw(self, videos: List[Dict]) -> int:
        seen = {v["bvid"] for v in self.raw_videos}
        new = [v for v in videos if v["bvid"] not in seen]
        self.raw_videos.extend(new)
        return len(new)

    def videos_for(self, game_id: Optional[str] = None) -> List[Dict]:
        pool = self.videos if self.normalized else self.raw_videos
        if not game_id:
            return pool
        return [v for v in pool if game_id in (v.get("game_ids") or
                                                [g["game_id"] for g in self.alias.find_in_text(v["title"])])]

    def add_source(self, name: str, meta: Dict) -> None:
        row = {"name": name}
        row.update({k: meta[k] for k in ("origin", "endpoint", "fetched_at", "snapshot_file", "live_error", "file",
                                          "age_h", "encoding") if meta.get(k) is not None})
        self.data_sources.append(row)
        if meta.get("origin") == "snapshot":
            self.warnings.append("%s: 실시간 수집 실패로 스냅샷(%s) 사용" % (name, meta.get("snapshot_file")))

    # ── 실행 기록 ──
    def log(self, agent: str, event: str, detail: str = "", ok: bool = True) -> Dict:
        row = {"t": round(time.time() - self._t0, 1), "agent": agent, "event": event,
               "detail": detail[:160], "ok": ok}
        self.trace.append(row)
        return row

    # ── 저장·이어하기 (사람의 답을 기다리는 동안 프로그램을 꺼도 되도록) ──
    _STATE = ("run_id", "raw_videos", "keywords", "aside_events", "videos", "normalized", "data_sources",
              "warnings", "findings", "cache", "trace")

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict({k: getattr(self, k) for k in self._STATE}, task=asdict(self.task))
        path.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
        path.chmod(0o600)  # 승인 양식 주소가 들어 있다
        return path

    @classmethod
    def load(cls, path: Path, alias_store: AliasStore) -> "Workspace":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        ws = cls(BiliTask(**data["task"]), alias_store)
        for k in cls._STATE:
            setattr(ws, k, data[k])
        return ws
