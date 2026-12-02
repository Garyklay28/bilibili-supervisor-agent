"""5 기획안 · 资料 조사: 원문 대조, 루프 연결, 硬标准 H14 (네트워크·API 키 없음)."""
import copy
import json
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest

from bili_agent import config
from bili_agent.agents import loop
from bili_agent.agents.workers import w5_planner as w5
from bili_agent.agents.workers import w5_researcher as rs
from bili_agent.tools import plan_rules
from bili_agent.tools import plan_standards as ps

from .test_plan import EVIDENCE, GOOD_PLAN, _tu, scores
from .test_plan_loop import DRAFT, LoopLLM, edit, ws_ready

URL = "https://wiki.biligame.com/ys/体力"
TEXT = "体力上限为240点。攀爬、冲刺、滑翔都会消耗体力，体力耗尽时会从空中坠落。"
F_OK = {"claim_zh": "滑翔会消耗体力", "url": URL, "quote": "攀爬、冲刺、滑翔都会消耗体力"}
F_NUM = {"claim_zh": "体力上限是240点", "url": URL, "quote": "体力上限为240点"}
GAME = {"game_id": "genshin_impact", "zh": "原神", "en": "Genshin"}


@pytest.fixture(autouse=True)
def research_on(monkeypatch):
    monkeypatch.setattr(config, "PLAN_RESEARCH", True)


def fetched(url=URL, text=TEXT):
    return NS(type="web_fetch_tool_result", content=NS(type="web_fetch_result", url=url, retrieved_at="2026-12-03T00:00:00Z",
                                                       content=NS(type="document", title="体力", source=NS(type="text", data=text))))


def found(*facts, fetch=True, stop="tool_use", submit=True, topic="体力够不够用"):
    blocks = [fetched()] if fetch else []
    if submit:
        blocks.append(_tu("submit_findings", {"summary_ko": "조사", "topic_zh": topic, "angle_zh": "a", "facts": [dict(f) for f in facts]}, 900))
    return NS(stop_reason=stop, content=blocks)


class Researcher:
    def __init__(self, *turns):
        self.turns, self.calls = list(turns), []

    def create(self, system, messages, tools, **kw):
        self.calls.append((copy.copy(messages), tools, kw))
        return self.turns.pop(0)


def run(*turns, ws=None, comments=()):
    ws, llm = ws or ws_ready(), Researcher(*turns)
    return rs.research(ws, llm, {"游戏": "原神"}, GAME, list(comments)), ws, llm


# ── 원문 대조 ─────────────────────────────────────────────
PAGES = {}
rs.collect_pages(NS(content=[fetched()]), PAGES)


def test_verified_facts_are_kept_with_ids():
    r, ws, llm = run(found(F_OK, F_NUM))
    assert [f["id"] for f in r["facts"]] == ["G1", "G2"] and r["facts"][0]["url"] == URL and r["dropped"] == []
    assert ws.cache["game_research"] == r and json.dumps(r, ensure_ascii=False)
    assert {t["type"] for t in llm.calls[0][1] if "type" in t and t["type"].startswith("web_")} == {"web_search_20260209", "web_fetch_20260209"}
    assert all(t["allowed_callers"] == ["direct"] for t in llm.calls[0][1] if t["name"].startswith("web_")) and llm.calls[0][2]["multi_turn"]


@pytest.mark.parametrize("bad", [
    dict(F_OK, quote="滑翔时不会消耗任何体力"),                    # 페이지에 없는 인용
    dict(F_OK, quote="滑翔"),                                     # 너무 짧은 인용
    dict(F_OK, url="https://example.com/never-read"),             # 읽지 않은 페이지
    dict(F_NUM, claim_zh="体力上限是280点"),                       # 인용에 없는 숫자
    dict(F_OK, claim_zh=" "),
])
def test_unverifiable_fact_is_rejected_once_then_dropped(bad):
    assert rs.fact_problem(bad, PAGES) and not rs.fact_problem(F_OK, PAGES)
    r, ws, llm = run(found(bad, F_OK), found(bad, F_OK))
    assert [f["claim_zh"] for f in r["facts"]] == [F_OK["claim_zh"]] and len(r["dropped"]) == 1 and len(llm.calls) == 2


def test_rejected_fact_can_be_fixed():
    r, _, _ = run(found(dict(F_OK, quote="不存在的原文内容")), found(F_OK, fetch=False))
    assert len(r["facts"]) == 1 and r["dropped"] == []


