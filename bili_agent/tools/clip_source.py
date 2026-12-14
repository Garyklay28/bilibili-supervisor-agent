"""YouTube 의 자유 이용(CC BY) 녹화: 찾기 → 작은 미리보기로 훑어보기 → 고른 몇 초만 받기. yt-dlp 와 ffmpeg 를 쓴다.

- 올린 사람이 **CC BY(재사용 허용)** 로 표시한 것만 쓴다. 검색 거름과 영상 정보에서 두 번 확인한다.
- 로그인·나이 확인이 필요한 영상은 건너뛰고, 자동 접속을 막으면(Blocked) 그날은 그만둔다. 쿠키를 쓰거나 우회하지 않는다.
- 소리는 받지 않는다. 영상 전체를 받지 않는다.
"""
import io
import json
import re
import shutil
import time
import urllib.request
from math import log
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import quote, urlparse

from PIL import Image, ImageDraw, ImageFont, ImageStat

from . import film_proc

LICENSE = "Creative Commons Attribution"
SHORTEST, LONGEST = 40, 4200          # 초. 너무 긴 생방송은 미리보기가 많아 보기 어렵다
TILE, COLS, ROWS = (256, 144), 6, 8   # 한 장에 48칸
MOST_TILES = 240                      # 한 영상에서 보여 주는 칸 수. 넘으면 건너뛰며 고른다
HOSTS = ("googlevideo.com", "ytimg.com")
_BLOCK = re.compile(r"not a bot|HTTP Error 429|Too Many Requests|HTTP Error 403", re.I)


class Blocked(RuntimeError):
    """사이트가 자동 접속을 막았다. 더 시도하지 않는다."""


class Unusable(RuntimeError):
    """이 영상은 쓸 수 없다(라이선스·나이 제한·화면 비율 등)."""


def ready() -> bool:
    return shutil.which("yt-dlp") is not None


def _yt(*args: str) -> Dict:
    try:
        return json.loads(film_proc.run(["yt-dlp", "-q", "--no-warnings", "--no-playlist", "--socket-timeout", "20", "--skip-download", "-J", *args], want_out=True, limit=120))
    except RuntimeError as exc:
        if isinstance(exc, film_proc.Stopped):
            raise
        raise (Blocked if _BLOCK.search(str(exc)) else Unusable)(str(exc)[-200:]) from None


def _own(url: str) -> str:
    u = urlparse(url)
    if u.scheme != "https" or not (u.hostname or "").endswith(HOSTS):
        raise Unusable("모르는 주소")
    return url


