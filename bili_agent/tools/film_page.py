"""自动成片 2단계: 연출표 + 배음의 시각 + 그림 → 움직이는 화면(HTML 프로젝트). LLM 없음, 같은 입력이면 같은 영상.

  timeline  镜头 의 시작·끝, 말 조각과 카드 항목이 나오는 시각
  cuts      그림마다 카메라가 어디서 어디로 가는지, 앞 그림에서 어떻게 넘어오는지
  cards     카드 HTML (동작은 film/runtime.js 가 data-fx·data-t 를 읽어 만든다)
  build     폴더에 index.html + 그림 + 소리를 놓는다 → HyperFrames 가 영상으로 굽는다

녹화(움직이는 화면)는 material 의 clips {id, shot, from, file, at, length, crop, by} 에 있다(w11_clips). 그 구간을 장면 길이만큼 프레임으로 풀어 쓴다.
소리는 쓰지 않는다. crop 은 [왼쪽, 위, 너비](0–1, 16:9) 로, 게임 자막·미니맵·표시를 잘라 내는 자리다.

사용자가 정한 것(2026-12-14): 글이 많은 화면은 3.5초 넘게 머문다 / 효과음은 뜻이 있는 곳에만 / AI 配音 표시.
"""
import json
import re
import shutil
import subprocess
from html import escape
from math import log
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageFilter, ImageStat

from .. import config
from . import film_proc
from ..agents.workers.w10_director import CARDS, NONE, find, units

RUNTIME = Path(__file__).resolve().parent.parent / "film"
GAP, LEAD, TAIL = 0.3, 0.2, 0.34      # 문장 사이, 镜头 시작에서 말까지, 말 끝에서 다음 镜头 까지
READ, CARD_MIN = 1.9, 3.5             # 마지막 항목이 나온 뒤 머무는 시간, 카드가 떠 있는 최소 시간
LIGHT, LIGHT_READ, LIGHT_MIN = 12, 0.9, 1.9  # 글이 이만큼도 안 되는 카드는 금방 읽힌다: 다 읽을 때까지 말이 비지 않게 짧게 둔다
CUT_MIN, CUT_MAX = 1.9, 5.8           # 그림 하나가 나오는 최소 시간, 이보다 길면 같은 그림을 다른 구도로 한 번 더 자른다
WIDE = 1660                           # 카드 자리의 너비
CLIP_W, FPS, OVER, SLOW = 1600, 30, 0.6, 0.7  # 녹화 프레임의 너비, 초당 프레임, 다음 장면으로 넘어가는 동안 더 쓰는 길이, 모자라면 이만큼까지 느리게
SOUND_GAP, SOUND_EVERY = 5.0, 12.0    # 효과음 사이의 최소 간격, 평균 몇 초에 하나까지


# ── 그림 다듬기 ───────────────────────────────────────────

def _bars(im: Image.Image) -> Tuple[int, int, int, int]:
    """영화식 검은 띠를 뺀 네모."""
    g = im.convert("L").resize((160, 90))
    px = g.load()
    dark = lambda cells: max(cells) < 14  # noqa: E731
    top = next((y for y in range(20) if not dark([px[x, y] for x in range(160)])), 0)
    low = next((y for y in range(20) if not dark([px[x, 89 - y] for x in range(160)])), 0)
    left = next((x for x in range(35) if not dark([px[x, y] for y in range(90)])), 0)
    right = next((x for x in range(35) if not dark([px[159 - x, y] for y in range(90)])), 0)
    w, h = im.size
    pad = lambda n: n + 1 if n else 0  # noqa: E731  경계가 흐린 한 줄까지
    return pad(left) * w // 160, pad(top) * h // 90, w - pad(right) * w // 160, h - pad(low) * h // 90


def _tag_side(im: Image.Image, f: List[float]) -> str:
    """글을 네모의 위와 아래 가운데 덜 복잡한 쪽에 붙인다(게임 글자를 가리지 않게). 높은 물건은 네모 안쪽(밖은 화면 끝이거나 자막 자리)."""
    if f[3] > 0.42:
        return "in"
    w, h = im.size
    x0, x1, tall = int(f[0] * w), int((f[0] + f[2]) * w), max(f[3] * 0.5, 0.05)
    strips = [(f[1] - tall, f[1]), (f[1] + f[3], f[1] + f[3] + tall)]
    if strips[0][0] < 0 and f[3] < 0.3 and strips[1][1] <= 1:
        return "below"
    if strips[0][0] < 0 or strips[1][1] > 1 or f[3] > 0.3 or x1 - x0 < 8:
        return ""
    above, below = [ImageStat.Stat(im.crop((x0, int(a * h), x1, max(int(b * h), int(a * h) + 4))).convert("L").filter(ImageFilter.FIND_EDGES)).mean[0] for a, b in strips]
    return "below" if above > 1.5 * below + 1 else ""


