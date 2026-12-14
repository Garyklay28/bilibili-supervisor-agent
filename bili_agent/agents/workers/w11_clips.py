"""에이전트 11 · 录像 — 자동成片: 镜头 마다 어울리는 **자유 이용(CC BY) 녹화**의 몇 초를 찾아 그림 사이에 끼운다.

  (찾기) 검색 ─(코드) 라이선스 확인 ─(훑기) 제목대로의 내용인지 ─(고르기) 镜头 마다 후보 여러 개
      ─(코드) 그 앞뒤를 작은 화질로 받아 1초씩 펼치기 ─(판정) 같은 일인가 + 시작하는 초 ─(코드) 점수대로 채우기 ─ 쓸 몇 초만 1080p 로 받기

실제 실행에서 배운 것(2026-12-14):
- 1번째: 카드를 정하기 전에 골라서 9개 중 3개가 카드에 가렸다 → 연출이 끝난 뒤에 부른다(film_maker.make 의 clips).
- 2번째: '다르면 빼라' 를 10초에 한 칸만 보는 담당에게 시키니, 작은 것까지 어긋난다며 거의 다 버려 2개만 남았다
  → 고르기 담당은 후보만 많이 내고, 빼는 일은 1초씩 보는 담당이 한다. 못 찍힌 것은 어긋난 것이 아니다.
- 제목만 맞고 내용은 상관없는 영상이 있었다 → 고르기 전에 한 번 훑어본다.

녹화가 없어도 실패가 아니다. 그 镜头 는 그림으로 만든다. 결과와 이유는 material.json 의 clips·clip_notes 에 적고, 다시 만들 때도 쓴다.
"""
import base64
import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from PIL import ImageStat

from ... import config
from ...tools import clip_source as cs
from ...tools import film_proc
from ...tools.film_page import CUT_MIN, OVER, bare, spans
from ...workspace import Workspace
from ..base import STR_LIST, submit, tool

GRADES = {"正是这件事": 3, "同一场戏": 2, "能当背景": 1, "矛盾": 0}
CLEAR, COVERS = "没有", ["没有", "大块文字或图片", "主播画面", "菜单或暂停", "黑屏或转场"]
MARKS = ["左上", "右上", "左下", "右下", "底部字幕"]
PER_SHOT, PER_PART, SPARES = 2, 2, 6    # 镜头 하나의 녹화 수, 한 자리의 후보 수, 어디에나 깔 수 있는 예비
BEFORE, AFTER, SPARE = 4.0, 8.0, 1.15   # 짚은 순간의 앞뒤로 더 보는 초, 나중에 더 느린 목소리로 바꿔도 모자라지 않을 여유
SEEN_MIN = 2.5                          # 카드에 가리지 않는 시간이 이보다 짧으면 '카드 뒤' 로 본다
SMALL, FULL, AT_ONCE = 240, 1080, 3     # 훑어볼 때와 쓸 때의 화질, 동시에 받는 수
BATCH = 12                              # 한 번에 판정하는 후보 수
TWIN = 0.66                             # 1초씩 견준 닮은 정도의 가운데 값이 이 이상이면 같은 장면(실측: 두 녹화가 찍은 같은 컷신 0.71, 같은 방의 다른 일 0.56 아래)
NAMES = "ABCDEFGH"

SEARCH = tool("search_recordings", "在 YouTube 上搜索标明可以转用（CC BY）的游戏录像。返回编号、标题、频道、分钟数、播放量。",
              {"query": {"type": "string", "description": "英文搜索词：游戏名 + 任务名/地点/人物"}}, ["query"])
SUBMIT_VIDEOS = submit({"videos": {"type": "array", "description": "最想用的在前，最多 8 支；没有合适的就交空列表", "items": {"type": "object", "required": ["id", "why_zh"], "properties": {
    "id": {"type": "string"}, "why_zh": {"type": "string"}}}}}, ["videos"])
SUBMIT_VIEW = submit({"videos": {"type": "array", "description": "每支都要写，最有用的在前", "items": {"type": "object", "required": ["video", "what_zh", "useful"], "properties": {
    "video": {"type": "string"}, "what_zh": {"type": "string", "description": "实际拍的是什么"}, "useful": {"type": "boolean", "description": "是不是这款游戏、这个选题的实际游戏画面"}}}}}, ["videos"])
