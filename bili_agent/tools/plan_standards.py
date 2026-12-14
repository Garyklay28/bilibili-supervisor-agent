"""策划案(plan-v2) 硬标准 — LLM 없음. check 는 내용 기획을, check_shots 는 批准 뒤에 쓴 分镜 을 본다. H1–H4(镜头 이어짐·길이·글자 수)는 提醒(warnings)일 뿐 막지 않는다.

2026-12-03 사용자: 평가는 内容企划 관점에서 한다. 镜头 이어짐·길이·글자 수로 기획안을 돌려보내지 않는다.
弹幕 은 B站 이 주는 기능이므로 화면 안에 직접 그려 넣지 않는다(H7).
오류마다 code·field·location·problem·fix_hint 를 붙여 작성 에이전트가 그 부분만 고치게 한다.
"""
import re
from typing import Any, Dict, List, Optional

from .. import config
from . import plan_rules

MAX_SHOT_S = 12
OPENING_S, OPENING_SHOTS = 5, 2
CHARS_PER_S = (3.0, 6.0)
MIN_PLAYBOOK_VIDEOS = 5
TITLE_LEN = (8, 40)
SOURCES = ["游戏画面", "官方素材", "图示", "AI生成", "他人视频"]  # 2026-12-14 이전 기획안에는 "自录" 가 남아 있다
ASSET_SOURCES = SOURCES + ["音乐/音效库"]
FACT_KINDS = ["web", "video", "activity", "stat", "hot_keyword"]
MIN_WEB_FACTS = 2  # 게임 자료를 찾았으면 내용에 적어도 이만큼 쓴다
SHOT_FIELDS = ["shots", "assets_needed", "ai_use"]  # 사람이 내용을 批准 한 뒤에 쓰는 것
NEW_FIELDS = ["audience_promise_zh", "reference_videos", "interaction_points", "facts"] + SHOT_FIELDS
PLACEHOLDER = re.compile(r"待核实|待确认|待定|待补|待查|根据情况|视情况|视具体|制作前(再|须|需)|拍摄前(再|须|需)|后续再定|此处(填|插入|放)|占位|TBD|TODO|[X×]{2,}",
                         re.I)