def prepare(src: Path, focus: List[float], mark: str, out: Path) -> Dict:
    """검은 띠와 사이트 표시를 잘라 내고 16:9 로 맞춘다. → 새 좌표의 중요한 곳과, 흐려지지 않는 최대 확대."""
    im = Image.open(src).convert("RGB")
    w, h = im.size
    x, y, fw, fh = focus
    f = [x * w, y * h, (x + fw) * w, (y + fh) * h]
    if f[2] - f[0] > 0.97 * w and f[3] - f[1] > 0.97 * h:
        f = None
    x0, y0, x1, y1 = _bars(im)
    if mark != "无":  # 표시는 대개 모서리의 15% 안에 있다. 중요한 곳이 잘리면 위·아래로 자른다
        cut_x = x0 + 0.15 * (x1 - x0) if "左" in mark else x1 - 0.15 * (x1 - x0)
        if f and (f[0] < cut_x - 0.02 * w if "左" in mark else f[2] > cut_x + 0.02 * w):
            y0, y1 = (y0 + int(0.13 * (y1 - y0)), y1) if "上" in mark else (y0, y1 - int(0.13 * (y1 - y0)))
        else:
            x0, x1 = (int(cut_x), x1) if "左" in mark else (x0, int(cut_x))
    cx, cy = ((f[0] + f[2]) / 2, (f[1] + f[3]) / 2) if f else ((x0 + x1) / 2, (y0 + y1) / 2)
    ww, wh = x1 - x0, y1 - y0
    if ww * 9 > wh * 16:
        n = wh * 16 / 9
        x0 = min(max(cx - n / 2, x0), x1 - n)
        x1 = x0 + n
    else:
        n = ww * 9 / 16
        y0 = min(max(cy - n / 2, y0), y1 - n)
        y1 = y0 + n
    real = x1 - x0
    size = 2560 if real > 2000 else 1920
    im = im.crop((int(x0), int(y0), int(x1), int(y1))).resize((size, size * 9 // 16), Image.LANCZOS)
    if real < 1700:
        im = im.filter(ImageFilter.UnsharpMask(2, 70, 2))
    mean = sum(i * n for i, n in enumerate(im.convert("L").histogram())) / (im.size[0] * im.size[1]) / 255
    if mean < 0.25:  # 어두운 그림은 조금 밝힌다(밤 장면이 새까맣게 보이지 않을 만큼만)
        gamma = min(max(log(0.27) / log(max(mean, 0.01)), 0.64), 1)
        im = im.point([round(255 * (v / 255) ** gamma) for v in range(256)] * 3)
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out, quality=90)
    if f:
        a, b = [min(max((v - x0) / (x1 - x0), 0), 1) for v in (f[0], f[2])]
        c, d = [min(max((v - y0) / (y1 - y0), 0), 1) for v in (f[1], f[3])]
        f = [round(v, 4) for v in (a, c, b - a, d - c)] if b - a > 0.02 and d - c > 0.02 else None
    return {"focus": f or [0, 0, 1, 1], "tag": _tag_side(im, f) if f else "", "zmax": round(min(max(real / 1920 * 2.5, 1.35), 3.2), 2)}


def prepare_clip(src: Path, clip: Dict, span: float, out: Path) -> int:
    """녹화의 한 구간 → out/0001.jpg … (FPS). 길이가 모자라면 조금 느리게 틀고, 어두우면 밝힌다. 돌려주는 값은 프레임 수."""
    x, y, w = clip["crop"]
    speed = min(max(clip["length"] / (span + OVER), SLOW), 1)
    cut = "crop=iw*%.4f:ih*%.4f:iw*%.4f:ih*%.4f" % (w, w, x, y)
    read = ["ffmpeg", "-v", "error", "-nostdin", "-ss", "%.3f" % clip["at"], "-t", "%.3f" % clip["length"], "-i", str(src), "-an"]
    gray = subprocess.run(read + ["-vf", "fps=1,%s,scale=64:36,format=gray" % cut, "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    mean = sum(gray) / max(len(gray), 1) / 255
    gamma = min(max(log(max(mean, 0.01)) / log(0.27), 1), 1.5)  # prepare 와 같은 기준
    out.mkdir(parents=True, exist_ok=True)
    film_proc.run(read + ["-vf", "%s,setpts=PTS/%.4f,fps=%d,scale=%d:%d:flags=lanczos,eq=gamma=%.3f" % (cut, speed, FPS, CLIP_W, CLIP_W * 9 // 16, gamma),
                          "-frames:v", str(int((span + OVER) * FPS) + 1), "-q:v", "3", str(out / "%04d.jpg")])
    return len(list(out.glob("*.jpg")))


# ── 시각 ──────────────────────────────────────────────────

def _share(text: str, other: str) -> float:
    """text 의 글자 가운데 other 에도 있는 것의 비율."""
    want, left = [c for c in (text or "").lower() if c.isalnum()], list((other or "").lower())
    hit = 0
    for c in want:
        if c in left:
            left.remove(c)
            hit += 1
    return hit / len(want) if want else 0.0


def hold(card: Dict) -> Tuple[float, float]:
    """마지막 항목 뒤에 머무는 시간과, 카드가 떠 있는 최소 시간"""
    light = units((card.get("title") or "") + "".join(i["text"] for i in card.get("items") or [])) <= LIGHT
    return (LIGHT_READ, LIGHT_MIN) if light else (READ, CARD_MIN)


def card_on(card: Dict, clock: "Clock", start: float) -> float:
    """카드가 나오는 시각. 담당이 적지 않았으면 제목이나 첫 항목을 말하는 때를 찾는다(말보다 먼저 나와 김이 새지 않게)."""
    if card.get("from"):
        return max(clock.at(card["from"], start + 0.25) - 0.12, start + 0.2)
    title = clock.near(card["title"]) if card.get("title") else None
    said = [t for t in (clock.at(i.get("from"), -1) if i.get("from") else clock.near(i["text"]) for i in card.get("items") or []) if t is not None and t >= 0]
    known = ([title] if title is not None else []) + said
    if not known:
        return start + 0.2
    lead = 0.7 if card.get("title") and title is None else 0.12  # 제목을 먼저 읽을 틈
    return max(min(known) - lead, start + 0.2)


class Clock:
    """镜头 하나의 말: 대사의 어느 글자가 언제 들리는가."""

    def __init__(self, line: str, parts: List[Tuple[Dict, float, float]]):
        self.line, self.parts = line, parts

    def at(self, piece: str, default: float) -> float:
        i = find(self.line, piece)
        for c, a, b in self.parts:
            if c["at"] <= i < c["at"] + len(c["show"]):
                return a + (b - a) * units(self.line[c["at"]:i]) / (units(c["show"]) or 1)
        return default

    def near(self, text: str) -> Optional[float]:
        """글과 가장 많이 겹치는 말 조각이 시작되는 시각. 절반도 겹치지 않으면 None"""
        best = max(self.parts, key=lambda p: _share(text, p[0]["show"]), default=None)
        return best[1] if best and _share(text, best[0]["show"]) >= 0.5 else None


def timeline(shots: List[Dict], direction: List[Dict], rows: List[Dict]) -> Tuple[List[Dict], float]:
    """rows = film_voice.measure 의 결과. 각 镜头 에 start·end·clock·카드 시각을 붙인다."""
    out, t = [], 0.0
    for n, (shot, d) in enumerate(zip(shots, direction)):
        start, v, parts, voice = t, t + LEAD + (0.15 if n == 0 else 0), [], []
        for r in (r for r in rows if r["shot"] == shot["no"]):
            voice.append({"file": r["file"], "at": v, "length": r["length"]})
            parts += [(c, v + a, v + b) for c, (a, b) in zip(r["parts"], r["times"])]
            v += r["length"] + GAP
        said, clock = v - GAP, Clock(shot["line_zh"], parts)
        end, card = max(said + TAIL, start + 2.2), None
        if d["card"]["type"] != NONE:
            c = d["card"]
            on = card_on(c, clock, start)
            times: List[float] = []
            for i, item in enumerate(c.get("items") or []):  # 말에 맞추되, 겹치면 조금씩 늦춘다
                at = clock.at(item.get("from"), -1) if item.get("from") else clock.near(item["text"])
                if at is None or at < 0:
                    at = (times[-1] + 0.35) if times else on + (0.5 if c.get("title") else 0.1)
                times.append(max(at - 0.08, on + 0.05, times[-1] + 0.3 if times else 0))
            off = clock.at(c.get("until"), 0) - 0.12 if c.get("until") else 0
            off = max([off, on + 1.5] + [x + 1.2 for x in times]) if off else 0  # 읽을 시간은 남긴다
            if not off and c["type"] == "大字" and shot["source"] != "图示" and d["pictures"]:  # 게임 화면이 주인공인 镜头: 다 읽으면 걷는다
                off = max([on + 1.0 + 0.17 * units((c.get("title") or "") + "".join(i["text"] for i in c.get("items") or []))] + [x + 1.6 for x in times])
            if off and off < end - 1.0:
                card = {"on": on, "off": off, "times": times}
            else:
                read, least = hold(c)
                end = max(end, on + least, (times[-1] if times else on) + read + (0.5 if c.get("stamp") else 0))
                card = {"on": on, "off": None, "times": times}
        if n + 1 < len(direction) and direction[n + 1]["section"]:
            end += 0.15
        if n + 1 == len(shots):
            end = max(end, said + 2.6)
        if card and card["off"] is None:
            card["off"] = end
        out.append({"no": shot["no"], "start": start, "end": end, "clock": clock, "voice": voice, "card": card, "d": d, "shot": shot})
        t = end
    return out, round(t, 2)


# ── 카메라 ────────────────────────────────────────────────

def spans(s: Dict, clips: List[Dict]) -> List[Tuple[float, float, Dict]]:
    """镜头 안에서 각 녹화가 나오는 (시작, 끝). from 의 말이 들리는 때부터이고, 너무 짧게 나올 것은 뺀다."""
    row: List[Tuple[float, Dict]] = []
    for c in clips:
        at = s["clock"].at(c["from"], 0) - 0.1 if c.get("from") else s["start"]
        at = s["start"] if not row and at - s["start"] < CUT_MIN else at
        if s["end"] - at >= CUT_MIN and (not row or at - row[-1][0] >= CUT_MIN):
            row.append((at, c))
    return [(at, row[k + 1][0] if k + 1 < len(row) else s["end"], c) for k, (at, c) in enumerate(row)]


def bare(s: Dict, a: float, b: float) -> Tuple[float, float]:
    """a–b 안에서 카드가 덮지 않은 가장 긴 구간. 카드는 어느 종류든 뒤 화면을 어둡게 해서 녹화가 보이지 않는다."""
    if not s["card"]:
        return a, b
    on, off = min(max(s["card"]["on"], a), b), min(max(s["card"]["off"], a), b)
    return max((a, on), (off, b), key=lambda p: p[1] - p[0])


def with_clips(scenes: List[Dict], clips: List[Dict]) -> None:
    """찾아 둔 녹화를 그림 자리에 끼운다. 녹화는 그 말이 시작되는 때부터 나오고, 모자라는 뒤쪽은 연출이 고른 그림으로 잇는다.

    실제로 읽은 길이를 알아야 하므로 시각이 정해진 뒤에 한다. 들어갈 자리가 너무 짧은 녹화는 쓰지 않는다."""
    for s in scenes:
        row = spans(s, [c for c in clips if c["shot"] == s["no"]])
        pics, out = s["d"]["pictures"], []
        if row and row[0][0] > s["start"]:
            if pics:
                out.append(dict(pics[0], at=s["start"]))
            else:
                row[0] = (s["start"],) + row[0][1:]
        for at, end, c in row:
            show = {"image": c["id"], "from": "", "label": "", "focus": None, "at": at}
            if end - at <= c["length"] / SLOW - OVER:
                out.append(show)
            elif pics:
                split = min(at + c["length"] - OVER, end - CUT_MIN)
                out += [show, dict(pics[-1], at=split)] if split - at >= CUT_MIN else [dict(pics[-1], at=at)]
        if any(p["image"] in {c["id"] for _, _, c in row} for p in out):
            s["d"] = dict(s["d"], pictures=out)


def _inside(x: float, y: float, z: float, r: float) -> List[float]:
    """보이는 네모가 그림 밖으로 나가지 않게 한다(기울기와 흔들림만큼 여유)."""
    half, pad = 0.5 / z, 0.012 + abs(r) * 0.35
    lim = lambda v: round(min(max(v, half + pad), 1 - half - pad) if half + pad < 0.5 else 0.5, 4)  # noqa: E731
    return [lim(x), lim(y), round(z, 3), r]


def camera(kind: str, s: float, e: float, f: List[float], zmax: float, flip: int) -> Tuple[List[List[float]], Optional[float]]:
    """움직임의 종류 → 지나는 점 [시각, x, y, 확대, 기울기] 과, 중요한 곳에 도착하는 시각."""
    cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
    full = max(f[2], f[3]) > 0.8
    near = min(max(0.5 / max(f[2], f[3]), min(max(0.62 / max(f[2], f[3]), 1.12), 1.35)), zmax) if not full else 1.35  # 큰 물건에는 덜 다가간다(네모가 화면을 넘지 않게)
    d, tilt = e - s, 0.018 * flip
    if kind == "hold":      # 녹화: 화면이 스스로 움직이므로 거의 그대로 둔다
        arrive, pts = None, [(s, 0.5, 0.5, 1.04, 0), (e, 0.5, 0.5, 1.08, 0)]
    elif kind == "push":    # 넓게 → 중요한 곳으로
        arrive = s + min(1.3, d * 0.45)
        pts = [(s, 0.5 + (cx - 0.5) * 0.3, 0.5 + (cy - 0.5) * 0.3, 1.1, tilt), (arrive, cx, cy, near * 0.95, 0), (e, cx, cy, near * 1.03, -tilt / 3)]
    elif kind == "close":   # 이미 가까이 → 더 가까이 (같은 그림의 두 번째 구도)
        arrive, z = s + 0.35, min(near * 1.25, zmax * 1.12)
        pts = [(s, cx + 0.03 * flip, cy, z * 0.94, -tilt / 2), (e, cx - 0.01 * flip, cy, z * 1.05, tilt / 2)]
    elif kind == "pull":    # 중요한 곳 → 넓게
        arrive = None
        pts = [(s, cx, cy, max(near * 0.9, 1.3), -tilt / 2), (e, 0.5, 0.5, 1.09, tilt / 3)]
    else:                   # pan: 천천히 옆으로
        arrive = None
        pts = [(s, 0.5 - 0.09 * flip, min(max(cy, 0.42), 0.58), 1.24, 0), (e, 0.5 + 0.09 * flip, min(max(cy, 0.42), 0.58), 1.36, tilt / 2)]
    return [[round(t, 3)] + _inside(x, y, z, r) for t, x, y, z, r in pts], arrive


def cuts(scenes: List[Dict], picks: Dict[int, Dict[str, Dict]], images: Dict[Tuple[int, str], Dict]) -> Tuple[List[Dict], List[Dict]]:
    """그림의 순서 → 컷 목록과 표시 네모 목록."""
    out: List[Dict] = []
    marks: List[Dict] = []
    flip = 1
    for s in scenes:
        shown: List[Tuple[float, Dict]] = []
        for p in s["d"]["pictures"]:
            at = s["start"] if not shown else p["at"] if "at" in p else s["clock"].at(p["from"], 0) - 0.1
            if not shown or (at - shown[-1][0] >= CUT_MIN and s["end"] - at >= CUT_MIN - 0.3):
                shown.append((at, p))
        if not shown:  # 그림이 없는 镜头: 앞 그림을 뒤에 둔다
            last = out[-1] if out else None
            if last is None:
                key = next(iter(images))
                last = dict(images[key], img=images[key]["file"], f=images[key]["focus"])
            shown = [(s["start"], {"image": None, "label": "", "use": last})]
        covered = bool(s["card"]) and CARDS[s["d"]["card"]["type"]][3]
        for i, (at, p) in enumerate(shown):
            end = shown[i + 1][0] if i + 1 < len(shown) else s["end"]
            im = p.get("use") or images[(s["no"], p["image"])]
            f, zmax = im.get("f") or im["focus"], im["zmax"]
            fit = "正好" if p.get("focus") else picks.get(s["no"], {}).get(p["image"], {}).get("fit", "背景")
            small = max(f[2], f[3]) <= 0.75
            spans = [(at, end)]
            on, off = (s["card"]["on"], s["card"]["off"]) if s["card"] else (end, end)
            if end - at > CUT_MAX and not covered and not im.get("clip"):  # 오래 머무는 그림은 말이 끊기는 자리에서 다른 구도로 자른다(카드를 읽는 동안에는 자르지 않는다)
                stops = [a for _, a, _ in s["clock"].parts if at + CUT_MIN < a < end - CUT_MIN and not on - 0.2 < a < off - 0.2]
                stops += [off] if at + CUT_MIN < off < end - CUT_MIN else []
                mid = min(stops, key=lambda a: abs(a - (at + end) / 2), default=None if s["card"] else (at + end) / 2)
                spans = [(at, mid - 0.06), (mid - 0.06, end)] if mid else spans
            for j, (a, b) in enumerate(spans):
                flip = -flip
                kind = "hold" if im.get("clip") else "pan" if covered else ("close" if fit != "背景" else "pull") if j else "push" if fit != "背景" else ("pan" if len(out) % 2 else "pull")
                cam, arrive = camera(kind, a, b, f, zmax, flip)
                first = not out
                burn = s["d"]["mood"] == "火" and i == 0 and j == 0 and not first
                tr = ["cut", 0] if first else ["burn", 1.1] if burn else ["glitch", 0.27] if s["d"]["section"] and i == 0 and j == 0 else ["cut", 0] if j else ["whip", 0.36] if i else ["zoom", 0.44]
                if tr[0] in ("whip", "zoom") and len(out) > 1 and tr[0] == out[-1]["tr"][0] == out[-2]["tr"][0]:
                    tr = ["zoom", 0.44] if tr[0] == "whip" else ["whip", 0.36]
                out.append({"s": round(a, 3), "img": im.get("img") or im["file"], "f": f, "tr": tr, "cam": cam, "ember": int(s["d"]["mood"] == "火"), "zmax": zmax, "site": im.get("site", "")})
                if im.get("clip"):
                    out[-1]["clip"] = im["clip"]
                if arrive and small and p.get("focus"):  # 담당이 그림을 보고 짚은 곳에만 네모를 그린다
                    on, off = arrive + 0.05, b
                    if s["card"] and s["card"]["on"] < off and s["card"]["off"] > on:  # 카드가 떠 있는 동안에는 그리지 않는다
                        on, off = (max(on, s["card"]["off"] + 0.1), off) if s["card"]["off"] < b - 1.2 else (on, s["card"]["on"])
                    if off - on > 1.0:
                        marks.append({"on": on, "off": off, "uv": [f[0], f[1], f[0] + f[2], f[1] + f[3]], "label": p["label"] if j == 0 or len(spans) == 1 else "", "side": im.get("tag", "")})
    return out, marks


# ── 카드 ──────────────────────────────────────────────────

def fit(text: str, width: float, top: int, low: int = 46, lines: int = 1) -> int:
    """칸에 들어가는 글자 크기."""
    size = width / max(units(text), 1)
    if size < low and lines > 1:
        size = width * lines * 0.88 / max(units(text), 1)
    return int(min(top, size))


def _fx(kind: str, t: float, **data) -> str:
    return 'data-fx="%s" data-t="%.3f"%s' % (kind, t, "".join(' data-%s="%s"' % (k, escape(str(v), True)) for k, v in data.items()))


def _state(item: Dict) -> str:
    return {"重点": " hot", "坏": " bad", "划掉": " out"}.get(item.get("state"), "")


ARROW = '<svg viewBox="0 0 100 100" %s><path d="M8 50 H86 M58 20 L88 50 L58 80" fill="none" stroke="#fb7299" stroke-width="13" stroke-linecap="round" stroke-linejoin="round"/></svg>'
WARN = '<svg viewBox="0 0 100 100"><path d="M50 8 L96 90 H4 Z" fill="none" stroke="#ff3d5e" stroke-width="9" stroke-linejoin="round"/><path d="M50 38 V62 M50 75 V77" stroke="#ff3d5e" stroke-width="10" stroke-linecap="round"/></svg>'
CROSS = "".join('<svg class="no" viewBox="0 0 100 100" preserveAspectRatio="none" %s><path vector-effect="non-scaling-stroke" d="{}"/></svg>'.format(d) for d in ("M14 16 L86 84", "M14 84 L86 16"))
SHAPES = {"三角": '<path d="M125 62 L185 166 L65 166 Z" fill="none" stroke="#4fd6b0" stroke-width="15" stroke-linejoin="round"/>', "圆圈": '<circle cx="125" cy="125" r="56" fill="none" stroke="#ff6b7d" stroke-width="15"/>',
          "叉": '<path d="M78 78 L172 172 M172 78 L78 172" stroke="#8fb8ff" stroke-width="16" stroke-linecap="round"/>', "方块": '<rect x="74" y="74" width="102" height="102" fill="none" stroke="#f0a0d8" stroke-width="15" stroke-linejoin="round"/>'}
ICONS = {"点赞": '<path d="M14 46 H30 V86 H14 Z M36 46 L52 12 C62 12 64 22 61 32 L58 42 H82 C89 42 91 49 89 55 L80 80 C78 85 75 86 70 86 H36 Z" fill="#fb7299"/>',
         "投币": '<circle cx="50" cy="50" r="40" fill="none" stroke="#ffc83d" stroke-width="9"/><path d="M34 34 H66 M50 34 V72 M34 48 V56 C34 60 38 62 42 62 M66 48 V56 C66 60 62 62 58 62 M34 48 H66" fill="none" stroke="#ffc83d" stroke-width="7" stroke-linecap="round"/>',
         "收藏": '<path d="M50 9 L62 37 L92 40 L69 60 L76 90 L50 74 L24 90 L31 60 L8 40 L38 37 Z" fill="#8fdcff"/>',
         "关注": '<circle cx="50" cy="50" r="42" fill="#fb7299"/><path d="M50 28 V72 M28 50 H72" stroke="#fff" stroke-width="10" stroke-linecap="round"/>'}


def _number(text: str, t: float, cls: str = "num") -> str:
    """숫자는 0 에서 올라간다. 숫자가 없으면 그냥 나타난다."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    if not m:
        return '<span class="%s" %s>%s</span>' % (cls, _fx("soft", t), escape(text))
    pre, post = text[:m.start()], text[m.end():]
    return '<span class="%s" %s>%s</span>' % (cls, _fx("count", t, v=m[0].replace(",", ""), pre=pre, post=post), escape(pre + "0" + post))


def card_body(card: Dict, on: float, times: List[float], hits: List) -> str:
    """카드 종류 → HTML. 충격·효과음이 어울리는 순간은 hits 에 (시각, 세기, 소리) 로 남긴다. stamp 는 마지막 항목 다음에 찍힌다."""
    body = _card(card, on, times, hits)
    if not card.get("stamp"):
        return body
    at = (times[-1] if times else on + 0.3) + 1.3
    hits.append((at, 0.6, "impact-bass-1"))
    return body + '<div class="stampwrap%s"><div class="big" %s>%s</div></div>' % (" over" if card["type"] in ("对比", "并列") else "", _fx("stamp", at), escape(card["stamp"]))


def _card(card: Dict, on: float, times: List[float], hits: List) -> str:
    kind, items, title, esc = card["type"], card.get("items") or [], (card.get("title") or "").strip(), escape
    head = '<h2 style="font-size:%dpx" %s>%s</h2>' % (fit(title, 1560, 74), _fx("soft", on + 0.1), esc(title)) if title and kind != "大字" else ""
    n = max(len(items), 1)
    colw = (WIDE - 48 * (n - 1)) / n
    if kind == "大字":
        hits.append((on + 0.3, 0.45, "whoosh-cinematic"))
        under = '<p class="under" %s>%s</p>' % (_fx("rise", times[0]), esc(items[0]["text"])) if items else ""
        return '<div class="huge" style="font-size:%dpx" %s>%s</div>%s' % (fit(title, 1500, 190), _fx("slam", on + 0.3), esc(title), under)
    if kind == "数字":
        size = fit("".join(i["text"] for i in items) + ("  →" if n > 1 else ""), 1400, 300)
        hits.append((times[-1], 0.5, "impact-bass-1"))
        old = '<span class="num old" %s>%s<i %s></i></span>%s' % (_fx("soft", times[0]), esc(items[0]["text"]), _fx("grow", times[1] - 0.1), ARROW % _fx("soft", times[1])) if n > 1 else ""
        return head + '<div class="figure" style="font-size:%dpx">%s%s</div>' % (size, old, _number(items[-1]["text"], times[-1]))
    if kind == "并列":
        cells = ""
        for k, (i, t) in enumerate(zip(items, times)):
            out = i.get("state") == "划掉"
            size = fit(i["text"], colw - 80, 84, 58, 2)
            extra = ""
            if out:
                extra = '<i class="ln" %s></i>' % _fx("grow", t + 0.75) + ('<em class="st" style="font-style:normal" %s>%s</em>' % (_fx("stamp", t + 1.0), esc(i["note"])) if i.get("note") else "")
                hits.append((t + 1.0, 0.45 if k == n - 1 else 0.25, "impact-bass-2" if k == n - 1 else ""))
            cells += '<div %s><div class="pane%s" style="height:100%%"><span class="ix num">%02d</span><p style="font-size:%dpx">%s</p>%s%s</div></div>' % (
                _fx("rise", t), _state(i), k + 1, size, esc(i["text"]), '<small>%s</small>' % esc(i["sub"]) if i.get("sub") else "", extra)
        return head + '<div class="row">%s</div>' % cells
    if kind == "对比":
        cells = ""
        for i, t in zip(items, times):
            x = CROSS % (_fx("tag", t + 1.0), _fx("tag", t + 1.2)) if i.get("state") == "划掉" else ""
            cells += '<div %s><div class="pane%s" style="height:100%%">%s<p style="font-size:%dpx">%s</p>%s</div></div>' % (
                _fx("rise", t), _state(i), '<small>%s</small>' % esc(i["sub"]) if i.get("sub") else "", fit(i["text"], colw - 80, 92, 72, 3), esc(i["text"]), x)
        return head + '<div class="row">%s</div>' % cells
    if kind == "时间线":
        gap = (WIDE - 420) / max(n - 1, 1)
        xs = [210 + gap * k for k in range(n)]
        w = min(gap * 0.94, 560)
        body = "".join('<div class="seg%s" style="left:%dpx;width:%dpx" %s></div>' % (" bad" if items[k].get("state") == "坏" else "", xs[k], gap, _fx("grow", times[k] + 0.2, dur=round(max(times[k + 1] - times[k] - 0.2, 0.3), 2))) for k in range(n - 1))
        for i, t, x in zip(items, times, xs):
            cls = " bad" if i.get("state") == "坏" else " hot" if i.get("state") == "重点" else ""
            body += '<div class="nd%s" style="left:%dpx" %s></div>' % (cls, x, _fx("pop", t))
            body += '<div class="nl" style="left:%dpx;width:%dpx;font-size:%dpx" %s>%s%s</div>' % (x - w / 2, w, fit(i["text"], w, 60, 46, 2), _fx("soft", t + 0.1), esc(i["text"]), "<small>%s</small>" % esc(i["sub"]) if i.get("sub") else "")
            if i.get("note"):
                body += '<div class="ns%s" style="left:%dpx;width:%dpx" %s><span>%s</span></div>' % (cls, x - w / 2, w, _fx("rise", t + 0.35), esc(i["note"]))
        hits.append((times[-1] + 0.1, 0.35, "impact-bass-1"))
        return head + '<div class="tl">%s</div>' % body
    if kind == "步骤":
        good = [(i, t) for i, t in zip(items, times) if i.get("state") != "坏"]
        bad = [(i, t) for i, t in zip(items, times) if i.get("state") == "坏"]
        wide = (WIDE - 142 * max(len(good) - 1, 0)) / max(len(good), 1)
        row = "".join((ARROW % _fx("soft", t - 0.1) if k else "") + '<div class="pane%s" %s><span class="ix num">%d</span><p style="font-size:%dpx">%s</p>%s</div>' % (
            _state(i), _fx("rise", t), k + 1, fit(i["text"], wide - 60, 76, 60, 2), esc(i["text"]), "<small>%s</small>" % esc(i["sub"]) if i.get("sub") else "") for k, (i, t) in enumerate(good))
        low = "".join('<div class="pane bad" %s>%s<p style="font-size:54px">%s%s</p></div>' % (_fx("pop", t), WARN, esc(i["text"]), " · " + esc(i["sub"]) if i.get("sub") else "") for i, t in bad)
        if bad:
            hits.append((bad[0][1] + 0.1, 0.5, "impact-bass-2"))
        return head + '<div class="flow">%s</div>' % row + ('<div class="warns">%s</div>' % low if bad else "")
    if kind == "按键":
        cells = ""
        for i, t in zip(items, times):
            face = SHAPES.get(i["text"]) or '<text x="125" y="%d" text-anchor="middle" font-size="%d" fill="#ffc83d" font-family="Oswald, PF, sans-serif" font-weight="700">%s</text>' % (
                125 + fit(i["text"], 170, 130, 1) * 0.36, fit(i["text"], 170, 130, 1), esc(i["text"]))
            cells += '<div class="key" %s><svg viewBox="0 0 250 250"><circle cx="125" cy="125" r="112" fill="#10151c" stroke="#fff" stroke-width="7"/>%s</svg><p>%s</p></div>' % (_fx("rise", t), face, esc(i.get("sub") or ""))
            hits.append((t + 0.1, 0, "key-press"))
        return head + '<div class="keys">%s</div>' % cells
    if kind == "进度":
        now, goal = [float(re.search(r"\d[\d,]*(?:\.\d+)?", i["text"])[0].replace(",", "")) for i in items]
        figure = [re.search(r"[$¥￥]?\s?\d[\d,]*(?:\.\d+)?\s?[%万亿]?", i["text"])[0].strip() for i in items]  # '目标 $15,000' → 숫자와 이름을 나눈다
        named = [i.get("sub") or i["text"].replace(n, "").strip(" ：:") for i, n in zip(items, figure)]
        share = min(max(now / goal, 0.02), 1) if goal else 1
        hits.append((times[0] + 0.1, 0, "pop"))
        return head + '<div class="goal"><div class="lab num"><span>%s%s</span><span %s><small>%s</small>%s</span></div><div class="bar"><div class="fill" style="width:%.1f%%" %s></div></div></div>' % (
            "<small>%s</small>" % esc(named[0]) if named[0] else "", _number(figure[0], times[0]), _fx("soft", times[1]), esc(named[1] or "目标"), esc(figure[1]), share * 100, _fx("grow", times[0], dur=1.1))
    if kind == "算式":
        size = fit(" ".join(i["text"] for i in items), WIDE - 260, 170)
        hits.append((times[-1], 0.5, "impact-bass-1"))
        return head + '<div class="sum num" style="font-size:%dpx">%s</div>' % (size, "".join('<span class="%s" %s>%s</span>' % (
            "op" if not re.search(r"[\w一-鿿]", i["text"]) else "hot" if i.get("state") == "重点" else "", _fx("slam" if k == n - 1 else "pop", t), esc(i["text"])) for k, (i, t) in enumerate(zip(items, times))))
    if kind == "占比":
        cells = ""
        for i, t in zip(items, times):
            part = float(re.search(r"\d+(?:\.\d+)?", i["sub"])[0])
            cells += '<div class="%s" style="flex:%s 1 0" %s><b class="num">%s</b><span style="font-size:46px">%s</span></div>' % (_state(i).strip(), part, _fx("grow", t, dur=0.5), esc(i["sub"]), esc(i["text"]))
        return head + '<div class="parts">%s</div>' % cells
    if kind == "二选一":
        hits.append((times[0], 0, "pop"))
        return head + '<div class="ask">%s</div>' % "".join('<div style="font-size:%dpx" %s>%s</div>' % (fit(i["text"], 700, 118, 70, 2), _fx("rise", t), esc(i["text"])) for i, t in zip(items, times))
    hits.append((times[0], 0, "sparkle"))
    return head + '<div class="acts">%s</div>' % "".join('<div %s><svg viewBox="0 0 100 100">%s</svg>%s</div>' % (_fx("pop", t), ICONS[i["text"]], esc(i["text"])) for i, t in zip(items, times))


# ── 자막 ──────────────────────────────────────────────────

def _same(clause: str, card: Dict) -> bool:
    """카드가 이미 크게 보여 주는 말이면 자막을 겹쳐 쓰지 않는다."""
    return _share(clause, "".join([card.get("title") or "", card.get("stamp") or ""] + [str(i.get(k) or "") for i in card.get("items") or [] for k in ("text", "sub", "note")])) >= 0.75


def captions(scenes: List[Dict], length: float) -> List[Tuple[float, float, str]]:
    rows: List[Tuple[float, float, str, bool]] = []
    for s in scenes:
        for c, a, b in s["clock"].parts:
            over = bool(s["card"]) and s["card"]["on"] < b and s["card"]["off"] > a + 0.2 and _same(c["show"], s["d"]["card"])
            text = escape(c["show"], False)
            for k in s["d"]["keywords"]:
                text = text.replace(escape(k, False), "<b>%s</b>" % escape(k, False), 1)
            rows.append((a, b, text, over))
    out = []
    for k, (a, b, text, over) in enumerate(rows):
        if not over:
            nxt = rows[k + 1][0] if k + 1 < len(rows) else length - 0.8
            out.append((a, max(min(b + 0.45, nxt - 0.04), a + 0.3), text))
    return out


def choose_sounds(events: List[Tuple[float, float, str]], length: float) -> List[Tuple[float, str]]:
    """효과음은 조금만: 센 순간부터 고르고, 서로 SOUND_GAP 초 넘게 띄운다."""
    out: List[Tuple[float, str]] = []
    for t, _, name in sorted((e for e in events if e[2]), key=lambda e: (-e[1], e[0])):
        close = [x for x in out if abs(x[0] - t) < SOUND_GAP]
        if name == "key-press" and close and all(x[1] == "key-press" for x in close):
            out.append((t, name))  # 연달아 누르는 단추는 한 묶음
        elif not close and len(out) < length / SOUND_EVERY:
            out.append((t, name))
    return sorted(out)


# ── 한 폴더로 묶기 ────────────────────────────────────────

# 배경 음악. 2026-12-15 사용자: 成片 전에 창작자가 고른다. 모두 Kevin MacLeod (incompetech.com), CC BY 4.0 이라 영상과 简介 에 곡 이름을 적는다.
# 파일은 FILM_ASSETS/music/<id>.mp3 (저장소에 올리지 않는다). 사이트 목록은 src/lib/films.ts 의 MUSIC, DB 는 007_film_music.sql 과 같다.
# (곡 이름, 쓸 수 있는 길이 초, 소리 크기 LUFS). 크기가 다른 곡도 Crypto 를 0.24 로 틀 때와 같은 크기로 들리게 맞춘다
MUSIC = {"crypto": ("Crypto", 203.6, -17.6), "volatile": ("Volatile Reaction", 164.9, -7.9), "heroic": ("Heroic Age", 97.0, -12.1),
         "investigations": ("Investigations", 93.1, -18.7), "sneaky": ("Sneaky Snitch", 136.2, -17.5), "pixelland": ("Pixelland", 233.3, -17.4),
         "wallpaper": ("Wallpaper", 219.6, -11.2), "darkest": ("Darkest Child", 238.2, -12.6)}
MUSIC_DEFAULT, MUSIC_VOLUME = "crypto", 0.24


def music_of(music: str) -> str:
    return music if music in MUSIC else MUSIC_DEFAULT


def music_volume(music: str) -> float:
    return round(min(0.4, MUSIC_VOLUME * 10 ** ((MUSIC[MUSIC_DEFAULT][2] - MUSIC[music_of(music)][2]) / 20)), 3)


def music_credit(music: str) -> str:
    return "“%s” Kevin MacLeod (incompetech.com)" % MUSIC[music_of(music)][0]


# 화면 스타일. 2026-12-16 사용자: 成片 전에 창작자가 고른다. 카드의 내용과 자리는 같고 겉모습만 바뀐다(연출을 다시 묻지 않는다).
# neon 은 film/style.css 그대로, 나머지는 film/styles/<id>.css 를 그 뒤에 덧붙인다. 사이트 목록은 src/lib/films.ts 의 STYLES, DB 는 015_film_style.sql 과 같다
STYLES = ("neon", "clean", "variety")
STYLE_DEFAULT = "neon"


def style_of(style: str) -> str:
    return style if style in STYLES else STYLE_DEFAULT


def css(style: str = STYLE_DEFAULT) -> str:
    style, base = style_of(style), (RUNTIME / "style.css").read_text(encoding="utf-8")
    return base if style == STYLE_DEFAULT else base + (RUNTIME / "styles" / (style + ".css")).read_text(encoding="utf-8")


VOLUME = {"impact-bass-1": (2.0, .34), "impact-bass-2": (1.8, .3), "whoosh-cinematic": (2.2, .22), "key-press": (.3, .5), "pop": (.7, .4), "sparkle": (1.6, .22)}


def build(plan: Dict, material: Dict, img_dir: Path, direction: List[Dict], rows: List[Dict], folder: Path, music: str = MUSIC_DEFAULT, style: str = STYLE_DEFAULT) -> Dict:
    """프로젝트 폴더를 만들고 요약을 돌려준다."""
    music, style = music_of(music), style_of(style)
    music_len = MUSIC[music][1]
    if folder.exists():
        shutil.rmtree(folder)
    (folder / "img").mkdir(parents=True)
    (folder / "a").mkdir()
    picks = {s["no"]: {p["image"]: p for p in s["picks"]} for s in material["shots"]}
    info = {i["id"]: i for i in material["images"]}
    clips = material.get("clips") or []
    made: Dict[str, Dict] = {}
    images: Dict[Tuple[int, str], Dict] = {}
    for d in direction:
        for p in d["pictures"]:
            pick = picks[d["no"]][p["image"]]
            focus, mark = p.get("focus") or pick["focus"], pick.get("mark") or "无"
            key = json.dumps([p["image"], focus, mark])
            if key not in made:
                name = "%s_%d.jpg" % (p["image"], len(made))
                made[key] = dict(prepare(img_dir / info[p["image"]]["file"], focus, mark, folder / "img" / name), file=name,
                                 site=re.sub(r"^www\.", "", info[p["image"]]["page_url"].split("/")[2]))
            images[(d["no"], p["image"])] = made[key]
    for c in clips:
        images[(c["shot"], c["id"])] = {"file": c["id"], "focus": [0, 0, 1, 1], "zmax": 1.2, "site": c["by"], "clip": c}
    if not images:  # 그림을 하나도 못 찾아도 카드만으로 만든다
        back = Image.linear_gradient("L").resize((1920, 1080)).convert("RGB").point([v // 14 + 4 for v in range(256)] + [v // 7 + 10 for v in range(256)] + [v // 4 + 18 for v in range(256)])
        back.save(folder / "img" / "back.jpg", quality=92)
        images[(0, "")] = {"file": "back.jpg", "focus": [0, 0, 1, 1], "zmax": 1.5, "site": ""}
    scenes, length = timeline(plan["shots"], direction, rows)
    with_clips(scenes, clips)
    cut_list, marks = cuts(scenes, picks, images)
    for k, c in enumerate(cut_list):  # 장면 길이가 정해진 뒤에 녹화를 그만큼만 푼다
        if c.get("clip"):
            end = cut_list[k + 1]["s"] if k + 1 < len(cut_list) else length
            c["img"] = "%s_%d" % (c["img"], k)
            c["n"] = prepare_clip(img_dir.parent / c["clip"]["file"], c["clip"], end - c["s"], folder / "img" / c["img"])
    r = lambda v: "%.3f" % v  # noqa: E731
    body: List[str] = []
    events: List[Tuple[float, float, str]] = []
    for s in scenes:
        no, card = s["no"], s["card"]
        if s["d"]["mood"] == "警报":
            body.append('<div id="al%d" class="clip alarm" data-start="%s" data-duration="%s" data-track-index="3" data-out="%s" %s></div>' % (
                no, r(s["start"]), r(s["end"] - s["start"]), r(s["end"]), _fx("pulse", s["start"] + 0.3, n=min(max(int((s["end"] - s["start"] - 0.6) / 0.5) // 2 * 2 - 1, 1), 5))))
        if s["d"]["section"] and s["start"] > 1:
            events.append((s["start"] - 0.1, 0.3, "whoosh-cinematic"))
        if s["d"]["mood"] == "火":
            events.append((s["start"] - 0.05, 0.55, "whoosh-cinematic"))
        if card:
            c, hits = s["d"]["card"], []
            inner = card_body(c, card["on"], card["times"], hits)
            events += hits
            live = next((x for x in reversed(cut_list) if x["s"] <= card["on"] + 0.3), {}).get("clip")  # 뒤가 녹화면 덜 어둡게 해서 움직임이 보이게 한다
            body.append('<div id="c%d" class="clip%s" data-start="%s" data-duration="%s" data-track-index="4" data-out="%s"><div class="veil" %s></div><div class="box" data-drift="%s,%s">%s</div></div>' % (
                no, (" cover" if CARDS[c["type"]][3] else "") + (" live" if live else ""), r(card["on"]), r(card["off"] - card["on"]), r(card["off"]), _fx("veil", card["on"]), r(card["on"]), r(card["off"]), inner))
    for k, m in enumerate(marks):
        body.append('<div id="m%d" class="clip" data-start="%s" data-duration="%s" data-track-index="5"><div class="trk" data-uv="%s"><div class="brk" %s><i></i><i></i><i></i><i></i></div>%s</div></div>' % (
            k, r(m["on"]), r(m["off"] - m["on"]), ",".join("%.4f" % v for v in m["uv"]), _fx("frame", m["on"] + 0.05), '<div class="at %s"><div class="tag" %s>%s</div></div>' % (m["side"], _fx("tag", m["on"] + 0.2), escape(m["label"])) if m["label"] else ""))
    for k, (a, b, text) in enumerate(captions(scenes, length)):
        size = fit(re.sub("<.+?>", "", text), 1640, 60, 1)
        body.append('<div id="cap%d" class="clip cap" data-start="%s" data-duration="%s" data-track-index="6"><p style="font-size:%dpx">%s</p></div>' % (k, r(a), r(b - a), size, text))
    for k, c in enumerate(cut_list):
        end = cut_list[k + 1]["s"] if k + 1 < len(cut_list) else length
        body.append('<div id="cr%d" class="clip credit" data-start="%s" data-duration="%s" data-track-index="7">%s</div>' % (k, r(c["s"]), r(end - c["s"]), escape(" · ".join(([("录像 " if c.get("clip") else "图源 ") + c["site"]] if c["site"] else []) + ["AI 配音"]))))
    body.append('<div id="music" class="clip credit low" data-start="%s" data-duration="5.5" data-track-index="8">音乐 %s CC BY 4.0</div>' % (r(length - 6), escape(music_credit(music))))
    audio = []
    for k, v in enumerate(v for s in scenes for v in s["voice"]):
        shutil.copy(v["file"], folder / "a" / ("v%d.wav" % k))
        audio.append('<audio id="v%d" src="a/v%d.wav" data-start="%s" data-duration="%s" data-volume="1" data-track-index="10"></audio>' % (k, k, r(v["at"]), r(v["length"])))
    sounds = choose_sounds(events, length)
    for k, (t, name) in enumerate(sounds):
        long, vol = VOLUME[name]
        audio.append('<audio id="fx%d" src="a/%s.mp3" data-start="%s" data-duration="%s" data-volume="%s" data-track-index="%d"></audio>' % (k, name, r(max(t, 0)), min(long, round(length - t, 2)), vol, 20 + k % 2))
        shutil.copy(config.FILM_ASSETS / "sounds" / (name + ".mp3"), folder / "a" / (name + ".mp3"))
    shutil.copy(config.FILM_ASSETS / "music" / (music + ".mp3"), folder / "a" / "music.mp3")
    shutil.copy(config.FILM_ASSETS / "gsap.min.js", folder / "a" / "gsap.min.js")
    skip, at, k = max(min(30.0, music_len - length), 0.0), 0.0, 0
    while at < length - 0.5:  # 음악보다 긴 영상은 이어서 다시 튼다
        take = min(music_len - skip, length - at)
        audio.append('<audio id="bgm%d" src="a/music.mp3" data-start="%s" data-duration="%s" data-media-start="%s" data-volume="%s" data-fade-in="0.4" data-fade-out="1.2" data-track-index="%d"></audio>' % (k, r(at), r(take), r(skip), music_volume(music), 11 + k % 2))
        at, skip, k = at + take, 0.0, k + 1
    film = {"D": length, "cuts": [{k: v for k, v in c.items() if k not in ("zmax", "site", "clip")} for c in cut_list], "hits": [[round(t, 3), w] for t, w, _ in sorted(events) if w >= 0.35]}
    html = """<!doctype html>
<html lang="zh"><head><meta charset="UTF-8" /><meta name="viewport" content="width=1920, height=1080" /><script src="a/gsap.min.js"></script>
<style>
%s</style></head><body>
<div id="root" data-composition-id="main" data-start="0" data-duration="%s" data-width="1920" data-height="1080" data-fps="30">
<canvas id="gl" width="1920" height="1080"></canvas><canvas id="em" width="1920" height="1080"></canvas><div id="shade"></div>
%s
<div id="scan"></div><div id="blk"></div>
%s
</div>
<script>const FILM = %s;
%s</script></body></html>
""" % (css(style), r(length), "\n".join(body), "\n".join(audio), json.dumps(film, ensure_ascii=False).replace("</", "<\\/"), (RUNTIME / "runtime.js").read_text(encoding="utf-8"))
    (folder / "index.html").write_text(html, encoding="utf-8")
    (folder / "package.json").write_text('{"name": "film", "private": true, "type": "module"}\n', encoding="utf-8")
    (folder / "meta.json").write_text(json.dumps({"id": "film", "name": "film"}), encoding="utf-8")
    return {"length": length, "music": music, "style": style, "cuts": cut_list, "marks": len(marks), "cards": [s["d"]["card"]["type"] for s in scenes], "sounds": sounds,
            "lines": [[round(a, 2), round(b, 2), c["show"]] for s in scenes for c, a, b in s["clock"].parts],
            "shots": [{"no": s["no"], "start": round(s["start"], 2), "end": round(s["end"], 2)} for s in scenes]}