MOMENT = {"video": {"type": "string", "description": "录像的字母，例如 A"}, "at": {"type": "string", "description": "格子上的时间，例如 12:40"}, "shows_zh": {"type": "string", "description": "格子里看到什么，为什么配这句"}}
SUBMIT_OPTIONS = submit({
    "outline": {"type": "array", "description": "先写这个：每支录像按时间分段，每段演的是哪个任务、哪个结局、正在发生什么", "items": {"type": "object", "required": ["video", "start", "end", "what_zh"], "properties": {
        "video": {"type": "string"}, "start": {"type": "string", "description": "例如 12:40"}, "end": {"type": "string"}, "what_zh": {"type": "string"}}}},
    "shots": {"type": "array", "description": "每个镜头都要写", "items": {"type": "object", "required": ["no", "parts", "none_zh"], "properties": {
        "no": {"type": "integer"}, "none_zh": {"type": "string", "description": "parts 为空时写原因，否则写空字符串"},
        "parts": {"type": "array", "description": "通常 1 段；台词中途换了一件事就写 2 段", "items": {"type": "object", "required": ["from", "options"], "properties": {
            "from": {"type": "string", "description": "从台词的哪几个字开始放；从头放就写空字符串"},
            "options": {"type": "array", "description": "1–2 个候选，最合适的在前", "items": {"type": "object", "required": ["video", "at", "shows_zh"], "properties": MOMENT}}}}}}}},
    "spare": {"type": "array", "description": "%d 个哪里都能垫的画面：这个选题的地点、人物、行动，画面清楚、一直在动" % SPARES, "items": {"type": "object", "required": ["video", "at", "shows_zh"], "properties": MOMENT}}}, ["outline", "shots", "spare"])
SUBMIT_GRADES = submit({"clips": {"type": "array", "items": {"type": "object", "required": ["clip", "start", "shows_zh", "opposite_zh", "grade", "cover", "marks"], "properties": {
    "clip": {"type": "string", "description": "例如 C03"}, "start": {"type": "integer", "description": "从第几秒开始（格子上的 +数字）"},
    "shows_zh": {"type": "string", "description": "从这一秒起，这几秒里发生了什么"},
    "opposite_zh": {"type": "string", "description": "画面里哪一点和台词相反。只是没拍到某个细节不算；没有就写空字符串"},
    "grade": {"type": "string", "enum": list(GRADES)},
    "cover": {"type": "string", "enum": COVERS, "description": "这几秒里有没有挡住游戏画面的东西"},
    "marks": dict(STR_LIST, description="哪里有上传者的标志或字幕：%s；没有就交空列表" % "、".join(MARKS))}}}}, ["clips"])


# ── 어디에 얼마나 ─────────────────────────────────────────

def place(line: str, text: str) -> int:
    from .w10_director import find as at  # 순환 import 방지
    return at(line, text) if (text or "").strip() else 0


def seen(s: Dict) -> float:
    """카드가 덮지 않아 녹화가 또렷이 보이는 초."""
    a, b = bare(s, s["start"], s["end"])
    return round(b - a, 1)


def target(scenes: List[Dict]) -> int:
    return min(ceil(len(scenes) * config.CLIP_SHARE), len(scenes))


def seconds(text) -> int:
    m = re.fullmatch(r"\s*(\d+):(\d\d)\s*", str(text))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else -1


def length(a: float, b: float) -> float:
    """a–b 에 나올 녹화를 몇 초 받아야 하는가."""
    return round(max((b - a) * SPARE, CUT_MIN) + OVER + 0.2, 1)


def box(marks: List[str], bars: Tuple[float, float]) -> List[float]:
    """[왼쪽, 위, 너비] (16:9). 게임 자막·미니맵·올린 사람의 표시가 있는 가장자리를 잘라 낸다."""
    top = max(0.12 if any("上" in m for m in marks) else 0.04, bars[0] + 0.01)
    low = min(0.84, 1 - bars[1] - 0.01)
    side = round(low - top, 3)
    return [round((1 - side) / 2, 3), round(top, 3), side]


# ── 담당 넷 ───────────────────────────────────────────────

