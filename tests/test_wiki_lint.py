"""wiki 검사: 저장소에 있는 data/wiki 가 규칙대로인지, 규칙을 어긴 페이지를 잡아내는지."""
import json
from pathlib import Path

import pytest

import main as cli
from bili_agent import config
from bili_agent.tools import wiki, wiki_lint, wiki_review as wr

from .test_wiki import GAME, c, pb

REPO_WIKI = Path(__file__).resolve().parent.parent / "data" / "wiki"


def test_committed_wiki_follows_the_rules(monkeypatch):
    monkeypatch.setattr(config, "WIKI_DIR", REPO_WIKI)
    r = wiki_lint.lint()
    assert r["errors"] == [] and r["games"] >= 1                      # 过期 같은 경고는 날짜가 지나면 생길 수 있다


@pytest.fixture
def good():
    wiki.ingest_playbook(pb([dict(c("封面", [1, 2], "封面用大字")), c("封面", [3], "封面不放字")]), today="2026-12-03")
    wiki.link_alternatives("genshin_impact", "c001", "c002", today="2026-12-03")
    wiki.ingest_facts(GAME, [{"claim_zh": "体力上限是240点", "quote": "体力上限为240点", "url": "https://wiki.biligame.com/ys/a",
                              "title": "a"}], today="2026-12-03")
    cs = wr.pending_comments([{"review_id": "rv1", "stage": "plan", "status": "decided", "action": "rewrite", "comment": "慢"}])
    wr.ingest_editorial({"rules": [{"rule_zh": "开头先放结果", "from_keys": ["k1"], "scope": "game"}], "skipped": []}, cs, GAME,
                        today="2026-12-03")
    return config.WIKI_DIR / "games" / "genshin_impact.json"


def broken(path, fn):
    d = json.loads(path.read_text(encoding="utf-8"))
    fn(d)
    path.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return wiki_lint.lint(today="2026-12-03")


def test_clean_wiki_passes(good, capsys):
    r = wiki_lint.lint(today="2026-12-03")
    assert r["ok"] and r["warnings"] == [] and (r["conclusions"], r["facts"], r["rules"]) == (2, 1, 1)
    assert cli.cmd_wiki(["--lint"]) == 0 and "结果：通过" in capsys.readouterr().out


@pytest.mark.parametrize("fn,msg", [
    (lambda d: d["conclusions"][1].update(id="c001"), "编号重复：c001"),
    (lambda d: d["conclusions"][0].update(support=[]), "没有依据视频"),
    (lambda d: d["conclusions"][0]["support"].append({"bvid": "BVnot", "seen": "2026-12-03"}), "依据视频不在「依据视频」里：BVnot"),
    (lambda d: d["conclusions"][1].update(alternatives=[]), "二选一只标了一边：c002"),
    (lambda d: d["conclusions"][1].update(topic="标题"), "二选一的两条主题不同"),
    (lambda d: d["conclusions"][0].update(statement_zh="这样做播放量一定会破百万"), "出现了播放量预测"),
    (lambda d: d["conclusions"][0].update(first_seen="2026-12-09"), "首次日期晚于最近日期"),
    (lambda d: d["videos"][next(iter(d["videos"]))].update(metrics={"view": 1}), "不该存的字段：videos."),
    (lambda d: d["facts"][0].update(quote="长" * 300), "原文超过 200 字"),
    (lambda d: d["facts"][0].update(url="wiki 上看到的"), "出处不是网址"),
    (lambda d: d.update(lessons=[{"id": "l001", "topic": "开场", "lesson_zh": "x", "uploads": [], "first_seen": "2026-12-03",
                                  "last_confirmed": "2026-12-03"}]), "没有依据上传"),
])
def test_rule_breaks_are_errors(good, fn, msg):
    r = broken(good, fn)
    assert not r["ok"] and any(msg in e for e in r["errors"]), r["errors"]


def test_editorial_must_not_keep_raw_comments(good, capsys):
    p = config.WIKI_DIR / "editorial.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d["rules"][0]["sources"][0].update(comment="原文", reviewer="某人")
    d["rules"][0]["scope"] = "unknown_game"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    r = wiki_lint.lint(today="2026-12-03")
    assert {e.split("：")[-1] for e in r["errors"]} >= {"rules.0.sources.0.comment", "rules.0.sources.0.reviewer", "unknown_game"}
    assert cli.cmd_wiki(["--lint"]) == 1 and "结果：不通过" in capsys.readouterr().out


def test_stale_unused_and_out_of_sync_are_warnings(good):
    broken(good, lambda d: d["videos"].update(BVextra={"title": "", "author": None, "first_seen": "2026-12-03"}))
    (config.WIKI_DIR / "games" / "genshin_impact.md").write_text("手改了", encoding="utf-8")
    r = wiki_lint.lint(today="2027-06-01")
    assert r["ok"] and any("和 json 不一致" in w for w in r["warnings"]) and any("BVextra 没有被任何结论用到" in w for w in r["warnings"])
    assert any("2 条做法已过期" in w for w in r["warnings"]) and any("1 条事实已过期" in w for w in r["warnings"])
