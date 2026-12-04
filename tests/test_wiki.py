"""장기 기억(LLM Wiki): 手册 의 共性·单例 이 실행을 넘어 쌓이는지. 가짜 Aside + 가짜 LLM, 저장 위치는 임시 폴더."""
import json

import pytest

import main as cli
from bili_agent import config
from bili_agent.agents.workers import w5_planner as w5
from bili_agent.agents.workers import w8_dissector as w8
from bili_agent.tools import playbook, wiki

from .test_live import CUT, DONE, PLAN, PRE, aside, bv, hit, run  # noqa: F401 (fixture)
from .test_pipeline import no_net  # noqa: F401 (fixture)

GAME = {"game_id": "genshin_impact", "zh": "原神", "ko": "원신"}


@pytest.fixture(autouse=True)
def wiki_on(monkeypatch):
    monkeypatch.setattr(config, "WIKI", True)


def pb(conclusions, day="2026-12-02", vids=range(1, 6), enough=True, game=GAME):
    return {"game": game, "fetched_at": day + "T23:00:00", "enough": enough, "conclusions": conclusions,
            "videos": [{"bvid": bv(i), "title": "视频%d" % i, "author": "up%d" % i, "metrics": {"view": 123456}} for i in vids]}


def c(topic, sup, text, same_as=None):
    return dict({"topic": topic, "statement_zh": text, "how_to_use_zh": "这样用。", "support_bvids": [bv(i) for i in sup]},
                **({"same_as": same_as} if same_as else {}))


def page():
    return wiki.load("genshin_impact")


def test_first_ingest_writes_pages_without_numbers():
    r = wiki.ingest_playbook(pb([c("开场", [1, 2], "先放结果"), c("标题", [3], "标题用问句")]), "run1", today="2026-12-03")
    assert r["new"] == ["c001", "c002"] and not r["skipped"]
    p = page()
    assert [(x["id"], wiki.level(x)) for x in p["conclusions"]] == [("c001", "共性"), ("c002", "单例")]
    md = (config.WIKI_DIR / "games" / "genshin_impact.md").read_text(encoding="utf-8")
    assert "[做法#c001]｜共性｜2 条视频" in md and "https://www.bilibili.com/video/%s/" % bv(1) in md
    assert "123456" not in md and "123456" not in json.dumps(p)                       # 조회수는 저장하지 않는다
    index = (config.WIKI_DIR / "index.md").read_text(encoding="utf-8")
    assert "[原神](games/genshin_impact.md) | 1 | 1 | 0 | 3 |" in index
    assert "新增 2" in (config.WIKI_DIR / "log.md").read_text(encoding="utf-8")


def test_same_playbook_twice_counts_once():
    one = pb([c("开场", [1, 2], "先放结果")])
    wiki.ingest_playbook(one, today="2026-12-03")
    r = wiki.ingest_playbook(one, today="2026-12-03")
    assert r["skipped"] == "这些视频已经记过，没有新内容" and len(page()["conclusions"][0]["support"]) == 2
    assert len(page()["ingests"]) == 1


def test_later_run_confirms_and_upgrades_single_case():
    wiki.ingest_playbook(pb([c("开场", [1, 2], "先放结果"), c("标题", [3], "标题用问句")]), today="2026-12-03")
    r = wiki.ingest_playbook(pb([c("标题", [7], "标题里用疑问句", same_as="c002"), c("开场", [8], "先放结果"),   # 글이 같으면 같은 결론
                                 c("封面", [8, 9], "封面大字", same_as="c001"),                              # 주제가 다르면 새 결론
                                 c("互动", [9], "结尾问一句", same_as="c404")], day="2026-12-20", vids=range(7, 10)), today="2026-12-21")
    assert r["confirmed"] == ["c002", "c001"] and r["upgraded"] == ["c002"] and r["new"] == ["c003", "c004"]
    assert [x["reason"] for x in r["ignored_same_as"]] == ["主题不同（开场 ≠ 封面）", "没有这个编号"]
    t = {x["id"]: x for x in page()["conclusions"]}
    assert t["c002"]["statement_zh"] == "标题用问句" and wiki.level(t["c002"]) == "共性"         # 처음 글을 고치지 않는다
    assert t["c002"]["first_seen"] == "2026-12-02" and t["c002"]["last_confirmed"] == "2026-12-20"
    assert [s["bvid"] for s in t["c001"]["support"]] == [bv(1), bv(2), bv(8)]


