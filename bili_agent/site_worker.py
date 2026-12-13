"""B站 웹사이트 작업자: 사이트에서 만든 작업을 이 컴퓨터에서 실행하고 결과를 돌려준다.

    caffeinate -i python main.py site-worker        # 켜 두는 동안 작업을 받는다 (Ctrl+C 로 종료)
    python main.py site-worker --once               # 지금 있는 작업 하나만

  사이트(create_job) → jobs 표 → claim_job → 슈퍼바이저 실행 → finish_run(awaiting)
                                      └ 批准·打回 하면 다시 같은 길 → 저장해 둔 지점에서 이어서(resume)

- 에이전트 파이프라인은 그대로 쓴다. 사람 승인 창구만 n8n 대신 웹사이트(SiteReview)로 바꿔 끼운다.
- 사람을 기다리는 동안 이 프로그램은 다른 작업을 한다. 이어 할 지점은 outputs/pending/<run_id>.json 과 plan_graph.sqlite.
- 크레딧 차감·환불·하루 비용 상한은 DB 함수(사이트 저장소 supabase/002_jobs.sql)가 맡는다. 여기서는 성공/실패만 알린다.
- 창작자가 쓴 글(방향·의견)은 이 작업에만 쓰고 장기 기억(wiki)에는 쌓지 않는다.
"""
import argparse
import json
import re
import threading
import time
import traceback
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from . import config
from .agents.loop import _cost, usage_with_cost
from .agents.supervisor import BiliSupervisor
from .agents.workers import w7_human_review as hr
from .agents.workers.w5_planner import assemble_plan
from .agents.workers.w5_researcher import FOUND
from .contracts import BiliTask
from .tools import plan_rules
from .tools.alias_store import AliasStore

POLL_S, BEAT_S = 5, 10
RUN_ID = re.compile(r"\d{8}-\d{6}")
LABEL = {"approve": hr.APPROVE, "rewrite": hr.REWRITE}
# 실행 기록 → 사이트에 보일 단계
DELEGATE_STAGE = {"collector": "collect", "normalizer": "collect", "scorer": "score", "analyst": "analyze"}
AGENT_STAGE = {"researcher": "research", "plan_writer": "write", "plan_evaluator": "check", "storyboard": "storyboard"}
PLAN_FIELDS = ("plan_id", "game", "game_id", "content_type", "target_duration_sec", "audience_promise_zh", "titles", "hooks", "selected_hook",
               "script_sections", "rationale_zh", "reference_videos", "facts", "interaction_points", "thumbnail_brief", "copyright_checklist",
               "platform_extras", "shots", "assets_needed", "ai_use")


class SiteDB:
    """사이트 Supabase 의 작업자 함수만 부른다 (표를 직접 읽거나 쓰지 않는다)."""

    def __init__(self, url: str, key: str):
        if not url or not key:
            raise SystemExit(".env 에 BILI_SITE_SUPABASE_URL 과 BILI_SITE_SUPABASE_SECRET_KEY 를 넣어 주세요 (.env.example 참고)")
        if not url.startswith("https://"):
            raise SystemExit("BILI_SITE_SUPABASE_URL 은 https 여야 합니다")
        if key.startswith("sb_publishable_"):
            raise SystemExit("publishable key 가 아니라 secret key 가 필요합니다")
        self.url = url
        self.headers = {"apikey": key, "Content-Type": "application/json"}
        if key.startswith("eyJ"):  # 예전 방식(service_role JWT)
            self.headers["Authorization"] = "Bearer " + key

    def rpc(self, name: str, **params) -> Any:
        req = urllib.request.Request("%s/rest/v1/rpc/%s" % (self.url, name), headers=self.headers, method="POST",
                                     data=json.dumps(params, ensure_ascii=False, default=str).encode("utf-8"))
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as exc:
            raise RuntimeError("%s: HTTP %s %s" % (name, exc.code, exc.read().decode("utf-8", "replace")[:300])) from exc


class SiteReview:
    """ReviewClient 자리에 끼우는 사이트 승인 창구. 답은 작업을 가져올 때 함께 온 decision 뿐이고, 기다리지 않는다."""

    def __init__(self, decision: Optional[Dict]):
        self.decision = decision

    def submit(self, payload: Dict) -> str:
        return "B站 웹사이트"

    def wait(self, review_id: str, minutes: float, poll_s: float) -> Optional[Dict]:
        d = self.decision
        if not d or d.get("review_id") != review_id:
            return None  # 아직 답이 없다 → 저장하고 멈춘다
        return {"status": "decided", "review_id": review_id, "stage": "plan", "digest": d.get("digest"), "decision": LABEL.get(d.get("action")),
                "comment": d.get("comment") or "", "reviewer": "网站创作者", "decided_at": d.get("decided_at")}


