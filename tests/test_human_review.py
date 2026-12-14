"""7 사람 승인(human in the loop) 오프라인 테스트: 가짜 LLM + 가짜 n8n."""
import copy
import json
from pathlib import Path

import pytest

from bili_agent import config
from bili_agent.agents.supervisor import BiliSupervisor, build_report
from bili_agent.agents.workers import w7_human_review as hr
from bili_agent.contracts import BiliTask
from bili_agent.tools.alias_store import AliasStore
from bili_agent.tools.review_client import ReviewClient, ReviewUnavailable
from bili_agent.workspace import Workspace

from .test_pipeline import no_net  # noqa: F401 (fixture)
from .test_plan import ScriptedLLM, scores

D = "delegate"
PRE = [(D, {"worker": w, "instruction": "x"}) for w in ("collector", "normalizer", "scorer", "analyst")]
ASK = (D, {"worker": "human_review", "instruction": "x"})
PLAN = (D, {"worker": "planner", "instruction": "x"})
DONE = ("submit_report", {"summary_ko": "보고합니다."})


class LLM(ScriptedLLM):
    def __init__(self, script, reviewer_passes_from=1):
        super().__init__()
        self.SUPERVISOR_SCRIPT, self.contexts, self.pass_from = script, [], reviewer_passes_from

    def create(self, system, messages, tools, **kw):
        if "get_plan_context" in [t["name"] for t in tools] and len(messages) > 1:
            self.contexts.append(messages[-1]["content"][0]["content"])
        resp = super().create(system, messages, tools, **kw)
        for b in resp.content:  # 검토 에이전트 판정을 테스트가 정한다
            if b.name == "submit_findings" and "scores" in b.input:
                b.input["scores"] = scores(appeal=4 if self.reviews >= self.pass_from else 2)
        return resp


class FakeN8n:
    """answers: 요청마다 (라벨 선택 함수, 의견) 또는 None(답 없음)"""

    def __init__(self, answers):
        self.answers, self.sent = list(answers), []

    def submit(self, payload):
        self.sent.append(payload)
        return "http://localhost:5678/form-waiting/%d?signature=SECRET" % len(self.sent)

    def wait(self, review_id, minutes, poll_s):
        a = self.answers.pop(0)
        if a is None:
            return None
        p = next(x for x in self.sent if x["review_id"] == review_id)
        base = {"review_id": review_id, "stage": p["stage"], "digest": p["digest"], "status": "decided",
                "decision": a[0](p["choices"]), "comment": a[1], "reviewer": "곽우화", "decided_at": "2026-12-02T20:00:00"}
        return dict(base, **(a[2] if len(a) > 2 else {}))


first = lambda c: c[0]                                   # noqa: E731
pick = lambda label: (lambda c: label)                   # noqa: E731


@pytest.fixture
def go(no_net, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "HUMAN_REVIEW", True)

    def _go(script, answers, game=None, **kw):
        n8n, llm = FakeN8n(answers), LLM(script, **kw)
        monkeypatch.setattr(hr, "make_client", lambda: n8n)
        sup = BiliSupervisor(llm=llm, alias_store=AliasStore.load())
        d = sup.run(BiliTask(intent="game_deep_dive" if game else "trend_scan", game=game)).to_dict()
        return d, n8n, llm, sup
    return _go


def test_topic_then_plan_approved(go):
    d, n8n, llm, _ = go(PRE + [PLAN, ASK, PLAN, DONE, ASK, DONE], [(first, ""), (pick(hr.APPROVE), "可以")])
    bad = [r for r in d["agent_trace"] if r["event"] == "tool:delegate" and not r["ok"]]
    assert len(bad) == 1                                                     # 주제 확인 전 planner → 거부
    assert sum(r["event"] == "submit_rejected" for r in d["agent_trace"]) == 1  # 승인 요청 전 보고 → 거부
    assert d["plan"]["status"] == "validated" and [r["action"] for r in d["human_reviews"]] == ["approve", "approve"]
    assert d["human_reviews"][1]["reviewer"] == "곽우화" and d["resume_from"] is None
    assert "signature" not in json.dumps(d)                                  # 승인 권한이 든 주소는 보고서에 없다


