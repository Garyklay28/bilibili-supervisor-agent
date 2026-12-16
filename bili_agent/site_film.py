"""B站 웹사이트 작업자의 자동 영상 줄: create_film 으로 들어온 작업을 이 컴퓨터가 완성본으로 만들어 올린다.

  claim_film → 그림 찾기(Claude) → 배음(이 컴퓨터) → 연출(Claude 1회) → 렌더(이 컴퓨터) → 올리기 → finish_film

- 기획안 작업과 동시에 돈다. 영상끼리는 한 편씩 차례로 만든다(배음·렌더가 이 컴퓨터를 많이 쓴다).
- 그림과 연출은 outputs/site_film/<기획안>/ 에 남긴다. 목소리·음악·화면 스타일만 바꾸거나 뒤에서 실패해 다시 만들 때는 Claude 를 부르지 않는다.
- 사이트에는 SITE_FILM_MB 로 줄인 파일을 올리고(무료 플랜 50MB 제한), 원본은 이 컴퓨터에 둔다.
- 보관 기간이 지난 파일은 여기서 지운다. 언제까지인지는 DB(app_settings.film_keep_days)가 정한다.
"""
import hashlib
import json
import re
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import config, film_maker
from .agents.loop import LLM, usage_with_cost
from .agents.workers import w9_material, w11_clips
from .contracts import BiliTask
from .site_worker import POLL_S, Beat, SiteDB, finish
from .tools import film_page, film_proc
from .tools.alias_store import AliasStore
from .workspace import Workspace

UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SWEEP_S = 3600


class NoPictures(RuntimeError):
    pass


class FilmBeat(Beat):
    """지금 단계와 비용. 배음은 만들어진 파일을 세어 몇 마디째인지도 알린다."""

    def __init__(self, db: SiteDB, run: int, ws: Workspace):
        super().__init__()
        self.db, self.run_no, self.ws, self.stage, self.files = db, run, ws, "find", []

    def step(self, name: str, files: List[Path] = ()) -> None:
        self.files, self.stage = list(files), name
        print("  %s %s" % (time.strftime("%H:%M:%S"), name), flush=True)
        try:
            self.send()
        except Exception as exc:
            print("! 신호 실패: %s" % exc, flush=True)

    def cost(self) -> float:
        return round(usage_with_cost(self.ws).get("estimated_cost_usd") or 0, 4)

    def send(self) -> None:
        files = self.files
        count = {"done": sum(f.exists() for f in files), "total": len(files)} if files else {}
        self.db.rpc("film_beat", p_run=self.run_no, p_progress=dict(stage=self.stage, **count), p_cost=self.cost())


# ── 올릴 것 만들기 ──────────────────────────────────────

def web_copy(film: Path, length: float, out: Path) -> Dict:
    """사이트에 올릴 크기로 줄인다. 이미 작으면 그대로. 길어서 화질이 모자라면 720p 로 낮춘다."""
    limit = config.SITE_FILM_MB * 1e6
    if film.stat().st_size <= limit:
        return {"file": film, "height": 1080}
    rate = int(limit * 8 / length / 1000) - 128 - 20  # kbps. 소리 128, 나머지는 파일 껍데기 몫
    height = 1080 if rate >= 1300 else 720
    log = str(out.parent / "pass")
    video = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(film), "-vf", "scale=-2:%d" % height, "-c:v", "libx264", "-preset", "slow", "-pix_fmt", "yuv420p",
             "-b:v", "%dk" % rate, "-maxrate", "%dk" % (rate * 3), "-bufsize", "%dk" % (rate * 6), "-passlogfile", log]
    film_proc.run(video + ["-pass", "1", "-an", "-f", "null", "-"])
    film_proc.run(video + ["-pass", "2", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)])
    for f in out.parent.glob("pass*"):
        f.unlink()
    return {"file": out, "height": height}


