"""B站 웹사이트 작업자: 가짜 LLM + 가짜 사이트 DB (네트워크·비용 없음)."""
import json

import pytest

from bili_agent import config, site_worker as sw
from bili_agent.agents.supervisor import BiliSupervisor
from bili_agent.agents.workers import w5_planner, w7_human_review as hr
from bili_agent.tools import wiki_review
from bili_agent.tools.alias_store import AliasStore

from .test_human_review import ASK, DONE, LLM, PLAN, PRE
from .test_pipeline import no_net  # noqa: F401 (fixture)


class FakeDB:
    def __init__(self):
        self.finished = []

    def rpc(self, name, **p):
        if name == "finish_run":
            json.dumps(p)  # 실제로 보낼 수 있는 값인지
            self.finished.append(p)
        return True


@pytest.fixture
def site(no_net, monkeypatch, tmp_path):  # noqa: F811
    for k in ("HUMAN_REVIEW", "REVIEW_WAIT_MIN", "LIVE_DISSECT", "WIKI_WRITE"):
        monkeypatch.setattr(config, k, getattr(config, k))  # 테스트가 끝나면 되돌린다
    monkeypatch.setattr(hr, "make_client", hr.make_client)
    monkeypatch.setattr(config, "SITE_DIR", tmp_path / "site")
    sw.configure()
    db, llms, state = FakeDB(), [], {"run": 0, "run_id": None}

    def go(script, decision=None, idea="", **kw):
        llm = LLM(script, **kw)
        llm.revisions = list(llms[-1].revisions) if llms else []  # 가짜 작성 에이전트가 매번 다른 수정을 내도록
        llms.append(llm)
        state["run"] += 1
        job = {"run": state["run"], "job_id": "0000-job", "game_id": "genshin_impact", "idea": idea, "decision": decision, "run_id": state["run_id"]}
        out = sw.run_job(db, job, lambda: BiliSupervisor(llm=llm, alias_store=AliasStore.load()))
        state["run_id"] = db.finished[-1]["p_run_id"]
        return out, db.finished[-1], llm
    return go


FIRST, AGAIN = PRE + [PLAN, ASK, DONE], [ASK, DONE]
answer = lambda done, action, comment="": dict({k: done["p_review"][k] for k in ("review_id", "digest")}, action=action, comment=comment)  # noqa: E731


def test_plan_then_approve_makes_storyboard(site):
    out, done, llm = site(FIRST, idea="想做新手向\n攻略")
    assert out == "awaiting" and done["p_review"]["can_approve"] and done["p_review"]["can_rewrite"] and done["p_review"]["rewrites_left"] == 2
    assert done["p_plan"]["titles"] and not done["p_plan"].get("shots") and "data_sources" not in done["p_plan"]  # 分镜 은 批准 뒤에
    out, done2, _ = site(AGAIN, answer(done, "approve"))
    assert out == "done" and len(done2["p_plan"]["shots"]) == 10 and done2["p_run_id"] == done["p_run_id"]
    assert not list(config.PENDING_DIR.glob("*.json"))


def test_rewrite_comes_back_for_another_decision(site, monkeypatch):
    monkeypatch.setattr(wiki_review, "ingest_editorial", lambda *a, **k: pytest.fail("사이트 의견은 wiki 에 쌓지 않는다"))
    monkeypatch.setattr(config, "WIKI", True)
    _, done, _ = site(FIRST)
    out, done2, llm = site(AGAIN, answer(done, "rewrite", "开头太慢，先放结果"))
    assert out == "awaiting" and "开头太慢，先放结果" in llm.revisions[0]
    assert done2["p_review"]["review_id"] != done["p_review"]["review_id"] and done2["p_review"]["rewrites_left"] == 1
    _, done3, _ = site(AGAIN, answer(done2, "rewrite", "再短一点"))
    assert not done3["p_review"]["can_rewrite"] and done3["p_review"]["rewrites_left"] == 0
    assert site(AGAIN, answer(done3, "approve"))[0] == "done"


def test_idea_is_passed_verbatim_as_the_topic(site, monkeypatch):
    seen = []
    real = LLM.create
    monkeypatch.setattr(LLM, "create", lambda self, system, messages, tools, **kw: (
        seen.append(messages[0]["content"]), real(self, system, messages, tools, **kw))[1])
    site(FIRST, idea="新手向")
    assert "topic(창작자가 정한 방향, 원문): 「新手向」" in seen[0] and "参考" not in seen[0].split("위 BiliTask")[0]


def test_low_scores_are_the_creators_call(site, monkeypatch):
    monkeypatch.setattr(config, "PLAN_MAX_DRAFTS", 1)
    _, done, _ = site(FIRST, reviewer_passes_from=99)
    r = done["p_review"]
    assert r["can_approve"] and not r["passed"] and r["problems"]             # 점수 미달: 이유를 보여 주고 사람이 정한다
    out, done2, _ = site(AGAIN, answer(done, "approve"))
    assert out == "done" and len(done2["p_plan"]["shots"]) == 10
    saved = json.loads(next(config.SITE_DIR.glob("*_run2.json")).read_text(encoding="utf-8"))
    assert saved["plan"]["status"] == "validated" and not saved["plan_validation"]["passed"]  # 评审 결과는 고치지 않고 남긴다