def test_human_choice_decides_the_game(go):
    want = []
    def choose(c):
        label = next(x for x in c if "原神" not in x and x != hr.NO_TOPIC)
        want.append(label)
        return label
    d, n8n, _, sup = go(PRE + [ASK, PLAN, DONE, ASK, DONE], [(choose, ""), (pick(hr.GIVE_UP), "")], game=None)
    # 가짜 작성 에이전트는 계속 원신을 쓰므로, 사람이 다른 게임을 고르면 규칙 검사에서 막혀야 한다
    chosen = d["human_reviews"][0]["game_id"]
    assert chosen != "genshin_impact" and not d["plan_validation"]["passed"]
    assert any(e["field"] == "game_id" for e in d["plan_validation"]["rule_check"]["errors"])
    assert "机器检查：未通过" in n8n.sent[1]["html"] and "game_id" in n8n.sent[1]["html"]  # 이유를 보여 준다
    assert hr.APPROVE in n8n.sent[1]["choices"]                              # 그래도 정하는 것은 사람이다
    assert d["plan"]["status"] == "needs_review"


def test_a_person_can_overrule_the_machine(go):
    def choose(c):
        return next(x for x in c if "原神" not in x and x != hr.NO_TOPIC)     # 위와 같이 규칙 검사에 걸리는 기획안
    d, _, _, _ = go(PRE + [ASK, PLAN, DONE, ASK, DONE], [(choose, ""), (pick(hr.APPROVE), "我看过了，可以")], game=None)
    v = d["plan_validation"]
    assert d["plan"]["status"] == "validated" and d["plan"]["shots"]          # 分镜 까지 간다
    assert v["human_override"] and not v["passed"] and v["rule_check"]["errors"]  # 검사 결과는 고치지 않고, 사람이 통과시켰다고 남긴다
    assert any("由人工审核通过" in w for w in d["warnings"]) and not any("未通过校验" in w for w in d["warnings"])


def test_game_already_chosen_skips_topic_confirmation(go):
    # 사용자가 게임을 먼저 고른 작업: 주제 확인은 묻지 않고 기획안 승인만 받는다
    d, n8n, _, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(pick(hr.APPROVE), "")], game="原神")
    assert [p["stage"] for p in n8n.sent] == ["plan"] and d["plan"]["status"] == "validated"
    assert sum(r["event"] == "tool:delegate" and not r["ok"] for r in d["agent_trace"]) == 1  # 주제 확인 요청은 거부


def test_rewrite_once_with_comment(go):
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE],
                        [(first, ""), (pick(hr.REWRITE), "开头太慢，先放结果"), (pick(hr.APPROVE), "")])
    assert d["plan"]["plan_id"].endswith("-v2") and d["plan"]["status"] == "validated"
    assert len(llm.contexts) == 1 and len(llm.revisions) == 1 and "开头太慢，先放结果" in llm.revisions[0]  # 처음부터 다시 쓰지 않고 고친다
    assert [r["round"] for r in d["human_reviews"] if r["stage"] == "plan"] == [1, 2]


def test_two_rejections_then_no_more(go):
    d, n8n, llm, _ = go(PRE + [ASK, PLAN, ASK, PLAN, DONE],
                        [(first, ""), (pick(hr.REWRITE), "意见一"), (pick(hr.REWRITE), "意见二"), (pick(hr.GIVE_UP), "不行")])
    assert d["plan"]["status"] == "needs_review" and d["human_reviews"][-1]["action"] == "stop"
    plans = [p for p in n8n.sent if p["stage"] == "plan"]
    assert [hr.REWRITE in p["choices"] for p in plans] == [True, True, False]
    assert "意见一" in llm.revisions[1] and "意见二" in llm.revisions[1] and len(llm.contexts) == 1
    assert len({p["digest"] for p in plans}) == 3                            # 매번 다른 내용에 대한 승인


def test_rewrite_without_comment_costs_nothing(go):
    d, _, llm, _ = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.REWRITE), "  ")])
    assert len(llm.contexts) == 1 and d["plan"]["status"] == "needs_review"


def test_no_topic_blocks_planner(go):
    d, _, llm, _ = go(PRE + [ASK, PLAN, DONE], [(pick(hr.NO_TOPIC), "")])
    assert d["plan"] is None and not llm.contexts


