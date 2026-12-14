"""自动成片: 대사 → 읽는 말 → 배음 파일 → 각 조각이 들리는 시각.

- 화면에 나오는 글은 승인된 대사 그대로이고, 읽는 말만 숫자를 중국어로 바꾼다($5,000 → 五千美元).
- 배음은 이 컴퓨터의 별도 환경(VoxCPM2, scripts/film_tts.py)이 만든다. 비용 없음.
- 시각은 파일의 길이와 쉬는 자리로 계산한다. 목소리를 바꾸면 전부 다시 계산된다.
"""
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Tuple

from .. import config
from . import film_proc

PAUSE, STOP = "，：、；", "。！？"
SHORT, LONG = 9, 34  # 한 번에 읽는 말은 LONG 까지 붙이고, 넘으면 나누되 SHORT 보다 짧은 조각은 만들지 않는다(짧은 조각은 다른 사람 목소리처럼 들린다)
HALF = {",": "，", ":": "：", ";": "；", "?": "？", "!": "！"}
READING = "v2"  # 읽는 방식이 바뀌면 올린다. 예전 방식으로 만든 파일을 다시 쓰지 않게 한다
DIGITS = "零一二三四五六七八九"
UNITS = [(10 ** 8, "亿"), (10 ** 4, "万")]


# ── 숫자 읽기 ─────────────────────────────────────────────

def _small(n: int) -> str:
    """0–9999"""
    out, zero = "", False
    for unit, name in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, unit)
        if d:
            out += ("零" if zero else "") + DIGITS[d] + name
            zero = False
        elif out:
            zero = True
    return out or DIGITS[0]


def say_int(n: int) -> str:
    out = ""
    for unit, name in UNITS:
        if n >= unit:
            head, n = divmod(n, unit)
            out += say_int(head) + name
            if 0 < n < unit // 10:
                out += "零"
    if n or not out:
        out += _small(n)
    return out[1:] if out.startswith("一十") else out


def say_number(text: str) -> str:
    whole, _, part = text.replace(",", "").partition(".")
    return say_int(int(whole)) + ("点" + "".join(DIGITS[int(d)] for d in part) if part else "")


def speak(text: str) -> str:
    """화면 글 → 읽는 말. 영문자에 붙은 숫자(GTA6, F1)는 그대로 둔다."""
    num = r"\d+(?:,\d{3})*(?:\.\d+)?"
    text = re.sub(r"[《》“”「」*【】]", " ", text)
    text = re.sub(r"[?!](?=\s*[^\s，。？！])", " ", text)  # 제목 안의 물음표에서 쉬지 않게
    text = re.sub(r"(\d{4})(?=年)", lambda m: "".join(DIGITS[int(d)] for d in m[1]), text)
    text = re.sub(r"\$\s?(%s)(\s?[万亿])?" % num, lambda m: say_number(m[1]) + (m[2] or "").strip() + "美元", text)
    text = re.sub(r"[¥￥]\s?(%s)(\s?[万亿])?" % num, lambda m: say_number(m[1]) + (m[2] or "").strip() + "元", text)
    text = re.sub(r"(%s)\s?%%(?=几率|概率)" % num, r"\1%的", text)  # '百分之十几率' 는 '십몇' 으로 들린다
    text = re.sub(r"(%s)\s?%%" % num, lambda m: "百分之" + say_number(m[1]), text)
    for sign, word in (("×", "乘"), ("+", "加"), ("=", "等于"), ("→", "，"), ("/", "或")):
        text = re.sub(r"\s*%s\s*" % re.escape(sign), word, text)
    text = re.sub(r"(?<![A-Za-z\d.])(%s)(?![A-Za-z\d])" % num, lambda m: say_number(m[1]), text)
    text = re.sub(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff])", "", text)
    return re.sub(r"\s+", " ", text).strip()


# ── 나누기 ────────────────────────────────────────────────

def weight(text: str) -> float:
    """읽는 데 걸리는 길이의 어림: 한자 1, 영어 낱말 1.6"""
    return len(re.findall(r"[一-鿿]", text)) + 1.6 * len(re.findall(r"[A-Za-z]+", text)) + 0.3


def full(line: str) -> str:
    """영어식 문장 부호를 중국어 부호로(글자 수는 그대로). 숫자 안의 것(1,000 / 3:30)과 영어 제목 안의 물음표는 둔다."""
    return re.sub(r"(?<!\d)[,:]|[,:](?!\d)|;|(?<![A-Za-z])[?!]|[?!](?=\s*$)", lambda m: HALF[m[0]], line)