def test_stale_conclusions_leave_the_planner_and_can_come_back():
    wiki.ingest_playbook(pb([c("开场", [1, 2], "先放结果"), c("标题", [3, 4, 5], "标题用问句")], day="2026-09-01"), today="2026-09-02")
    wiki.ingest_playbook(pb([c("标题", [6], "x", same_as="c002")], day="2026-11-25", vids=[6]), today="2026-11-26")
    v = wiki.for_planner("genshin_impact", today="2026-12-03")
    assert [x["id"] for x in v["conclusions"]] == ["c002"] and v["stale_count"] == 1      # c001: 93일 확인 없음
    assert wiki.ref_problems("见 [做法#c001] 和 [做法#c002]、[做法#c009]", "genshin_impact", today="2026-12-03") == [
        {"ref": "c001", "problem": "这个做法已经 93 天没有被新视频证实（过期）"}, {"ref": "c009", "problem": "wiki 里没有这个做法编号"}]
    assert wiki.existing_for_writer("genshin_impact", today="2026-12-03")[0]["stale"] is True
    r = wiki.ingest_playbook(pb([c("开场", [7], "x", same_as="c001")], day="2026-12-03", vids=[7]), today="2026-12-03")
    assert r["revived"] == ["c001"] and [x["id"] for x in wiki.for_planner("genshin_impact", today="2026-12-03")["conclusions"]] == ["c002", "c001"]


@pytest.mark.parametrize("kw, why", [({"enough": False}, "样本不足"), ({"game": dict(GAME, game_id="custom_x")}, "没有固定编号")])
def test_weak_or_unknown_is_not_written(kw, why):
    r = wiki.ingest_playbook(pb([c("开场", [1, 2], "先放结果")], **kw), today="2026-12-03")
    assert why in r["skipped"] and not (config.WIKI_DIR / "games").exists()


def test_same_as_passes_the_code_check():
    k = playbook.check_conclusions([{"topic": "开场", "statement_zh": "先放结果", "support_bvids": ["a"], "same_as": " c001 "}], ["a"], "")
    assert k["kept"][0]["same_as"] == "c001"


def test_cli_ingest(tmp_path, capsys):
    f = tmp_path / "playbook_genshin.json"
    f.write_text(json.dumps(pb([c("开场", [1, 2], "先放结果")])), encoding="utf-8")
    trace = tmp_path / "playbook_genshin_trace.json"
    trace.write_text(json.dumps({"events": []}), encoding="utf-8")
    assert cli.cmd_wiki(["--ingest", str(f), str(trace)]) == 0                             # 와일드카드에 실행 기록이 섞여도
    out = capsys.readouterr().out
    assert "原神 ← playbook_genshin.json：新增 1" in out and "playbook_genshin_trace.json：不是做法手册，跳过" in out
    md = config.WIKI_DIR / "games" / "genshin_impact.md"
    md.write_text("旧", encoding="utf-8")
    assert cli.cmd_wiki(["--rebuild"]) == 0 and md.read_text(encoding="utf-8").startswith("# 原神")


# ── 전체 흐름: 해부 → wiki → 다음 기획안 ─────────────────────
def test_dissect_fills_wiki_and_next_plan_reads_it(no_net, aside, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "LIVE_DISSECT", True)
    aside([hit(i) for i in range(1, 15)])
    d, llm, sup = run(PRE + [CUT, PLAN, DONE])
    assert d["playbook"]["wiki"]["new"] == ["c001"] and wiki.level(page()["conclusions"][0]) == "共性"
    assert "wiki(" in llm.contexts[-1] and "c001" in llm.contexts[-1]                     # 같은 실행의 기획안도 쌓인 결론을 본다

    monkeypatch.setattr(config, "LIVE_DISSECT", False)                                    # 다음 실행: 해부 없이도
    d2, llm2, sup2 = run(PRE + [PLAN, DONE])
    assert d2["playbook"] is None and "c001" in llm2.contexts[-1]
    ws = sup2.last_ws
    ws.cache["plan_draft"]["rationale_zh"] = "开场参考 [做法#c001]，另见 [做法#c777]"
    errs = [e for e in w5.rule_check(ws)["errors"] if e["code"] == "H15"]
    assert [e["location"] for e in errs] == ["[做法#c777]"]


