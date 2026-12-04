"""테스트는 개발자의 .env 와 실제 n8n 에 닿지 않는다."""
import pytest

from bili_agent import config
from bili_agent.tools import aside_live


@pytest.fixture(autouse=True)
def isolate_human_review(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HUMAN_REVIEW", False)
    monkeypatch.setattr(config, "LIVE_DISSECT", False)
    monkeypatch.setattr(config, "PLAN_RESEARCH", False)  # 자료 조사는 test_research.py 에서만 켠다
    monkeypatch.setattr(config, "LIVE_DIR", tmp_path / "live")
    monkeypatch.setattr(config, "WIKI", False)                # wiki 는 test_wiki.py 에서만 켠다
    monkeypatch.setattr(config, "WIKI_DIR", tmp_path / "wiki")  # 저장소의 data/wiki 에는 쓰지 않는다
    monkeypatch.setattr(config, "LIVE_INTERVAL_S", 0)
    monkeypatch.setattr(config, "REVIEW_URL", "http://127.0.0.1:9")  # 아무도 듣지 않는 포트
    monkeypatch.setattr(config, "REVIEW_SECRET", "test-only")
    monkeypatch.setattr(config, "PENDING_DIR", tmp_path / "pending")
    monkeypatch.setattr(config, "PLAN_GRAPH_DB", tmp_path / "plan_graph.sqlite")
    monkeypatch.setattr(aside_live.shutil, "which", lambda name: None)  # 실제 Aside 를 열지 않는다
    monkeypatch.setattr(aside_live, "cover_image", lambda url: None)    # 네트워크 없음
