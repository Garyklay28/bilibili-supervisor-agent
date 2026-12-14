"""에이전트 10 · 剪辑 — 자동成片 2단계: 镜头 마다 어느 말에 어느 그림을 보이고, 어떤 정보 카드를 띄울지 정한다.

  分镜 + 고른 그림 + 배음의 시각 ─(연출 담당 ⇄ 코드) 연출표 → film_page 가 카메라·전환·카드·자막으로 바꾼다

왜 이렇게 나눴나:
- 움직임(카메라·전환·글자 동작)은 코드가 규칙으로 만든다. 담당은 '무엇을 보여 줄지' 만 정한다 → 싸고, 화면이 깨지지 않는다.
- 카드는 정해진 종류에서만 고른다. 글자 수·항목 수·숫자는 코드가 검사한다(분镜 에 없는 숫자는 쓸 수 없다).
- 담당이 실패하거나 일부가 잘못돼도 완성본은 나온다: 잘못된 부분만 빼고, 빈 곳은 기본 연출(plain)로 채운다.
"""
import base64
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ... import config
from ...tools import plan_standards
from ...tools import web_images as wi
from ...tools.film_voice import clauses
from ...workspace import Workspace
from ..base import STR_LIST, submit

NONE = "无"
# 종류 → (항목 최소, 최대, 항목 글자 수, 그림을 거의 가리는가, 설명)
CARDS: Dict[str, Tuple[int, int, int, bool, str]] = {
    "大字": (0, 1, 18, False, "一句短问题或结论，占满画面。title 写大字，items 可放一行小字"),
    "数字": (1, 2, 10, False, "一个关键数字。title 写它是什么，items 写数字；两项时是「旧→新」"),
    "并列": (2, 4, 10, True, "并排的几样东西，说到哪个出现哪个。要清空/失效的 state 写「划掉」，note 写盖章的字（例如 清空）"),
    "对比": (2, 2, 18, True, "两种情况并排看。sub 写什么情况，text 写内容，stamp 可盖结论（例如 选这个）"),
    "时间线": (2, 4, 10, True, "按先后排列的阶段。text 写阶段，sub 写补充，note 写当时的状态，state 写 坏/重点"),
    "步骤": (2, 4, 12, True, "路线或做法，用箭头相连。要避开的写在最后，state 写「坏」"),
    "按键": (1, 4, 6, False, "按什么键。text 写键（三角、圆圈、叉、方块、Y、E…），sub 写平台"),
    "进度": (2, 2, 10, False, "朝目标前进。items 第一项是现在，第二项是目标，都要有数字"),
    "算式": (3, 7, 12, True, "一步步算出来。每个数和符号各占一项，最后一项是结果，state 写「重点」"),
    "占比": (2, 4, 10, True, "一整条分成几段。text 写名字，sub 写百分比（例如 50%）"),
    "二选一": (2, 2, 12, False, "向观众提问的两个选项"),
    "求关注": (1, 4, 2, False, "items 只能是 点赞、投币、收藏、关注"),
}
STATES = ["普通", "重点", "坏", "划掉"]
MOODS = [NONE, "火", "警报"]
FOLLOW = ["点赞", "投币", "收藏", "关注"]
TITLE, LABEL, NOTE, STAMP, SUB = 16, 8, 6, 6, 16
MAX_ALARM = 2   # 경보는 자주 쓰면 뜻이 없어진다
NO_TITLE = ("大字", "按键", "二选一", "求关注")  # 제목 없이도 무슨 말인지 아는 카드
MAX_COVER = 3   # 게임 화면 镜头(图示 가 아닌 것) 가운데 그림을 거의 가리는 카드를 쓸 수 있는 수
SEND_BACK = 2

_ITEM = {"type": "object", "required": ["text", "from"], "properties": {
    "text": {"type": "string"}, "sub": {"type": "string"}, "note": {"type": "string"}, "state": {"type": "string", "enum": STATES},
    "from": {"type": "string", "description": "说到台词里的哪几个字时出现，照抄台词"}}}
