"""CLI 데모: 총괄 슈퍼바이저를 흉내 내어 BiliTask 하나를 보내고 BiliReport 를 출력한다.

예)
  python main.py --intent trend_scan                       # Aside CSV(있으면) → 6단계 에이전트
  python main.py --intent game_deep_dive --game 英雄联盟 --db-export
  python main.py --intent title_check --title "【S16】BLG夺冠全过程复盘"
  python main.py --intent performance_review
  python main.py --intent trend_scan --dry-run             # API 키 없이 데이터 파이프라인만
  python main.py live                                      # 게임 고르기 → 최근 인기 영상 실시간 수집 (무료, Aside 필요)
  python main.py live --game 原神 --dissect                # + 영상 해부·做法手册 (Claude 비용 발생)
  python main.py register-upload --bvid BV1xx --report outputs/report_x.json   # 올린 영상을 기획안과 연결
  python main.py resume --checkpoint outputs/pending/<run_id>.json   # 사람의 답을 기다리며 멈춘 실행을 이어서
  python main.py wiki --ingest outputs/playbook_x.json   # 저장해 둔 手册 를 장기 기억(data/wiki)에 쌓기 (무료)
  python main.py wiki --rebuild                          # 페이지·목차만 다시 만들기 (过期 표시 갱신)
  python main.py wiki --alternative genshin_impact c011 c015   # 두 做法 을 '둘 중 하나' 로 표시
  python main.py material outputs/site/x.json --scan-only # 分镜 의 근거 페이지에서 게임 화면만 모으기 (무료)
  python main.py material outputs/site/x.json             # + 더 찾고 镜头 마다 고르기 (Claude 비용 발생)
  python main.py film outputs/site/x.json outputs/material/x --clips   # 자유 이용 녹화도 찾아 섞는다 (Claude 비용 + 내려받기)
  python main.py film outputs/site/x.json outputs/material/x --plain   # 분镜 + 그림 → 배음·동작이 든 영상, 기본 연출 (무료)
  python main.py film outputs/site/x.json outputs/material/x           # 연출은 Claude 가 정한다 (비용 발생)
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from bili_agent import config
from bili_agent.agents.loop import LLM
from bili_agent.agents.supervisor import BiliSupervisor, usage_with_cost
from bili_agent.agents.workers import w8_dissector
from bili_agent.agents.workers.w6_performance import register_upload
from bili_agent.contracts import INTENTS, BiliTask
from bili_agent.tools import live_crawl, metrics, playbook, team_db, wiki, wiki_lint, wiki_review
from bili_agent.tools.alias_store import TEMP_PREFIX
from bili_agent.tools.aside_live import LiveError
from bili_agent.tools.plan_rules import plan_to_markdown
from bili_agent.workspace import Workspace


def cmd_register(argv) -> int:
    ap = argparse.ArgumentParser(prog="main.py register-upload", description="업로드한 영상을 기획안과 연결 (6 성과 기록)")
    ap.add_argument("--bvid", required=True)
    ap.add_argument("--report", required=True, help="기획안이 들어 있는 BiliReport JSON")
    a = ap.parse_args(argv)
    row = register_upload(a.bvid, json.loads(Path(a.report).read_text(encoding="utf-8")))
    print("등록: %s ↔ %s" % (row["bvid"], row["plan_id"]))
    return 0


def cmd_wiki(argv) -> int:
    ap = argparse.ArgumentParser(prog="main.py wiki", description="장기 기억(data/wiki): 저장해 둔 手册 의 共性·单例 을 쌓는다 (LLM 없음)")
    ap.add_argument("--ingest", nargs="+", default=[], help="playbook_*.json 또는 playbook 이 든 보고서 JSON (오래된 것부터)")
    ap.add_argument("--rebuild", action="store_true", help="저장된 json 으로 페이지·목차만 다시 만든다 (过期 표시 갱신)")
    ap.add_argument("--alternative", nargs=3, metavar=("GAME_ID", "ID1", "ID2"), help="두 做法 을 '둘 중 하나' 로 표시 (같은 주제)")
    ap.add_argument("--retire-rule", metavar="RULE_ID", help="편집 규범(打回 의견 요약) 하나를 내린다. 기획안에 더 주지 않음")
    ap.add_argument("--lint", action="store_true", help="wiki 가 규칙대로인지 검사만 한다 (오류가 있으면 종료 코드 1)")
    a = ap.parse_args(argv)
    if not (a.ingest or a.rebuild or a.alternative or a.retire_rule or a.lint):
        ap.error("--ingest, --rebuild, --alternative, --retire-rule, --lint 중 하나")
    if a.lint:
        r = wiki_lint.lint()
        print("检查 %s：%d 个游戏，做法 %d，事实 %d，复盘经验 %d，编辑规范 %d" % (
            config.WIKI_DIR, r["games"], r["conclusions"], r["facts"], r["lessons"], r["rules"]))
        for e in r["errors"]:
            print("  错误  " + e)
        for w in r["warnings"]:
            print("  提醒  " + w)
        print("结果：%s（错误 %d，提醒 %d）" % ("通过" if r["ok"] else "不通过", len(r["errors"]), len(r["warnings"])))
        return 0 if r["ok"] else 1
    if a.retire_rule:
        why = wiki_review.retire_rule(a.retire_rule)
        print(("没有停用：%s" % why) if why else "已停用 [规范#%s]，以后的策划案不再使用" % a.retire_rule)
        if why:
            return 1
    if a.alternative:
        why = wiki.link_alternatives(*a.alternative)
        print(("没有标注：%s" % why) if why else "已标注：[做法#%s] 和 [做法#%s] 二选一" % tuple(a.alternative[1:]))
        if why:
            return 1
    for f in a.ingest:
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        pb = data.get("playbook") or data
        if not isinstance(pb, dict) or "conclusions" not in pb or "game" not in pb:
            print("%s：不是做法手册，跳过" % Path(f).name)  # 예: playbook_*_trace.json (실행 기록)
            continue
        r = wiki.ingest_playbook(pb, Path(f).stem)
        print("%s ← %s：新增 %d，再次证实 %d，升为共性 %d%s" % (pb["game"]["zh"], Path(f).name, len(r["new"]), len(r["confirmed"]),
                                                    len(r["upgraded"]), "（%s）" % r["skipped"] if r["skipped"] else ""))
    if a.rebuild:
        print("重新生成 %d 个游戏页面%s" % (wiki.rebuild_pages(), "和编辑规范" if wiki_review.rebuild_editorial() else ""))
    print("目录：%s" % (config.WIKI_DIR / "index.md"))
    return 0


def game_choices(sup: BiliSupervisor) -> list:
    """오늘 데이터에 나온 게임을 점수순으로 (LLM 없음). 웹 화면의 게임 선택에도 같은 목록을 쓴다."""
    sup.run_dry(BiliTask(intent="trend_scan"))
    ws = sup.last_ws
    active = {e["game_id"] for e in metrics.event_signals(ws.videos, ws.alias)}
    active |= {g["game_id"] for e in ws.aside_events for g in ws.alias.find_in_text(e["name"])}
    return [{"game_id": s["game_id"], "zh": s["game_zh"], "ko": s["game_ko"], "score": s["score"], "videos": s["videos_in_pool"],
             "official_activity": s["game_id"] in active} for s in ws.cache.get("game_scores") or []]


def cmd_live(argv) -> int:
    ap = argparse.ArgumentParser(prog="main.py live", description="게임을 고르고 최근 인기 영상을 실시간으로 본다")
    ap.add_argument("--list", action="store_true", help="고를 수 있는 게임 목록만 (JSON)")
    ap.add_argument("--game", help="게임 이름. 없으면 목록에서 고른다(사전에 없는 이름도 됨)")
    ap.add_argument("--refresh", action="store_true", help="저장된 결과(기본 6시간)를 쓰지 않고 다시 검색")
    ap.add_argument("--dissect", action="store_true", help="영상을 해부해 做法手册 을 만든다 (Claude 비용 발생)")
    a = ap.parse_args(argv)
    sup, name = BiliSupervisor(), a.game
    if a.list or not name:
        games = game_choices(sup)
        if a.list:
            print(json.dumps(games, ensure_ascii=False, indent=1))
            return 0
        print("今天数据里的游戏（分数仅供排序参考，非播放量预测）：")
        for i, g in enumerate(games, 1):
            print("%2d. %s  分数 %.2f  视频 %d%s" % (i, g["zh"], g["score"], g["videos"], "  有官方活动" if g["official_activity"] else ""))
        ans = input("输入序号，或直接输入别的游戏名：").strip()
        name = games[int(ans) - 1]["zh"] if ans.isdecimal() and 0 < int(ans) <= len(games) else ans
    if not name.strip():
        print("没有选择游戏。")
        return 1
    ws = Workspace(BiliTask(intent="game_deep_dive", game=name), sup.alias)
    game = ws.requested_game
    if game["game_id"].startswith(TEMP_PREFIX):
        print("「%s」不在别名词典里，这次只当搜索词用。" % game["zh"])
    try:
        found = live_crawl.find(game, ws.alias, refresh=a.refresh)
        print("\n%s｜抓取 %s%s｜近 %d 天｜搜索到 %d 条，保留 %d 条%s" % (
            game["zh"], found["fetched_at"], "（缓存）" if found["from_cache"] else "", found["days"], found["searched"],
            len(found["candidates"]), "" if found["enough"] else "｜样本不足"))
        for v in found["candidates"]:
            print("  %s  播放 %-8d %4ds  %s｜%s" % (v["bvid"], v["view"], v["duration_sec"], v["author"], v["title"]))
        for x in found["excluded"]:
            print("  - 去掉 %s｜%s｜%s" % (x["bvid"], x["title"], x["reason"]))
        if not a.dissect:
            return 0
        pb = w8_dissector.dissect(ws, LLM(), game)
    except LiveError as exc:
        print("실시간 수집 실패 [%s] %s" % (exc.kind, exc), file=sys.stderr)
        return 2
    if not pb["videos"]:
        print("\n没有剖析成功的视频，不生成手册。", file=sys.stderr)
        for w in ws.warnings:
            print("! " + w, file=sys.stderr)
        return 2
    out = Path("outputs") / ("playbook_%s_%s" % (game["game_id"], ws.run_id))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(pb, ensure_ascii=False, indent=2), encoding="utf-8")
    out.with_name(out.name + "_trace.json").write_text(json.dumps({"usage": usage_with_cost(ws), "trace": ws.trace}, ensure_ascii=False, indent=1),
                                                       encoding="utf-8")
    out.with_suffix(".md").write_text(playbook.to_markdown(pb), encoding="utf-8")
    u, short = usage_with_cost(ws), playbook.summary_markdown(pb["summary"])
    out.with_name(out.name + "_summary.md").write_text(short, encoding="utf-8")
    print("\n" + short)
    print("完整手册: %s.md（剖析 %d 条，结论 %d 条）\nLLM %d 次, 输入 %d, 输出 %d, 约 $%s" % (
        out, pb["stats"]["videos"], len(pb["conclusions"]), u["llm_calls"], u["input_tokens"], u["output_tokens"], u.get("estimated_cost_usd", "?")))
    if pb.get("reused_dissections"):
        print("复用以前的拆解 %d 条（不再花钱）%s" % (pb["reused_dissections"], "；热门视频都拆过，结论直接用 wiki" if pb.get("no_new_videos") else ""))
    if pb.get("wiki"):
        w = pb["wiki"]
        print("wiki：新增 %d，再次证实 %d，依据视频仍在热门 %d，二选一 %d 对%s" % (
            len(w["new"]), len(w["confirmed"]), len(w["refreshed"]), len(w["alternatives"]), "（%s）" % w["skipped"] if w["skipped"] else ""))
    for w in ws.warnings:
        print("! " + w)
    return 0


def cmd_material(argv) -> int:
    ap = argparse.ArgumentParser(prog="main.py material", description="자동成片 1단계: 分镜 의 镜头 마다 쓸 게임 화면을 웹에서 찾는다")
    ap.add_argument("report", help="分镜 이 든 보고서 또는 기획안 JSON")
    ap.add_argument("--scan-only", action="store_true", help="근거 페이지의 그림만 모은다 (LLM 없음, 무료)")
    a = ap.parse_args(argv)
    data = json.loads(Path(a.report).read_text(encoding="utf-8"))
    plan = data.get("plan") or data
    if not plan.get("shots"):
        print("这份策划案还没有分镜。", file=sys.stderr)
        return 1
    from bili_agent.agents.workers import w9_material
    ws = Workspace(BiliTask(intent="game_deep_dive", game=plan["game"]), BiliSupervisor().alias)
    folder = config.MATERIAL_DIR / ("%s_%s" % (plan.get("plan_id") or Path(a.report).stem, ws.run_id))
    r = w9_material.find(ws, None if a.scan_only else LLM(), plan, ws.requested_game, folder)
    for row in ws.trace:
        print("%6.1fs %-16s %-12s %s" % (row["t"], row["agent"], row["event"], row["detail"]))
    u = usage_with_cost(ws)
    if u["llm_calls"]:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "trace.json").write_text(json.dumps({"usage": u, "trace": ws.trace, "warnings": ws.warnings}, ensure_ascii=False, indent=1), encoding="utf-8")
        print("LLM %d 次，搜索 %d 次，约 $%s" % (u["llm_calls"], u.get("web_searches", 0), u.get("estimated_cost_usd", "?")))
    for w in ws.warnings:
        print("! " + w)
    if r is None:
        return 2
    for p in r["pages"]:
        print("%s %3d 张  %s %s" % ("引用" if p["cited"] else "搜到", p["images"], p["url"], p["error"]))
    for s in r["shots"]:
        print("镜头 %2d  %s%s" % (s["no"], "；".join("%s[%s] %s" % (p["image"], p["fit"], p["shows_zh"]) for p in s["picks"]), "  缺：" + s["missing_zh"] if s["missing_zh"] else ""))
    print("图片 %d 张：%s" % (len(r["images"]), folder))
    return 0


def cmd_film(argv) -> int:
    ap = argparse.ArgumentParser(prog="main.py film", description="자동成片 2단계: 分镜 과 고른 그림으로 배음·카메라·카드가 든 영상을 만든다")
    ap.add_argument("report", help="分镜 이 든 보고서 또는 기획안 JSON")
    ap.add_argument("material", help="main.py material 이 만든 폴더")
    ap.add_argument("--plain", action="store_true", help="기본 연출로 만든다 (LLM 없음, 무료)")
    ap.add_argument("--submission", help="이미 받은 연출 제출 JSON 으로 다시 만든다 (무료)")
    ap.add_argument("--voice", default=config.FILM_VOICE)
    ap.add_argument("--music", default="crypto", help="배경 음악 (film_page.MUSIC 의 이름)")
    ap.add_argument("--style", default="neon", choices=("neon", "clean", "variety"), help="화면 스타일 (film_page.STYLES)")
    ap.add_argument("--clips", action="store_true", help="자유 이용(CC BY) 녹화를 찾아 그림 사이에 끼운다 (Claude 비용 + 내려받기). 이미 찾은 폴더면 그대로 쓴다")
    ap.add_argument("--no-render", action="store_true", help="화면만 만들고 영상으로 굽지 않는다")
    a = ap.parse_args(argv)
    data = json.loads(Path(a.report).read_text(encoding="utf-8"))
    plan = data.get("plan") or data
    if not plan.get("shots"):
        print("这份策划案还没有分镜。", file=sys.stderr)
        return 1
    from bili_agent import film_maker
    from bili_agent.agents.workers import w11_clips
    ws = Workspace(BiliTask(intent="game_deep_dive", game=plan["game"]), BiliSupervisor().alias)
    out = config.FILM_DIR / ("%s_%s" % (plan.get("plan_id") or Path(a.report).stem, ws.run_id))
    given = json.loads(Path(a.submission).read_text(encoding="utf-8")) if a.submission else None
    made = film_maker.make(ws, None if a.plain or given else LLM(), plan, Path(a.material), out, a.voice, given,
                           clips=(lambda scenes: w11_clips.find(ws, LLM(), plan, ws.requested_game, Path(a.material), scenes)) if a.clips else None, music=a.music, style=a.style)
    for row in ws.trace:
        print("%6.1fs %-16s %-12s %s" % (row["t"], row["agent"], row["event"], row["detail"]))
    u = usage_with_cost(ws)
    (out / "trace.json").write_text(json.dumps({"usage": u, "trace": ws.trace, "warnings": ws.warnings}, ensure_ascii=False, indent=1), encoding="utf-8")
    if u["llm_calls"]:
        print("LLM %d 次，约 $%s" % (u["llm_calls"], u.get("estimated_cost_usd", "?")))
    for w in ws.warnings:
        print("! " + w)
    print("%.1f 秒，%d 个镜头切换：%s" % (made["length"], len(made["cuts"]), out))
    if not a.no_render:
        r = film_maker.render(out)
        print("成片 %.1f 秒 %.0f MB，停住 %s，黑屏 %s：%s" % (r["length"], r["bytes"] / 1e6, r["frozen"] or "无", r["black"] or "无", r["file"]))
    return 0


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "film":
        return cmd_film(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "material":
        return cmd_material(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "live":
        return cmd_live(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "wiki":
        return cmd_wiki(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "register-upload":
        return cmd_register(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "site-worker":
        from bili_agent import site_worker
        return site_worker.main(sys.argv[2:])
    resume = len(sys.argv) > 1 and sys.argv[1] == "resume"
    argv = sys.argv[2:] if resume else sys.argv[1:]
    ap = argparse.ArgumentParser(description="빌리빌리 서브 슈퍼바이저 (수직 구조, 에이전트 6개 + 사람 승인)")
    if resume:
        ap.add_argument("--checkpoint", required=True, help="outputs/pending/<run_id>.json")
    ap.add_argument("--intent", choices=INTENTS, default="trend_scan")
    ap.add_argument("--game", help="게임 이름(한·중·영)")
    ap.add_argument("--title", help="title_check 용 중국어 제목")
    ap.add_argument("--topic", default="", help="만들 영상의 방향(중국어 한 문장). 주면 선제를 바꾸지 않고 이 방향으로 조사·기획한다")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--dry-run", action="store_true", help="LLM 호출 없이 기본 계획을 코드로 실행")
    ap.add_argument("--db-export", action="store_true", help="팀 공용 DB(13장) 행을 JSON 으로 저장")
    ap.add_argument("--db-push", action="store_true", help="팀 공용 DB 에 upsert (SUPABASE_URL·SERVICE_ROLE_KEY 필요)")
    ap.add_argument("--out", help="보고서 JSON 저장 경로(기본: outputs/report_<시각>.json)")
    args = ap.parse_args(argv)

    sup = BiliSupervisor()
    if resume:
        report = sup.resume(Path(args.checkpoint))
    else:
        task = BiliTask(intent=args.intent, game=args.game, user_title=args.title, period_days=args.days, topic=args.topic)
        report = sup.run_dry(task) if args.dry_run else sup.run(task)
    data = report.to_dict()

    print("\n=== 에이전트 실행 기록 ===")
    for row in data["agent_trace"]:
        print("%6.1fs %-16s %-30s %s%s" % (row["t"], row["agent"], row["event"], "" if row["ok"] else "[ERROR] ", row["detail"]))
    print("\n=== 단계별 결과 ===")
    for k, v in data["agent_stages"].items():
        print("- %s: %s" % (k, v))
    print("\n=== 요약 ===\n" + data["summary_ko"])
    u = data.get("usage") or {}
    if u.get("llm_calls"):
        print("\n=== 사용량 ===\nLLM 호출 %d회, 입력 %d 토큰, 출력 %d 토큰, 추정 비용 $%s" % (
            u["llm_calls"], u["input_tokens"], u["output_tokens"], u.get("estimated_cost_usd", "?")))
    if data["warnings"]:
        print("\n=== 경고 ===\n- " + "\n- ".join(data["warnings"]))

    out = Path(args.out) if args.out else Path("outputs") / ("report_%s.json" % datetime.now().strftime("%Y%m%d_%H%M%S"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n보고서 저장: %s" % out)
    if data.get("plan"):
        stem = out.with_name(out.stem + "_plan")
        stem.with_suffix(".json").write_text(json.dumps(data["plan"], ensure_ascii=False, indent=2), encoding="utf-8")
        stem.with_suffix(".md").write_text(plan_to_markdown(data["plan"], data.get("plan_validation")), encoding="utf-8")
        print("策划案 저장: %s.json / .md (status=%s)" % (stem, data["plan"].get("status")))
    if data.get("playbook"):
        pb_md = out.with_name(out.stem + "_playbook.md")
        pb_md.write_text(playbook.to_markdown(data["playbook"]), encoding="utf-8")
        out.with_name(out.stem + "_playbook_summary.md").write_text(playbook.summary_markdown(data["playbook"]["summary"]), encoding="utf-8")
        print("做法手册 저장: %s (요약: *_playbook_summary.md)" % pb_md)
    if args.db_export or args.db_push:
        rows = team_db.build_rows(sup.last_ws, data)
        counts = team_db.export(rows, out.with_name(out.stem + "_db_rows.json"))
        print("팀 DB 행 저장: %s" % counts)
        if args.db_push:
            print("팀 DB upsert: %s" % team_db.push(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