def test_next_dissection_adds_to_existing_conclusion(no_net, aside, monkeypatch):  # noqa: F811
    wiki.ingest_playbook(pb([c("开场", [1, 2], "先提问")], day="2026-11-20"), today="2026-11-21")
    monkeypatch.setattr(config, "LIVE_DISSECT", True)
    asked, real = [], w8._ask
    monkeypatch.setattr(w8, "_ask", lambda ws, llm, spec, msg, *a, **k: asked.append((spec.name, msg)) or real(ws, llm, spec, msg, *a, **k))
    aside([hit(i) for i in range(1, 15)])
    d, llm, _ = run(PRE + [CUT, PLAN, DONE])
    assert d["playbook"]["wiki"]["confirmed"] == ["c001"]                                 # 같은 글 → 같은 결론에 영상 추가
    writer = [m for n, m in asked if n == "playbook_writer"][0]
    assert "<wiki_existing>" in writer and '"id": "c001"' in writer
    assert len(page()["conclusions"]) == 1 and len(page()["conclusions"][0]["support"]) == 8   # bv1·bv2 는 두 번 세지 않음


# ── 2단계: 게임 사실 ─────────────────────────────────────
from bili_agent.agents.workers import w5_researcher as rs  # noqa: E402

from .test_research import F_NUM, F_OK, URL, found  # noqa: E402
from .test_research import run as research  # noqa: E402


def fact(claim, quote, url=URL):
    return {"claim_zh": claim, "quote": quote, "url": url, "title": "体力"}


def test_facts_are_stored_once_and_go_stale():
    r = wiki.ingest_facts(GAME, [fact("滑翔会消耗体力", "攀爬、冲刺、滑翔都会消耗体力"), dict(fact("x", "y"), wiki_id="f009")], "r1", today="2026-11-01")
    assert r["new"] == ["f001"]                                                              # wiki 에서 가져다 쓴 것은 다시 넣지 않는다
    assert wiki.ingest_facts(GAME, [fact("滑翔耗体力", "攀爬、冲刺、滑翔都会消耗体力。")], today="2026-11-01")["skipped"] == "这些事实今天已经记过"
    assert wiki.ingest_facts(GAME, [fact("滑翔会消耗体力", "攀爬、冲刺、滑翔都会消耗体力", url="http://" + URL[8:] + "/")],
                             today="2026-11-20")["confirmed"] == ["f001"]                   # 같은 페이지·같은 인용 = 같은 사실
    assert [f["wiki_id"] for f in wiki.facts_for_researcher("genshin_impact", today="2026-12-20")] == ["f001"]
    assert wiki.facts_for_researcher("genshin_impact", today="2026-12-21") == []             # 31일 확인 없음 → 过期
    assert wiki.get_fact("genshin_impact", "f001", today="2026-12-21") is None
    md = (config.WIKI_DIR / "games" / "genshin_impact.md").read_text(encoding="utf-8")
    assert "[事实#f001]** 滑翔会消耗体力" in md and "原文「攀爬、冲刺、滑翔都会消耗体力」" in md
    long = wiki.ingest_facts(GAME, [fact("长", "字" * 300)], today="2026-11-20")
    assert len(wiki.load("genshin_impact")["facts"][-1]["quote"]) == wiki.MAX_QUOTE + 1 and long["new"] == ["f002"]


def test_research_reuses_wiki_facts_and_stores_new_ones():
    wiki.ingest_facts(GAME, [fact("体力上限是240点", "体力上限为240点", url="https://wiki.biligame.com/ys/old")], "r0")
    reuse = {"claim_zh": "随便改写的说法 999", "wiki_id": "f001"}
    r, ws, llm = research(found(F_OK, reuse))
    sent = llm.calls[0][0][0]["content"]
    assert "wiki 里核对过的事实" in sent and '"wiki_id": "f001"' in sent
    assert [(f["id"], f["claim_zh"], f.get("wiki_id")) for f in r["facts"]] == [
        ("G1", "滑翔会消耗体力", None), ("G2", "体力上限是240点", "f001")]                    # 가져다 쓴 것은 wiki 의 글 그대로
    assert r["facts"][1]["url"] == "https://wiki.biligame.com/ys/old" and r["wiki"]["new"] == ["f002"] and r["wiki"]["reused"] == 1
    assert [f["claim_zh"] for f in wiki.load("genshin_impact")["facts"]] == ["体力上限是240点", "滑翔会消耗体力"]


