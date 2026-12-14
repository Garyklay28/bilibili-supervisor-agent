"""기획안 루프 (LangGraph): 资料 → 작성 → 硬标准 → 评审 → 판단 → 사람에게 → 승인 대기.

왜 LangGraph 인가: '고쳐서 다시 검사' 하는 반복과 '사람을 기다리며 며칠 멈췄다가 이어 가기' 를 그래프와 저장소가 맡는다.
그래프가 맡는 범위는 이 구간뿐이고 1~4 단계와 슈퍼바이저는 그대로다.

  research(资料) ─창작자가 정한 방향의 자료가 없음→ END (다른 선제로 바꾸지 않는다)
  research(资料) → write → hard_check ─통과→ score → decide ─다시→ write
                └─실패──────────────→ decide ─끝→ handoff ⏸ → submit_review → wait_human ⏸ ─打回→ research
                                                                                    ├批准→ storyboard(分镜) → END
                                                                                    └放弃→ END
- 멈춘(interrupt) 노드는 이어 갈 때 처음부터 다시 돈다 → 양식 보내기(submit_review)와 기다리기(wait_human)를 나눠 두 번 보내지 않는다.
- 상태에는 초안·점수·의견만 넣는다. 양식 주소(승인 권한)와 원본 데이터는 작업 공간에만 있다.
- 한도: 첫 단계 3개 + 돌려보낼 때마다 2개 × 2회 = 최대 7개, 작업당 $2, 나아지지 않으면 조기 중단. 가장 좋은 원고를 남긴다.
"""
import sqlite3
import uuid
from typing import Any, Callable, Dict, List, Optional, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .. import config
from ..workspace import Workspace
from .loop import over_budget, usage_with_cost
from .workers import w5_evaluator as ev
from .workers import w5_planner as w5
from .workers import w5_researcher as researcher

# 이 필드의 문제를 고치다 보면 같이 바뀌는 것이 당연한 필드(과한 수정 경고에서 제외)
RELATED = {"target_duration_sec": ["script_sections"], "script_sections": ["target_duration_sec", "facts"], "facts": ["script_sections"]}
REVISION_NOISE = {"rationale_zh"}
OFF_TOPIC = ("topic", "direction", "expired")  # 일부만 고쳐서는 안 되는 문제 → 근거 전체를 다시 보고 쓴다
NO_REVIEW = {"passed": None, "scores": [], "issues": [], "invalid": [], "minor": [], "total": 0}


class State(TypedDict, total=False):
    instruction: str
    context: str
    human_round: int        # 사람이 돌려보낸 횟수
    attempt: int            # 지금까지 쓴 원고 수 (plan_id 의 v 번호)
    phase_attempt: int      # 이번 단계(처음 / 돌려보낸 뒤)에서 쓴 원고 수
    draft: Optional[Dict]
    validation: Optional[Dict]
    best: Optional[Dict]    # {draft, validation, attempt, rank}
    kept: Optional[Dict]    # 사람이 보고 돌려보낸 원고. 새 원고를 못 쓰면 이것을 그대로 다시 보여 준다
    history: List[Dict]
    comments: List[str]
    stop_reason: Optional[str]
    outcome: Optional[str]  # approve / stop / failed / done


def _problems(v: Optional[Dict]) -> List[Dict]:
    return (v["rule_check"]["errors"] + v["reviewer"]["issues"]) if v else []


def _fail_set(v: Dict) -> List[str]:
    return sorted({"%s@%s" % (e["code"], e.get("location")) for e in v["rule_check"]["errors"]} | {i["code"] for i in v["reviewer"]["issues"]}
                  | {"invalid:" + k for k in v["reviewer"]["invalid"]})


def _rank(v: Dict) -> List[int]:
    on_topic = not any(i["code"] in OFF_TOPIC for i in v["reviewer"]["issues"])  # 选题限制·방향을 어겼거나 이미 지난 내용은 점수가 높아도 뒤로
    return [int(v["passed"]), int(v["rule_check"]["passed"]), int(on_topic), v["reviewer"]["total"], -len(v["rule_check"]["errors"])]


def unrequested(changed: List[str], problems: List[Dict]) -> List[str]:
    """고치라고 하지 않았는데 바뀐 곳."""
    fields = {p["field"] for p in problems}
    if fields & (set(ev.RUBRIC) | {"blocking", "topic"}):  # 评审 의견은 어느 필드를 고칠지 열려 있다
        return []
    allowed = fields | {r for f in fields for r in RELATED.get(f, [])} | REVISION_NOISE
    return [c for c in changed if c not in allowed]