def test_same_page_different_url_spelling():
    assert rs.fact_problem(dict(F_OK, url="http://wiki.biligame.com/ys/体力/#section"), PAGES) is None


def test_fetch_error_and_search_results_are_not_pages():
    pages = {}
    rs.collect_pages(NS(content=[NS(type="web_fetch_tool_result", content=NS(type="web_fetch_tool_result_error", error_code="url_not_accessible")),
                                 NS(type="web_search_tool_result", content=[NS(url=URL, title="体力", page_age=None)])]), pages)
    assert pages == {}


def test_pause_turn_is_resent_without_user_message():
    r, _, llm = run(found(submit=False, stop="pause_turn"), found(F_OK, fetch=False))
    assert len(r["facts"]) == 1 and [m["role"] for m in llm.calls[1][0]] == ["user", "assistant"]


def test_nothing_found_is_a_warning_not_a_stop():
    r, ws, _ = run(found(topic="t"))
    assert r["facts"] == [] and any("没有一条能对上原文" in w for w in ws.warnings)
    r, ws, _ = run(NS(stop_reason="refusal", content=[]))
    assert r is None and any("没有查到游戏资料" in w for w in ws.warnings)


def test_second_round_appends_and_keeps_ids():
    _, ws, _ = run(found(F_OK))
    r, _, llm = run(found(F_OK, F_NUM), ws=ws, comments=["讲讲数值"])
    assert [(f["id"], f["claim_zh"]) for f in r["facts"]] == [("G1", F_OK["claim_zh"]), ("G2", F_NUM["claim_zh"])]
    assert "讲讲数值" in llm.calls[0][0][0]["content"] and "G1" in llm.calls[0][0][0]["content"]
    r, _, _ = run(NS(stop_reason="refusal", content=[]), ws=ws)
    assert len(r["facts"]) == 2  # 다시 찾다 실패해도 앞의 사실은 남는다


def test_search_cost_is_counted():
    ws = ws_ready()
    u = NS(input_tokens=0, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0, server_tool_use=NS(web_search_requests=3))
    loop._record_usage(ws, NS(usage=u), "researcher")
    c = loop.usage_with_cost(ws)
    assert c["web_searches"] == 3 and c["estimated_cost_usd"] == 0.03