def _clock(t: float) -> str:
    ms = int(round(t * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def srt(lines: List[List]) -> str:
    return "\n".join("%d\n%s --> %s\n%s\n" % (i, _clock(a), _clock(max(b, a + 0.3)), text) for i, (a, b, text) in enumerate(lines, 1))


def moves(made: Dict, direction: List[Dict], shots: List[Dict]) -> List[Dict]:
    """镜头 마다 [시작 시각, 이름]. 화면에서 누르면 그 자리로 간다."""
    cards, by_no = {d["no"]: d["card"] for d in direction}, {s["no"]: s for s in shots}
    out = []
    for s in made["shots"]:
        shot, card = by_no[s["no"]], cards.get(s["no"]) or {}
        name = card.get("title") or re.split("[，。；？]", shot.get("screen_text_zh") or "")[0][:24] or re.split("[，。！？；]", shot["line_zh"])[0][:24]
        out.append({"no": s["no"], "s": round(s["start"] + 0.05, 2), "name": name, "card": "" if card.get("type", "无") == "无" else card["type"]})
    return out


def credits(sites: List[str], videos: List[Dict] = (), music: str = film_page.MUSIC_DEFAULT) -> str:
    """투고할 때 简介 에 붙일 글. 음악과 녹화는 CC BY 라 만든 사람·제목·주소·고친 점을 꼭 적어야 한다."""
    return "\n".join((["画面来源：" + "、".join(sites) + "（游戏画面版权归原权利方所有）"] if sites else []) +
                     (["录像来源（CC BY 3.0 https://creativecommons.org/licenses/by/3.0/，已剪辑、裁切、调亮，去掉原声）："] + ["· %s《%s》 %s" % (v["channel"], v["title"], v["url"]) for v in videos] if videos else []) +
                     ["配音：AI 合成", "音乐：%s，CC BY 4.0 https://creativecommons.org/licenses/by/4.0/" % film_page.music_credit(music)])


# ── 한 편 만들기 ────────────────────────────────────────

def _kept(home: Path, plan: Dict) -> Path:
    """이 기획안의 그림·연출을 두는 곳. 分镜 이 달라졌으면 비운다."""
    key = hashlib.sha1(json.dumps(plan["shots"], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    mark = home / "shots.sha1"
    if not mark.exists() or mark.read_text().strip() != key:
        for old in (home / "material", home / "submission.json"):
            shutil.rmtree(old) if old.is_dir() else old.unlink(missing_ok=True)
        home.mkdir(parents=True, exist_ok=True)
        mark.write_text(key)
    return home


def produce(ws: Workspace, llm, job: Dict, beat: FilmBeat) -> Dict:
    """완성본을 만들어 올리고 사이트에 보일 결과를 돌려준다."""
    plan, home = job["plan"], _kept(config.SITE_FILM_DIR / job["job_id"], job["plan"])
    out, material_dir, kept = home / job["film_id"], home / "material", home / "submission.json"
    if not (material_dir / "material.json").exists():
        beat.step("find")
        shutil.rmtree(material_dir, ignore_errors=True)
        if w9_material.find(ws, llm, plan, ws.requested_game, material_dir) is None:
            raise NoPictures("；".join(ws.warnings) or "그림을 찾지 못했습니다")
    material = film_maker.load_material(material_dir)
    if not any(s["picks"] for s in material["shots"]):
        raise NoPictures("镜头 에 쓸 그림이 하나도 없습니다")
    given = json.loads(kept.read_text(encoding="utf-8")) if kept.exists() else None
    # 녹화를 못 찾아도 그림만으로 만든다. 한 번 찾은 것은 목소리를 바꿀 때 다시 쓴다
    made = film_maker.make(ws, llm, plan, material_dir, out, job["voice"], given, beat.step, lambda scenes: w11_clips.find(ws, llm, plan, ws.requested_game, material_dir, scenes),
                           music=job.get("music") or film_page.MUSIC_DEFAULT, style=job.get("style") or film_page.STYLE_DEFAULT)
    if given is None and (out / "submission.json").exists():
        shutil.copy(out / "submission.json", kept)
    beat.step("render")
    film = film_maker.render(out)
    if abs(film["length"] - made["length"]) > 1.5:
        raise RuntimeError("길이가 다릅니다: 화면 %.1f초, 영상 %.1f초" % (made["length"], film["length"]))
    if film["frozen"] or film["black"]:
        print("! 멈춘 화면 %s, 검은 화면 %s" % (film["frozen"], film["black"]), flush=True)
    beat.step("upload")
    copy = web_copy(Path(film["file"]), film["length"], out / "web.mp4")
    first = made["shots"][0]
    film_proc.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", "%.2f" % (first["start"] + (first["end"] - first["start"]) * 0.6), "-i", film["file"],
                   "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "4", str(out / "poster.jpg")])
    base = "%s/%s/" % (job["user_id"], job["film_id"])
    _upload(beat.db, base + "poster.jpg", out / "poster.jpg", "image/jpeg")
    _upload(beat.db, base + "film.mp4", copy["file"], "video/mp4")
    direction = json.loads((out / "direction.json").read_text(encoding="utf-8"))
    sites = list(dict.fromkeys(c["site"] for c in made["cuts"] if c["site"] and not c.get("clip")))
    videos = list({c["clip"]["url"]: c["clip"] for c in made["cuts"] if c.get("clip")}.values())
    used = {p["image"] for d in direction for p in d["pictures"]}
    pages = list(dict.fromkeys([(v["url"], "录像：%s（%s）" % (v["title"], v["channel"])) for v in videos] + [(i["page_url"], i["page_title"]) for i in material["images"] if i["id"] in used]))
    result = {"path": base + "film.mp4", "poster": base + "poster.jpg", "length": round(film["length"], 1), "bytes": copy["file"].stat().st_size, "height": copy["height"],
              "cuts": len(made["cuts"]), "cards": sum(c != "无" for c in made["cards"]), "moves": moves(made, direction, plan["shots"]), "srt": srt(made["lines"]),
              "credits_zh": credits(sites, videos, made["music"]), "sources": [{"url": u, "title": t} for u, t in pages], "missing": _missing(plan, material, {c["clip"]["shot"] for c in made["cuts"] if c.get("clip")})}
    (out / "web.mp4").unlink(missing_ok=True)
    shutil.rmtree(out / "project", ignore_errors=True)  # 그림과 배음은 따로 남아 있다
    return result


def _missing(plan: Dict, material: Dict, filmed: set) -> List[int]:
    """실제 화면이 필요한데 그림도 녹화(filmed)도 못 찾아 카드로 채운 镜头."""
    have = filmed | {s["no"] for s in material["shots"] if s["picks"]}
    return [s["no"] for s in plan["shots"] if s.get("source") != "图示" and s["no"] not in have]


def _upload(db: SiteDB, path: str, file: Path, kind: str) -> None:
    for wait in (5, 20, 60, 0):
        try:
            return db.upload(path, file, kind)
        except Exception as exc:
            print("! 올리기 실패: %s" % exc, flush=True)
            if not wait or film_proc.STOP.wait(wait):
                raise


def run_film(db: SiteDB, job: Dict, make_llm: Callable[[], Any] = LLM) -> str:
    """영상 하나를 끝까지 만들고 결과를 보낸다. 돌려주는 값: done / failed."""
    beat, sent = None, {"p_outcome": "failed", "p_error": "error"}
    try:
        for k in ("film_id", "job_id", "user_id"):  # 폴더와 파일 이름이 되는 값
            if not UUID.fullmatch(job[k]):
                raise RuntimeError("잘못된 번호: %s" % k)
        alias = AliasStore.load()
        game = alias.resolve_id(job["game_id"])
        if not game:
            raise RuntimeError("별칭 사전에 없는 게임: %s" % job["game_id"])
        ws = Workspace(BiliTask(intent="game_deep_dive", game=game["zh"], task_id="film-" + job["film_id"]), alias)
        beat = FilmBeat(db, job["run"], ws)
        beat.start()
        sent = {"p_outcome": "done", "p_result": produce(ws, make_llm(), job, beat)}
    except NoPictures as exc:
        print("! 그림 없음: %s" % exc, flush=True)
        sent = {"p_outcome": "failed", "p_error": "no_pictures"}
    except film_proc.Stopped:
        sent = {"p_outcome": "failed", "p_error": "worker_stopped"}
    except Exception:
        traceback.print_exc()
    if beat:
        beat.stop()
        _keep_trace(job, beat)
    ok = finish(db, job["run"], "finish_film", p_cost=beat.cost() if beat else 0, **sent)
    if not ok and sent["p_outcome"] == "done":  # 사이트가 이미 환불했다 → 올린 파일을 남기지 않는다
        try:
            db.remove([sent["p_result"]["path"], sent["p_result"]["poster"]])
        except Exception as exc:
            print("! 파일 지우기 실패: %s" % exc, flush=True)
        return "failed"
    return sent["p_outcome"]


def _keep_trace(job: Dict, beat: FilmBeat) -> None:
    out = config.SITE_FILM_DIR / job["job_id"] / job["film_id"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "trace.json").write_text(json.dumps({"usage": usage_with_cost(beat.ws), "trace": beat.ws.trace, "warnings": beat.ws.warnings}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")


# ── 작업 받기 ───────────────────────────────────────────

def sweep(db: SiteDB) -> int:
    """보관 기간이 지난 파일을 지운다."""
    n = 0
    for row in db.rpc("expired_films") or []:
        paths = [p for p in (row.get("path"), row.get("poster")) if p and re.fullmatch(UUID.pattern + "/" + re.escape(row["film_id"]) + r"/(film\.mp4|poster\.jpg)", p)]
        if paths:
            db.remove(paths)
        db.rpc("film_files_deleted", p_film=row["film_id"])
        n += 1
    return n


def ready() -> List[str]:
    """영상을 만드는 데 필요한데 없는 것."""
    need = {"배음 환경 %s" % config.FILM_TTS_PYTHON: config.FILM_TTS_PYTHON.exists(), "효과음·목소리 폴더 %s" % config.FILM_ASSETS: (config.FILM_ASSETS / "voices").is_dir(),
            "배경 음악 %s/music" % config.FILM_ASSETS: all((config.FILM_ASSETS / "music" / (m + ".mp3")).exists() for m in film_page.MUSIC)}
    need.update({name: shutil.which(name) is not None for name in ("npx", "ffmpeg", "ffprobe")})
    return [k for k, ok in need.items() if not ok]


def one(db: SiteDB) -> int:
    job = db.rpc("claim_film")
    if job:
        _do(db, job)
    return 0


def _do(db: SiteDB, job: Dict) -> None:
    print("\n▶ %s 自动成片 %s %s %s" % (job["film_id"][:8], job["game_id"], job["voice"], job.get("style") or film_page.STYLE_DEFAULT), flush=True)
    t0 = time.time()
    print("■ %s %s (%d초)" % (job["film_id"][:8], run_film(db, job), time.time() - t0), flush=True)


def _loop(db: SiteDB) -> None:
    swept = 0.0
    while not film_proc.STOP.is_set():
        try:
            if time.time() - swept > SWEEP_S:
                n, swept = sweep(db), time.time()
                if n:
                    print("보관 기간이 지난 영상 %d편의 파일을 지웠습니다" % n, flush=True)
            job = db.rpc("claim_film")
        except Exception as exc:
            missing = "HTTP 404" in str(exc)
            print("! 영상 작업 확인 실패: %s" % ("004_films.sql 을 아직 적용하지 않았습니다" if missing else exc), flush=True)
            film_proc.STOP.wait(300 if missing else 30)
            continue
        if job:
            _do(db, job)
        else:
            film_proc.STOP.wait(POLL_S)


def start(db: SiteDB) -> Optional[threading.Thread]:
    missing = ready()
    if missing:
        print("! 자동 영상은 만들지 않습니다. 없는 것: " + ", ".join(missing), flush=True)
        return None
    t = threading.Thread(target=_loop, args=(db,), daemon=True)
    t.start()
    return t


def stop(t: Optional[threading.Thread]) -> None:
    """만들던 영상을 멈추고 환불까지 보낸 뒤 돌아온다."""
    film_proc.STOP.set()
    if t:
        t.join(timeout=90)
