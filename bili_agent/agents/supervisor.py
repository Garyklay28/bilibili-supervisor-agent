"""빌리빌리 서브 슈퍼바이저 — 수직(계층형) 구조.

총괄 슈퍼바이저 ──BiliTask──▶ BiliSupervisor(Claude) ──delegate──▶ 에이전트 6개 (기획안 12장)
                ◀─BiliReport─                       ◀── 작업 공간(Workspace)으로 결과 공유 ──

  1 collector → 2 normalizer → 3 scorer(코드) → 4 analyst → 5 planner(작성+검토) │ 6 performance(별도)
  BILI_HUMAN_REVIEW=1 이면 4 다음(게임을 고르지 않은 작업의 주제 확인), 5 다음(기획안 승인)에 7 human_review 가 들어간다.
  BILI_LIVE_DISSECT=1 이면 5 앞에 8 dissector(고른 게임의 최근 인기 영상 해부 → 做法手册)가 들어간다.

- 에이전트끼리는 직접 대화하지 않는다. 모든 지시는 슈퍼바이저가, 모든 데이터는 작업 공간이 전달한다.
- 순서는 슈퍼바이저(LLM)가 정하지만, 앞 단계 없이 뒤 단계를 부르는 일은 코드가 막는다(requires 체인).
- run_dry(): LLM 없이 intent별 기본 계획을 코드로 실행 (API 키 없이 데이터 파이프라인 확인·테스트용).
"""
from pathlib import Path
from typing import Dict, Optional

from .. import config
from ..contracts import BiliReport, BiliTask
from ..tools import metrics, plan_rules
from ..tools.alias_store import TEMP_PREFIX, AliasStore
from ..workspace import Workspace
from .loop import LLM, run_tool_loop, usage_with_cost
from .workers import WORKERS, w7_human_review as hr
from .workers.w4_analyst import h_get_duration_type_distribution, h_get_top_titles
from .workers.w5_planner import assemble_plan

PIPELINE = ["collector", "normalizer", "scorer", "analyst", "planner"]
DEFAULT_PLANS = {
    "trend_scan": PIPELINE,
    "game_deep_dive": PIPELINE,
    "title_check": ["collector", "normalizer", "scorer", "analyst"],
    "event_watch": ["collector", "normalizer", "scorer", "analyst"],
    "performance_review": ["performance"],
}

SUPERVISOR_TOOLS = [
    {"name": "delegate",
     "description": "에이전트 하나에게 일을 맡기고 결과를 받는다. 앞 단계가 끝나지 않았으면 코드가 거부한다.",
     "input_schema": {"type": "object", "properties": {
         "worker": {"type": "string", "enum": list(WORKERS)},
         "instruction": {"type": "string", "description": "에이전트에게 줄 구체적인 지시(한국어). 에이전트는 이 대화를 볼 수 없다."}},
         "required": ["worker", "instruction"]}},
    {"name": "submit_report",
     "description": "최종 보고서를 총괄 슈퍼바이저에게 제출하고 종료한다. 반드시 마지막에 한 번 호출.",
     "input_schema": {"type": "object", "properties": {
         "summary_ko": {"type": "string", "description": "한국어 3~5문장, 이번 주 행동 제안 포함"},
         "warnings": {"type": "array", "items": {"type": "string"}}},
         "required": ["summary_ko"]}},
]