def clauses(line: str) -> List[Dict]:
    """대사 → 조각 [{show, at, end}] (at = 대사 안의 위치, end = 읽을 때의 끝 부호). '怎么取：' 처럼 쌍점으로 끝나면 한 문장으로 읽는다."""
    out, line = [], full(line)
    for m in re.finditer(r"[^%s%s]+" % (PAUSE, STOP), line):
        show, tail = m[0].strip(), line[m.end():m.end() + 1]
        if show.strip("《》“”「」 "):
            end = tail if tail and tail in STOP else ("？" if re.search("怎么|什么|为何|哪|吗|干嘛", show) else "。") if tail == "：" else "，"
            nth = tail == "、" and re.fullmatch("[一二三四五六七八九十]{1,2}", show) and (not out or out[-1]["end"] in STOP)  # '四、' 만 읽으면 너무 짧다 → '第四'
            out.append({"show": show, "at": m.start() + m[0].index(show), "end": end, "say": ("第" if nth else "") + speak(show)})
    return out


def _len(part: List[Dict]) -> float:
    return sum(weight(c["say"]) for c in part)


def _halves(part: List[Dict]) -> List[List[Dict]]:
    """너무 긴 말은 문장 끝이나 쉼표에서 나눈다. 양쪽 길이가 비슷한 곳을 고르고, 짧은 조각이 남으면 나누지 않는다."""
    ways = [k for k in range(1, len(part)) if min(_len(part[:k]), _len(part[k:])) >= SHORT]
    if _len(part) <= LONG or not ways:
        return [part]
    k = min(ways, key=lambda i: abs(_len(part[:i]) - _len(part[i:])) - (14 if part[i - 1]["end"] in STOP else 0))
    return _halves(part[:k]) + _halves(part[k:])


def sentences(line: str) -> List[List[Dict]]:
    """한 번에 읽는 말로 묶는다. 한 镜头 의 말은 되도록 이어서 읽는다."""
    part = clauses(line)
    return _halves(part) if part else []


def script(shots: List[Dict]) -> List[Dict]:
    """镜头 → 읽을 말의 목록 [{shot, say, parts}]. 파일 이름은 읽는 말로 정해, 대사가 같으면 다시 만들지 않는다."""
    rows = []
    for s in shots:
        for part in sentences(s["line_zh"]):
            say = re.sub("，$", "。", "".join(c["say"] + c["end"] for c in part))
            rows.append({"shot": s["no"], "say": say, "parts": part, "id": hashlib.sha1((READING + say).encode()).hexdigest()[:12]})
    return rows


# ── 배음 파일과 시각 ─────────────────────────────────────

def make(rows: List[Dict], voice: str) -> Path:
    """없는 파일만 만든다. 배음 폴더를 돌려준다."""
    folder = config.FILM_VOICE_DIR / voice
    folder.mkdir(parents=True, exist_ok=True)
    todo = [{"id": r["id"], "say": r["say"]} for r in rows if not (folder / (r["id"] + ".wav")).exists()]
    if todo:
        ref = config.FILM_ASSETS / "voices" / (voice + ".wav")
        if not ref.exists():
            raise FileNotFoundError("没有这个声音：%s" % voice)
        film_proc.run([str(config.FILM_TTS_PYTHON), str(config.ROOT_DIR / "scripts" / "film_tts.py"), str(ref), str(folder)],
                      input=json.dumps(todo, ensure_ascii=False), env=config.film_env())
    return folder


def duration(f: Path) -> float:
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)]))


def silences(f: Path) -> List[Tuple[float, float]]:
    s = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(f), "-af", "silencedetect=n=-36dB:d=0.07", "-f", "null", "-"], capture_output=True, text=True).stderr
    return [(float(a), float(b)) for a, b in zip(re.findall(r"silence_start: ([\d.]+)", s), re.findall(r"silence_end: ([\d.]+)", s))]


def split_times(weights: List[float], length: float, quiet: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """조각마다 (시작, 끝). 글자 수로 어림한 자리에서 가장 가까운 쉼에 붙인다."""
    quiet = [q for q in quiet if 0.05 < q[0] < length - 0.15]
    total, acc, cuts = sum(weights), 0.0, []
    for w in weights[:-1]:
        acc += w
        guess = length * acc / total
        near = min((q for q in quiet if not cuts or q[0] > cuts[-1][1]), key=lambda q: abs((q[0] + q[1]) / 2 - guess) - (q[1] - q[0]) * 1.5, default=None)
        cuts.append(near if near and abs((near[0] + near[1]) / 2 - guess) < 0.75 else (guess, guess))
    return list(zip([0.0] + [c[1] for c in cuts], [c[0] for c in cuts] + [length]))


def measure(rows: List[Dict], folder: Path) -> List[Dict]:
    """파일마다 길이와 조각의 시각을 붙인다."""
    for r in rows:
        f = folder / (r["id"] + ".wav")
        r["file"], r["length"] = str(f), duration(f)
        r["times"] = split_times([weight(c["say"]) for c in r["parts"]], r["length"], silences(f))
    return rows
