"""5 기획안: 창작자가 방향을 정한 작업에서 작성·评审·중단이 그 방향을 지키는가 (네트워크·API 키 없음)."""
import copy
import json

import pytest

from bili_agent import config, site_worker as sw
from bili_agent.agents.supervisor import worker_context
from bili_agent.agents.workers import w5_evaluator as ev
from bili_agent.agents.workers import w5_planner as w5
from bili_agent.agents.workers import w5_researcher as rs
from bili_agent.agents.workers import w7_human_review as hr

from .test_human_review import ASK, DONE, PLAN, PRE
from .test_pipeline import no_net  # noqa: F401 (fixture)
from .test_plan import OK_TOPIC, scores
from .test_plan_loop import DRAFT, HAY, LoopLLM, ws_ready
from .test_site_worker import FIRST, site  # noqa: F401 (fixture)

TOPIC = "第三章的杰森露西娅如何去健身维持肌肉"
ON = dict(OK_TOPIC, follows_direction=True)
U = "https://guide.example/gym"


def found(n=6, **over):
    facts = [{"id": "G%d" % i, "question_id": "Q1" if i <= 2 else "Q2", "claim_zh": "事实%d" % i, "quote": "quote %d" % i, "title": "Gym", "url": U}
             for i in range(1, n + 1)]
    qs = [{"id": "Q1", "question_zh": "去哪健身", "status": rs.FOUND, "answer_zh": "没核对过的总结", "missing_zh": "", "facts": ["G1", "G2"], "sites": 2},
          {"id": "Q2", "question_zh": "怎么练", "status": rs.FOUND, "answer_zh": "没核对过的总结", "missing_zh": "", "facts": [f["id"] for f in facts[2:]], "sites": 1},
          {"id": "Q3", "question_zh": "能练到几级", "status": rs.MISSING, "answer_zh": "没核对过的总结", "missing_zh": "没有网页写上限", "facts": [], "sites": 0}]
    return dict({"game_id": "genshin_impact", "topic_zh": "第三章去哪健身", "angle_zh": "照着做", "facts": facts, "dropped": [], "pages_read": 1,
                 "searches": ["GTA6 健身", "GTA6 健身", "gta 6 gym"], "pages": [{"title": "Gym", "url": U}], "direction": TOPIC, "kind": rs.FACTUAL,
                 "questions": qs, "enough": True, "corrections": [], "alternatives_zh": []}, **over)


def web(*ids):
    return [{"id": "F%d" % i, "claim_zh": "事实", "source_kind": "web", "source_ref": g} for i, g in enumerate(ids, 1)]


GOOD = dict(DRAFT, facts=web("G1", "G3", "G4", "G5", "G6"))


@pytest.fixture
def plan(monkeypatch):
    """조사 결과를 정해 두고 기획안 단계만 돌린다."""
    monkeypatch.setattr(config, "PLAN_RESEARCH", True)

    def go(drafts, evals, research=None, topic=TOPIC):
        ws, llm = ws_ready(), LoopLLM(drafts, evals)
        ws.task.topic = topic
        ws.findings["analyst"] = {"summary_ko": "발매 시간 안내가 유행"}

        def fake(ws_, *a, **k):
            if research:
                ws_.cache["game_research"] = copy.deepcopy(research)
            return research
        monkeypatch.setattr(rs, "research", fake)
        return w5.run(ws, llm, "game_id=genshin_impact 几点能玩 을 추천, 방향은 참고용", "분석 요약: 발매 시간 안내가 유행"), ws, llm
    return go


def test_writer_gets_the_direction_and_not_the_supervisors_advice(plan):
    r, ws, llm = plan([GOOD], [(scores(), ON)], found())
    assert r["status"] == "validated"
    first = llm.seen[0][1]
    assert "「%s」" % TOPIC in first and ws.today in first and "几点能玩" not in first and "발매 시간" not in first


def test_plan_context_uses_trends_only_for_packaging():
    ws = ws_ready()
    ws.findings["analyst"] = {"summary_ko": "발매 시간이 유행", "claims": ["x"], "duration_advice": {"recommended_bucket": "1-3분"}, "title_review": {}}
    free = w5.h_get_plan_context(ws)
    ws.task.topic = TOPIC
    ws.cache["game_research"] = found()
    ctx = w5.h_get_plan_context(ws)
    key = next(k for k in ctx if k.startswith("direction"))
    assert ctx[key] == TOPIC and set(ctx["analysis"]) == {"duration_advice", "title_review"} and "title_benchmark" in ctx
    src = lambda c: next(v for k, v in c.items() if k.startswith("fact_sources"))  # noqa: E731
    assert src(free)["hot_keyword"] and not src(ctx)["hot_keyword"]
    assert "score" in free and "score" not in ctx and not any(k.startswith("direction") for k in free)
    text = json.dumps(ctx, ensure_ascii=False)
    assert "没核对过的总结" not in text and "没有网页写上限" in text  # 대조하지 못한 요약은 주지 않고, 무엇이 없는지는 알려 준다


def test_nothing_found_stops_instead_of_changing_the_topic(plan):
    r, ws, llm = plan([], [], found(enough=False, alternatives_zh=["健身房都在哪", "会员值不值"]))
    assert not r["ok"] and llm.seen == [] and ws.cache["plan_stopped"] == "no_material" and "plan_draft" not in ws.cache
    assert "健身房都在哪" in r["reason"] and any("没有换题" in w for w in ws.warnings)


def test_broken_research_stops_too(plan):
    r, ws, llm = plan([], [], None)
    assert not r["ok"] and llm.seen == [] and ws.cache["plan_stopped"] == "research_failed"


def test_without_a_direction_missing_research_does_not_stop(plan):
    r, ws, _ = plan([DRAFT], [scores()], None, topic="")
    assert r["ok"] and "plan_stopped" not in ws.cache