SUBMIT = submit({"shots": {"type": "array", "items": {"type": "object", "required": ["no", "section", "pictures", "card", "keywords", "mood"], "properties": {
    "no": {"type": "integer"},
    "section": {"type": "boolean", "description": "从这个镜头开始讲新的一部分"},
    "pictures": {"type": "array", "items": {"type": "object", "required": ["image", "from", "label", "box"], "properties": {
        "image": {"type": "string"}, "from": {"type": "string", "description": "说到台词里的哪几个字时换成这张图，照抄台词"},
        "label": {"type": "string", "description": "标在画面重点旁边的短字，没有就空"},
        "box": {"type": "array", "items": {"type": "number"}, "description": "重点在图里的位置 [左, 上, 右, 下]，按你看到的图的像素；没有明确的重点就空数组"}}}},
    "card": {"type": "object", "required": ["type", "from", "until", "title", "items"], "properties": {
        "type": {"type": "string", "enum": [NONE, *CARDS]}, "from": {"type": "string", "description": "说到台词里的哪几个字时出现，照抄台词"}, "until": {"type": "string", "description": "说到哪几个字时收起；空着就留到镜头结束"},
        "title": {"type": "string"}, "items": {"type": "array", "items": _ITEM}, "stamp": {"type": "string"}}},
    "keywords": dict(STR_LIST, description="字幕里要变色的词，照抄台词，0–2 个"),
    "mood": {"type": "string", "enum": MOODS}}}}}, ["shots"])


# ── 검사에 쓰는 작은 함수 ─────────────────────────────────

def units(text: str) -> float:
    """글자 폭의 어림: 한자 1, 영문·숫자 0.56, 빈칸 0.3"""
    return sum(1 if ord(c) > 0x2E80 else 0.3 if c == " " else 0.56 for c in text or "")


def find(line: str, piece: str) -> int:
    """대사 안에서 조각의 자리. 빈칸·부호가 조금 달라도 찾는다. 없으면 -1"""
    keep = [(i, c.lower()) for i, c in enumerate(line) if c.isalnum() or c in "$%"]
    want = "".join(c.lower() for c in piece or "" if c.isalnum() or c in "$%")
    at = "".join(c for _, c in keep).find(want) if want else -1
    return keep[at][0] if at >= 0 else -1


def numbers(text: str) -> set:
    return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")}


def look_size(image: Dict) -> Tuple[int, int]:
    """담당에게 보이는 그림의 크기."""
    w = min(config.FILM_LOOK_W, image["w"])
    return w, round(image["h"] * w / image["w"])


def to_focus(box, image: Optional[Dict]) -> Optional[List[float]]:
    """픽셀 네모 → [왼쪽, 위, 너비, 높이] (0–1). 쓸 수 없는 값이면 None (조금 넓혀서 물건을 자르지 않는다)."""
    if not image or not isinstance(box, list) or len(box) != 4 or not all(isinstance(v, (int, float)) for v in box):
        return None
    w, h = look_size(image)
    x0, y0, x1, y1 = box[0] / w, box[1] / h, box[2] / w, box[3] / h
    if not (-0.02 <= x0 < x1 <= 1.02 and -0.02 <= y0 < y1 <= 1.02) or max(x1 - x0, y1 - y0) < 0.015:
        return None
    px, py = max(0.1 * (x1 - x0), 0.012), max(0.1 * (y1 - y0), 0.018)
    x0, y0, x1, y1 = max(x0 - px, 0), max(y0 - py, 0), min(x1 + px, 1), min(y1 + py, 1)
    return [round(v, 4) for v in (x0, y0, x1 - x0, y1 - y0)]


def _words(card: Dict) -> str:
    return " ".join([card.get("title") or "", card.get("stamp") or ""] + [" ".join(str(i.get(k) or "") for k in ("text", "sub", "note")) for i in card.get("items") or []])


def card_problem(card: Dict, shot: Dict) -> str:
    """카드를 쓸 수 없는 이유. 없으면 빈 글."""
    if card.get("type") not in CARDS:
        return "没有这种卡片"
    low, high, limit, _, _ = CARDS[card["type"]]
    items = card.get("items") or []
    if not low <= len(items) <= high:
        return "「%s」要有 %d–%d 项，现在是 %d 项" % (card["type"], low, high, len(items))
    if card["type"] == "大字" and not (card.get("title") or "").strip():
        return "「大字」没有写 title"
    long = [i.get("text") for i in items if units(i.get("text")) > limit or units(i.get("sub")) > SUB or units(i.get("note")) > NOTE]
    if units(card.get("title")) > TITLE + 4 or units(card.get("stamp")) > STAMP:
        long.append(card.get("title") if units(card.get("title")) > TITLE + 4 else card.get("stamp"))
    if long:
        return "这些字太长，观众来不及看：%s（每项最多 %d 字）" % ("、".join(map(str, long)), limit)
    if any(not str(i.get("text") or "").strip() for i in items):
        return "有空的项目"
    if plan_standards.hedge(_words(card)) and not plan_standards.hedge(shot.get("line_zh")):
        return "卡片只写确定的结论，不写「%s」" % plan_standards.hedge(_words(card))
    known = numbers(" ".join(str(shot.get(k) or "") for k in ("line_zh", "screen_text_zh", "visual_zh")))
    made_up = sorted(numbers(_words(card)) - known)
    if made_up:
        return "分镜里没有这些数字：%s" % "、".join(made_up)
    if card["type"] == "进度" and not all(numbers(i["text"]) for i in items):
        return "「进度」的两项都要有数字"
    if card["type"] == "占比" and not all(re.search(r"\d+(?:\.\d+)?\s*%", str(i.get("sub") or "")) for i in items):
        return "「占比」每项的 sub 要写百分比"
    if card["type"] == "求关注" and any(i["text"] not in FOLLOW for i in items):
        return "「求关注」只能写 %s" % "、".join(FOLLOW)
    return ""