class BiliSupervisor:
    def __init__(self, llm: Optional[LLM] = None, alias_store: Optional[AliasStore] = None):
        self.llm = llm
        self.alias = alias_store or AliasStore.load()
        self.last_ws: Optional[Workspace] = None  # 마지막 실행의 작업 공간 (DB 행 만들기용)

    # ── LLM 슈퍼바이저 ─────────────────────────────────────
    def run(self, task: BiliTask) -> BiliReport:
        ws = Workspace(task, self.alias)
        ws.log("supervisor", "task", task.to_prompt().replace("\n", " | "))
        return self._run(ws, task.to_prompt() + "\n\n위 BiliTask를 처리하세요.")

    def resume(self, checkpoint: Path) -> BiliReport:
        """사람의 답을 기다리며 멈춘 실행을 이어서 한다. 끝난 단계는 다시 하지 않는다."""
        ws = Workspace.load(checkpoint, self.alias)
        ws.log("supervisor", "resume", str(checkpoint))
        ws.cache.pop("review_unavailable", None)  # 지난번에 n8n 이 꺼져 있었더라도 이번에 다시 확인한다
        report = self._run(ws, worker_context(ws) + "\n\n앞 단계는 이미 끝났고, 사람의 답을 기다리며 멈춰 있었습니다. "
                               "human_review 를 다시 불러 답을 확인하고 이어서 진행하세요.")
        if report.resume_from is None:
            Path(checkpoint).unlink()  # 다 끝났으면 승인 양식 주소가 든 파일을 남기지 않는다
        return report

    def _run(self, ws: Workspace, first: str) -> BiliReport:
        self.llm = self.llm or LLM()
        self.last_ws = ws
        system = (config.PROMPT_DIR / "supervisor.md").read_text(encoding="utf-8")
        system += "\n\n" + ("[사람 승인: 켜짐]" if config.HUMAN_REVIEW else "[사람 승인: 꺼짐 — human_review 를 부르지 마세요]")
        system += "\n" + ("[영상 해부: 켜짐]" if config.LIVE_DISSECT else "[영상 해부: 꺼짐 — dissector 를 부르지 마세요]")
        result, warns = run_tool_loop(self.llm, ws, "supervisor", system, SUPERVISOR_TOOLS,
                                      {"delegate": self._delegate}, first, "submit_report",
                                      config.SUPERVISOR_MAX_STEPS,
                                      terminal_check=lambda inp: check_report_submission(ws, inp))
        ws.warnings += warns
        if result is None:
            return build_report(ws, "슈퍼바이저가 보고서를 완성하지 못했습니다. warnings 를 확인하세요.")
        ws.warnings += result.get("warnings", [])
        return build_report(ws, result["summary_ko"])

    def _delegate(self, ws: Workspace, worker: str, instruction: str) -> Dict:
        spec = WORKERS.get(worker)
        if spec is None:
            raise ValueError("unknown worker %r" % worker)
        if spec.requires and spec.requires not in ws.findings:
            # 수직 구조의 순서 가드레일: 순서는 LLM 이 정하지만 앞 단계를 건너뛰는 일은 막는다.
            raise RuntimeError("%s(%s) 는 %s 가 먼저 끝나야 합니다." % (worker, spec.stage, spec.requires))
        if spec.requires and not ws.collected:
            raise RuntimeError("수집된 영상이 0개라 %s 를 진행할 수 없습니다. collector 에게 다른 출처(공개 API 등)를 쓰도록 다시 지시하세요." % worker)
        if worker in ws.findings and worker not in ("performance", "human_review"):
            raise RuntimeError("%s 는 이미 실행했습니다. 결과는 작업 공간에 있습니다." % worker)
        if ws.cache.get("plan_stopped"):  # 다시 부르면 같은 조사에 또 비용이 든다
            raise RuntimeError("창작자가 정한 방향의 자료를 찾지 못해 기획을 멈췄습니다. 다른 주제로 바꾸지 말고 submit_report 하세요.")
        self._check_human_gate(ws, worker)
        self._check_dissect_gate(ws, worker)
        ws.log("supervisor", "delegate→" + worker, instruction)
        context = worker_context(ws)
        if spec.run_code:  # 코드가 단계를 진행 (3 점수화: LLM 없음 / 5 기획안: 작성·검토 루프)
            return {"worker": worker, "stage": spec.stage, **spec.run_code(ws, self.llm, instruction, context)} \
                if worker in ("planner", "human_review", "dissector") else {"worker": worker, "stage": spec.stage, **spec.run_code(ws, self.llm, instruction)}
        pre = spec.pre_run(ws) if spec.pre_run else None
        msg = context + ("\n\n[코드가 먼저 처리한 결과]\n%s" % pre if pre else "") + "\n\n[지시]\n" + instruction
        findings, warns = run_tool_loop(self.llm, ws, worker, spec.system_prompt, spec.all_tools, spec.handlers,
                                        msg, "submit_findings", config.WORKER_MAX_STEPS)
        ws.warnings += warns
        if findings is None:
            return {"worker": worker, "ok": False, "warnings": warns}
        if worker == "collector" and not ws.collected:
            return {"worker": worker, "ok": False, "findings": findings,
                    "error": "수집된 영상이 0개입니다. 다른 출처를 쓰도록 collector 를 다시 부르세요."}
        if spec.after:
            findings = dict(findings, **spec.after(ws, findings))
        ws.findings[worker] = findings
        return {"worker": worker, "stage": spec.stage, "ok": True, "findings": findings}

    @staticmethod
    def _check_human_gate(ws: Workspace, worker: str) -> None:
        """사람 승인 관문. 슈퍼바이저(LLM)가 순서를 바꾸거나 건너뛰어도 여기서 막힌다."""
        if not config.HUMAN_REVIEW:
            if worker == "human_review":
                raise RuntimeError("사람 승인이 꺼져 있습니다(BILI_HUMAN_REVIEW=0). human_review 없이 진행하세요.")
            return
        if ws.cache.get("review_unavailable") or hr.stopped(ws):
            raise RuntimeError("사람 승인을 받지 못해 더 진행할 수 없습니다. submit_report 하세요.")
        if hr.pending(ws) and worker != "human_review":
            raise RuntimeError("사람의 답을 기다리는 중입니다. submit_report 하세요(나중에 이어서 실행).")
        if worker in ("planner", "dissector") and not hr.approved_topic(ws):
            raise RuntimeError("%s 전에 human_review 로 사람의 주제 확인을 받아야 합니다." % worker)
        if worker == "human_review" and "planner" not in ws.findings and hr.approved_topic(ws):
            raise RuntimeError("게임은 이미 사람이 정했습니다. %s 를 부르세요." % ("dissector" if config.LIVE_DISSECT and
                                                                     "dissector" not in ws.findings else "planner"))

    @staticmethod
    def _check_dissect_gate(ws: Workspace, worker: str) -> None:
        """비용이 드는 영상 해부는 켰을 때만, 그리고 켰으면 기획안 앞에서 반드시 한 번 시도한다."""
        if worker == "dissector" and not config.LIVE_DISSECT:
            raise RuntimeError("영상 해부가 꺼져 있습니다(BILI_LIVE_DISSECT=0). dissector 없이 진행하세요.")
        if worker == "planner" and config.LIVE_DISSECT and "dissector" not in ws.findings:
            raise RuntimeError("planner 전에 dissector 로 고른 게임의 최근 인기 영상을 먼저 해부해야 합니다.")

    # ── LLM 없는 실행 (dry-run) ────────────────────────────
    def run_dry(self, task: BiliTask) -> BiliReport:
        """intent별 기본 계획을 코드로 실행. 문장은 템플릿이고, 숫자는 실제 계산 결과다. 기획안 단계는 건너뛴다."""
        ws = self.last_ws = Workspace(task, self.alias)
        ws.log("supervisor(dry)", "task", task.to_prompt().replace("\n", " | "))
        gid = ws.requested_game["game_id"] if ws.requested_game else None
        for worker in DEFAULT_PLANS[task.intent]:
            spec = WORKERS[worker]
            ws.log("supervisor(dry)", "delegate→" + worker, spec.stage)
            if worker == "collector":
                h = spec.handlers
                a = h["load_aside"](ws)
                if not a["videos"].get("used") or a["videos"]["freshness"]["need_supplement"]:
                    h["collect_popular_games"](ws)  # Aside 가 없거나, 최근 게시 영상이 부족하면 보충
                h["collect_trending"](ws)
                h["load_ranking_snapshot"](ws)
                ws.findings[worker] = {"summary_ko": "(dry-run) 게임 영상 %d개, 핫키워드 %d개 수집" % (
                    len(ws.raw_videos), len(ws.keywords)), "data_quality_notes": []}
            elif worker == "normalizer":
                n = spec.pre_run(ws)
                ws.findings[worker] = {"summary_ko": "(dry-run) 정규화 %d개 (게임 매칭 %d)" % (n["videos"], n["matched_to_game"]),
                                       "alias_candidates": []}
            elif worker == "scorer":
                spec.run_code(ws)
            elif worker == "analyst":
                scores = ws.cache.get("game_scores") or []
                dist = h_get_duration_type_distribution(ws, game_id=gid)
                if task.user_title:
                    spec.handlers["get_title_benchmark"](ws, game_id=gid)
                    spec.handlers["diagnose_title"](ws, title=task.user_title)
                ev = metrics.event_signals(ws.videos, ws.alias)
                ws.findings[worker] = {
                    "summary_ko": "(dry-run) 점수 상위 게임 %d개" % len(scores[:5]),
                    "opportunities": [{"game_zh": s["game_zh"], "game_ko": s["game_ko"],
                                       "reason_ko": "반응률 배수 %.2f, 풀 내 영상 %d개" % (s["engagement_multiple"], s["videos_in_pool"])}
                                      for s in scores[:5]],
                    "events": [{"game_zh": e["game_zh"], "kind": "official_activity",
                                "evidence": "활동 %s 참여 영상 %d개" % (e["mission_id"], e["videos"]),
                                "recommendation_ko": "(dry-run)"} for e in ev[:3]],
                    "duration_advice": {"recommended_bucket": dist["best_median_bucket(count>=2)"] or "-",
                                        "reason_ko": "(dry-run) 2개 이상 구간 중 조회수 중앙값 최고"},
                    "overseas_trend_cards": [{"source_bvid": t["bvid"], "title_zh": t["title"], "title_ko": "(LLM 실행 시 번역)",
                                              "why_ko": "반응률 배수 %.2f" % t["engagement_multiple"]}
                                             for t in h_get_top_titles(ws, n=5, game_id=gid)["titles"]],
                    "claims": []}
            elif worker == "planner":
                ws.log("supervisor(dry)", "skip", "기획안(작성+검토)은 LLM 실행 시에만 생성")
            elif worker == "performance":
                up = spec.handlers["list_uploads"](ws)
                w = spec.handlers["propose_weights"](ws)
                ws.findings[worker] = {"summary_ko": "(dry-run) 업로드 %d개, 성과 있는 영상 %d개, 보정안 %s" % (
                    len(up["uploads"]), up["with_data"], "있음" if w["ready"] else "표본 부족"),
                    "per_video": [], "next_actions_ko": []}
        return build_report(ws, "(dry-run) LLM 없이 기본 계획으로 실행한 결과입니다. 숫자는 실제 계산값입니다.")


