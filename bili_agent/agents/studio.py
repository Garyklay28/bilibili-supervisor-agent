"""LangGraph Studio 진입점 (langgraph.json 이 가리키는 곳). 실제 실행 경로(plan_graph.PlanLoop)는 바꾸지 않는다.

  .venv/bin/langgraph dev        # 저장소 맨 위에서. 주소가 나오면 브라우저에서 Studio 를 연다(LangSmith 로그인은 사람이)

그래프 두 개
- plan_loop     : 실제 기획안 루프와 똑같은 그래프 (PlanLoop._graph()). 구조를 보는 용도.
- plan_loop_run : prepare(작업 공간 준비·초기 상태 채우기) → plan_loop. Studio 에서 한 단계씩 실행해 보는 용도.

비용 안전장치
- 기본은 보기 전용: 노드가 실행되면 Claude 를 부르지 않고 바로 멈춘다(비용 0).
- 실행하려면 .env 에 BILI_STUDIO_RUN=1. 그러면 노드가 실제로 Claude 를 부른다(작업당 PLAN_BUDGET_USD 한도는 그대로).
  작업 공간: BILI_STUDIO_WORKSPACE=outputs/pending/<run_id>.json(저장된 실행) 또는 BILI_STUDIO_GAME=原神
  (1~4 단계를 LLM 없이 코드로 준비, 무료).
- Studio 에서는 n8n 양식을 보내지 않는다. wait_human 에서 멈추면 Studio 의 Resume 에
  {"action": "approve" | "rewrite" | "stop", "comment": "..."} 를 넣어 답한다.
- 상태 저장은 langgraph dev 서버가 한다(여기서는 checkpointer 를 넣지 않는다).
"""
import os
from pathlib import Path
from typing import Dict

from langgraph.graph import END, START, StateGraph

from .. import config
from ..contracts import BiliTask
from ..tools.alias_store import AliasStore
from ..workspace import Workspace
from .plan_graph import PlanLoop, State

VIEW_ONLY_MSG = ("LangGraph Studio 查看模式：不调用 Claude（不花钱）。要在 Studio 里实际运行，"
                 "请在 .env 设 BILI_STUDIO_RUN=1，并设 BILI_STUDIO_GAME=游戏名 或 BILI_STUDIO_WORKSPACE=保存的工作区，然后重启 langgraph dev。")
DEFAULT_INSTRUCTION = "为这个游戏写一份策划案"
_cache: Dict[str, Workspace] = {}


class ViewOnlyLLM:
    """보기 전용: 호출되면 바로 멈춘다."""

    def create(self, *a, **kw):
        raise RuntimeError(VIEW_ONLY_MSG)


def run_enabled() -> bool:
    return os.getenv("BILI_STUDIO_RUN", "0") == "1"


def workspace() -> Workspace:
    """Studio 가 쓸 작업 공간. 실행 모드에서만 데이터를 준비한다(한 번만)."""
    if "ws" in _cache:
        return _cache["ws"]
    alias = AliasStore.load()
    path, game = os.getenv("BILI_STUDIO_WORKSPACE", ""), os.getenv("BILI_STUDIO_GAME", "")
    if run_enabled() and path:
        ws = Workspace.load(Path(path), alias)
    elif run_enabled() and game:
        from .supervisor import BiliSupervisor  # 순환 import 방지
        sup = BiliSupervisor(alias_store=alias)
        sup.run_dry(BiliTask(intent="game_deep_dive", game=game))  # 1~4 단계 코드만, LLM 없음
        ws = sup.last_ws
    else:
        ws = Workspace(BiliTask(intent="trend_scan"), alias)
    _cache["ws"] = ws
    return ws


def _loop() -> PlanLoop:
    ws = workspace()
    if run_enabled():
        from .loop import LLM
        llm = LLM()
    else:
        llm = ViewOnlyLLM()
    loop = PlanLoop(ws, llm, ask=lambda round_: ws.log("studio", "submit_review", "Studio 에서는 n8n 양식을 보내지 않음 (round=%d)" % round_))
    if not run_enabled():
        for name in ("research", "write", "hard_check", "score", "decide", "handoff", "storyboard"):  # 노드 안의 코드도 돌리지 않는다
            setattr(loop, name, _blocked)
    return loop


def _blocked(st: State) -> Dict:
    raise RuntimeError(VIEW_ONLY_MSG)


def plan_loop():
    """실제 기획안 루프와 같은 그래프."""
    return _loop()._graph().compile()


def _prepare(st: State) -> Dict:
    """Studio 입력에 없는 초기 상태를 채운다(PlanLoop.start 와 같은 값)."""
    if not run_enabled():
        raise RuntimeError(VIEW_ONLY_MSG)
    from .supervisor import worker_context
    ws = workspace()
    return {"instruction": st.get("instruction") or DEFAULT_INSTRUCTION, "context": st.get("context") or worker_context(ws),
            "human_round": 0, "attempt": 0, "phase_attempt": 0, "draft": None, "validation": None, "best": None, "history": [],
            "comments": [], "stop_reason": None, "outcome": None}


def plan_loop_run():
    """prepare → plan_loop. Studio 에서 instruction 만 넣고 실행해 볼 수 있다."""
    g = StateGraph(State)
    g.add_node("prepare", _prepare)
    g.add_node("plan_loop", plan_loop())
    g.add_edge(START, "prepare")
    g.add_edge("prepare", "plan_loop")
    g.add_edge("plan_loop", END)
    return g.compile()