def test_real_sdk_shapes():
    """실제 SDK 가 스트림에서 만든 web_fetch 결과 객체도 같은 방법으로 읽는다."""
    block = {"type": "web_fetch_tool_result", "tool_use_id": "srvtoolu_1", "caller": {"type": "direct"},
             "content": {"type": "web_fetch_result", "url": URL, "retrieved_at": "2026-12-03T00:00:00Z",
                         "content": {"type": "document", "title": "体力", "source": {"type": "text", "media_type": "text/plain", "data": TEXT}}}}
    events = [{"type": "message_start", "message": {"id": "m", "type": "message", "role": "assistant", "model": "x", "content": [], "stop_reason": None,
                                                    "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}},
              {"type": "content_block_start", "index": 0, "content_block": block}, {"type": "content_block_stop", "index": 0},
              {"type": "message_delta", "delta": {"stop_reason": "pause_turn", "stop_sequence": None},
               "usage": {"output_tokens": 5, "server_tool_use": {"web_search_requests": 2, "web_fetch_requests": 1}}}, {"type": "message_stop"}]
    body = "".join("event: %s\ndata: %s\n\n" % (e["type"], json.dumps(e)) for e in events)
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())
    c = anthropic.Anthropic(api_key="test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    r = loop.LLM(c).create("s", [{"role": "user", "content": "x"}], rs.web_tools() + [rs.SUBMIT], agent="researcher", multi_turn=True)
    pages = {}
    rs.collect_pages(r, pages)
    assert rs.fact_problem(F_OK, pages) is None and r.stop_reason == "pause_turn"
    ws = ws_ready()
    loop._record_usage(ws, r, "researcher")
    assert loop.usage_with_cost(ws)["web_searches"] == 2
    loop.LLM(c).create("s", [{"role": "user", "content": "x"}, {"role": "assistant", "content": r.content}], rs.web_tools(), multi_turn=True)
    back = sent[1]["messages"][1]["content"][0]
    assert back["content"]["content"]["source"]["data"] == TEXT and sent[0]["tools"][0]["name"] == "web_search"


# ── 硬标准·보여 주기 ────────────────────────────────────────
WEB = {"facts": [dict(F_OK, id="G1", title="t", retrieved_at=None), dict(F_NUM, id="G2", title="t", retrieved_at=None)]}
WEB_FACTS = [{"id": "F8", "claim_zh": "滑翔会消耗体力", "source_kind": "web", "source_ref": "G1"},
             {"id": "F9", "claim_zh": "体力上限是240点", "source_kind": "web", "source_ref": "G2"}]


def errors(plan, research=WEB):
    ev = dict(EVIDENCE, web=ps.evidence_index([], [], [], None, research)["web"])
    return {e["code"] for e in ps.check(plan, ev)["errors"]}


def test_found_game_facts_must_be_used():
    assert errors(GOOD_PLAN) == {"H14"}
    assert errors(dict(GOOD_PLAN, facts=GOOD_PLAN["facts"] + WEB_FACTS[:1])) == {"H14"}
    assert not errors(dict(GOOD_PLAN, facts=GOOD_PLAN["facts"] + WEB_FACTS))
    assert not errors(GOOD_PLAN, {"facts": WEB["facts"][:1]}) and not errors(GOOD_PLAN, None)  # 자료가 모자라면 요구하지 않는다
    assert "H8" in errors(dict(GOOD_PLAN, facts=GOOD_PLAN["facts"] + [dict(WEB_FACTS[0], source_ref="G99")]))


# ── 루프 ─────────────────────────────────────────────────
class FullLLM(LoopLLM):
    def __init__(self, research, drafts, evals):
        super().__init__(drafts, evals)
        self.research = list(research)

    def create(self, system, messages, tools, **kw):
        if tools[0]["name"] == "web_search":
            self.seen.append(("research", messages[0]["content"]))
            return self.research.pop(0)
        return super().create(system, messages, tools, **kw)


def test_research_before_writing_and_only_once_per_phase():
    ws = ws_ready()
    draft = dict(DRAFT, facts=DRAFT["facts"] + WEB_FACTS)
    llm = FullLLM([found(F_OK, F_NUM)], [draft, edit(1)], [scores(appeal=3), scores()])
    assert w5.run(ws, llm, "写")["status"] == "validated"
    assert [k for k, _ in llm.seen][:2] == ["research", "write"] and llm.count("research") == 1
    ev_msg = next(m for k, m in llm.seen if k == "eval")
    assert "攀爬、冲刺、滑翔都会消耗体力" in ev_msg and "游戏资料" in ev_msg
    rev = [m for k, m in llm.seen if k == "write"][1]
    assert "game_research" in rev and "G1" in rev  # 고치는 담당도 자료를 받는다
    plan = w5.assemble_plan(ws)
    web = [f for f in plan["facts"] if f["source_kind"] == "web"]
    assert web[0]["url"] == URL and web[0]["quote"] == F_OK["quote"]
    assert URL in plan_rules.plan_to_markdown(plan, ws.cache["plan_validation"])
    ctx = w5.h_get_plan_context(ws, "genshin_impact")
    assert ctx["game_research(选题方向和核对过原文的游戏事实)"]["facts"][1]["id"] == "G2"


def test_failed_research_does_not_stop_the_plan():
    ws = ws_ready()
    llm = FullLLM([NS(stop_reason="refusal", content=[])], [DRAFT], [scores()])
    assert w5.run(ws, llm, "写")["status"] == "validated" and any("没有查到游戏资料" in w for w in ws.warnings)


def test_budget_and_switch_skip_research(monkeypatch):
    monkeypatch.setattr(config, "PLAN_RESEARCH", False)
    llm = FullLLM([], [DRAFT], [scores()])
    w5.run(ws_ready(), llm, "写")
    monkeypatch.setattr(config, "PLAN_RESEARCH", True)
    monkeypatch.setattr(config, "PLAN_BUDGET_USD", 0.0)
    llm2 = FullLLM([], [DRAFT], [scores()])
    w5.run(ws_ready(), llm2, "写")
    assert llm.count("research") == llm2.count("research") == 0


def test_brief_has_no_user_information():
    ws = ws_ready()
    b = w5.research_brief(ws, w5.research_game(ws, "game_id=genshin_impact"), "写")
    assert set(b) == {"游戏", "指示", "分析", "官方活动", "手册"}