LEAKED_JSON = re.compile(r'"\s*,\s*"[a-z][a-z_]{3,}"\s*:')  # 2026-12-03 실측: rationale_zh 안에 다음 필드가 글자로 섞여 들어옴
# H17. 2026-12-14 사용자: 시청자는 정해진 결론을 보러 온다. 확인할 수 없는 "누구는 이렇다, 누구는 저렇다" 를 영상에서 늘어놓지 않는다.
# 엇갈린 자료는 조사 담당이 판정하고(w5_researcher 의 overruled_zh), 끝내 모르는 것은 영상에서 뺀다.
_WHO = "(?:来源|攻略站?|网站|站点|玩家|网友|人|指南|资料|报告|报道|文章|帖子|博主|观点|说法|看法|意见)"
HEDGE = re.compile("|".join([
    r"(?<!没)(?:也有|还有|另有|有的|有些|有|某些|某|一些|部分|另一些|另一)%s[^，。；！？\n]{0,8}?(?:说|称|反馈|认为|实测|表示|提到|报告|指出|反映|显示)" % _WHO,
    r"(?:来源|说法|各家|观点|攻略|资料|答案|意见)[^，。；！？\n]{0,6}?(?:不一|不统一|不相同|有分歧|打架|矛盾|有出入|对不上)",
    r"(?:有|存在)(?:一定|一些)?分歧|(?:尚|仍|存在)有?争议|众说纷纭|各说各话|各执一词|一说[^。；\n]{1,40}一说|单一来源",
    r"(?:未|尚未|还没有?|没有|没|无法|未能|未经)(?:被|得到|经过|完全|官方)*(?:证实|核实|验证|考证)|(?:尚未|未经|官方未|官方没有?)确认",
    r"(?<![数根占依证凭])据(?:说|称|传(?!送)|报道|标题|爆料|网传|了解)|网传",
    r"(?:没法|无法|不能|不敢|难以|没办法|很难)(?:给出|给|下|有)?(?:一个)?(?:明确|确定|最终)?的?(?:定论|结论|打包票)|不下定论|(?:没有|尚无|暂无|没)(?:一个)?(?:定论|统一的?(?:说法|答案|结论)|确切的?(?:说法|答案))",
    r"(?:我|这点|暂时|目前)(?:也|还|都)*(?:没查到|没找到|不确定|说不准)|说不准|仅供参考",
    r"[帮替](?:我们?|大家|忙)?(?:一起)?[^，。！？\n]{0,6}(?:验证|核实|证实)",
]))
DEBATE = re.compile("争议|争论|传闻|传言|爆料|谣言|流言|辟谣|真假|怎么看|讨论|观点")  # 방향 자체가 논쟁·소문이면 엇갈린 말이 곧 내용이다
# H18. 2026-12-14 사용자: 직접 녹화해서 편집하는 방식은 없앴다. 화면은 모두 웹에서 찾은 그림이므로 녹화 지시나 "내가 녹화했다" 는 말이 있으면 안 된다.
_REC = r"(?<![登记纪收目附摘抄])录(?!入)"  # 登录·记录·纪录·收录 은 녹화가 아니다
RECORDED = re.compile(r"自录|录给你|我[^，。；、：:\n]{0,4}(?:实测|亲测)|(?:实机|游戏)录屏|(?:我|主播|UP ?主)[^，。；、：:\n]{0,6}?%s" % _REC, re.I)           # 시청자에게 하는 말
RECORDING = re.compile(r"%s|录屏|录制|OBS|(?:自己|亲自)[^，。；、：:\n]{0,6}?%s" % (RECORDED.pattern, _REC), re.I)  # 화면·소재를 구하는 방법
# "不使用他人录屏" 처럼 쓰지 않겠다는 약속은 녹화가 아니다 (2026-12-14 사이트: 이 말 때문에 세 번 다시 써도 통과하지 못했다)
_NOT_USED = re.compile(r"(?:不|勿|禁止|避免|杜绝|没有?)(?:会|得|能|可|再|直接|擅自)*(?:使用|采用|引用|搬运|盗用|挪用|截取|剪辑|转载|照搬|出现|需要?|用|含)[^，。；！？\n]*$|(?:不|勿|无|没有?|禁止|避免)(?:会|再|直接|擅自)*$")


def recorded(pattern: "re.Pattern", text: str) -> Optional["re.Match"]:
    """녹화를 전제로 한 말. 같은 절 안에서 '쓰지 않는다' 고 한 것은 넘어간다."""
    return next((m for m in pattern.finditer(text) if not _NOT_USED.search(text[:m.start()])), None)


SECTION_TIMING = re.compile(r"之间有空档或重叠|^最后一段结束于|的起止时间无效")
SHOT_RULES_ZH = {"H5": "没有占位话", "H7": "画面、屏幕文字、素材里不模拟弹幕（弹幕是 B站自带的功能；口播里请观众发弹幕可以）",
                 "H17": "台词和屏幕文字只讲确定的结论，不说「有来源说…」「说法不一」「尚未证实」",
                 "H18": "画面全部从网上找图，没有人去录：来源不写「自录」，画面、素材里不写「主播录屏」「自己录制」",
                 "H12": "不用别人的视频，除非写明授权", "H13": "用到 AI 配音或 AI 画面时写明 AI 声明"}