class PlanLoop:
    """작업 공간 하나의 기획안 루프. ask: 사람 승인 양식을 보내는 함수(7 사람 승인이 넣어 준다)."""

    def __init__(self, ws: Workspace, llm, ask: Optional[Callable[[int], Any]] = None):
        self.ws, self.llm, self.ask = ws, llm, ask
        self.thread = ws.cache.get("plan_thread")

    # ── 노드 ───────────────────────────────────────────────
    def research(self, st: State) -> Dict:
        """쓰기 전에(그리고 사람이 돌려보낼 때마다) 选题 방향과 게임 사실을 찾는다.

        창작자가 방향을 정하지 않았으면 못 찾아도 쓰기는 계속한다. 정했으면 다른 선제로 바꾸지 않고 여기서 멈춘다(사이트는 크레딧을 돌려준다).
        """
        game = w5.research_game(self.ws, st["instruction"])
        if config.PLAN_RESEARCH and game and not over_budget(self.ws):
            researcher.research(self.ws, self.llm, w5.research_brief(self.ws, game, st["instruction"]), game, st["comments"])
        if not (config.PLAN_RESEARCH and self.ws.task.topic and st["human_round"] == 0):
            return {}
        r = researcher.facts_for(self.ws, (game or {}).get("game_id"))
        if r and r.get("enough"):
            return {}
        why = "no_material" if r else "research_failed"
        text = ("按这个方向没有查到足够的资料，没有换题，也没有写策划案" if r else "查资料时出错，没有写策划案") + \
            ("。可以考虑：" + "；".join(r["alternatives_zh"]) if r and r["alternatives_zh"] else "")
        self.ws.cache["plan_stopped"] = why
        self.ws.warnings.append(text)
        self.ws.log("planner", "stopped", why, ok=False)
        return {"outcome": "stopped", "stop_reason": text}

    def write(self, st: State) -> Dict:
        n = st["attempt"] + 1
        base: Optional[Dict] = w5.content_only(st["draft"]) if st.get("draft") else None  # 예전 원고에 남은 分镜 은 버린다
        problems = _problems(st.get("validation"))
        comments = st["comments"]
        if base is None:
            draft, changed = w5.write(self.ws, self.llm, st["instruction"], st["context"]), []
        else:
            full = (st["human_round"] > 0 and st["phase_attempt"] == 0) or any(p["code"] in OFF_TOPIC for p in problems)
            new = w5.revise(self.ws, self.llm, base, problems, comments, st["context"], full)
            draft, changed = w5.merge_revision(base, new) if new else (None, [])
            if not comments:
                extra = unrequested(changed, problems)
                if extra:
                    self.ws.log("plan_writer", "unrequested_changes", "、".join(extra), ok=False)
                    self.ws.warnings.append("策划案 v%d 返工时改了没有要求改的地方：%s" % (n, "、".join(extra[:8])))
        up: Dict[str, Any] = {"attempt": n, "phase_attempt": st["phase_attempt"] + 1}
        if draft is None:
            return dict(up, stop_reason="写作代理没有交出新稿（输出中断或出错）", outcome="write_failed")
        if base is not None and not changed:
            return dict(up, stop_reason="返工没有改动任何内容", outcome="write_failed")
        return dict(up, draft=draft, outcome=None, stop_reason=None)

    def hard_check(self, st: State) -> Dict:
        self._show(st["draft"], st["attempt"])
        rule = w5.rule_check(self.ws)
        self.ws.log("planner", "hard_check", "v%d errors=%d" % (st["attempt"], len(rule["errors"])), ok=rule["passed"])
        return {"validation": {"plan_id": w5.assemble_plan(self.ws)["plan_id"], "passed": False, "rule_check": rule,
                               "reviewer": dict(NO_REVIEW), "attempt": st["attempt"]}}

    def score(self, st: State) -> Dict:
        self._show(st["draft"], st["attempt"])
        plan = w5.assemble_plan(self.ws)
        review = ev.evaluate(self.ws, self.llm, plan, w5.evidence(self.ws, plan["game_id"]),
                             w5.playbook_for(self.ws, plan["game_id"]), st["comments"])
        v = dict(st["validation"], reviewer=review, passed=bool(review["passed"] and st["validation"]["rule_check"]["passed"]))
        self.ws.log("planner", "evaluated", "v%d total=%d passed=%s" % (st["attempt"], review["total"], v["passed"]), ok=v["passed"])
        return {"validation": v}

    def decide(self, st: State) -> Dict:
        if st.get("outcome") == "write_failed":  # 새 원고가 없다 → 지금까지 가장 좋은 것으로 끝낸다
            if st.get("best"):
                return {"outcome": "handoff"}
            if not st.get("kept"):
                return {"outcome": "failed"}
            # 2026-12-14 사이트: 의견이 "挺好的" 라 고칠 것이 없었는데 실패로 처리해 원고까지 버리고 환불했다
            return {"outcome": "handoff", "best": dict(st["kept"], kept=True), "stop_reason": "%s，保留上一稿" % st.get("stop_reason")}
        v = st["validation"]
        cost = usage_with_cost(self.ws).get("estimated_cost_usd")
        row = {"attempt": st["attempt"], "human_round": st["human_round"], "passed": v["passed"], "rule_errors": len(v["rule_check"]["errors"]),
               "scores": {s["key"]: s["score"] for s in v["reviewer"]["scores"]}, "total": v["reviewer"]["total"],
               "failed": _fail_set(v), "cost_usd": cost}
        prev = [h for h in st["history"] if h["human_round"] == st["human_round"]][-1:]
        best = st.get("best")
        if best is None or _rank(v) > best["rank"]:
            best = {"draft": st["draft"], "validation": v, "attempt": st["attempt"], "rank": _rank(v)}
        limit = config.PLAN_MAX_DRAFTS if st["human_round"] == 0 else config.PLAN_REWRITE_DRAFTS
        stop = None
        if v["passed"]:
            stop = "达标"
        elif not _problems(v):
            stop = "评审没有给出有效结果"  # 고칠 항목이 없으니 다시 써도 소용없다
        elif st["phase_attempt"] >= limit:
            stop = "写满 %d 稿" % limit
        elif over_budget(self.ws):
            stop = "费用到上限（约 $%s）" % cost
        elif prev and prev[0]["failed"] == row["failed"] and row["total"] <= prev[0]["total"]:
            stop = "连续两稿没过的条目一样，分数没有提高"
        out = {"history": st["history"] + [row], "best": best, "outcome": "handoff" if stop else "write", "stop_reason": stop}
        if not stop and best["attempt"] != st["attempt"]:  # 나빠졌으면 가장 좋은 원고에서 다시 고친다
            out.update(draft=best["draft"], validation=best["validation"])
        return out

    def handoff(self, st: State) -> Dict:
        self._publish(st)
        if config.HUMAN_REVIEW and st["human_round"] == 0:
            interrupt("handoff")
        if config.HUMAN_REVIEW:
            return {"outcome": "ask"}
        return {"outcome": "storyboard" if st["best"]["validation"]["passed"] else "done"}

    def submit_review(self, st: State) -> Dict:
        self.ask(st["human_round"] + 1)
        return {}

    def wait_human(self, st: State) -> Dict:
        ans = interrupt("wait_human")
        if ans.get("action") != "rewrite":
            note = [ans["comment"]] if ans.get("action") == "approve" and ans.get("comment") else []
            return {"outcome": ans.get("action") or "stop", "comments": st["comments"] + note}
        best = st["best"]  # 사람이 본 원고에서 이어 고친다. 가장 좋은 원고는 의견을 반영한 것 중에서 다시 고른다
        return {"outcome": "rewrite", "human_round": st["human_round"] + 1, "phase_attempt": 0, "comments": st["comments"] + [ans["comment"]],
                "draft": best["draft"], "validation": best["validation"], "best": None, "kept": {k: best[k] for k in ("draft", "validation", "attempt", "rank")},
                "stop_reason": None}

    def storyboard(self, st: State) -> Dict:
        """批准 된 내용에 分镜 을 붙인다. 못 쓰면 승인은 그대로 두고, 사람 승인이 켜져 있으면 이어하기로 다시 시도할 수 있게 멈춘다."""
        b = st["best"]
        self._show(w5.content_only(b["draft"]), b["attempt"])
        done = w5.storyboard(self.ws, self.llm, st["comments"])
        if done is None:
            self.ws.warnings.append("策划案内容已定，但分镜没有写出来" + ("，可以用 resume 再试一次" if config.HUMAN_REVIEW else ""))
            self.ws.log("storyboard", "failed", "", ok=False)
            if config.HUMAN_REVIEW:
                interrupt("storyboard")
            return {}
        fields, result = done
        self._show(dict(w5.content_only(b["draft"]), **fields), b["attempt"])
        self.ws.cache["plan_validation"] = dict(self.ws.cache["plan_validation"], storyboard=result)
        self.ws.log("storyboard", "written", "shots=%d errors=%d notes=%d" % (len(fields["shots"]), len(result["errors"]), len(result["warnings"])), ok=result["passed"])
        if not result["passed"]:
            self.ws.warnings.append("分镜还有必须改的地方：%s" % "；".join("%s %s" % (e["location"], e["problem"]) for e in result["errors"][:5]))
        return {}

    # ── 작업 공간과 맞추기 ──────────────────────────────────
    def _show(self, draft: Dict, attempt: int) -> None:
        self.ws.cache["plan_draft"], self.ws.cache["plan_version"] = draft, attempt

    def _publish(self, st: State) -> None:
        b = st["best"]
        self._show(b["draft"], b["attempt"])
        v = dict(b["validation"], rounds=st["history"], stop_reason=st.get("stop_reason"), kept_previous=bool(b.get("kept")))
        self.ws.cache["plan_validation"] = v
        self.ws.findings["planner"] = {"summary_ko": b["draft"].get("summary_ko", ""), "plan_id": v["plan_id"],
                                       "status": "validated" if v["passed"] else "needs_review"}
        self.ws.log("planner", "handoff", "v%d %s" % (b["attempt"], st.get("stop_reason")), ok=v["passed"])

    # ── 그래프 ─────────────────────────────────────────────
    def _graph(self) -> StateGraph:
        g = StateGraph(State)
        for n in ("research", "write", "hard_check", "score", "decide", "handoff", "submit_review", "wait_human", "storyboard"):
            g.add_node(n, getattr(self, n))
        g.add_edge(START, "research")
        g.add_conditional_edges("research", lambda s: END if s.get("outcome") == "stopped" else "write", ["write", END])
        g.add_conditional_edges("write", lambda s: "decide" if s.get("outcome") == "write_failed" else "hard_check", ["decide", "hard_check"])
        g.add_conditional_edges("hard_check", lambda s: "score" if s["validation"]["rule_check"]["passed"] else "decide", ["score", "decide"])
        g.add_edge("score", "decide")
        g.add_conditional_edges("decide", lambda s: {"write": "write", "handoff": "handoff", "failed": END}[s["outcome"]], ["write", "handoff", END])
        g.add_conditional_edges("handoff", lambda s: {"ask": "submit_review", "storyboard": "storyboard"}.get(s["outcome"], END), ["submit_review", "storyboard", END])
        g.add_edge("submit_review", "wait_human")
        g.add_conditional_edges("wait_human", lambda s: {"rewrite": "research", "approve": "storyboard"}.get(s["outcome"], END), ["research", "storyboard", END])
        g.add_edge("storyboard", END)
        return g

    def _with_app(self, fn: Callable) -> Any:
        path = config.PLAN_GRAPH_DB
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False)
        try:
            saver = SqliteSaver(conn)
            return fn(self._graph().compile(checkpointer=saver), saver, {"configurable": {"thread_id": self.thread}, "recursion_limit": 100})
        finally:
            conn.close()

    def _invoke(self, inp: Any) -> Dict:
        def go(app, saver, cfg):
            app.invoke(inp, cfg)
            snap = app.get_state(cfg)
            if not snap.next:
                saver.delete_thread(self.thread)
                self.ws.cache.pop("plan_thread", None)
            return dict(snap.values)
        return self._with_app(go)

    def start(self, instruction: str, context: str) -> Dict:
        if self.thread:
            self.discard()
        self.thread = self.ws.cache["plan_thread"] = uuid.uuid4().hex
        return self._invoke({"instruction": instruction, "context": context, "human_round": 0, "attempt": 0, "phase_attempt": 0,
                             "draft": None, "validation": None, "best": None, "kept": None, "history": [], "comments": [], "stop_reason": None, "outcome": None})

    def where(self) -> Optional[str]:
        """지금 멈춰 있는 노드 이름. 끝났거나 기록이 없으면 None."""
        if not self.thread:
            return None
        nxt = self._with_app(lambda app, saver, cfg: app.get_state(cfg).next)
        return nxt[0] if nxt else None

    def go_on(self, value: Any = None) -> Dict:
        """멈춘 곳에서 이어 간다. value 가 없으면 오류로 멈췄던 노드를 다시 시도한다."""
        return self._invoke(None if value is None else Command(resume=value))

    def discard(self) -> None:
        self._with_app(lambda app, saver, cfg: saver.delete_thread(self.thread))
        self.ws.cache.pop("plan_thread", None)
        self.thread = None