def test_what_the_machine_objects_to():
    ok = {"rule_check": {"passed": True}, "reviewer": {"scores": [{"score": 3}], "issues": [{"code": "tone"}]}}
    assert hr.machine_ok(ok)
    assert not hr.machine_ok(dict(ok, rule_check={"passed": False}))         # 硬标准 미통과
    assert not hr.machine_ok(dict(ok, reviewer={"scores": [], "issues": []}))  # 评审을 못 받음
    assert not hr.machine_ok(dict(ok, reviewer={"scores": [{"score": 5}], "issues": [{"code": "blocking"}]}))  # 발표하면 안 되는 문제


@pytest.fixture
def failing(monkeypatch):
    """코드 검사를 끝내 통과하지 못하는 기획안 (2026-12-14 사이트에서 版权清单 하나 때문에 세 번 다 떨어진 경우)."""
    err = {"code": "H18", "field": "copyright_checklist", "location": "版权清单", "problem": "这里却写着「录屏」", "fix_hint": "删掉"}
    monkeypatch.setattr(w5_planner, "rule_check", lambda ws: {"passed": False, "errors": [dict(err)], "warnings": []})


def test_a_person_can_approve_what_the_machine_refused(site, failing):
    out, done, _ = site(FIRST)
    r = done["p_review"]
    assert out == "awaiting" and not r["can_approve"] and r["problems"][0]["where"] == "版权清单"
    out, done2, _ = site(AGAIN, answer(done, "approve"))
    assert out == "done" and len(done2["p_plan"]["shots"]) == 10
    saved = json.loads(next(config.SITE_DIR.glob("*_run2.json")).read_text(encoding="utf-8"))
    assert saved["plan"]["status"] == "validated" and saved["plan_validation"]["human_override"] and not saved["plan_validation"]["passed"]


def test_requests_sent_before_the_button_existed_can_be_approved(site, failing):
    _, done, _ = site(FIRST)
    cp = next(config.PENDING_DIR.glob("*.json"))                             # 批准 선택지가 없던 때에 저장한 작업
    d = json.loads(cp.read_text(encoding="utf-8"))
    del d["cache"]["human_reviews"][-1]["choices"][hr.APPROVE]
    cp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    assert site(AGAIN, answer(done, "approve"))[0] == "done"


@pytest.mark.parametrize("revised", [None, {"summary_ko": "수정"}])
def test_a_rewrite_that_changes_nothing_keeps_the_plan(site, monkeypatch, revised):
    """2026-12-14 사이트: 의견이 「挺好的…」 라 고칠 것이 없었는데 실패로 처리하고 원고를 버렸다."""
    _, done, _ = site(FIRST)
    real = w5_planner.revise
    monkeypatch.setattr(w5_planner, "revise", lambda *a, **k: revised)
    out, kept, _ = site(AGAIN, answer(done, "rewrite", "挺好的，直接出成稿"))
    r = kept["p_review"]
    assert out == "awaiting" and r["kept_previous"] and kept["p_plan"]["titles"] == done["p_plan"]["titles"]
    assert r["review_id"] != done["p_review"]["review_id"] and r["rewrites_left"] == 1 and r["scores"]
    monkeypatch.setattr(w5_planner, "revise", real)
    out, again, _ = site(AGAIN, answer(kept, "rewrite", "开头再快一点"))       # 다시 돌려보내도 이어진다
    assert out == "awaiting" and not again["p_review"]["kept_previous"]
    assert site(AGAIN, answer(again, "approve"))[0] == "done"


def test_failures_are_reported_so_the_site_refunds(site, monkeypatch):
    assert site([DONE])[1]["p_error"] == "no_plan"                          # 기획안 없이 끝남
    _, done, _ = site(FIRST)
    out, bad, _ = site(AGAIN, dict(answer(done, "approve"), digest="x"))     # 보여 준 것과 다른 내용에 대한 승인
    assert out == "failed" and not bad.get("p_plan")
    out, lost, _ = site(AGAIN, {"review_id": "r", "digest": "d", "action": "approve"})  # 이어 할 파일이 없음
    assert out == "failed" and lost["p_error"] == "error"


def test_ctrl_c_still_reports_failure(site, monkeypatch):
    def stop(self, task):
        raise KeyboardInterrupt
    monkeypatch.setattr(BiliSupervisor, "run", stop)
    with pytest.raises(KeyboardInterrupt):
        site(FIRST)


def test_stages_collapse_and_start_after_resume():
    row = lambda agent, event="llm_turn": {"agent": agent, "event": event}  # noqa: E731
    old = [row("supervisor", "delegate→collector"), row("collector"), row("supervisor", "delegate→scorer"), row("supervisor", "delegate→analyst"),
           row("researcher"), row("plan_writer"), row("plan_writer"), row("plan_evaluator"), row("plan_writer"), row("plan_evaluator")]
    assert sw.stages(old) == ["collect", "score", "analyze", "research", "write", "check", "write", "check"]
    assert sw.stages(old + [row("supervisor", "resume"), row("storyboard")]) == ["storyboard"]


def test_refuses_publishable_key_and_plain_http():
    for url, key in (("", ""), ("http://x.co", "sb_secret_x"), ("https://x.co", "sb_publishable_x")):
        with pytest.raises(SystemExit):
            sw.SiteDB(url, key)