SHOT_NOTES_ZH = {  # 参考, 어겨도 통과에 영향 없음
    "H1": "分镜首尾相接，总长等于目标时长（误差 ≤1 秒）", "H2": "普通镜头 ≤%d 秒，前 %d 秒至少 %d 个镜头" % (MAX_SHOT_S, OPENING_S, OPENING_SHOTS),
    "H3": "每个镜头都有画面、台词或屏幕文字、素材来源，有素材清单", "H4": "台词每秒 %d–%d 个字" % CHARS_PER_S,
}
STANDARDS_ZH = {
    "AUDIENCE": "写明给谁看、看完得到什么", "H5": "没有占位话",
    "H6": "目标时长在该游戏手册的中间一半区间（样本 ≥%d 个时）" % MIN_PLAYBOOK_VIDEOS,
    "H8": "每个事实都有出处，出处存在于手册或每日数据", "H9": "参考视频 2–3 个，写明学了什么、不照搬什么",
    "H10": "3 个不同标题，每个 %d–%d 字" % TITLE_LEN, "H11": "原有规则（结构、版权、数据来源、分数声明、不预测播放量）",
    "H14": "查到游戏资料时，内容至少用上 %d 条（facts 里 source_kind=web）" % MIN_WEB_FACTS,
    "H15": "引用的做法编号 [做法#c001] 必须在该游戏的 wiki 里、没有过期；二选一的做法只能用一个；复盘经验 [经验#l001] 必须在 wiki 里",
    "H16": "创作者写了方向时：必须用上直接回答方向的事实（Q1），按方向查到的事实至少用 %d 条（查到的更少就全用）" % config.TOPIC_MIN_USED,
    "H17": "观众看到和听到的话只给一个确定的结论：不说「有来源说…也有玩家说…」「说法不一」「尚未证实」「没法下定论」，也不请观众帮忙验证事实。没有定论的内容不讲",
    "H18": "没有人为这条视频录游戏：不说「我录了」「录给你看」「我拿实机录屏」「我实测」，版权清单里不写「自己录制」",
}


def spoken_len(text: str) -> int:
    """말할 때의 길이: 한자는 한 글자씩, 영문·숫자는 덩어리 하나를 1로."""
    return len(re.findall(r"[一-鿿]", text or "")) + len(re.findall(r"[A-Za-z0-9]+", text or ""))


def norm(s: Any) -> str:
    return re.sub(r"[^\w]", "", str(s or "")).lower()