def worker_context(ws: Workspace) -> str:
    lines = [ws.task.to_prompt(), "run_id: %s" % ws.run_id, "오늘(중국 시간): %s" % ws.today]
    if ws.requested_game:
        g = ws.requested_game
        lines.append("requested_game: game_id=%s zh=%s ko=%s%s" % (
            g["game_id"], g["zh"], g["ko"], " (별칭 사전에 없음 — 이번 실행에서만 쓰는 이름)" if g["game_id"].startswith(TEMP_PREFIX) else ""))
    if ws.collected:
        lines.append("data: 수집 %d개 / 정규화 %d개, 핫키워드 %d개, Aside 공식 활동 %d개" % (
            len(ws.raw_videos), len(ws.videos), len(ws.keywords), len(ws.aside_events)))
    for name, f in ws.findings.items():
        lines.append("[%s 요약] %s" % (name, f.get("summary_ko", "")))
    return "\n".join(lines)


def check_report_submission(ws: Workspace, inp: Dict) -> Optional[str]:
    text = " ".join([inp.get("summary_ko", "")] + list(inp.get("warnings", [])))
    hits = plan_rules.find_prediction_phrases(text)
    if hits:
        return ("summary_ko/warnings 에 조회수·반응 예측 표현이 있습니다: %s. 점수는 정렬 참고용이므로 과거 데이터 사실로만 다시 쓰세요."
                % " / ".join("「%s」" % h for h in hits))
    if config.HUMAN_REVIEW and "planner" in ws.findings and not ws.cache.get("review_unavailable") \
            and not any(r["stage"] == "plan" for r in ws.cache.get("human_reviews") or []):
        return "기획안이 있으니 human_review 로 사람의 최종 승인을 먼저 요청하세요."
    return None


