"""5 기획안: 硬标准, 评审, LangGraph 루프 (네트워크·API 키 없음)."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from bili_agent import config
from bili_agent.agents import plan_graph
from bili_agent.agents.loop import run_tool_loop
from bili_agent.agents.supervisor import BiliSupervisor
from bili_agent.agents.workers import w5_evaluator as ev
from bili_agent.agents.workers import w5_planner as w5
from bili_agent.agents.workers import w7_human_review as hr
from bili_agent.contracts import BiliTask
from bili_agent.tools import plan_rules
from bili_agent.tools import plan_standards as ps
from bili_agent.tools.alias_store import AliasStore
from bili_agent.tools.review_client import ReviewUnavailable
from bili_agent.workspace import Workspace

from .test_human_review import ASK, DONE, LLM, PLAN, PRE, FakeN8n, first, go, no_net, pick  # noqa: F401
from .test_pipeline import KEYWORDS, VIDEOS
from .test_plan import EVIDENCE, GOOD_PLAN, OK_TOPIC, _tu, scores

ROOT = Path(__file__).resolve().parent.parent
PB = {"stats": {"videos": 8, "duration_sec": {"p25": 40, "median": 60, "p75": 90}}}


def codes(plan, **kw):
    return {e["code"] for e in ps.check(plan, EVIDENCE, kw.get("pb"))["errors"]}


def bad(fn):
    p = copy.deepcopy(GOOD_PLAN)
    fn(p)
    return p


# ── 硬标准 ──────────────────────────────────────────────────
def test_good_plan_passes_all_standards():
    assert ps.check(GOOD_PLAN, EVIDENCE, PB) == {"passed": True, "errors": [], "warnings": []}


BAD_DRAFTS = {
    "没写给谁看": (lambda p: p.update(audience_promise_zh=" "), "AUDIENCE"),
    "占位话": (lambda p: p["script_sections"][2].update(points_zh="新版本内容待核实后补上"), "H5"),
    "时长脱离手册": (lambda p: p.update(target_duration_sec=400), "H6"),
    "无出处的事实": (lambda p: p["facts"][0].update(source_ref="BV不存在"), "H8"),
    "照搬(没写不照搬什么)": (lambda p: p["reference_videos"][0].update(not_copied_zh=""), "H9"),
    "参考视频不存在": (lambda p: p["reference_videos"][0].update(bvid="BVx"), "H9"),
    "标题太长": (lambda p: p["titles"].__setitem__(0, "原神" * 25), "H10"),
    "预测播放量": (lambda p: p["titles"].__setitem__(0, "预计播放破百万的原神攻略"), "H11"),
}


# 分镜 에서 다시 내게 하는 것
BAD_SHOTS = {
    "画面里模拟弹幕": (lambda p: p["shots"][7].update(visual_zh="画面右侧飘过弹幕文字"), "H7"),
    "屏幕文字里写弹幕": (lambda p: p["shots"][7].update(screen_text_zh="弹幕告诉我"), "H7"),
    "自制弹幕素材": (lambda p: p["assets_needed"][0].update(asset_zh="弹幕文字卡"), "H7"),
    "用别人的视频": (lambda p: p["shots"][2].update(source="他人视频"), "H12"),
    "AI 配音没声明": (lambda p: p.update(ai_use={"voice": True, "visuals": False, "disclosure_zh": ""}), "H13"),
    "没有分镜表": (lambda p: p.update(shots=[]), "NO_SHOTS"),
    "分镜占位话": (lambda p: p["shots"][2].update(visual_zh="新版本内容待核实后补上"), "H5"),
    "分镜预测播放量": (lambda p: p["shots"][0].update(line_zh="这期预计播放破百万"), "H11"),
}


@pytest.mark.parametrize("name", list(BAD_SHOTS))
def test_bad_shots_are_sent_back_but_never_block_the_content(name):
    fn, code = BAD_SHOTS[name]
    assert code in {e["code"] for e in ps.check_shots(bad(fn))["errors"]} and not codes(bad(fn), pb=PB)


# 分镜 은 提醒 일 뿐 막지 않는다
SHOT_NOTES = {
    "镜头引用不存在的事实": (lambda p: p["shots"][2].update(fact_ids=["F9"]), "H8"),
    "镜头断档": (lambda p: p["shots"][3].update(start_sec=14), "H1"),
    "总长不符": (lambda p: p["shots"][-1].update(end_sec=58), "H1"),
    "镜头太长": (lambda p: (p["shots"][3].update(end_sec=26), p["shots"][4].update(start_sec=26)), "H2"),
    "开头只有一个镜头": (lambda p: (p["shots"].__setitem__(0, dict(p["shots"][0], end_sec=6, line_zh="四星武器也打满星了没骗你，全程只用了四十秒")), p["shots"].pop(1)), "H2"),
    "没有画面": (lambda p: p["shots"][2].update(visual_zh=" "), "H3"),
    "没有台词也没有屏幕文字": (lambda p: p["shots"][2].update(line_zh=""), "H3"),
    "台词念不完": (lambda p: p["shots"][0].update(line_zh="四星武器也打满星了" * 4), "H4"),
    "没有素材清单": (lambda p: p.update(assets_needed=[]), "H3"),
}


@pytest.mark.parametrize("name", list(SHOT_NOTES))
def test_shot_problems_are_notes_only(name):
    fn, code = SHOT_NOTES[name]
    r = ps.check_shots(bad(fn))
    assert r["passed"] and code in {w["code"] for w in r["warnings"]}
    assert "小细节" in plan_rules.plan_to_markdown(GOOD_PLAN, {"rule_check": ps.check(GOOD_PLAN, EVIDENCE), "storyboard": r, "reviewer": {"passed": True}})


def test_section_timing_is_a_note_only():
    r = ps.check(bad(lambda p: p["script_sections"][1].update(start_sec=9)), EVIDENCE, PB)
    assert r["passed"] and [w["code"] for w in r["warnings"]] == ["H11"]


def test_spoken_danmaku_and_no_interaction_are_fine():
    assert not codes(bad(lambda p: p.update(interaction_points=[])))  # GOOD_PLAN 의 镜头8 은 말로 '弹幕告诉我' 라고 한다


@pytest.mark.parametrize("name", list(BAD_DRAFTS))
def test_bad_drafts_are_blocked(name):
    fn, code = BAD_DRAFTS[name]
    assert code in codes(bad(fn), pb=PB)


@pytest.mark.parametrize("f", ["docs/example_report_plan_run4.json", "docs/example_report_six_agents.json",
                               "docs/example_report_plan_needs_review.json"])
def test_old_samples_are_flagged(f):
    plan = json.loads((ROOT / f).read_text(encoding="utf-8"))["plan"]
    found = codes(plan)
    assert {"AUDIENCE", "H9"} <= found  # 누구를 위한 영상인지·参考视频 이 없는 것을 잡는다


@pytest.mark.parametrize("plan", [{}, {"shots": "x", "facts": 3, "hooks": ["a"], "titles": None, "ai_use": "no"},
                                  {"shots": [{"start_sec": "0", "end_sec": None}], "interaction_points": [{"at_sec": "a"}]}])
def test_malformed_plan_is_an_error_not_a_crash(plan):
    assert not ps.check(plan, EVIDENCE)["passed"]


def test_h6_needs_enough_samples():
    few = {"stats": dict(PB["stats"], videos=3)}
    p = bad(lambda p: p.update(target_duration_sec=400))
    assert "H6" in codes(p, pb=PB) and "H6" not in codes(p, pb=few)


def test_screen_text_shot_needs_no_line():
    assert ps.check_shots(bad(lambda p: p["shots"][2].update(line_zh="", screen_text_zh="四星武器"))) == {"passed": True, "errors": [], "warnings": []}


def test_markdown_shows_shots_and_scores():
    md = plan_rules.plan_to_markdown(GOOD_PLAN, {"rule_check": ps.check(GOOD_PLAN, EVIDENCE),
                                                 "reviewer": ev.judge({"scores": scores(), "blocking_issues": [], "topic_check": OK_TOPIC, "minor": []}, ev.haystack(GOOD_PLAN))})
    assert "## 分镜表" in md and "互动设计" in md and "① 选题价值：4 分" in md


# ── 부분 수정 ───────────────────────────────────────────────
def test_merge_keeps_everything_else():
    new, changed = w5.merge_revision(GOOD_PLAN, {"audience_promise_zh": "换一句", "titles": GOOD_PLAN["titles"], "shots": []})
    assert changed == ["audience_promise_zh"] and new == dict(GOOD_PLAN, audience_promise_zh="换一句")


def test_unrequested_changes_are_reported():
    probs = [{"field": "titles", "code": "H10"}]
    assert plan_graph.unrequested(["titles", "thumbnail_brief", "rationale_zh"], probs) == ["thumbnail_brief"]
    assert plan_graph.unrequested(["script_sections"], [{"field": "target_duration_sec", "code": "H6"}]) == []
    assert plan_graph.unrequested(["hooks"], [{"field": "appeal", "code": "appeal"}]) == []


def test_coerce_json_strings_and_bad_shapes():
    c = w5.coerce({"shots": json.dumps([{"start_sec": 0}]), "thumbnail_brief": "不是对象", "titles": "x", "facts": ["{\"id\": \"F1\"}", "乱"],
                   "summary_ko": "s", "unknown": 1})
    assert c["shots"] == [{"start_sec": 0}] and c["thumbnail_brief"] == {} and c["titles"] == [] and c["facts"] == [{"id": "F1"}]
    assert "unknown" not in c
    assert [s["no"] for s in w5.number_shots({"shots": [{"no": 1}, {"no": 1}]})["shots"]] == [1, 2]


# ── 评审 ────────────────────────────────────────────────────
HAY = ev.haystack(GOOD_PLAN)


def judge(**over):
    s = scores()
    for k, v in over.items():
        if k in ("blocking", "topic", "minor"):
            continue
        next(x for x in s if x["key"] == k).update(v)
    return ev.judge({"scores": s, "blocking_issues": over.get("blocking", []), "topic_check": over.get("topic", OK_TOPIC), "minor": over.get("minor", [])}, HAY)


def test_judge_pass_line():
    assert judge()["passed"]
    assert not judge(tone={"score": 3})["passed"]
    assert judge(tone={"unresolved": ["小问题"]})["passed"] and not judge(evidence={"unresolved": ["数字没出处"]})["passed"]
    r = judge(blocking=[{"location": "标题", "problem_zh": "标题和内容不符"}])
    assert not r["passed"] and r["issues"][0]["code"] == "blocking"


@pytest.mark.parametrize("quote", ["完全没有写过的句子", "", "的", None, "四星武器…没有这句"])
def test_quote_must_be_in_plan(quote):
    r = judge(tone={"quote_zh": quote})
    assert r["invalid"] == ["tone"] and not r["passed"]


def test_quote_with_ellipsis_ok_and_hidden_fields_not_quotable():
    assert judge(tone={"quote_zh": "四星武器也打满星了……没骗你"})["passed"]
    plan = dict(GOOD_PLAN, rationale_zh="写作代理自己的说明文字")
    assert "写作代理自己" not in ev.haystack(plan) and "rationale_zh" not in ev.plan_view(plan)


# ── 루프 ────────────────────────────────────────────────────
BOARD = {k: GOOD_PLAN[k] for k in ps.SHOT_FIELDS}


class LoopLLM:
    """초안·수정·채점을 순서대로 돌려준다. None 이면 제출 실패(거절)."""

    def __init__(self, drafts, evals, boards=None):
        self.drafts, self.evals, self.seen, self.n = list(drafts), list(evals), [], 0
        self.boards = [BOARD] * 3 if boards is None else list(boards)

    def create(self, system, messages, tools, **kw):
        self.n += 1
        is_board = [t["name"] for t in tools] == ["submit_findings"] and "shots" in tools[0]["input_schema"]["properties"]
        is_eval = [t["name"] for t in tools] == ["submit_findings"] and not is_board
        if is_board:
            self.seen.append(("board", messages[-1]["content"] if len(messages) == 1 else json.dumps(messages[-1]["content"], ensure_ascii=False)))
            item = self.boards.pop(0)
            if item is None:
                return SimpleNamespace(stop_reason="refusal", content=[])
            return SimpleNamespace(stop_reason="tool_use", content=[_tu("submit_findings", dict(copy.deepcopy(item), summary_ko="分镜"), self.n)])
        self.seen.append(("eval" if is_eval else "write", messages[0]["content"]))
        self.tools = getattr(self, "tools", []) + [set() if is_eval else set(tools[-1]["input_schema"]["properties"])]
        item = (self.evals if is_eval else self.drafts).pop(0)
        topic = OK_TOPIC
        if isinstance(item, tuple):
            item, topic = item
        if item is None:
            return SimpleNamespace(stop_reason="refusal", content=[])
        sub = {"summary_ko": "채점", "scores": item, "blocking_issues": [], "topic_check": topic, "minor": []} if is_eval else dict(copy.deepcopy(item), summary_ko="초안")
        return SimpleNamespace(stop_reason="tool_use", content=[_tu("submit_findings", sub, self.n)])

    def count(self, kind):
        return sum(k == kind for k, _ in self.seen)


DRAFT = dict(w5.content_only(GOOD_PLAN), game_id="genshin_impact", rationale_zh="依据")


def ws_ready(**kw):
    ws = Workspace(BiliTask(intent="game_deep_dive", game="原神"), AliasStore.load())
    ws.videos, ws.normalized, ws.keywords = [dict(v, game_ids=["genshin_impact"]) for v in VIDEOS], True, KEYWORDS
    ws.data_sources = [{"name": "test", "origin": "live"}]
    return ws


def edit(n):
    return {"audience_promise_zh": "第%d次" % n}


def play(drafts, evals, ws=None, boards=None):
    ws, llm = ws or ws_ready(), LoopLLM(drafts, evals, boards)
    return w5.run(ws, llm, "写"), ws, llm


def test_hard_failure_never_reaches_evaluator():
    r, ws, llm = play([bad(lambda p: p.update(DRAFT, titles=["短"] * 3)), {"titles": GOOD_PLAN["titles"]}], [scores()])
    assert r["status"] == "validated" and r["drafts_written"] == 2 and llm.count("eval") == 1
    assert "H10" in llm.seen[1][1]  # 수정 요청에는 걸린 항목이 들어간다


def test_three_drafts_max_and_best_is_kept():
    r, ws, llm = play([DRAFT, edit(1), edit(2)], [scores(appeal=3), scores(3, appeal=2), scores(appeal=1)])
    assert r["status"] == "needs_review" and llm.count("write") == 3
    v = ws.cache["plan_validation"]
    assert v["attempt"] == 1 and len(v["rounds"]) == 3 and v["stop_reason"] == "写满 3 稿"  # 마지막이 아니라 가장 좋은 1번
    assert w5.assemble_plan(ws)["plan_id"].endswith("-v1")


def test_stops_early_without_progress():
    r, ws, llm = play([DRAFT, edit(1)], [scores(appeal=3), scores(appeal=3)])
    assert llm.count("write") == 2 and "分数没有提高" in r["stop_reason"]


def test_budget_stops(monkeypatch):
    monkeypatch.setattr(config, "PLAN_BUDGET_USD", 0.0)
    r, ws, llm = play([DRAFT], [scores(appeal=3)])
    assert llm.count("write") == 1 and "费用到上限" in r["stop_reason"]


def test_invalid_evaluation_is_not_pass_and_not_rewritten():
    nonsense = [dict(s, quote_zh="瞎编的引用内容") for s in scores(5)]
    r, ws, llm = play([DRAFT], [nonsense, nonsense])  # 한 번 다시 내게 하고, 그래도 틀리면 무효
    assert r["status"] == "needs_review" and llm.count("write") == 1 and r["stop_reason"] == "评审没有给出有效结果"
    r, ws, llm = play([DRAFT], [None])
    assert r["status"] == "needs_review" and llm.count("write") == 1


def test_writer_failure():
    r, ws, llm = play([None], [])
    assert not r["ok"] and "planner" not in ws.findings
    r, ws, llm = play([DRAFT, None], [scores(appeal=3)])  # 다시 쓰기에 실패하면 앞 원고를 남긴다
    assert r["ok"] and r["status"] == "needs_review" and ws.cache["plan_validation"]["attempt"] == 1


def test_revision_without_change_stops():
    r, ws, llm = play([DRAFT, {}], [scores(appeal=3)])
    assert r["stop_reason"] == "返工没有改动任何内容" and llm.count("eval") == 1


def test_thread_removed_when_finished():
    r, ws, _ = play([DRAFT], [scores()])
    assert "plan_thread" not in ws.cache and config.PLAN_GRAPH_DB.stat().st_mode & 0o077 == 0
    import sqlite3
    assert sqlite3.connect(str(config.PLAN_GRAPH_DB)).execute("select count(*) from checkpoints").fetchone()[0] == 0


def test_evaluator_does_not_see_writer_notes():
    _, _, llm = play([dict(DRAFT, rationale_zh="我觉得这稿很好")], [scores()])
    assert "我觉得这稿很好" not in llm.seen[1][1] and "评分标准" in llm.seen[1][1]


def test_truncated_output_is_not_a_submission():
    class Cut:
        def create(self, *a, **kw):
            return SimpleNamespace(stop_reason="max_tokens", content=[_tu("submit_findings", {"summary_ko": "x"}, 1)])
    r, warns = run_tool_loop(Cut(), ws_ready(), "t", "", [], {}, "hi", "submit_findings", 3)
    assert r is None and "max_tokens" in warns[0]


# ── 사람과 이어지는 부분 ─────────────────────────────────────
def test_low_scores_still_offer_approval_and_cost_cap_hides_rewrite(go, monkeypatch):  # noqa: F811
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.GIVE_UP), "")], reviewer_passes_from=99)
    assert n8n.sent[1]["choices"] == [hr.APPROVE, hr.REWRITE, hr.GIVE_UP]     # 점수 미달은 사람이 보고 정한다
    assert "① 选题价值：2 分" in n8n.sent[1]["html"] and "没有全部达标" in n8n.sent[1]["html"]
    monkeypatch.setattr(config, "PLAN_BUDGET_USD", 0.0)
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.APPROVE), "")])
    assert n8n.sent[1]["choices"] == [hr.APPROVE, hr.GIVE_UP]


def test_rewrite_then_close_program_then_resume(go):  # noqa: F811
    # 打回 → 다시 씀 → 두 번째 승인을 기다리다 프로그램 종료 → 새 프로세스(새 슈퍼바이저)에서 이어서 승인
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.REWRITE), "开头太慢"), None])
    assert d["resume_from"] and d["plan"]["plan_id"].endswith("-v2")
    n8n.answers = [(pick(hr.REWRITE), "还是慢"), (pick(hr.APPROVE), "可以")]
    llm2 = LLM([ASK, DONE])
    llm2.revisions.append("(앞 실행의 수정)")  # 가짜 작성 에이전트가 앞 실행과 다른 내용을 내도록
    r = BiliSupervisor(llm=llm2, alias_store=AliasStore.load()).resume(Path(d["resume_from"])).to_dict()
    assert r["plan"]["status"] == "validated" and r["plan"]["plan_id"].endswith("-v3")
    assert "开头太慢" in llm2.revisions[-1] and "还是慢" in llm2.revisions[-1] and not llm2.contexts  # 앞 단계·첫 작성은 다시 하지 않음
    assert len([p for p in n8n.sent if p["stage"] == "plan"]) == 3  # 같은 양식을 두 번 보내지 않는다


def test_n8n_fails_while_sending_plan_form(go, monkeypatch):  # noqa: F811
    real = FakeN8n.submit

    def submit(self, payload):
        if payload["stage"] == "plan":
            raise ReviewUnavailable("n8n down")
        return real(self, payload)
    monkeypatch.setattr(FakeN8n, "submit", submit)
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, "")])
    assert d["plan"]["status"] == "needs_review" and any("사람 승인을 받지 못함" in w for w in d["warnings"])


def test_lost_loop_record_fails_closed(go):  # noqa: F811
    d, n8n, _, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), None])
    config.PLAN_GRAPH_DB.unlink()
    n8n.answers = [(pick(hr.APPROVE), "")]
    r = BiliSupervisor(llm=LLM([ASK, DONE]), alias_store=AliasStore.load()).resume(Path(d["resume_from"])).to_dict()
    assert r["plan"]["status"] == "needs_review" and any("저장 기록이 없습니다" in w for w in r["warnings"])


def test_form_address_is_not_in_loop_database(go):  # noqa: F811
    go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), None])
    assert b"SECRET" not in config.PLAN_GRAPH_DB.read_bytes()


# ── 2026-12-03 실제 실행에서 나온 문제 ────────────────────────
def test_leaked_json_in_text_is_caught():
    p = bad(lambda p: p.update(rationale_zh="……未收到修订请求。\",\"audience_promise_zh\":\"给喜欢原神的观众"))
    assert "FORMAT" in codes(p)
    assert "FORMAT" not in codes(bad(lambda p: p.update(rationale_zh="他说\"好\"，\"真的\"：没问题")))


def test_leaked_string_field_goes_back_to_its_place():
    c = w5.coerce({"rationale_zh": "依据\\n第二行。\",\"audience_promise_zh\":\"给喜欢原神的观众。"})
    assert c["rationale_zh"] == "依据\n第二行。" and c["audience_promise_zh"] == "给喜欢原神的观众。"
    kept = w5.coerce({"rationale_zh": "依据\",\"shots\":\"[乱", "audience_promise_zh": "原来的"})  # 되돌릴 수 없는 모양은 그대로 두고 FORMAT 이 잡는다
    assert kept["audience_promise_zh"] == "原来的" and ps.LEAKED_JSON.search(kept["rationale_zh"])


def test_other_games_activity_is_not_this_games():
    ws = ws_ready()
    ws.videos = [dict(VIDEOS[0], game_ids=["genshin_impact"]),
                 dict(VIDEOS[1], title="⚡全盛时期的翁法罗斯⚡", mission_id=4073717, game_ids=["honkai_star_rail", "genshin_impact"]),
                 dict(VIDEOS[2], title="三角洲行动 新赛季", mission_id=99, game_ids=["delta_force"])]
    assert [e["mission_id"] for e in w5.official_activities(ws, "genshin_impact")] == [11]
    assert list(w5.evidence(ws, "genshin_impact")["activity"]) == ["11"]


def test_failed_rewrite_is_not_counted_as_a_draft():
    r, ws, llm = play([DRAFT, None], [scores(appeal=3)])
    assert r["drafts_written"] == 1 and r["evaluated"] == 1 and "没有交出新稿" in r["stop_reason"]


def test_fact_evidence_carries_quotes():
    pb = {"stats": {}, "videos": [{"bvid": "BVp", "title": "t", "author": "a", "metrics": {}, "segments": [{"start": 1, "quote_zh": "原文"}]}]}
    assert ps.evidence_index([], [], [], pb)["video"]["BVp"]["segments"][0]["quote_zh"] == "原文"


def test_llm_wrapper_streams_long_output():
    import anthropic
    import httpx
    ev_ = [("message_start", {"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [],
                              "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 3, "output_tokens": 0}}}),
           ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "t", "name": "submit_findings", "input": {}}}),
           ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": "{\"summary_ko\": \"완\"}"}}),
           ("content_block_stop", {"type": "content_block_stop", "index": 0}),
           ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None}, "usage": {"output_tokens": 7}}),
           ("message_stop", {"type": "message_stop"})]
    body = "".join("event: %s\ndata: %s\n\n" % (n, json.dumps(d)) for n, d in ev_)
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
    from bili_agent.agents.loop import LLM as Real
    c = anthropic.Anthropic(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    r = Real(c).create("s", [{"role": "user", "content": "x"}], [], agent="plan_writer", multi_turn=True)
    assert sent[0]["system"][0]["cache_control"] == sent[0]["cache_control"] == {"type": "ephemeral"}
    assert sent[0]["output_config"] == {"effort": config.EFFORT["plan_writer"]}
    Real(c).create("s", [{"role": "user", "content": "x"}], [], agent="처음 보는 에이전트")
    assert "cache_control" not in sent[1] and "output_config" not in sent[1]
    assert sent[0]["stream"] is True and sent[0]["max_tokens"] == config.MAX_TOKENS
    assert r.stop_reason == "tool_use" and r.content[0].input == {"summary_ko": "완"} and r.usage.output_tokens == 7


# ── 2026-12-03 사용자 요청: 选题限制 · 세부에 너그럽게 · 비용 ───────────
BAD_TOPIC = dict(OK_TOPIC, audience_is_players=False, reason_zh="在教 UP 主起标题")


@pytest.mark.parametrize("topic", [BAD_TOPIC, dict(OK_TOPIC, needs_offline_shoot=True), json.dumps(BAD_TOPIC)])
def test_topic_limits_block_even_full_marks(topic):
    s = scores(5)
    r = ev.judge({"scores": s, "blocking_issues": [], "topic_check": topic, "minor": []}, HAY)
    assert not r["passed"] and [i["code"] for i in r["issues"]] == ["topic"]


@pytest.mark.parametrize("topic", [None, "x", {}, {"audience_is_players": "yes", "needs_offline_shoot": False}])
def test_missing_topic_check_is_not_a_pass(topic):
    r = ev.judge({"scores": scores(5), "blocking_issues": [], "topic_check": topic}, HAY)
    assert not r["passed"] and r["invalid"] == ["topic_check"]
    assert any(p.startswith("缺少 topic_check") for p in ev.submission_problems({"scores": scores(5), "topic_check": topic}, HAY))


def test_minor_notes_never_block_but_are_shown():
    r = judge(minor=["镜头 3 字号可以大一点", " "])
    assert r["passed"] and r["minor"] == ["镜头 3 字号可以大一点"]
    md = plan_rules.plan_to_markdown(GOOD_PLAN, {"rule_check": ps.check(GOOD_PLAN, EVIDENCE), "reviewer": r})
    assert "小细节" in md and "字号可以大一点" in md
    assert "字号可以大一点" in hr._plan_html(GOOD_PLAN, {"passed": True, "reviewer": r}, 1, True, 0.5)


def test_off_topic_draft_loses_to_lower_score_on_topic():
    r, ws, llm = play([DRAFT, edit(1), edit(2)], [(scores(5), BAD_TOPIC), scores(appeal=3), scores(appeal=2)])
    assert ws.cache["plan_validation"]["attempt"] == 2
    assert not any("shots" in t for t in llm.tools)  # 内容 단계에서는 分镜 을 쓸 수 없다


def test_partial_revision_gets_evidence_in_message():
    r, ws, llm = play([DRAFT, edit(1)], [scores(appeal=3), scores()])
    assert r["status"] == "validated" and "근거 요약" in llm.seen[2][1] and "fact_sources" in llm.seen[2][1]


def test_evaluator_gets_full_detail_only_for_used_videos():
    full = {"title": "t", "hook": {}, "title_pattern_zh": "p", "segments": [{"quote_zh": "原文"}], "tier": "A"}
    vs = ev._videos_for_review({"reference_videos": [{"bvid": "BVa"}], "facts": [{"source_ref": "BVb"}]},
                               {"videos": [dict(full, bvid=b) for b in ("BVa", "BVb", "BVc")]})
    assert ["segments" in v for v in vs] == [True, True, False]


def test_cost_uses_cache_prices_and_is_split_by_agent():
    from bili_agent.agents import loop
    ws = ws_ready()
    u = SimpleNamespace(input_tokens=1_000_000, cache_read_input_tokens=1_000_000, cache_creation_input_tokens=1_000_000, output_tokens=100_000)
    loop._record_usage(ws, SimpleNamespace(usage=u), "a")
    loop._record_usage(ws, SimpleNamespace(), "b")
    c = loop.usage_with_cost(ws)
    assert c["input_tokens"] == 3_000_000 and c["estimated_cost_usd"] == 2 + 2.5 + 0.1 + 1 and c["by_agent"]["b"]["estimated_cost_usd"] == 0
    assert loop.usage_with_cost(ws_ready())["llm_calls"] == 0


def test_music_library_is_an_asset_source_not_a_shot_source():
    assert "音乐/音效库" in w5.PLAN_PROPS["assets_needed"]["items"]["properties"]["source"]["enum"]
    assert "H3" in {w["code"] for w in ps.check_shots(bad(lambda p: p["shots"][0].update(source="音乐/音效库")))["warnings"]}



def test_the_writer_hands_over_a_cover_prompt():
    # 2026-12-15 사용자: 封面 설명 말고 창작자가 복사해서 생图 모델에 넣을 提示词 를 준다
    tb = w5.PLAN_PROPS["thumbnail_brief"]
    assert "image_prompt_zh" in tb["properties"] and "image_prompt_zh" in tb["required"]
    plan = copy.deepcopy(GOOD_PLAN)
    plan["thumbnail_brief"]["image_prompt_zh"] = "角色立绘居中，背景深色，大字「零命也能满分」，16:9横版视频封面，高清"
    assert "生图提示词：角色立绘居中" in plan_rules.plan_to_markdown(plan)
    assert "生图提示词" not in plan_rules.plan_to_markdown(GOOD_PLAN)  # 그 전 기획안은 줄이 없다

# ── 2026-12-03 사용자: 内容企划 관점에서 평가 ──────────────────
def test_evaluator_judges_content_not_shots():
    view = ev.plan_view(GOOD_PLAN)
    assert not set(ps.SHOT_FIELDS) & set(view) and "interaction_points" in view
    assert "满星结算画面弹出" not in ev.haystack(GOOD_PLAN)  # 화면 설명은 채점 근거가 아니다
    assert list(ev.RUBRIC) == ["appeal", "substance", "differentiation", "structure", "packaging", "tone", "evidence"]


# ── 分镜 은 내용이 통과·승인된 뒤에 ────────────────────────────
def test_storyboard_written_once_after_content_passes():
    r, ws, llm = play([DRAFT, edit(1)], [scores(appeal=3), scores()])
    assert [k for k, _ in llm.seen] == ["write", "eval", "write", "eval", "board"]
    p = w5.assemble_plan(ws)
    assert len(p["shots"]) == 10 and p["audience_promise_zh"] == "第1次" and ws.cache["plan_validation"]["storyboard"]["passed"]


def test_no_storyboard_for_failed_content():
    r, ws, llm = play([DRAFT, None], [scores(appeal=3)])
    assert r["status"] == "needs_review" and llm.count("board") == 0 and not w5.assemble_plan(ws)["shots"]


def test_storyboard_with_danmaku_is_sent_back_once():
    bad_board = dict(BOARD, shots=[dict(x, visual_zh="弹幕飘过") for x in GOOD_PLAN["shots"]])
    r, ws, llm = play([DRAFT], [scores()], boards=[bad_board, BOARD])
    assert llm.count("board") == 2 and "弹幕" in [t for k, t in llm.seen if k == "board"][1] and ws.cache["plan_validation"]["storyboard"]["passed"]
    r, ws, llm = play([DRAFT], [scores()], boards=[bad_board, bad_board])  # 그래도 남으면 결과에 표시
    assert r["status"] == "validated" and any("分镜还有必须改的地方" in w for w in ws.warnings)


def test_storyboard_cannot_change_approved_content():
    r, ws, llm = play([DRAFT], [scores()], boards=[dict(BOARD, titles=["偷偷换掉的标题一号", "二", "三"], script_sections=[])])
    assert w5.assemble_plan(ws)["titles"] == GOOD_PLAN["titles"] and w5.assemble_plan(ws)["script_sections"] == GOOD_PLAN["script_sections"]


def test_old_draft_with_shots_is_cleaned_when_rewritten():
    old = dict(DRAFT, **BOARD)
    r, ws, llm = play([old, edit(1)], [scores(appeal=3), scores()])
    assert "满星结算画面弹出" not in llm.seen[2][1]


def test_approval_survives_storyboard_and_form_has_no_shots(go):  # noqa: F811
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.APPROVE), "开头快一点")])
    assert d["plan"]["status"] == "validated" and len(d["plan"]["shots"]) == 10 and llm.boards == 1
    assert "分镜表" not in n8n.sent[1]["html"] and "批准以后" in n8n.sent[1]["html"]
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.GIVE_UP), "")])
    assert not d["plan"]["shots"] and not hasattr(llm, "boards")


def test_failed_storyboard_can_be_resumed_without_asking_again(go, monkeypatch):  # noqa: F811
    real = w5.storyboard
    monkeypatch.setattr(w5, "storyboard", lambda *a: None)
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.APPROVE), "")])
    assert d["plan"]["status"] == "validated" and not d["plan"]["shots"] and d["resume_from"]
    monkeypatch.setattr(w5, "storyboard", real)
    r = BiliSupervisor(llm=LLM([ASK, DONE]), alias_store=AliasStore.load()).resume(Path(d["resume_from"])).to_dict()
    assert r["plan"]["status"] == "validated" and len(r["plan"]["shots"]) == 10 and r["resume_from"] is None
    assert len([p for p in n8n.sent if p["stage"] == "plan"]) == 1 and not Path(d["resume_from"]).exists()


# ── H17 확정된 결론 (2026-12-14 사용자: 확인할 수 없는 논쟁을 영상에서 늘어놓지 않는다) ─────
@pytest.mark.parametrize("text", [  # 실제 GTA6 기획안에서 나온 말
    "有来源说做完《What's in the bag?》后房子开放；也有玩家反馈，第二章地板互动不可用。", "没提示的话就等第三章。有来源实测，红区消失。",
    "各家说法不统一，我只告诉你有这些报告。", "金额有分歧：一说始终 $5,000，一说等于你存的数额。", "数额：来源说法不一", "这点尚未证实", "这点我没法下定论。",
    "有些观点认为该存，而又有些观点认为不该存", "帮大家验证数额到底固定不固定", "据说能拿两次", "这个我还没查到", "目前没有定论"])
def test_wavering_lines_are_caught(text):
    assert ps.hedge(text)


@pytest.mark.parametrize("text", [
    "第二章就能回去取，从北边绕进去。", "很多人以为存得越多拿得越多，其实固定 $5,000。", "急用钱第二章去，想省事第三章去。", "数据说明这把武器更强", "根据传送点的位置，往左走",
    "没有人说话的时候按三角", "你是第二章就取了，还是等到第三章？", "他手里有证据说明自己没撒谎", "有攻略的同学可以跳过", "地图上有说明", "再确认一次就能取走", "未确认订单会自动取消"])
def test_settled_lines_are_left_alone(text):
    assert not ps.hedge(text)


def test_wavering_plan_is_rejected_unless_the_topic_is_a_debate():
    waver = bad(lambda p: p["script_sections"][2].update(points_zh=p["script_sections"][2]["points_zh"] + "这点各家说法不统一。"))
    e = [x for x in ps.check(waver, EVIDENCE)["errors"] if x["code"] == "H17"]
    assert e and e[0]["location"] == "正文" and "说法不统一" in e[0]["problem"]
    assert "H17" not in {x["code"] for x in ps.check(waver, EVIDENCE, settled=False)["errors"]}
    shot = bad(lambda p: p["shots"][2].update(line_zh="有玩家说能拿两次"))
    assert "H17" in {x["code"] for x in ps.check_shots(shot)["errors"]} and "H17" not in {x["code"] for x in ps.check_shots(shot, False)["errors"]}


# ── H18: 아무도 녹화하지 않는다 (2026-12-14 사용자가 직접 녹화 편집 방식을 없앰) ──
@pytest.mark.parametrize("fn", [
    lambda p: p["shots"][1].update(source="自录"),
    lambda p: p["shots"][1].update(visual_zh="主播自录：第二章小地图上的红区"),
    lambda p: p["shots"][1].update(visual_zh="UP主录屏：诺艾尔挥剑"),
    lambda p: p["shots"][1].update(framing_zh="录屏时把小地图放大"),
    lambda p: p["shots"][1].update(line_zh="这一段我录给你看"),
    lambda p: p["assets_needed"][0].update(how_to_get_zh="用自己的账号录制，使用 OBS"),
    lambda p: p["assets_needed"][0].update(source="自录"),
])
def test_storyboard_never_asks_anyone_to_record(fn):
    assert "H18" in {e["code"] for e in ps.check_shots(bad(fn))["errors"]}


@pytest.mark.parametrize("fn", [
    lambda p: p["script_sections"][2].update(points_zh="我录了三遍给你看，四星队能打满星。"),
    lambda p: p["hooks"][0].update(line_zh="原神大剑挥一下就僵直？我拿实机录屏来对照。"),
    lambda p: p["copyright_checklist"].append("不引用他人画面，全部自己录制"),
    lambda p: p["hooks"][0].update(line_zh="这个位置我亲自实测过，真的能拿到。"),
])
def test_plan_never_claims_own_recording(fn):
    assert "H18" in codes(bad(fn), pb=PB)


@pytest.mark.parametrize("text", ["操作讲解用图示和文字标注完成，图示为自制示意，不使用他人录屏", "不搬运他人录屏或直播画面", "禁止录屏转载", "没有录制任何画面"])
def test_promising_not_to_use_recordings_is_fine(text):
    """2026-12-14 사이트: 첫 문장 때문에 세 원고가 모두 떨어졌다."""
    assert "H18" not in codes(bad(lambda p: p["copyright_checklist"].append(text)), pb=PB)
    assert "H18" not in {e["code"] for e in ps.check_shots(bad(lambda p: p["assets_needed"][0].update(how_to_get_zh=text)))["errors"]}


@pytest.mark.parametrize("text", ["登录界面弹出", "我登录之后第一件事", "我打破了记录", "新纪录诞生的结算画面", "图鉴里收录的角色", "墙上的录音机", "主播台上的奖杯"])
def test_ordinary_words_are_not_recording(text):
    assert "H18" not in {e["code"] for e in ps.check_shots(bad(lambda p: p["shots"][1].update(visual_zh=text, line_zh="全程一共只用了四十秒钟")))["errors"]}
    assert "H18" not in codes(bad(lambda p: p["hooks"][0].update(line_zh=text)), pb=PB)