def test_unknown_wiki_id_is_rejected_then_dropped():
    r, _, llm = research(found(F_OK, {"claim_zh": "c", "wiki_id": "f404"}), found(F_OK, {"claim_zh": "c", "wiki_id": "f404"}))
    assert len(llm.calls) == 2 and r["dropped"][0]["reason"].startswith("wiki 里没有这条事实")
    assert rs.fact_problem({"claim_zh": "c", "wiki_id": "f404"}, {}) is not None


def test_research_without_wiki_is_unchanged(monkeypatch):
    monkeypatch.setattr(config, "WIKI", False)
    wiki.ingest_facts(GAME, [fact("体力上限是240点", "体力上限为240点")])
    r, _, llm = research(found(F_OK, F_NUM))
    assert "wiki" not in llm.calls[0][0][0]["content"] and "wiki" not in r and len(wiki.load("genshin_impact")["facts"]) == 1


# ── 실제 실행에서 본 문제 (2026-12-03 원신 재해부) ──────────
def test_support_video_still_hot_refreshes_date_without_counting_again():
    wiki.ingest_playbook(pb([c("开场", [1, 2], "先放结果"), c("标题", [3], "问句")], day="2026-12-01"), today="2026-12-01")
    r = wiki.ingest_playbook(pb([], day="2026-12-10", vids=[2, 8]), today="2026-12-10")      # 결론은 없어도 영상 목록은 있다
    assert r["refreshed"] == ["c001"] and r["skipped"] == "没有通过检查的结论"
    t = {x["id"]: x for x in page()["conclusions"]}
    assert t["c001"]["last_confirmed"] == "2026-12-10" and len(t["c001"]["support"]) == 2 and t["c002"]["last_confirmed"] == "2026-12-01"
    assert page()["videos"][bv(2)]["last_seen"] == "2026-12-10"


def test_opposite_practices_are_either_or():
    wiki.ingest_playbook(pb([c("封面", [1, 2], "封面用大字")]), today="2026-12-03")
    r = wiki.ingest_playbook(pb([dict(c("封面", [3, 4], "封面不放字"), alternative_to="c001"),
                                 dict(c("标题", [3], "问句"), alternative_to="c001")], day="2026-12-04", vids=[3, 4]), today="2026-12-04")
    assert r["alternatives"] == [["c002", "c001"]] and r["ignored_links"][0]["reason"] == "主题不同（标题 ≠ 封面）"
    v = {x["id"]: x for x in wiki.for_planner("genshin_impact", today="2026-12-04")["conclusions"]}
    assert v["c001"]["alternatives(二选一，不要同时用)"] == ["c002"]
    assert wiki.ref_problems("[做法#c002] 加 [做法#c001]", "genshin_impact", today="2026-12-04")[0]["problem"].endswith("只能用一个")
    assert not wiki.ref_problems("[做法#c002]", "genshin_impact", today="2026-12-04")
    assert "另一种做法：[做法#c002]（二选一）" in (config.WIKI_DIR / "games" / "genshin_impact.md").read_text(encoding="utf-8")
    assert wiki.link_alternatives("genshin_impact", "c001", "c003") == "主题不同（封面 ≠ 标题）"
    assert cli.cmd_wiki(["--alternative", "genshin_impact", "c001", "c404"]) == 1


def test_seen_videos_are_not_dissected_again(no_net, aside, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "LIVE_DISSECT", True)
    aside([hit(i) for i in range(1, 15)])
    d1, llm1, _ = run(PRE + [CUT, PLAN, DONE])
    assert len(llm1.seen) == 8 and d1["playbook"]["reused_dissections"] == 0
    d2, llm2, _ = run(PRE + [CUT, PLAN, DONE])                                               # 같은 인기 영상 8개
    pb2 = d2["playbook"]
    assert llm2.seen == [] and pb2["reused_dissections"] == 8 and pb2["no_new_videos"] is True   # 해부·归纳 LLM 0회
    assert [x["wiki_id"] for x in pb2["conclusions"]] == ["c001"] and pb2["stats"]["videos"] == 8
    assert pb2["wiki"]["skipped"] == "热门视频都拆过，这次没有重新归纳" and "c001" in llm2.contexts[-1]
