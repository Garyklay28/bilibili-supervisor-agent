"""자동成片 2–3단계를 잇는다: 배음 → 연출 → 화면 → 영상 파일.

  분镜 + 그림 폴더(w9_material) ─ 배음(이 컴퓨터, 무료) ─ 연출(Claude 1회 또는 기본 연출) ─ 녹화 찾기(w11_clips, 고를 때만) ─ HTML ─ 렌더(이 컴퓨터, 무료) → mp4

배음이 먼저다: 카드와 그림이 바뀌는 시각을 실제로 들리는 시각에 맞추기 때문이다.
"""
import json
import re
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import config
from .agents.workers import w10_director
from .tools import film_page, film_voice
from .tools.film_proc import run as _run
from .workspace import Workspace


def load_material(folder: Path) -> Dict:
    return json.loads((folder / "material.json").read_text(encoding="utf-8"))


def make(ws: Workspace, llm, plan: Dict, material_dir: Path, out: Path, voice: str = "", given: Optional[Dict] = None,
         step: Callable = lambda name, files=(): None, clips: Optional[Callable] = None, music: str = film_page.MUSIC_DEFAULT,
         style: str = film_page.STYLE_DEFAULT) -> Dict:
    """out 폴더에 project/(화면) 와 direction.json 을 만든다. given = 이미 있는 제출(다시 묻지 않고 같은 연출로 만들 때).

    step(단계, 만들어질 파일들) 은 웹사이트에 어디까지 했는지 알릴 때 쓴다.
    clips(장면들) 은 녹화를 찾아 material.json 에 적는다(w11_clips.find). 카드와 말의 시각이 정해진 뒤에 부른다: 카드에 가려질 镜头 를 피하고 필요한 초를 알기 위해서다."""
    material, shots = load_material(material_dir), plan["shots"]
    rows = film_voice.script(shots)
    step("voice", [config.FILM_VOICE_DIR / (voice or config.FILM_VOICE) / (r["id"] + ".wav") for r in rows])
    rows = film_voice.measure(rows, film_voice.make(rows, voice or config.FILM_VOICE))
    ws.log("film", "voice", "%d 마디, %.0f초" % (len(rows), sum(r["length"] for r in rows)))
    step("direct")
    if given is not None:
        direction, left = w10_director.clean(given, shots, {s["no"]: s["picks"] for s in material["shots"]}, {i["id"]: i for i in material["images"]})
        if left:
            ws.log("film_director", "dropped", "；".join(left))
    else:
        seconds: Dict[int, float] = {}
        for r in rows:
            seconds[r["shot"]] = seconds.get(r["shot"], 0.8) + r["length"] + film_page.GAP
        direction, given = w10_director.direct(ws, llm, plan, material, material_dir / "img", seconds)
    out.mkdir(parents=True, exist_ok=True)
    if given is not None:  # 원본을 남기면 화면 규칙을 고쳐도 돈을 다시 쓰지 않는다(main.py film --submission)
        (out / "submission.json").write_text(json.dumps(given, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "direction.json").write_text(json.dumps(direction, ensure_ascii=False, indent=1), encoding="utf-8")
    if clips is not None and "clips" not in material:
        clips(film_page.timeline(shots, direction, rows)[0])
        material = load_material(material_dir)
    made = film_page.build(plan, material, material_dir / "img", direction, rows, out / "project", music, style)
    (out / "film.json").write_text(json.dumps(made, ensure_ascii=False, indent=1), encoding="utf-8")
    ws.log("film", "page", "%.0f초, 컷 %d개, 효과음 %d개" % (made["length"], len(made["cuts"]), len(made["sounds"])))
    return made


def render(out: Path) -> Dict:
    """project/ → film.mp4. 올리기 좋은 소리 크기로 맞추고, 멈춘 화면과 검은 화면이 있는지 잰다."""
    raw, done = out / "raw.mp4", out / "film.mp4"
    _run(["npx", "--yes", config.FILM_RENDERER, "render", "-q", "delivery", "-f", "30", "-o", str(raw.resolve())], cwd=out / "project", env=config.film_env())
    _run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(raw), "-c:v", "libx264", "-preset", "slow", "-crf", "23", "-maxrate", "10M", "-bufsize", "20M", "-pix_fmt", "yuv420p",
          "-af", "loudnorm=I=-14.5:TP=-1.5:LRA=11", "-ar", "48000", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(done)])
    raw.unlink()
    seen = _run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(done), "-vf", "freezedetect=n=0.002:d=0.5,blackdetect=d=0.15:pix_th=0.06", "-an", "-f", "null", "-"])
    length = film_voice.duration(done)
    black = [float(t) for t in re.findall(r"black_start:([\d.]+)", seen) if float(t) < length - 1.0]  # 끝에서 어두워지는 것은 일부러 한 것
    return {"file": str(done), "length": length, "bytes": done.stat().st_size, "frozen": [float(t) for t in re.findall(r"freeze_start: ([\d.]+)", seen)], "black": black}
