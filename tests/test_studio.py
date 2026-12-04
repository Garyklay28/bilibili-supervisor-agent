"""LangGraph Studio 진입점: 실제 루프와 같은 그래프인지, 기본은 Claude·n8n 을 부르지 않는지."""
import importlib
import json
from pathlib import Path

import pytest

from bili_agent.agents import studio
from bili_agent.agents.plan_graph import PlanLoop

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for k in ("BILI_STUDIO_RUN", "BILI_STUDIO_WORKSPACE", "BILI_STUDIO_GAME"):
        monkeypatch.delenv(k, raising=False)
    studio._cache.clear()
    yield
    studio._cache.clear()


def edges(g):
    return sorted((e.source, e.target, e.conditional) for e in g.get_graph().edges)


def test_studio_graph_is_the_real_plan_loop():
    real = PlanLoop.__new__(PlanLoop)._graph().compile()
    assert edges(studio.plan_loop()) == edges(real)
    assert sorted(studio.plan_loop_run().get_graph().nodes) == ["__end__", "__start__", "plan_loop", "prepare"]


def test_langgraph_json_points_to_the_factories():
    cfg = json.loads((ROOT / "langgraph.json").read_text(encoding="utf-8"))
    for name, ref in cfg["graphs"].items():
        mod_name, fn = ref.split(":")
        assert "/" not in mod_name, "파일 경로로 주면 패키지 안의 상대 import 가 깨진다 → 모듈 이름으로"
        assert callable(getattr(importlib.import_module(mod_name), fn)), name


def test_view_only_by_default_costs_nothing():
    with pytest.raises(RuntimeError, match="查看模式"):
        studio.plan_loop_run().invoke({"instruction": "x"})
    full = {"instruction": "x", "context": "", "human_round": 0, "attempt": 0, "phase_attempt": 0, "draft": None, "validation": None,
            "best": None, "history": [], "comments": [], "stop_reason": None, "outcome": None}
    with pytest.raises(RuntimeError, match="查看模式"):
        studio.plan_loop().invoke(full)
    with pytest.raises(RuntimeError, match="查看模式"):
        studio.ViewOnlyLLM().create("s", [], [])
    assert studio.workspace().videos == [] and studio.workspace().raw_videos == []                  # 데이터도 준비하지 않는다


def test_studio_never_sends_n8n_forms(monkeypatch):
    from bili_agent.agents.workers import w7_human_review as hr
    monkeypatch.setattr(hr, "make_client", lambda: pytest.fail("n8n 에 연결하면 안 된다"))
    loop = studio._loop()
    loop.ask(1)
    assert (loop.ws.trace[-1]["agent"], loop.ws.trace[-1]["event"]) == ("studio", "submit_review")


def test_run_mode_prepares_the_initial_state(monkeypatch):
    monkeypatch.setenv("BILI_STUDIO_RUN", "1")
    monkeypatch.setattr("bili_agent.agents.supervisor.worker_context", lambda ws: "上下文")
    out = studio._prepare({"instruction": ""})
    assert out["instruction"] == studio.DEFAULT_INSTRUCTION and out["context"] == "上下文" and out["human_round"] == 0
    assert studio._prepare({"instruction": "写原神"})["instruction"] == "写原神"