def stages(trace: List[Dict]) -> List[str]:
    """이번 실행에서 지나온 단계. 쓰기↔검사를 되풀이하면 그만큼 다시 나온다 (화면의 '제 N 稿')."""
    start = max((i for i, r in enumerate(trace) if r["event"] == "resume"), default=-1) + 1
    out: List[str] = []
    for r in trace[start:]:
        s = DELEGATE_STAGE.get(r["event"].split("→")[-1]) if r["event"].startswith("delegate→") else AGENT_STAGE.get(r["agent"])
        if s and (not out or out[-1] != s):
            out.append(s)
    return out


def plan_for_site(plan: Dict) -> Dict:
    return {k: plan[k] for k in PLAN_FIELDS if plan.get(k) is not None}  # data_sources(내부 파일 이름) 등은 보내지 않는다


def review_for_site(ws, rec: Dict) -> Dict:
    v = ws.cache.get("plan_validation") or {}
    actions = {c["action"] for c in rec["choices"].values()}
    rv = v.get("reviewer") or {}
    return {"review_id": rec["review_id"], "digest": rec["digest"], "round": rec["round"],
            "passed": bool(v.get("passed")), "can_approve": "approve" in actions, "can_rewrite": "rewrite" in actions,
            "rewrites_left": max(0, config.PLAN_MAX_REWRITES - rec["round"] + 1) if "rewrite" in actions else 0,
            "drafts": len(v.get("rounds") or []),
            "scores": [{k: s.get(k) for k in ("name", "score", "reason_zh")} for s in rv.get("scores") or []],
            "problems": [{"where": p.get("location") or p.get("field"), "problem": p.get("problem")}
                         for p in (v.get("rule_check") or {}).get("errors", []) + (rv.get("issues") or [])],
            "minor": plan_rules.minor_notes(v), "research": research_for_site(ws)}


def research_for_site(ws) -> Optional[Dict]:
    """무엇을 찾아봤는지 창작자에게 보여 줄 것. 코드가 원문과 대조한 사실만 싣고, 요약문(answer_zh)은 대조하지 못한 글이라 뺀다."""
    r = ws.cache.get("game_research")
    if not r:
        return None
    by_id = {f["id"]: f for f in r["facts"]}
    show = lambda ids: [{k: by_id[i][k] for k in ("claim_zh", "url")} for i in ids if i in by_id]  # noqa: E731
    return {"direction": r.get("direction") or "", "topic_zh": r["topic_zh"], "facts": len(r["facts"]), "enough": r.get("enough", True),
            "questions": [{"question_zh": q["question_zh"], "status": q["status"], "sites": q["sites"], "facts": show(q["facts"]),
                           "missing_zh": "" if q["status"] == FOUND else q.get("missing_zh") or ""} for q in r.get("questions") or []],
            "corrections": [c["text_zh"] for c in r.get("corrections") or []], "alternatives_zh": r.get("alternatives_zh") or [],
            "searches": list(dict.fromkeys(r.get("searches") or [])), "pages": [{"title": p["title"], "url": p["url"]} for p in r.get("pages") or []]}


class Heart(threading.Thread):
    """실행하는 동안 단계와 비용을 사이트에 알린다."""

    def __init__(self, db: SiteDB, run: int, sup: BiliSupervisor, base_cost: float):
        super().__init__(daemon=True)
        self.db, self.run_no, self.sup, self.base, self.done = db, run, sup, base_cost, threading.Event()

    def cost(self) -> float:
        ws = self.sup.last_ws
        return round(max((usage_with_cost(ws).get("estimated_cost_usd") or 0) - self.base, 0), 4) if ws else 0

    def run(self) -> None:
        while not self.done.wait(BEAT_S):
            try:
                ws = self.sup.last_ws
                self.db.rpc("job_beat", p_run=self.run_no, p_progress=stages(list(ws.trace)) if ws else [], p_cost=self.cost())
            except Exception as exc:  # 신호 한 번을 놓쳐도 작업은 계속한다
                print("! 신호 실패: %s" % exc, flush=True)


def outcome(sup: BiliSupervisor, decision: Optional[Dict]) -> Dict:
    """실행이 끝난 작업 공간 → finish_run 에 보낼 값."""
    ws = sup.last_ws
    if ws.cache.get("plan_stopped"):  # 방향의 자료가 없어 멈춤 → 전액 환불하고, 무엇을 찾아봤는지와 가까운 방향을 보여 준다
        return {"p_outcome": "failed", "p_error": ws.cache["plan_stopped"], "p_review": {"research": research_for_site(ws)}}
    plan = assemble_plan(ws)
    if plan is None:
        return {"p_outcome": "failed", "p_error": "no_plan"}
    rec = next((r for r in reversed(hr.reviews(ws)) if r["stage"] == "plan"), None)
    if decision and decision["action"] == "approve":
        if not plan.get("shots"):
            return {"p_outcome": "failed", "p_error": "storyboard_failed"}
        return {"p_outcome": "done", "p_plan": plan_for_site(plan)}
    if rec and rec["status"] == "pending":
        return {"p_outcome": "awaiting", "p_plan": plan_for_site(plan), "p_review": review_for_site(ws, rec)}
    return {"p_outcome": "failed", "p_error": "rewrite_failed" if decision else "no_review"}