def _ask(ws: Workspace, llm, name: str, prompt: str, tools: List[Dict], handlers: Dict, content, steps: int, check) -> Optional[Dict]:
    from ..loop import run_tool_loop  # 순환 import 방지
    result, warns = run_tool_loop(llm, ws, name, (config.PROMPT_DIR / prompt).read_text(encoding="utf-8"), tools, handlers, content, "submit_findings", steps, terminal_check=check, multi_turn=True)
    ws.warnings += warns
    return result


def _picture(data: bytes) -> Dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(data).decode()}}


def _again(problems: Callable[[Dict], List[str]]) -> Callable[[Dict], Optional[str]]:
    """고칠 점이 있으면 한 번만 돌려보낸다."""
    back: List[int] = []

    def check(inp: Dict) -> Optional[str]:
        bad = problems(inp)
        if not bad or back:
            return None
        back.append(1)
        return "；".join(bad) + "。其余的照旧，重新交整份"
    return check


def scout(ws: Workspace, llm, plan: Dict, game: Dict, source) -> List[Dict]:
    """볼 만한 녹화. 고른 것을 바로 확인해 보고, 쓸 수 있는 것이 없으면 이유를 알려 주며 한 번 더 찾게 한다."""
    found: Dict[str, Dict] = {}
    good: List[Dict] = []
    looked: Dict[str, str] = {}
    asked: List[str] = []

    def search(_ws, query: str) -> Dict:
        if len(asked) >= config.CLIP_QUERIES:
            return {"error": "已经搜够了，从找到的里面选"}
        asked.append(query)
        rows = source.search(query)
        found.update({r["id"]: r for r in rows})
        return {"还能搜": config.CLIP_QUERIES - len(asked), "录像": rows}

    def problems(inp: Dict) -> List[str]:
        ids = list(dict.fromkeys(v.get("id") for v in inp.get("videos") or []))
        for i in ids:
            if i in found and i not in looked and len(good) < config.CLIP_LOOK:
                try:
                    good.append(source.look(i))
                    looked[i] = "可以用"
                except cs.Unusable as exc:
                    looked[i] = str(exc)
        if len(good) >= config.CLIP_LOOK or len(asked) >= config.CLIP_QUERIES:
            return []
        if good:
            return ["能用的只有 %d 支（%s）。还能搜 %d 次，换词（任务名、结局、地点）再找几支" % (len(good), "、".join(v["id"] for v in good), config.CLIP_QUERIES - len(asked))]
        if not ids:
            return [] if asked else ["还没有搜过"]
        return ["这些都不能用：%s。换别的词再搜，或者交空列表" % "；".join("%s %s" % (i, looked.get(i, "不在搜索结果里")) for i in ids)]

    brief = {"游戏": {k: game.get(k) for k in ("zh", "en") if game.get(k)}, "标题": (plan.get("titles") or [""])[0],
             "镜头": [{"no": s["no"], "台词": s["line_zh"], "要看到": s.get("visual_zh")} for s in plan["shots"]]}
    _ask(ws, llm, "clip_scout", "w11_scout.md", [SEARCH, SUBMIT_VIDEOS], {"search_recordings": search}, json.dumps(brief, ensure_ascii=False), config.CLIP_QUERIES + 4, _again(problems))
    for i, why in looked.items():
        ws.log("clip_scout", "video", "%s %s：%s" % (i, found[i]["title"][:50], why), ok=why == "可以用")
    return good