def test_plan_must_use_what_was_found(plan):
    few = dict(DRAFT, facts=web("G3", "G4"))
    r, ws, llm = plan([few, {"facts": GOOD["facts"]}], [(scores(), ON)], found())
    assert r["status"] == "validated" and r["drafts_written"] == 2
    assert "没有用上直接回答创作者方向的事实（Q1 去哪健身）" in llm.seen[1][1] and "只用了 2 条" in llm.seen[1][1]
    assert TOPIC in llm.seen[1][1]  # 고칠 때도 방향이 보인다


def test_creative_direction_needs_no_facts():
    ws = ws_ready()
    ws.task.topic, ws.cache["plan_draft"] = "搞笑小剧场", copy.deepcopy(DRAFT)
    ws.cache["game_research"] = found(0, kind=rs.CREATIVE)
    assert not [e for e in w5.rule_check(ws)["errors"] if e["code"] == "H16"]


@pytest.mark.parametrize("topic,said", [("新手攻略，1 分钟左右", True), ("三分钟讲清圣遗物", True), ("5min 速通", True), (TOPIC, False), ("第3章怎么过", False)])
def test_length_in_the_direction(topic, said):
    assert bool(w5.HAS_LENGTH.search(topic)) is said


@pytest.mark.parametrize("over,code", [({"follows_direction": False}, "direction"), ({"expired": True}, "expired")])
def test_off_topic_or_expired_is_flagged_to_the_person(over, code):
    r = ev.judge({"scores": scores(5), "blocking_issues": [], "topic_check": dict(ON, **over), "minor": []}, HAY, TOPIC)
    assert not r["passed"] and [i["code"] for i in r["issues"]] == [code] and "换成" not in r["issues"][0]["fix_hint"].replace("换成现在", "")
    assert not hr.machine_ok({"rule_check": {"passed": True}, "reviewer": r})


def test_reviewer_must_judge_the_direction():
    need = ev.submit_tool(TOPIC)["input_schema"]["properties"]["topic_check"]["required"]
    assert "follows_direction" in need and "follows_direction" not in ev.submit_tool()["input_schema"]["properties"]["topic_check"]["required"]
    assert ev.judge({"scores": scores(5), "topic_check": OK_TOPIC}, HAY, TOPIC)["invalid"] == ["topic_check"]
    assert ev.judge({"scores": scores(5), "topic_check": OK_TOPIC}, HAY)["passed"]


def test_reviewer_sees_direction_date_and_open_questions(plan):
    _, ws, llm = plan([GOOD], [(scores(), ON)], found())
    msg = json.loads(next(m for k, m in llm.seen if k == "eval"))
    assert msg["创作者定的方向(原话，绝对优先)"] == TOPIC and msg["今天"] == ws.today and "今日热搜" not in msg
    assert {"question_zh": "能练到几级", "status": rs.MISSING} in msg["按方向查资料的结果"]


def test_off_topic_draft_is_rewritten_with_full_evidence(plan):
    off = dict(ON, follows_direction=False, reason_zh="讲的是几点能玩")
    r, _, llm = plan([GOOD, {"audience_promise_zh": "按方向重写"}], [(scores(5), off), (scores(), ON)], found())
    assert r["status"] == "validated" and "没有按创作者定的方向写：讲的是几点能玩" in llm.seen[2][1]


# ── 사이트 ────────────────────────────────────────────────
def test_site_refunds_and_shows_where_it_looked(site, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "PLAN_RESEARCH", True)
    calls = []

    def fake(ws, *a, **k):
        calls.append(1)
        ws.cache["game_research"] = found(enough=False, alternatives_zh=["健身房都在哪"])
    monkeypatch.setattr(rs, "research", fake)
    out, done, llm = site(PRE + [PLAN, PLAN, ASK, DONE], idea=TOPIC)  # 슈퍼바이저가 다시 불러도 조사는 한 번
    assert out == "failed" and done["p_error"] == "no_material" and not done.get("p_plan") and len(calls) == 1 and not llm.contexts
    r = done["p_review"]["research"]
    assert r["direction"] == TOPIC and not r["enough"] and r["searches"] == ["GTA6 健身", "gta 6 gym"] and r["alternatives_zh"] == ["健身房都在哪"]
    assert r["questions"][0]["facts"] == [{"claim_zh": "事实1", "url": U}, {"claim_zh": "事实2", "url": U}]
    assert r["questions"][0]["missing_zh"] == "" and r["questions"][2]["missing_zh"] == "没有网页写上限"


def test_site_review_carries_the_research(site):  # noqa: F811
    _, done, _ = site(FIRST)
    assert done["p_review"]["research"] is None  # 조사를 끈 실행
    class W:  # noqa: E301
        cache = {"game_research": {k: v for k, v in found().items() if k not in ("direction", "questions", "enough", "corrections", "alternatives_zh")}}
    r = sw.research_for_site(W)
    assert r["direction"] == "" and r["questions"] == [] and r["pages"] and r["enough"]


def test_overruled_facts_reach_the_creator_and_reviewer_but_not_the_writer(plan):
    no = [{"claim_zh": "存多少拿多少", "url": U, "quote": "q", "why_zh": "只是转述"}]
    _, ws, llm = plan([GOOD], [(scores(), ON)], found(overruled=no))
    assert sw.research_for_site(ws)["overruled"] == [{"claim_zh": "存多少拿多少", "url": U, "why_zh": "只是转述"}]
    assert "存多少拿多少" not in json.dumps(w5.h_get_plan_context(ws, "genshin_impact"), ensure_ascii=False)


def test_every_agent_is_told_the_date():
    ws = ws_ready()
    assert ws.today in worker_context(ws)