class YouTube:
    gap = 1.5  # 요청 사이의 간격(초)

    def search(self, query: str) -> List[Dict]:
        """자유 이용 표시가 있는 영상만. 생방송 기록과 너무 짧거나 긴 것은 뺀다."""
        time.sleep(self.gap)
        got = _yt("--flat-playlist", "--playlist-end", "20", "--yes-playlist", "https://www.youtube.com/results?search_query=%s&sp=EgIwAQ%%3D%%3D" % quote(query))
        return [{"id": e["id"], "title": e.get("title") or "", "channel": e.get("channel") or "", "minutes": round(e["duration"] / 60, 1), "views": e.get("view_count") or 0}
                for e in got.get("entries") or [] if re.fullmatch(r"[\w-]{11}", str(e.get("id"))) and SHORTEST <= (e.get("duration") or 0) <= LONGEST and not e.get("live_status")]

    def look(self, vid: str) -> Dict:
        """영상 정보와 받을 주소. 쓸 수 없으면 Unusable."""
        time.sleep(self.gap)
        d = _yt("https://www.youtube.com/watch?v=" + vid)
        if not str(d.get("license") or "").startswith(LICENSE):
            raise Unusable("没有标明可以转用")
        if d.get("age_limit"):
            raise Unusable("有年龄限制")
        videos = [f for f in d["formats"] if f.get("protocol") == "https" and str(f.get("vcodec")).startswith("avc1") and f.get("height")]
        boards = [f for f in d["formats"] if str(f.get("format_id")).startswith("sb") and (f.get("width") or 0) >= 160 and f.get("fragments")]
        best = max(videos, key=lambda f: f["height"], default=None)
        if not best or best["height"] < 720:
            raise Unusable("画面不够清楚")
        if abs(best["width"] / best["height"] - 16 / 9) > 0.03:
            raise Unusable("不是 16:9 的画面")
        if not boards:
            raise Unusable("没有预览图")
        return {"id": vid, "url": "https://www.youtube.com/watch?v=" + vid, "title": d.get("title") or "", "channel": d.get("channel") or d.get("uploader") or "", "seconds": float(d["duration"]),
                "videos": videos, "board": max(boards, key=lambda f: f["width"])}

    def tiles(self, video: Dict) -> List[Tuple[float, Image.Image]]:
        """(초, 작은 화면) 의 목록. 보통 10초에 하나."""
        b, out = video["board"], []
        count = max(int(round(video["seconds"] * b["fps"])), 1)
        for part in b["fragments"]:
            req = urllib.request.Request(_own(part["url"]), headers=b.get("http_headers") or {})
            with urllib.request.urlopen(req, timeout=30) as r:
                im = Image.open(io.BytesIO(r.read(8_000_000))).convert("RGB")
            for y in range(im.height // b["height"]):
                for x in range(im.width // b["width"]):
                    if len(out) < count:
                        box = (x * b["width"], y * b["height"], (x + 1) * b["width"], (y + 1) * b["height"])
                        out.append((len(out) / b["fps"], im.crop(box).resize(TILE)))
        return out[::-(-len(out) // MOST_TILES) or 1]

    def fetch(self, video: Dict, at: float, length: float, height: int, out: Path) -> Path:
        """at 초부터 length 초만 받는다(소리 없음). 다시 인코딩하므로 시작이 정확하다."""
        f = max((f for f in video["videos"] if f["height"] <= height), key=lambda f: f["height"], default=min(video["videos"], key=lambda f: f["height"]))
        agent = (f.get("http_headers") or {}).get("User-Agent") or "Mozilla/5.0"
        try:
            film_proc.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-rw_timeout", "30000000", "-user_agent", agent, "-ss", "%.3f" % max(at, 0), "-t", "%.3f" % length, "-i", _own(f["url"]), "-an",
                           "-c:v", "libx264", "-preset", "veryfast", "-crf", "17" if height > 720 else "25", "-pix_fmt", "yuv420p", str(out)], limit=240)
        except RuntimeError as exc:
            if not isinstance(exc, film_proc.Stopped) and re.search(r"\b(403|429)\b", str(exc)):
                raise Blocked(str(exc)[-200:]) from None
            raise
        return out


# ── 보여 줄 표 ───────────────────────────────────────────

def lift(im: Image.Image) -> Image.Image:
    """밤 장면은 작은 칸에서 알아볼 수 없다. 어두우면 밝혀서 보여 준다."""
    mean = ImageStat.Stat(im.convert("L")).mean[0] / 255
    gamma = min(max(log(max(mean, 0.02)) / log(0.33), 1), 2.2)
    return im if gamma == 1 else im.point([round(255 * (v / 255) ** (1 / gamma)) for v in range(256)] * 3)


def clock(sec: float) -> str:
    return "%d:%02d" % (int(sec) // 60, int(sec) % 60)


def sheets(tiles: List[Tuple[str, Image.Image]]) -> List[bytes]:
    """이름표가 붙은 작은 화면들을 한 장에 48칸씩 모은다(JPEG)."""
    font, out = ImageFont.load_default(17), []
    for k in range(0, len(tiles), COLS * ROWS):
        part = tiles[k:k + COLS * ROWS]
        sh = Image.new("RGB", (COLS * TILE[0], -(-len(part) // COLS) * TILE[1]))
        d = ImageDraw.Draw(sh)
        for i, (name, im) in enumerate(part):
            x, y = i % COLS * TILE[0], i // COLS * TILE[1]
            sh.paste(lift(im), (x, y))
            d.rectangle((x, y, x + d.textlength(name, font) + 8, y + 21), fill="black")
            d.text((x + 4, y + 1), name, font=font, fill="yellow")
        buf = io.BytesIO()
        sh.save(buf, "JPEG", quality=82)
        out.append(buf.getvalue())
    return out


def seconds_of(file: Path) -> List[Image.Image]:
    """1초에 한 장씩."""
    folder = file.with_suffix("")
    folder.mkdir(exist_ok=True)
    film_proc.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(file), "-vf", "fps=1:round=up,scale=%d:%d" % TILE, "-q:v", "4", str(folder / "%03d.jpg")])
    ims = [Image.open(f).convert("RGB") for f in sorted(folder.glob("*.jpg"))]
    shutil.rmtree(folder)
    return ims


def bars(file: Path) -> Tuple[float, float]:
    """위아래 검은 띠의 비율(컷신). 여러 순간에서 모두 검은 줄만 센다."""
    ims = [im.convert("L").resize((64, 144)) for im in seconds_of(file)] or [Image.new("L", (64, 144), 255)]
    dark = [all(im.crop((0, y, 64, y + 1)).getextrema()[1] < 26 for im in ims) for y in range(144)]
    top = next((i for i, v in enumerate(dark) if not v), 0)
    low = next((i for i, v in enumerate(reversed(dark)) if not v), 0)
    return (top / 144, low / 144) if top <= 30 and low <= 30 else (0.0, 0.0)  # 그냥 어두운 화면은 띠로 보지 않는다