# ── 기본 연출: 담당 없이도 화면이 나온다 ─────────────────

def plain(shot: Dict, picks: List[Dict]) -> Dict:
    """그림은 말의 조각에 고르게 나눠 붙이고, 图示 镜头 나 그림이 없는 镜头 에는 화면 글을 크게 띄운다."""
    parts = clauses(shot["line_zh"])
    n = min(len(picks), len(parts))
    pictures = [{"image": p["image"], "from": parts[i * len(parts) // n]["show"], "label": "", "focus": None} for i, p in enumerate(picks[:n])]
    words = re.split(r"[：:]", (shot.get("screen_text_zh") or "").strip(), maxsplit=1)
    card = {"type": NONE}
    if (shot["source"] == "图示" or not picks) and words[0]:
        title, rest = words[0].strip(), (words[1].strip() if len(words) > 1 else "")
        if units(title) <= TITLE + 4:
            card = {"type": "大字", "title": title, "items": [{"text": rest}] if rest and units(rest) <= CARDS["大字"][2] else []}
    return {"no": shot["no"], "section": False, "pictures": pictures, "card": card, "keywords": [], "mood": NONE}


def clean(result: Optional[Dict], shots: List[Dict], picks: Dict[int, List[Dict]], images: Dict[str, Dict]) -> Tuple[List[Dict], List[str]]:
    """제출한 연출 → (실제로 쓸 연출, 고칠 점). 잘못된 부분만 빼고, 빈 곳은 기본 연출로 채운다."""
    given = {s.get("no"): s for s in (result or {}).get("shots") or []}
    out, bad, cover = [], [], 0
    for shot in shots:
        no, line, mine = shot["no"], shot["line_zh"], picks.get(shot["no"]) or []
        base, d = plain(shot, mine), given.get(no)
        if d is None:
            bad.append("镜头 %d 没有写" % no)
            out.append(base)
            continue
        allowed, pictures, last = [p["image"] for p in mine], [], -1
        for p in d.get("pictures") or []:
            at = 0 if not pictures else find(line, p.get("from"))
            if p.get("image") not in allowed or p["image"] in [q["image"] for q in pictures]:
                bad.append("镜头 %d 不能用 %s（能用的：%s，各一次）" % (no, p.get("image"), "、".join(allowed) or "没有"))
            elif at < 0 or (pictures and at <= last):
                bad.append("镜头 %d 的 from「%s」不在台词里，或者没有按先后排" % (no, p.get("from")))
            else:
                label = str(p.get("label") or "").strip()
                if units(label) > LABEL:
                    bad.append("镜头 %d 的标注「%s」太长（最多 %d 字）" % (no, label, LABEL))
                    label = ""
                if numbers(label) - numbers(line + str(shot.get("screen_text_zh"))):
                    bad.append("镜头 %d 的标注「%s」有分镜里没有的数字" % (no, label))
                    label = ""
                focus = to_focus(p.get("box"), images.get(p["image"]))
                if p.get("box") and not focus:
                    bad.append("镜头 %d 的 %s：box 不在图里（这张图 %d×%d）" % ((no, p["image"]) + look_size(images[p["image"]])))
                if label and not focus:
                    bad.append("镜头 %d 的标注「%s」没有 box，不知道标在哪里" % (no, label))
                    label = ""
                pictures.append({"image": p["image"], "from": p.get("from") if pictures else "", "label": label, "focus": focus})
                last = at
        card = dict(d.get("card") or {"type": NONE})
        if card.get("type") != NONE:
            why = card_problem(card, shot)
            if not why and shot["source"] != "图示" and mine and CARDS[card["type"]][3]:
                cover += 1
                if cover > MAX_COVER:
                    why = "盖住画面的卡片太多（实拍镜头最多 %d 个），这里直接放图" % MAX_COVER
            for key in ("from", "until"):
                if card.get(key) and find(line, card[key]) < 0:
                    bad.append("镜头 %d 卡片的 %s「%s」不在台词里" % (no, key, card[key]))
                    card[key] = ""
            for i in card.get("items") or []:
                if i.get("from") and find(line, i["from"]) < 0:
                    bad.append("镜头 %d 卡片里的 from「%s」不在台词里" % (no, i["from"]))
                    i["from"] = ""
            if not why and not (card.get("title") or "").strip() and card["type"] not in NO_TITLE:
                bad.append("镜头 %d 的「%s」没有 title，观众不知道在讲什么" % (no, card["type"]))  # 알리기만 하고 카드는 쓴다
                head = re.split(r"[：:]", shot.get("screen_text_zh") or "")
                if len(head) > 1 and units(head[0].strip()) <= TITLE:
                    card["title"] = head[0].strip()  # 分镜 의 화면 글 머리를 빌린다
            if why:
                bad.append("镜头 %d 的卡片：%s" % (no, why))
                card = {"type": NONE}
        if card.get("type") == NONE and (shot["source"] == "图示" or not mine):
            if "镜头 %d 的卡片" % no not in " ".join(bad):
                bad.append("镜头 %d 是图示或没有图，要有卡片" % no)
            card = base["card"]
        mood = d.get("mood") if d.get("mood") in MOODS else NONE
        if mood == "警报" and sum(r["mood"] == "警报" for r in out) >= MAX_ALARM:
            mood = NONE
        out.append({"no": no, "section": bool(d.get("section")), "pictures": pictures or base["pictures"], "card": card,
                    "keywords": [k for k in d.get("keywords") or [] if k and k in line][:2], "mood": mood})
    return out, bad


def direct(ws: Workspace, llm, plan: Dict, material: Dict, img_dir: Path, seconds: Dict[int, float]) -> Tuple[List[Dict], Optional[Dict]]:
    """(쓸 연출, 제출 원본). llm 이 None 이거나 담당이 실패하면 기본 연출이고 원본은 None."""
    from ..loop import run_tool_loop  # 순환 import 방지
    shots = plan["shots"]
    picks = {s["no"]: s["picks"] for s in material["shots"]}
    images = {i["id"]: i for i in material["images"]}
    if llm is None:
        return clean({"shots": [plain(s, picks.get(s["no"]) or []) for s in shots]}, shots, picks, images)[0], None
    sent_back: List[int] = []

    def check(inp: Dict) -> Optional[str]:
        bad = clean(json.loads(json.dumps(inp)), shots, picks, images)[1]
        if not bad or len(sent_back) >= SEND_BACK:
            return None
        sent_back.append(len(bad))
        return "；".join(bad) + "。其余的照旧，重新交整份"

    brief = {"标题": (plan.get("titles") or [""])[0], "镜头": [{
        "no": s["no"], "source": s["source"], "台词": s["line_zh"], "秒": round(seconds.get(s["no"]) or s["end_sec"] - s["start_sec"], 1), "要看到": s.get("visual_zh"), "屏幕文字": s.get("screen_text_zh"),
        "能用的图": [{"image": p["image"], "fit": p["fit"], "图里是": p["shows_zh"]} for p in picks.get(s["no"]) or []]} for s in shots]}
    prompt = (config.PROMPT_DIR / "w10_director.md").read_text(encoding="utf-8").replace("{{CARDS}}", "\n".join(
        "- `%s`（%d–%d 项，每项最多 %d 字%s）：%s" % (k, a, b, n, "，会盖住画面" if c else "", told) for k, (a, b, n, c, told) in CARDS.items()))
    content: List[Dict] = [{"type": "text", "text": json.dumps(brief, ensure_ascii=False)}]
    for name in dict.fromkeys(p["image"] for s in shots for p in picks.get(s["no"]) or []):
        w, h = look_size(images[name])
        content += [{"type": "text", "text": "图 %s（%d×%d 像素）" % (name, w, h)},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(wi.thumb(img_dir / images[name]["file"], w)).decode()}}]
    result, warns = run_tool_loop(llm, ws, "film_director", prompt, [SUBMIT], {}, content, "submit_findings", SEND_BACK + 2,
                                  terminal_check=check, multi_turn=True)
    ws.warnings += warns
    if result is None:
        ws.warnings.append("导演没有交结果，用基本排法出片")
    rows, left = clean(result, shots, picks, images)
    if result is not None and left:
        ws.log("film_director", "dropped", "；".join(left))
    return rows, result