def texts(obj: Any, skip=()) -> List[str]:
    """기획안 안의 모든 글자 값."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [t for k, v in obj.items() if k not in skip for t in texts(v, skip)]
    if isinstance(obj, list):
        return [t for v in obj for t in texts(v, skip)]
    return []


def evidence_index(videos: List[Dict], activities: List[Dict], keywords: List[Dict], playbook: Optional[Dict],
                   research: Optional[Dict] = None) -> Dict[str, Dict]:
    """사실의 출처로 인정하는 것 전부: 手册 영상·숫자, 일일 데이터 영상, 공식 활동, 핫키워드."""
    vids = {v["bvid"]: {k: v.get(k) for k in ("title", "author", "view", "like", "coin", "favorite", "share", "danmaku", "mission_id")} for v in videos}
    acts = {str(e["mission_id"]): e for e in activities}
    stats: Dict[str, Any] = {}
    if playbook:
        for v in playbook["videos"]:
            vids[v["bvid"]] = dict(v["metrics"], title=v["title"], author=v["author"], segments=v.get("segments") or [])
            if v["metrics"].get("mission_id"):
                acts.setdefault(str(v["metrics"]["mission_id"]), {"mission_id": v["metrics"]["mission_id"], "from_playbook": v["bvid"]})
        stats = {k: x for k, x in playbook["stats"].items() if x not in (None, {}, [])}
    return {"video": vids, "activity": acts, "stat": stats, "hot_keyword": {k["keyword"]: k for k in keywords},
            "web": {f["id"]: f for f in (research or {}).get("facts") or []}}


def hedge(text: Any) -> str:
    """결론 없이 흔들리는 말. 없으면 빈 글."""
    m = HEDGE.search(str(text or ""))
    return m.group(0) if m else ""


def _settled(where: List, err) -> None:
    """H17. where: [(필드, 자리, 글)]"""
    for field, loc, text in where:
        bad = hedge(text)
        if bad:
            err("H17", field, loc, "观众要的是确定的结论，这里在摇摆：「%s」" % bad,
                "直接讲结论。没有定论的内容整段删掉，不要换个说法留着；要纠正误解就写「很多人以为…其实…」")


def _dicts(x: Any) -> List[Dict]:
    return [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []


def _num(x: Any) -> Optional[float]:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _recorder():
    errors: List[Dict] = []
    notes: List[Dict] = []

    def err(code: str, field: str, location: str, problem: str, fix: str = "", into: Optional[List[Dict]] = None) -> None:
        (errors if into is None else into).append({"code": code, "field": field, "location": location, "problem": problem, "fix_hint": fix})

    def note(*args: str) -> None:
        err(*args, into=notes)
    return errors, notes, err, note


def _text_rules(part: Dict, err) -> None:
    """H5 占位话(저작권 체크리스트는 '제작 전 확인' 이 정상이라 뺀다) · 새어 들어온 JSON."""
    seen = set()
    for key in part:
        if key in ("copyright_checklist", "data_sources", "score_reference", "plan_id"):
            continue
        for t in texts(part[key]):
            m = PLACEHOLDER.search(t)
            if m and (key, m.group(0)) not in seen:
                seen.add((key, m.group(0)))
                err("H5", key, key, "占位话「%s」：%s" % (m.group(0), t[:40]), "写成确定的内容，不确定就换一个说法")
    for key in part:
        if any(LEAKED_JSON.search(t) for t in texts(part[key])):
            err("FORMAT", key, key, "文字里混进了别的字段的 JSON（…\",\"字段\":…）", "重新提交这个字段的干净文字，混进去的内容放回它自己的字段")


def check_shots(plan: Dict, settled: bool = True) -> Dict:
    """批准 뒤에 쓴 分镜 검사 {passed, errors[], warnings[]}: errors 는 다시 내게 하는 것(版权·AI 声明·弹幕·占位话·예측), warnings 는 H1–H4 提醒."""
    errors, notes, err, note = _recorder()
    total = _num(plan.get("target_duration_sec")) or 0
    shots = _dicts(plan.get("shots"))
    facts = {str(f.get("id")) for f in _dicts(plan.get("facts"))}
    part = {k: plan.get(k) for k in SHOT_FIELDS}
    if not shots:
        err("NO_SHOTS", "shots", "shots", "没有分镜表", "按时间顺序写出每个镜头")
    prev = 0.0
    opening = 0
    for i, s in enumerate(shots):
        loc = "镜头%s" % s.get("no", i + 1)
        a, b = _num(s.get("start_sec")), _num(s.get("end_sec"))
        if a is None or b is None or a >= b:
            note("H1", "shots", loc, "起止时间无效（%s–%s）" % (s.get("start_sec"), s.get("end_sec")))
            continue
        if abs(a - prev) > 0.05:
            note("H1", "shots", loc, "和上一个镜头之间有空档或重叠（%s→%s）" % (prev, a), "从 %s 秒开始" % prev)
        prev = b
        opening += a < OPENING_S
        if b - a > MAX_SHOT_S:
            note("H2", "shots", loc, "长 %.1f 秒，超过 %d 秒" % (b - a, MAX_SHOT_S), "拆成几个镜头")
        line, screen = str(s.get("line_zh") or "").strip(), str(s.get("screen_text_zh") or "").strip()
        if not str(s.get("visual_zh") or "").strip() or not (line or screen) or s.get("source") not in SOURCES:
            note("H3", "shots", loc, "缺少画面、台词/屏幕文字或素材来源", "补全 visual_zh、line_zh 或 screen_text_zh、source")
        if line:
            rate = spoken_len(line) / (b - a)
            if not CHARS_PER_S[0] <= rate <= CHARS_PER_S[1]:
                note("H4", "shots", loc, "台词 %d 字 / %.1f 秒 = 每秒 %.1f 字" % (spoken_len(line), b - a, rate),
                    "台词写 %d–%d 字，或改镜头时长" % (round(CHARS_PER_S[0] * (b - a)), int(CHARS_PER_S[1] * (b - a))))
        rec = recorded(RECORDING, "%s\n%s\n%s" % (s.get("source") or "", s.get("visual_zh") or "", s.get("framing_zh") or "")) or recorded(RECORDED, "%s\n%s" % (line, screen))
        if rec:
            err("H18", "shots", loc, "没有人会去录这个画面，这里却写着「%s」" % rec.group(0), "来源写「游戏画面」，visual_zh 直接写画面里看得到什么（一张截图就能看懂）")
        if s.get("source") == "他人视频" and not str(s.get("license_zh") or "").strip():
            err("H12", "shots", loc, "用了别人的视频却没写授权", "换成游戏画面/官方素材/图示，或写明授权")
        for fid in s.get("fact_ids") if isinstance(s.get("fact_ids"), list) else []:
            if str(fid) not in facts:
                note("H8", "shots", loc, "引用了不存在的事实 %s" % fid)
    if shots and total and abs(prev - total) > 1:
        note("H1", "shots", "最后一个镜头", "结束于 %s 秒，目标时长 %s 秒" % (prev, total))
    if shots and opening < OPENING_SHOTS:
        note("H2", "shots", "前 %d 秒" % OPENING_S, "只有 %d 个镜头" % opening, "前 %d 秒至少切 %d 个镜头" % (OPENING_S, OPENING_SHOTS))
    for a in _dicts(plan.get("assets_needed")):
        if a.get("source") == "他人视频" and not str(a.get("license_zh") or "").strip():
            err("H12", "assets_needed", str(a.get("asset_zh")), "用了别人的视频却没写授权")
        rec = recorded(RECORDING, "\n".join(str(a.get(k) or "") for k in ("source", "asset_zh", "how_to_get_zh")))
        if rec:
            err("H18", "assets_needed", str(a.get("asset_zh")), "素材要靠录制才有：「%s」" % rec.group(0), "改成从官网、wiki、攻略页能找到的图，或改用图示；配音由 AI 完成")
    if not _dicts(plan.get("assets_needed")):
        note("H3", "assets_needed", "assets_needed", "没有素材清单")
    # H7 弹幕 은 B站 기능: 화면·屏幕文字·소재에 그려 넣지 않는다 (口播 에서 말로 부르는 것은 괜찮다)
    for i, s in enumerate(shots):
        if any("弹幕" in t for k in ("visual_zh", "framing_zh", "screen_text_zh") for t in texts(s.get(k))):
            err("H7", "shots", "镜头%s" % s.get("no", i + 1), "画面或屏幕文字里出现了弹幕", "删掉画面里的弹幕；想让观众发弹幕就放在口播里说")
    for a in _dicts(plan.get("assets_needed")):
        if "弹幕" in str(a.get("asset_zh") or ""):
            err("H7", "assets_needed", str(a.get("asset_zh")), "素材里有自制弹幕", "删掉这个素材")

    _text_rules(part, err)
    if settled:
        _settled([("shots", "镜头%s" % s.get("no", i + 1), "%s\n%s" % (s.get("line_zh") or "", s.get("screen_text_zh") or "")) for i, s in enumerate(shots)], err)
    for phrase in plan_rules.find_prediction_phrases(" ".join(texts(part))):
        err("H11", "shots", "分镜", "出现播放量/反响预测类表述: 「%s」" % phrase)

    # H13 AI 声明
    ai = plan.get("ai_use") if isinstance(plan.get("ai_use"), dict) else {}
    used = ai.get("voice") or ai.get("visuals") or any(s.get("source") == "AI生成" for s in shots)
    if used and "AI" not in str(ai.get("disclosure_zh") or "").upper():
        err("H13", "ai_use", "ai_use.disclosure_zh", "用到 AI 但没写投稿时的 AI 声明")

    return {"passed": not errors, "errors": errors, "warnings": notes}


def check(plan: Dict, evidence: Dict[str, Dict], playbook: Optional[Dict] = None, require_activity_tag: bool = False, settled: bool = True) -> Dict:
    """settled=False: 창작자의 방향이 논쟁·소문 자체라 엇갈린 말을 다뤄도 된다(H17 을 보지 않는다).
    내용 기획 검사 {passed, errors[], warnings[]}. 分镜 은 보지 않는다(批准 뒤에 쓴다). 모양이 잘못된 값이 들어와도 예외를 내지 않고 오류로 남긴다."""
    plan = {k: v for k, v in plan.items() if k not in SHOT_FIELDS}
    try:
        base = plan_rules.check_plan(plan, require_activity_tag=require_activity_tag)
    except Exception as exc:  # 필드 모양이 완전히 틀린 기획안
        base = {"passed": False, "errors": [{"field": "plan", "problem": "字段格式错误：%s" % exc}], "warnings": []}
    errors, notes, err, note = _recorder()
    for e in base["errors"]:  # 구간 시간이 안 맞는 것은 提醒
        (notes if SECTION_TIMING.search(e["problem"]) else errors).append(dict(e, code="H11", location=e["field"]))
    total = _num(plan.get("target_duration_sec")) or 0
    facts = {str(f.get("id")): f for f in _dicts(plan.get("facts"))}
    if not str(plan.get("audience_promise_zh") or "").strip():
        err("AUDIENCE", "audience_promise_zh", "audience_promise_zh", "没写给谁看、看完得到什么")
    _text_rules(plan, err)
    brief = plan.get("thumbnail_brief") if isinstance(plan.get("thumbnail_brief"), dict) else {}
    spoken = ([("hooks", "钩子 %s" % h.get("type"), h.get("line_zh")) for h in _dicts(plan.get("hooks"))] +
               [("script_sections", str(s.get("section")), s.get("points_zh")) for s in _dicts(plan.get("script_sections"))] +
               [("titles", "标题", t) for t in (plan.get("titles") if isinstance(plan.get("titles"), list) else [])] +
               [("thumbnail_brief", "封面文字", brief.get("text_zh"))] +
               [("interaction_points", str(p.get("kind")), p.get("line_zh")) for p in _dicts(plan.get("interaction_points"))])
    if settled:
        _settled(spoken, err)
    said = [(f, loc, recorded(RECORDED, str(t or ""))) for f, loc, t in spoken] + [
        ("copyright_checklist", "版权清单", recorded(RECORDING, t)) for t in texts(plan.get("copyright_checklist"))]
    for field, loc, rec in said:
        if rec:
            err("H18", field, loc, "没有人为这条视频录游戏，这里却写着「%s」" % rec.group(0), "删掉录制的说法，直接讲内容；画面来自网上找到的图，注明出处")

    # H6 时长
    d = ((playbook or {}).get("stats") or {}).get("duration_sec")
    if playbook and playbook["stats"]["videos"] >= MIN_PLAYBOOK_VIDEOS and d and total and not d["p25"] <= total <= d["p75"]:
        err("H6", "target_duration_sec", "target_duration_sec", "目标 %d 秒，不在该游戏热门视频的 %d–%d 秒" % (total, d["p25"], d["p75"]))

    # H8 事实
    for fid, f in facts.items():
        kind, ref = f.get("source_kind"), str(f.get("source_ref") or "")
        if kind not in FACT_KINDS or ref not in {str(k) for k in evidence.get(kind, {})}:
            err("H8", "facts", "事实 %s" % fid, "出处 %s:%s 在手册和每日数据里找不到" % (kind, ref), "换成存在的出处，或删掉这个事实")
        if not str(f.get("claim_zh") or "").strip():
            err("H8", "facts", "事实 %s" % fid, "没写事实内容")

    # H14 游戏资料
    web = evidence.get("web") or {}
    used = {str(f.get("source_ref")) for f in facts.values() if f.get("source_kind") == "web"} & set(web)
    if len(web) >= MIN_WEB_FACTS and len(used) < MIN_WEB_FACTS:
        err("H14", "facts", "facts", "只用了 %d 条查到的游戏事实，至少 %d 条" % (len(used), MIN_WEB_FACTS), "从游戏资料里选能撑起内容的事实，写进要点和 facts")

    # H9 参考视频
    refs = _dicts(plan.get("reference_videos"))
    if not 2 <= len({r.get("bvid") for r in refs}) <= 3:
        err("H9", "reference_videos", "reference_videos", "需要 2–3 个参考视频，现在 %d 个" % len(refs))
    for r in refs:
        if r.get("bvid") not in evidence.get("video", {}):
            err("H9", "reference_videos", str(r.get("bvid")), "手册和每日数据里没有这个视频")
        if not str(r.get("learned_zh") or "").strip() or not str(r.get("not_copied_zh") or "").strip():
            err("H9", "reference_videos", str(r.get("bvid")), "要写明学了什么、没有照搬什么")

    # H10 标题
    for t in plan.get("titles") if isinstance(plan.get("titles"), list) else []:
        if not TITLE_LEN[0] <= len(str(t)) <= TITLE_LEN[1]:
            err("H10", "titles", "标题", "「%s」%d 字，应为 %d–%d 字" % (t, len(str(t)), *TITLE_LEN))

    return {"passed": not errors, "errors": errors, "warnings": base["warnings"] + notes}
