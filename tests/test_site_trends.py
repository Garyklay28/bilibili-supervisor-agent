"""사이트의 今日趋势 자동 갱신: 가짜 크롤러 파일 + 가짜 사이트 DB (네트워크 없음)."""
import io
import json
import os
import time

import pytest

from bili_agent import config, site_trends as st
from bili_agent.tools import bilibili_api

from .test_pipeline import KEYWORDS, VIDEOS, no_net  # noqa: F401 (fixture)

OPENED = []
TODAY = time.strftime("%Y-%m-%d")


class DB:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    def rpc(self, name, **p):
        if self.error:
            raise RuntimeError(self.error)
        assert name == "put_trends" and set(p) == {"p_day", "p_data"}
        self.sent.append((p["p_day"], json.loads(json.dumps(p["p_data"]))))


def crawl(folder, day=TODAY, title="原神新版本全角色攻略", hours=1.0, n=30):
    stamp = lambda h: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - h * 3600))  # noqa: E731
    folder.mkdir(exist_ok=True)
    path = folder / ("bilibili_%s.json" % day)
    path.write_text(json.dumps({"crawled_at": stamp(hours), "hot_keywords": [{"rank": 1, "keyword": "原神", "heat_score": 9, "is_game": True}], "videos": [
        {"bvid": "BV%d" % i, "title": title, "owner": "UP", "category": "手机游戏", "pubdate": stamp(hours + 5), "event_radar": {"view": 1000 + i, "like": 50, "coin": 9, "favorite": 5}}
        for i in range(n)]}, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def aside(no_net, monkeypatch, tmp_path):  # noqa: F811
    folder = tmp_path / "crawler"
    folder.mkdir()
    monkeypatch.setattr(config, "ASIDE_SOURCE_DIR", str(folder))
    monkeypatch.setattr(st.urllib.request, "urlopen", lambda url, timeout: OPENED.append(url) or io.BytesIO())
    OPENED.clear()
    return folder


def again(t, db):
    t.due = 0  # 10분이 지났다
    return t.tick(db)


def test_new_crawl_is_sent_once(aside):
    crawl(aside)
    t, db = st.Trends(), DB()
    assert t.tick(db) and not t.tick(db) and not again(t, db)  # 같은 파일은 한 번만
    (day, data), = db.sent
    assert day == TODAY and data["source_file"] == "bilibili_%s.json" % TODAY
    g = data["games"][0]
    assert g["id"] == "genshin_impact" and g["zh"] == "原神" and set(g["components"]) == {"demand", "outlier", "freshness", "competition"}
    assert [v["view"] for v in g["top_videos"]] == [1029, 1028, 1027] and g["top_videos"][0]["published_at"]
    assert data["keywords"][0]["game_ids"] == ["genshin_impact"]


def test_pages_are_opened_after_upload_and_once_more(aside):
    crawl(aside)
    t, db = st.Trends(), DB()
    pages = [config.SITE_URL + "/", config.SITE_URL + "/trends"]
    for want in (pages, pages * 2, pages * 2):
        again(t, db)
        assert OPENED == want


def test_waits_ten_minutes_between_checks(aside):
    t, db = st.Trends(), DB()
    assert not t.tick(db)
    crawl(aside)
    assert not t.tick(db) and not db.sent and again(t, db)


def test_rewritten_or_newer_file_is_sent_again(aside):
    path = crawl(aside)
    t, db = st.Trends(), DB()
    t.tick(db)
    crawl(aside, title="崩坏：星穹铁道攻略")
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert again(t, db) and [d["games"][0]["zh"] for _, d in db.sent][1] != "原神"


def test_half_written_file_keeps_the_previous_day(aside):
    crawl(aside, "2026-01-01")
    (aside / ("bilibili_%s.json" % TODAY)).write_text('{"videos": [', encoding="utf-8")
    t, db = st.Trends(), DB()
    t.tick(db)
    assert [d for d, _ in db.sent] == ["2026-01-01"]
    crawl(aside)
    assert again(t, db) and db.sent[-1][0] == TODAY


def test_old_crawl_is_not_published_as_today(aside, capsys):
    crawl(aside, "2026-01-01", hours=72)  # 크롤러가 사흘째 안 돌았다 → 파이프라인은 공개 API 로 대신한다
    t, db = st.Trends(), DB()
    assert not t.tick(db) and not again(t, db) and not db.sent
    assert capsys.readouterr().out.count("바꾸지 않았습니다") == 1


def test_saved_snapshots_never_reach_the_site(aside, monkeypatch, capsys):
    crawl(aside)
    monkeypatch.setattr(bilibili_api, "fetch_trending_keywords", lambda: {"keywords": KEYWORDS, "origin": "snapshot", "snapshot_file": "trending_20261116.json"})
    t, db = st.Trends(), DB()
    assert t.tick(db) and [k["keyword"] for k in db.sent[0][1]["keywords"]] == ["原神"]  # 크롤러 것만
    crawl(aside, n=1, hours=30)  # 영상이 모자라 공개 API 로 보충하려 했지만 막혔다
    monkeypatch.setattr(bilibili_api, "fetch_popular_game_videos", lambda pages=None: {"videos": [dict(v) for v in VIDEOS], "origin": "snapshot"})
    assert not again(t, db) and len(db.sent) == 1 and "10분 뒤" in capsys.readouterr().out
    monkeypatch.setattr(bilibili_api, "fetch_popular_game_videos", lambda pages=None: {"videos": [dict(v) for v in VIDEOS], "origin": "live"})
    assert again(t, db)


def test_failure_is_quiet_and_retried(aside, capsys):
    crawl(aside)
    t, db = st.Trends(), DB("put_trends: HTTP 404 PGRST202")
    assert not t.tick(db) and not again(t, db)
    assert capsys.readouterr().out.count("005_trends.sql") == 1  # 같은 안내를 되풀이하지 않는다
    db.error = None
    assert again(t, db) and db.sent