def _finish(db: SiteDB, run: int, **kw) -> None:
    for wait in (2, 5, 15, 30, 60, 0):  # 비용을 들여 만든 결과라 네트워크가 잠깐 끊겨도 버리지 않는다
        try:
            if db.rpc("finish_run", p_run=run, **kw) is False:
                print("! 사이트가 이 실행을 이미 실패로 처리했습니다 (오래 신호가 없었음). 결과는 outputs/site 에 있습니다", flush=True)
            return
        except Exception as exc:
            print("! 결과 전송 실패: %s" % exc, flush=True)
            time.sleep(wait)


def run_job(db: SiteDB, job: Dict, make_supervisor: Callable[[], BiliSupervisor] = BiliSupervisor) -> str:
    """작업 하나(처음 또는 이어서)를 끝까지 실행하고 결과를 보낸다. 돌려주는 값: awaiting / done / failed."""
    decision, run = job.get("decision"), job["run"]
    checkpoint, base, heart = None, 0.0, None
    result: Dict = {"p_outcome": "failed", "p_error": "worker_stopped"}
    run_id = job.get("run_id")
    try:
        sup = make_supervisor()
        review = SiteReview(decision)
        hr.make_client = lambda: review
        if decision:
            if not RUN_ID.fullmatch(run_id or ""):
                raise RuntimeError("이어 할 실행 번호가 없습니다")
            checkpoint = config.PENDING_DIR / (run_id + ".json")
            usage = json.loads(checkpoint.read_text(encoding="utf-8"))["cache"].get("usage")
            base = (_cost(usage) or 0) if usage else 0
        heart = Heart(db, run, sup, base)
        heart.start()
        if decision:
            report = sup.resume(checkpoint)
        else:
            game = sup.alias.resolve_id(job["game_id"])
            if not game:
                raise RuntimeError("별칭 사전에 없는 게임: %s" % job["game_id"])
            report = sup.run(BiliTask(intent="game_deep_dive", game=game["zh"], task_id="site-" + job["job_id"], topic=job.get("idea") or ""))
        run_id = sup.last_ws.run_id
        config.SITE_DIR.mkdir(parents=True, exist_ok=True)
        (config.SITE_DIR / ("%s_run%s.json" % (job["job_id"], run))).write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        result = outcome(sup, decision)
        for w in report.warnings:
            print("! " + w, flush=True)
    except Exception:
        traceback.print_exc()
        result = {"p_outcome": "failed", "p_error": "error"}
    finally:  # Ctrl+C 로 꺼도 환불은 하고 나간다
        if heart:
            heart.done.set()
            heart.join(timeout=35)
        _finish(db, run, p_cost=heart.cost() if heart else 0, p_run_id=run_id, **result)
    return result["p_outcome"]


def configure() -> None:
    config.HUMAN_REVIEW, config.REVIEW_WAIT_MIN = True, 0  # 승인은 사이트에서, 기다리지 않고 저장
    config.LIVE_DISSECT = False                             # 사용자 결정(2026-12-13): 사이트 작업은 해부하지 않는다
    config.WIKI_WRITE = False


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(prog="main.py site-worker", description="B站 웹사이트 작업자")
    ap.add_argument("--once", action="store_true", help="작업 하나만 하고 끝낸다")
    args = ap.parse_args(argv)
    configure()
    db = SiteDB(config.SITE_SUPABASE_URL, config.SITE_SUPABASE_SECRET_KEY)
    AliasStore.load()  # 설정이 잘못됐으면 작업을 받기 전에 멈춘다
    print("B站 웹사이트 작업을 기다립니다 (끝내기 Ctrl+C)", flush=True)
    try:
        while True:
            try:
                job = db.rpc("claim_job")
            except Exception as exc:
                print("! 작업 확인 실패: %s" % exc, flush=True)
                job = None
                time.sleep(30)
            if job:
                what = {"approve": "分镜", "rewrite": "按意见重写"}.get((job.get("decision") or {}).get("action"), "策划案")
                print("\n▶ %s %s %s" % (job["job_id"][:8], job["game_id"], what), flush=True)
                t0 = time.time()
                print("■ %s %s (%d초)" % (job["job_id"][:8], run_job(db, job), time.time() - t0), flush=True)
            if args.once:
                return 0
            if not job:
                time.sleep(POLL_S)
    except KeyboardInterrupt:
        print("\n작업자를 껐습니다")
        return 0