def viewer(ws: Workspace, llm, plan: Dict, game: Dict, videos: List[Dict]) -> List[Dict]:
    """제목만 맞고 내용은 상관없는 영상을 거른다. 영상마다 고르게 뽑은 24칸만 본다."""
    content: List[Dict] = [{"type": "text", "text": json.dumps({"游戏": game.get("zh"), "标题": (plan.get("titles") or [""])[0], "台词": [s["line_zh"] for s in plan["shots"]]}, ensure_ascii=False)}]
    by = dict(zip(NAMES, videos))
    for n, v in by.items():
        some = v["tiles"][::max(len(v["tiles"]) // 24, 1)][:24]
        content += [{"type": "text", "text": "录像 %s：%s（%s，长 %s）" % (n, v["title"][:100], v["channel"], cs.clock(v["seconds"]))}, _picture(cs.sheets([("%s %s" % (n, cs.clock(t)), im) for t, im in some])[0])]
    result = _ask(ws, llm, "clip_viewer", "w11_viewer.md", [SUBMIT_VIEW], {}, content, 3, _again(
        lambda inp: ["还没写：" + "、".join(sorted(set(by) - {r.get("video") for r in inp.get("videos") or []}))] if set(by) - {r.get("video") for r in inp.get("videos") or []} else []))
    if result is None:
        return videos[:config.CLIP_VIDEOS]
    rows = [r for r in result.get("videos") or [] if r.get("video") in by]
    for r in rows:
        ws.log("clip_viewer", "video", "%s：%s" % (by[r["video"]]["title"][:40], r.get("what_zh")), ok=bool(r.get("useful")))
    return [by[n] for n in dict.fromkeys(r["video"] for r in rows if r.get("useful"))][:config.CLIP_VIDEOS]


def options(inp: Dict, scenes: List[Dict], videos: Dict[str, Dict]) -> Tuple[List[Dict], Dict[int, str], List[str]]:
    """제출 → (후보들, 후보가 없는 镜头 의 이유, 고칠 점). 예비는 shot 이 0 이다."""
    by_no, out, none, bad = {s["no"]: s for s in scenes}, [], {}, []

    def moment(where: str, o: Dict) -> Optional[Dict]:
        v, at = videos.get(str(o.get("video"))), seconds(o.get("at"))
        if v is None or not 0 <= at < v["seconds"] - CUT_MIN:
            bad.append("%s：没有录像 %s 的 %s" % (where, o.get("video"), o.get("at")))
            return None
        return {"video": o["video"], "at": float(at), "shows_zh": str(o.get("shows_zh") or "")}

    for row in inp.get("shots") or []:
        s = by_no.get(row.get("no"))
        if s is None or s["no"] in none or any(c["shot"] == s["no"] for c in out):
            bad.append("没有镜头 %s，或者写了两次" % row.get("no"))
            continue
        parts: List[Dict] = []
        for p in row.get("parts") or []:
            at = place(s["shot"]["line_zh"], p.get("from"))
            if at < 0 or (parts and at <= parts[-1]["where"]):
                bad.append("镜头 %d 的 from「%s」不在台词里，或者没有按先后排" % (s["no"], p.get("from")))
            elif len(parts) < PER_SHOT:
                parts.append({"where": at, "from": (p.get("from") or "") if at else "", "options": p.get("options") or []})
        for k, (a, b, p) in enumerate(spans(s, parts)):
            x, y = bare(s, a, b)
            for o in p["options"][:PER_PART if seen(s) >= SEEN_MIN else 1]:  # 카드 뒤에 깔 것은 하나면 된다
                m = moment("镜头 %d" % s["no"], o)
                if m:
                    out.append(dict(m, shot=s["no"], part=k, **{"from": p["from"]}, need=length(a, b), view=length(a, s["end"] if k == 0 else b), show=[round(x - a, 1), round(y - a, 1)]))
        if not any(c["shot"] == s["no"] for c in out):
            none[s["no"]] = str(row.get("none_zh") or "") or "没有给出能用的候选"
    usual = sorted(length(s["start"], s["end"]) for s in scenes)[len(scenes) * 3 // 4]
    for o in (inp.get("spare") or [])[:SPARES]:
        m = moment("spare", o)
        if m:
            out.append(dict(m, shot=0, part=0, **{"from": ""}, need=usual, view=usual, show=[0.0, usual]))
    silent = [str(s["no"]) for s in scenes if s["no"] not in none and not any(c["shot"] == s["no"] for c in out)]
    if silent:
        bad.append("还没写镜头 %s" % "、".join(silent))
    have = len({c["shot"] for c in out if c["shot"]})
    if have < target(scenes):
        bad.append("只有 %d 个镜头有候选，至少要 %d 个。没有正好的就给同一地点、同一人物的画面，后面有人逐秒再看" % (have, target(scenes)))
    return out, none, bad


def finder(ws: Workspace, llm, scenes: List[Dict], picks: Dict[int, List[Dict]], videos: Dict[str, Dict]) -> Tuple[List[Dict], Dict[int, str], List[Dict]]:
    """미리보기 표를 보고 镜头 마다 후보를 낸다. → (후보들, 없는 이유, 녹화의 구분)"""
    rows = [{"no": s["no"], "台词": s["shot"]["line_zh"], "要看到": s["shot"].get("visual_zh"), "画面": "看得见 %.0f 秒" % seen(s) if seen(s) >= SEEN_MIN else "在信息卡片后面当背景",
             "已经有的图": ["%s：%s" % (p["fit"], p["shows_zh"]) for p in picks.get(s["no"]) or []][:1]} for s in scenes]
    content: List[Dict] = [{"type": "text", "text": json.dumps({"至少几个镜头要有候选": target(scenes), "镜头": rows}, ensure_ascii=False)}]
    for name, v in videos.items():
        step = v["tiles"][1][0] - v["tiles"][0][0] if len(v["tiles"]) > 1 else 0
        content.append({"type": "text", "text": "录像 %s（%s，长 %s，每格相隔约 %.0f 秒）" % (name, v["title"][:100], cs.clock(v["seconds"]), step)})
        content += [_picture(b) for b in cs.sheets([("%s %s" % (name, cs.clock(t)), im) for t, im in v["tiles"]])]
    result = _ask(ws, llm, "clip_finder", "w11_finder.md", [SUBMIT_OPTIONS], {}, content, 4, _again(lambda inp: options(inp, scenes, videos)[2]))
    if result is None:
        raise RuntimeError("没有得到候选画面")
    found, none, left = options(result, scenes, videos)
    if left:
        ws.log("clip_finder", "left", "；".join(left))
    outline = result.get("outline") or []
    for c in found:
        c["scene_zh"] = next((str(o.get("what_zh")) for o in outline if o.get("video") == c["video"] and seconds(o.get("start")) <= c["at"] <= seconds(o.get("end"))), "")
    return found, none, outline


def graded(inp: Dict, cands: List[Dict]) -> Tuple[Dict[str, Dict], Dict[str, str], List[str]]:
    """제출 → (쓸 수 있는 것, 쓰지 않는 것과 이유, 고칠 점)."""
    by_id, good, no, bad = {c["id"]: c for c in cands}, {}, {}, []
    for g in inp.get("clips") or []:
        c = by_id.get(g.get("clip"))
        if c is None:
            bad.append("没有 %s" % g.get("clip"))
        elif not GRADES.get(g.get("grade")):
            no[c["id"]] = "和台词矛盾：" + str(g.get("opposite_zh") or g.get("shows_zh") or "")
        elif g.get("cover") in COVERS[1:]:
            no[c["id"]] = "画面被挡住：" + g["cover"]
        elif not isinstance(g.get("start"), int) or not 0 <= g["start"] <= c["last"]:
            bad.append("%s 的 start 要在 0–%d" % (c["id"], c["last"]))
        else:
            good[c["id"]] = dict(g, score=GRADES[g["grade"]])
    lost = [c["id"] for c in cands if c["id"] not in {g.get("clip") for g in inp.get("clips") or []}]
    if lost:
        bad.append("还没写：%s" % "、".join(lost))
    return good, no, bad


def batches(cands: List[Dict]) -> List[List[Dict]]:
    """한 번에 30개를 물으니 답이 한도(32000)에 가까웠다(실측 25700) → BATCH 개쯤씩. 같은 镜头 의 후보는 떼어 놓지 않는다."""
    out: List[List[Dict]] = []
    for c in cands:
        if not out or (len(out[-1]) >= BATCH and c["shot"] != out[-1][-1]["shot"]):
            out.append([])
        out[-1].append(c)
    return out


def judge(ws: Workspace, llm, scenes: List[Dict], cands: List[Dict]) -> Tuple[Dict[str, Dict], Dict[str, str]]:
    """1초씩 펼친 화면을 보고 같은 일인지와 시작할 초를 정한다. 한 묶음의 답을 못 받아도 나머지는 쓴다."""
    good: Dict[str, Dict] = {}
    no: Dict[str, str] = {}
    for part in batches(cands):
        result = _judge(ws, llm, scenes, part)
        fine, wrong, _ = graded(result or {}, part)
        good.update(fine)
        no.update({c["id"]: "没有得到判断" for c in part if c["id"] not in fine}, **wrong)
    if cands and set(no.values()) == {"没有得到判断"} and not good:
        raise RuntimeError("录像片段没有判断结果")
    return good, no


def _judge(ws: Workspace, llm, scenes: List[Dict], cands: List[Dict]) -> Optional[Dict]:
    at, tiles, told = {s["no"]: k for k, s in enumerate(scenes)}, [], []
    line = lambda k: scenes[k]["shot"]["line_zh"] if 0 <= k < len(scenes) else ""  # noqa: E731
    for c in cands:
        c["last"] = max(int(c["window"] - c["need"]), 0)
        row = {"clip": c["id"], "要用几秒": c["need"], "start 最大": c["last"], "这一段演的是": c["scene_zh"], "想要的画面": c["shows_zh"]}
        if c["shot"]:
            k = at[c["shot"]]
            row.update({"镜头": c["shot"], "上一句": line(k - 1), "台词": line(k), "下一句": line(k + 1), "从这里开始放": c["from"] or "开头",
                        "观众看得清": "第 %.0f–%.0f 秒" % tuple(c["show"]) if c["show"][1] - c["show"][0] >= CUT_MIN else "在信息卡片后面当背景"})
        else:
            row["台词"] = "（备用：哪句话后面都能垫的背景）"
        told.append(row)
        ims = cs.seconds_of(c["file"])
        c["faces"] = faces(ims)
        tiles += [("%s +%d" % (c["id"], i), im) for i, im in enumerate(ims)]
    content = [{"type": "text", "text": json.dumps(told, ensure_ascii=False)}] + [_picture(b) for b in cs.sheets(tiles)]
    return _ask(ws, llm, "clip_judge", "w11_judge.md", [SUBMIT_GRADES], {}, content, 4, _again(lambda inp: graded(inp, cands)[2]))


# ── 채우기 ───────────────────────────────────────────────

def faces(tiles: List) -> List[List[float]]:
    """1초마다의 화면을 밝기와 상관없이 견줄 수 있는 작은 무늬로. 위아래 띠와 자막은 뺀다."""
    out = []
    for im in tiles:
        w, h = im.size
        v = list(im.convert("L").crop((0, h // 10, w, h * 85 // 100)).resize((24, 10)).tobytes())
        mean = sum(v) / len(v)
        size = sum((x - mean) ** 2 for x in v) ** 0.5
        out.append([(x - mean) / size for x in v] if size > 60 else [])  # 거의 한 색이면 견주지 않는다
    return out


def twins(a: List[List[float]], b: List[List[float]]) -> bool:
    """다른 녹화가 찍은 같은 컷신인가."""
    a, b = sorted(([f for f in x if f] for x in (a, b)), key=len)
    near = sorted(max(sum(p * q for p, q in zip(x, y)) for y in b) for x in a)
    return len(near) > 1 and near[len(near) // 2] >= TWIN

def choose(scenes: List[Dict], cands: List[Dict], good: Dict[str, Dict], picks: Dict[int, List[Dict]], gone: Set[str] = frozenset()) -> List[Dict]:
    """점수가 높은 것부터 镜头 에 놓고, 목표 비율이 될 때까지 배경으로 쓸 만한 것을 더한다. 같은 장면은 두 번 쓰지 않는다."""
    out: List[Dict] = []
    free = [dict(c, real=c["begin"] + good[c["id"]]["start"], score=good[c["id"]]["score"]) for c in cands if c["id"] in good and c["id"] not in gone]
    pool = [c for c in free if c["shot"]]
    used = lambda: {c["shot"] for c in out}  # noqa: E731

    def part(c: Dict) -> List:
        a = int(c["real"] - c["begin"])
        return (c.get("faces") or [])[a:a + ceil(c["need"])]

    def fresh(c: Dict) -> bool:
        for k in out:
            if k["video"] == c["video"]:
                if min(k["real"] + k["need"], c["real"] + c["need"]) - max(k["real"], c["real"]) > 0.25 * min(k["need"], c["need"]):
                    return False
            elif twins(part(k), part(c)):
                return False
        return True

    def put(c: Dict) -> bool:
        if any((k["shot"], k["part"]) == (c["shot"], c["part"]) for k in out) or not fresh(c):
            return False
        out.append(c)
        return True

    for score in (3, 2):  # 같은 일이거나 같은 장면이면 비율과 상관없이 쓴다
        for c in pool:
            if c["score"] == score:
                put(c)
    exact = {s["no"] for s in scenes if any(p["fit"] == "正好" for p in picks.get(s["no"]) or [])}
    hidden = {s["no"] for s in scenes if seen(s) < SEEN_MIN}
    rank = lambda no: 0 if no in hidden else 2 if no in exact else 1  # noqa: E731  배경은 카드 뒤부터, 딱 맞는 그림이 있는 곳은 마지막에
    for c in sorted((c for c in pool if c["score"] == 1 and c["part"] == 0), key=lambda c: rank(c["shot"])):
        if len(used()) < target(scenes) and c["shot"] not in used():
            put(c)
    spare = [c for c in free if not c["shot"]]
    for s in sorted(scenes, key=lambda s: rank(s["no"])):  # 그래도 모자라면 예비를 카드 뒤와 딱 맞는 그림이 없는 곳에 깐다
        if len(used()) >= target(scenes) or not spare or rank(s["no"]) == 2 or s["no"] in used():
            continue
        need = length(s["start"], s["end"])
        c = next((c for c in spare if need <= c["view"] + 1.5 and fresh(c)), None)
        if c:
            spare.remove(c)
            out.append(dict(c, shot=s["no"], need=need, spare=True))
    by_no = {s["no"]: s for s in scenes}
    out.sort(key=lambda c: (c["shot"], c["part"]))
    for no in used():  # 둘 중 하나만 남았으면 镜头 끝까지 이어지게 다시 잰다
        mine = [c for c in out if c["shot"] == no]
        for a, b, c in spans(by_no[no], mine):
            c["need"] = length(a, b)
    return out


# ── 전체 ─────────────────────────────────────────────────

def _dark(file: Path) -> bool:
    """거의 검은 화면뿐이면 쓰지 않는다."""
    means = [ImageStat.Stat(im.convert("L")).mean[0] for im in cs.seconds_of(file)]
    return not means or max(means) < 9


def _get(ws: Workspace, source, jobs: List[Tuple]) -> Tuple[List[Optional[Path]], bool]:
    """여러 조각을 동시에 받는다. 한 조각이 안 된다고 나머지까지 버리지 않는다. → (파일들, 사이트가 막았는가)"""
    shut: List[int] = []

    def one(job: Tuple) -> Tuple[Optional[Path], str]:
        if shut:
            return None, "blocked"
        try:
            return source.fetch(*job), ""
        except film_proc.Stopped:
            raise
        except cs.Blocked as exc:
            shut.append(1)
            return None, str(exc)[-160:]
        except (RuntimeError, OSError) as exc:
            return None, str(exc)[-160:]

    with ThreadPoolExecutor(AT_ONCE) as pool:
        got = list(pool.map(one, jobs))
    for _, why in got:
        if why:
            ws.log("clips", "skipped", why, ok=False)
    return [f for f, _ in got], bool(shut)


def collect(ws: Workspace, llm, plan: Dict, game: Dict, material: Dict, scenes: List[Dict], folder: Path, source) -> Dict:
    """material.json 에 더할 것. folder 에 V01.mp4 … 를 남긴다."""
    picks = {s["no"]: s["picks"] for s in material["shots"]}
    found = []
    for v in scout(ws, llm, plan, game, source):
        try:
            found.append(dict(v, tiles=source.tiles(v)))
        except (cs.Unusable, OSError) as exc:
            ws.log("clips", "no_preview", "%s %s" % (v["id"], str(exc)[-120:]), ok=False)
    videos = dict(zip(NAMES, viewer(ws, llm, plan, game, found) if found else []))
    if not videos:
        return {"clips": [], "recordings": [], "clip_notes": []}
    cands, none, outline = finder(ws, llm, scenes, picks, videos)
    look = folder / "look"
    look.mkdir(parents=True, exist_ok=True)
    for i, c in enumerate(cands, 1):
        c["id"], c["begin"] = "C%02d" % i, max(c["at"] - BEFORE, 0.0)
        c["window"] = round(min(c["view"] + BEFORE + AFTER, videos[c["video"]]["seconds"] - c["begin"]), 1)
    files, shut = _get(ws, source, [(videos[c["video"]], c["begin"], c["window"], SMALL, look / (c["id"] + ".mp4")) for c in cands])
    if shut and not any(files):
        raise cs.Blocked("网站不让自动访问")
    no: Dict[str, str] = {}
    for c, f in zip(cands, files):
        c["file"] = f
        if f is None or c["window"] < c["need"]:
            no[c["id"]] = "下载失败" if f is None else "离录像结尾太近"
    ready = [c for c in cands if c["id"] not in no]
    good, wrong = judge(ws, llm, scenes, ready) if ready else ({}, {})
    no.update(wrong)
    kept: Dict[str, Path] = {}
    long: Dict[str, float] = {}
    size = 0.0
    for _ in range(3):  # 받지 못했거나 검은 것이 있으면 다음 후보로 다시 채운다
        chosen = choose(scenes, cands, good, picks, set(no))
        todo = [c for c in chosen if c["id"] not in kept or c["need"] > long[c["id"]]]
        if not todo or shut or size > config.CLIP_MB * 1e6:
            break
        files, shut = _get(ws, source, [(videos[c["video"]], c["real"], c["need"], FULL, folder / (c["id"] + ".mp4")) for c in todo])
        for c, f in zip(todo, files):
            if f is None or _dark(f):
                no[c["id"]] = "下载失败" if f is None else "画面几乎全黑"
            else:
                kept[c["id"]], long[c["id"]] = f, c["need"]
                size += f.stat().st_size
    clips, notes = [], []
    for c in (c for c in chosen if c["id"] in kept):
        v, g = videos[c["video"]], good[c["id"]]
        file = kept[c["id"]].rename(folder / ("V%02d.mp4" % (len(clips) + 1)))
        clips.append({"id": file.stem, "shot": c["shot"], "from": c["from"], "file": "clips/" + file.name, "at": 0.0, "length": long[c["id"]], "crop": box([x for x in g.get("marks") or [] if x in MARKS], cs.bars(file)),
                      "by": "YouTube @%s CC BY" % re.sub(r"\s+", " ", v["channel"]).strip()[:28], "title": v["title"], "channel": v["channel"], "url": v["url"], "start": round(c["real"], 1),
                      "grade": g["grade"], "shows_zh": str(g.get("shows_zh") or "")})
        notes.append({"shot": c["shot"], "used": True, "why_zh": "%s %s（%s%s）%s" % (c["video"], cs.clock(c["real"]), g["grade"], "，备用" if c.get("spare") else "", g.get("shows_zh") or "")})
    have = {c["shot"] for c in clips}
    for s in (s for s in scenes if s["no"] not in have):
        tried = ["%s %s %s" % (c["video"], cs.clock(c["at"]), no.get(c["id"]) or "只能当背景，用图片更好") for c in cands if c["shot"] == s["no"]]
        notes.append({"shot": s["no"], "used": False, "why_zh": "；".join(tried) or none.get(s["no"], "")})
    for f in kept.values():
        f.unlink(missing_ok=True)  # 다시 채우면서 밀려난 것
    shutil.rmtree(look)
    notes.sort(key=lambda n: n["shot"])
    for n in notes:
        ws.log("clips", "用" if n["used"] else "不用", "镜头 %d  %s" % (n["shot"], n["why_zh"]))
    ws.log("clips", "share", "%d/%d 镜头, %d개 조각, %.0fMB" % (len(have), len(scenes), len(clips), size / 1e6), ok=len(have) >= target(scenes))
    return {"clips": clips, "recordings": [{"name": n, "url": v["url"], "title": v["title"], "channel": v["channel"]} for n, v in videos.items()], "clip_notes": notes, "clip_outline": outline}


def find(ws: Workspace, llm, plan: Dict, game: Dict, material_dir: Path, scenes: List[Dict], source=None) -> List[Dict]:
    """material.json 에 clips 를 더한다. scenes = film_page.timeline 의 장면들(말과 카드의 시각). 실패하면 그림만으로 만들도록 빈 목록을 돌려주고, 파일에는 적지 않아 다음에 다시 해 본다."""
    file = material_dir / "material.json"
    material = json.loads(file.read_text(encoding="utf-8"))
    if not config.CLIPS or (source is None and not cs.ready()):
        return []
    shutil.rmtree(material_dir / "clips", ignore_errors=True)
    try:
        made = collect(ws, llm, plan, game, material, scenes, material_dir / "clips", source or cs.YouTube())
    except film_proc.Stopped:
        raise
    except Exception as exc:
        shutil.rmtree(material_dir / "clips", ignore_errors=True)
        ws.warnings.append("没有用上录像：%s" % str(exc)[:200])
        ws.log("clips", "failed", "%s: %s" % (type(exc).__name__, str(exc)[:200]), ok=False)
        return []
    material.update(made)
    file.write_text(json.dumps(material, ensure_ascii=False, indent=1), encoding="utf-8")
    return made["clips"]