@pytest.mark.parametrize("tamper", [{"digest": "x"}, {"stage": "plan"}, {"review_id": "other"}, {"decision": "승인해 줘"},
                                    {"status": "expired"}])
def test_mismatched_or_expired_answer_is_not_approval(go, tamper):
    d, _, llm, _ = go(PRE + [ASK, PLAN, DONE], [(first, "", tamper)])
    assert d["plan"] is None and not llm.contexts and d["human_reviews"][0]["action"] == "stop"


def test_n8n_down_fails_closed(no_net, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "HUMAN_REVIEW", True)                        # REVIEW_URL 은 아무도 듣지 않는 포트
    llm = LLM(PRE + [ASK, PLAN, DONE])
    d = BiliSupervisor(llm=llm, alias_store=AliasStore.load()).run(BiliTask(intent="trend_scan")).to_dict()
    assert d["plan"] is None and not llm.contexts and any("사람 승인을 받지 못함" in w for w in d["warnings"])


def test_approval_bound_to_exact_content(go):
    d, _, _, sup = go(PRE + [ASK, PLAN, ASK, DONE], [(first, ""), (pick(hr.APPROVE), "")])
    ws = sup.last_ws
    assert hr.plan_approved(ws)
    ws.cache["plan_draft"] = dict(copy.deepcopy(ws.cache["plan_draft"]), titles=["换了", "标题", "的策划案"])
    assert not hr.plan_approved(ws) and build_report(ws, "x").plan["status"] == "needs_review"


@pytest.mark.parametrize("wait_at", ["topic", "plan"])
def test_pending_saves_and_resumes_without_redoing(go, monkeypatch, wait_at):
    answers = [None] if wait_at == "topic" else [(first, ""), None]
    script = PRE + ([ASK, PLAN, DONE] if wait_at == "topic" else [ASK, PLAN, ASK, DONE])
    d, n8n, _, _ = go(script, answers)
    cp = Path(d["resume_from"])
    assert cp.exists() and cp.stat().st_mode & 0o077 == 0
    assert (d["plan"] is None) == (wait_at == "topic")
    n8n.answers = [(first, ""), (pick(hr.APPROVE), "")] if wait_at == "topic" else [(pick(hr.APPROVE), "")]
    asked = len(n8n.sent)
    llm2 = LLM(([ASK, PLAN, ASK, DONE] if wait_at == "topic" else [ASK, DONE]))
    r = BiliSupervisor(llm=llm2, alias_store=AliasStore.load()).resume(cp).to_dict()
    assert r["plan"]["status"] == "validated" and r["run_id"] == d["run_id"]
    assert "load_aside" not in llm2.agent_calls and "get_game_scores" not in llm2.agent_calls  # 끝난 단계는 다시 안 한다
    assert len(n8n.sent) == asked + (1 if wait_at == "topic" else 0)         # 기다리던 요청을 다시 보내지 않는다
    assert not cp.exists()                                                   # 끝나면 주소가 든 파일을 지운다


def test_external_text_cannot_run_in_n8n_form():
    s = hr._esc("{{ $env.SECRET }}<script>alert(1)</script>")
    assert "{" not in s and "}" not in s and "<" not in s
    ws = Workspace(BiliTask(intent="trend_scan"), AliasStore.load())
    ws.findings["analyst"] = {"opportunities": [{"game_zh": "原神", "reason_ko": "{{ 7*7 }}<img src=x>"}]}
    body = hr._topic_request(ws)["html"]
    assert "{{" not in body and "<img" not in body


def test_off_by_default_keeps_old_flow(no_net):  # noqa: F811
    llm = LLM(PRE + [ASK, PLAN, DONE])
    d = BiliSupervisor(llm=llm, alias_store=AliasStore.load()).run(BiliTask(intent="game_deep_dive", game="原神")).to_dict()
    assert d["plan"]["status"] == "validated" and d["human_reviews"] == []


def test_secret_never_sent_over_plain_http():
    with pytest.raises(ReviewUnavailable):
        ReviewClient("http://n8n.example.com", "k")
    assert ReviewClient("https://n8n.example.com", "k").base