def build_report(ws: Workspace, summary_ko: str) -> BiliReport:
    """에이전트 결과 + 결정적 계산값을 BiliReport 로 조립. 점수는 코드 계산값을 붙인다(전사 오류 방지)."""
    f = ws.findings
    a = f.get("analyst", {})
    scores = {s["game_zh"]: s for s in ws.cache.get("game_scores") or []}
    opportunities = [dict(o, score=(scores.get(o.get("game_zh")) or {}).get("score"),
                          components=(scores.get(o.get("game_zh")) or {}).get("components"))
                     for o in a.get("opportunities", [])]
    title_diag = None
    if ws.cache.get("title_diagnosis") or a.get("title_review"):
        title_diag = dict(ws.cache.get("title_diagnosis") or {"benchmark": ws.cache.get("title_benchmark")},
                          **(a.get("title_review") or {}))
    duration = None
    if a.get("duration_advice"):
        gid = ws.requested_game["game_id"] if ws.requested_game else "all"
        duration = dict(a["duration_advice"], distribution=ws.cache.get("distribution:%s" % gid) or ws.cache.get("distribution:all"))
    for name in ("collector", "normalizer"):
        for note in f.get(name, {}).get("data_quality_notes", []) or []:
            ws.warnings.append("%s: %s" % (name, note))

    plan, validation = assemble_plan(ws), ws.cache.get("plan_validation")
    if plan is not None:
        machine_ok = bool(validation and (hr.machine_ok(validation) if config.HUMAN_REVIEW else validation["passed"]))
        human_ok = hr.plan_approved(ws) if config.HUMAN_REVIEW else machine_ok
        plan["status"] = "validated" if human_ok else "needs_review"  # 사람 승인이 켜져 있으면 사람의 판단이 가장 높다
        if human_ok and not machine_ok:
            validation = dict(validation or {}, human_override=True)
            ws.warnings.append("策划案 %s 没有通过机器检查，由人工审核通过" % plan["plan_id"])
        elif not machine_ok:
            ws.warnings.append("策划案 %s 未通过校验，需要人工审核" % plan["plan_id"])
        elif not human_ok:
            ws.warnings.append("策划案 %s 还没有得到人工批准" % plan["plan_id"])
    perf = None
    if "performance" in f:
        perf = {"agent": f["performance"], "uploads": ws.cache.get("performance_uploads"),
                "weight_proposal": ws.cache.get("weight_proposal")}

    checkpoint = None
    no_storyboard = bool(config.HUMAN_REVIEW and plan is not None and plan["status"] == "validated" and not plan.get("shots") and ws.cache.get("plan_thread"))
    if hr.pending(ws) or no_storyboard:
        checkpoint = str(ws.save(config.PENDING_DIR / ("%s.json" % ws.run_id)))
        ws.warnings.append(("分镜 을 다시 쓰려면 이어서 실행" if no_storyboard else "사람의 답을 기다리는 중입니다. 답한 뒤 이어서 실행") + ": python main.py resume --checkpoint %s" % checkpoint)

    return BiliReport(
        task_id=ws.task.task_id, intent=ws.task.intent, summary_ko=summary_ko, run_id=ws.run_id,
        opportunities=opportunities, events=a.get("events", []),
        title_diagnosis=title_diag, duration_advice=duration,
        overseas_trend_cards=a.get("overseas_trend_cards", []),
        alias_candidates=f.get("normalizer", {}).get("alias_candidates", []),
        plan=plan, plan_validation=validation, playbook=ws.cache.get("playbook"), performance=perf,
        # 양식 주소(승인 권한이 든 링크)는 보고서에 넣지 않는다
        human_reviews=[{k: v for k, v in r.items() if k not in ("form_url", "choices")}
                       for r in ws.cache.get("human_reviews") or []],
        resume_from=checkpoint,
        agent_stages={k: v.get("summary_ko") for k, v in f.items()},
        data_sources=ws.data_sources, agent_trace=ws.trace, usage=usage_with_cost(ws),
        warnings=list(dict.fromkeys(ws.warnings)),
    )
