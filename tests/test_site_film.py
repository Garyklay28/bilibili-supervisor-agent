"""웹사이트 자동 영상 줄: 가짜 사이트 DB, 가짜 그림 찾기·연출·렌더 (네트워크·비용 없음)."""
import json
import sys
import threading
import time

import pytest

from bili_agent import config, film_maker, site_film as sf
from bili_agent.agents.workers import w9_material, w11_clips
from bili_agent.tools import film_proc

JOB, FILM, USER = ("%s1111111-1111-4111-8111-111111111111" % c for c in "abc")
PLAN = {"shots": [
    {"no": 1, "source": "游戏画面", "line_zh": "火灾之后，存的钱都没了。", "screen_text_zh": "只剩 $5,000，别慌"},
    {"no": 2, "source": "游戏画面", "line_zh": "回去取。", "screen_text_zh": ""}]}


class FakeDB:
    def __init__(self, accept=True):
        self.calls, self.files, self.accept, self.expired = [], {}, accept, []

    def rpc(self, name, **p):
        json.dumps(p)  # 실제로 보낼 수 있는 값인지
        self.calls.append((name, p))
        return {"finish_film": self.accept, "expired_films": self.expired}.get(name, True)

    def upload(self, path, file, kind):
        self.files[path] = (file.stat().st_size, kind)

    def remove(self, paths):
        for p in paths:
            self.files.pop(p, None)

    def last(self, name):
        return [p for n, p in self.calls if n == name][-1]


@pytest.fixture
def room(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SITE_FILM_DIR", tmp_path)
    film_proc.STOP.clear()
    log = []

    def find(ws, llm, plan, game, folder):
        log.append("find")
        folder.mkdir(parents=True)
        (folder / "material.json").write_text(json.dumps({"shots": [{"no": 1, "picks": [{"image": "I01"}]}, {"no": 2, "picks": []}],
                                                          "images": [{"id": "I01", "page_url": "https://gta.wiki/w/House", "page_title": "House"}]}))
        return {}

    def make(ws, llm, plan, material_dir, out, voice, given, step, clips, music="crypto", style="neon"):
        log.append(("make", voice, given) + ((music,) if music != "crypto" else ()) + ((style,) if style != "neon" else ()))
        step("voice", [material_dir / "material.json", out / "none.wav"])
        out.mkdir(parents=True)
        (out / "project").mkdir()
        (out / "submission.json").write_text('{"shots": []}')
        (out / "direction.json").write_text(json.dumps([{"no": 1, "card": {"type": "数字", "title": "只剩"}, "pictures": [{"image": "I01"}]}, {"no": 2, "card": {"type": "无"}, "pictures": []}]))
        return {"length": 6.0, "music": music, "cuts": [{"site": "gta.wiki"}], "cards": ["数字", "无"], "shots": [{"no": 1, "start": 0, "end": 4}, {"no": 2, "start": 4, "end": 6}],
                "lines": [[0.0, 2.0, "火灾之后"], [2.0, 4.0, "存的钱都没了"], [4.0, 6.0, "回去取"]]}

    def render(out):
        (out / "film.mp4").write_bytes(b"x" * 1000)
        return {"file": str(out / "film.mp4"), "length": 6.1, "bytes": 1000, "frozen": [], "black": []}

    monkeypatch.setattr(w9_material, "find", find)
    monkeypatch.setattr(film_maker, "make", make)
    monkeypatch.setattr(film_maker, "render", render)
    monkeypatch.setattr(film_proc, "run", lambda cmd, **kw: open(cmd[-1], "wb").write(b"j") and "")
    return log


def job(voice="m-young", film=FILM, plan=PLAN, **more):
    return dict({"run": 7, "film_id": film, "job_id": JOB, "user_id": USER, "game_id": "gta6", "voice": voice, "plan": plan}, **more)


def test_a_film_is_uploaded_to_its_owners_folder(room):
    db = FakeDB()
    assert sf.run_film(db, job(), lambda: None) == "done"
    assert set(db.files) == {"%s/%s/%s" % (USER, FILM, n) for n in ("film.mp4", "poster.jpg")}
    r = db.last("finish_film")["p_result"]
    assert r["path"] in db.files and r["length"] == 6.1 and r["cards"] == 1 and r["missing"] == [2]
    assert [m["name"] for m in r["moves"]] == ["只剩", "回去取"] and r["sources"] == [{"url": "https://gta.wiki/w/House", "title": "House"}]
    assert r["srt"].startswith("1\n00:00:00,000 --> 00:00:02,000\n火灾之后\n") and "CC BY 4.0" in r["credits_zh"] and "AI" in r["credits_zh"]
    steps = [p["p_progress"] for n, p in db.calls if n == "film_beat"]
    assert [s["stage"] for s in steps] == ["find", "voice", "render", "upload"] and steps[1] == {"stage": "voice", "done": 1, "total": 2}
    out = config.SITE_FILM_DIR / JOB / FILM
    assert (out / "film.mp4").exists() and (out / "trace.json").exists() and not (out / "project").exists()


def test_another_voice_reuses_pictures_and_direction(room):
    other = FILM.replace("b1", "d1", 1)
    sf.run_film(FakeDB(), job(), lambda: None)
    assert sf.run_film(FakeDB(), job("f-warm", other), lambda: None) == "done"
    assert room == ["find", ("make", "m-young", None), ("make", "f-warm", {"shots": []})]
    third = FILM.replace("b1", "e1", 1)
    sf.run_film(FakeDB(), job("f-cool", third, {"shots": PLAN["shots"][:1]}), lambda: None)  # 分镜 이 달라지면 다시 찾는다
    assert room[-2:] == ["find", ("make", "f-cool", None)]


def test_recordings_are_looked_for_once_and_credited(room, monkeypatch):
    tries = []
    clip = {"id": "V01", "shot": 2, "title": "All endings", "channel": "Player", "url": "https://www.youtube.com/watch?v=x"}

    def find(ws, llm, plan, game, folder, scenes):
        tries.append(1)
        if len(tries) > 1:  # 첫 번째는 사이트가 막혀 적지 못한 것
            m = json.loads((folder / "material.json").read_text())
            (folder / "material.json").write_text(json.dumps(dict(m, clips=[clip])))

    made = film_maker.make
    monkeypatch.setattr(w11_clips, "find", find)

    def make(ws, llm, plan, folder, *rest, **kw):
        if "clips" not in json.loads((folder / "material.json").read_text()):  # film_maker.make 가 하는 일
            rest[-1]([])
        return dict(made(ws, llm, plan, folder, *rest, **kw), cuts=[{"site": "YouTube @Player CC BY", "clip": clip}, {"site": "gta.wiki"}])
    monkeypatch.setattr(film_maker, "make", make)
    db = FakeDB()
    for k in "def":
        assert sf.run_film(db, job(film=FILM.replace("b1", k + "1", 1)), lambda: None) == "done"
    assert len(tries) == 2
    r = db.last("finish_film")["p_result"]
    assert r["missing"] == []  # 2번은 그림이 없지만 녹화가 있다
    assert r["sources"][0] == {"url": clip["url"], "title": "录像：All endings（Player）"}
    assert "画面来源：gta.wiki（" in r["credits_zh"] and "Player《All endings》 https://www.youtube.com/watch?v=x" in r["credits_zh"]


def test_failures_are_reported_so_the_site_refunds(room, monkeypatch):
    monkeypatch.setattr(w9_material, "find", lambda *a: None)
    db = FakeDB()
    assert sf.run_film(db, job(), lambda: None) == "failed" and db.last("finish_film")["p_error"] == "no_pictures" and not db.files
    monkeypatch.setattr(w9_material, "find", lambda *a: 1 / 0)
    db = FakeDB()
    assert sf.run_film(db, job(), lambda: None) == "failed" and db.last("finish_film")["p_error"] == "error"
    db = FakeDB()
    assert sf.run_film(db, dict(job(), user_id="../x"), lambda: None) == "failed" and not db.files


def test_a_film_the_site_gave_up_on_leaves_no_files(room):
    db = FakeDB(accept=False)
    assert sf.run_film(db, job(), lambda: None) == "failed" and not db.files


def test_upload_is_retried(room, monkeypatch):
    monkeypatch.setattr(film_proc.STOP, "wait", lambda t: False)
    db, real, tries = FakeDB(), FakeDB.upload, []

    def flaky(path, file, kind):
        tries.append(path)
        if len(tries) < 3:
            raise RuntimeError("끊김")
        real(db, path, file, kind)
    db.upload = flaky
    assert sf.run_film(db, job(), lambda: None) == "done" and len(tries) == 4


def test_sweep_only_touches_film_files(room):
    db = FakeDB()
    mine = "%s/%s/film.mp4" % (USER, FILM)
    db.files = {mine: 1, "other/x.mp4": 1}
    db.expired = [{"film_id": FILM, "path": mine, "poster": None}, {"film_id": JOB, "path": "other/x.mp4", "poster": mine}]
    assert sf.sweep(db) == 2 and db.files == {"other/x.mp4": 1}


def test_turning_the_worker_off_stops_the_program_and_its_children(tmp_path):
    film_proc.STOP.clear()
    flag = tmp_path / "alive"
    child = "import time,sys\nfor _ in range(100):\n open(sys.argv[1],'a').write('x'); time.sleep(.1)"
    code = "import subprocess,sys; subprocess.run([sys.executable,'-c',%r,%r])" % (child, str(flag))
    threading.Timer(1.0, film_proc.STOP.set).start()
    t0 = time.time()
    with pytest.raises(film_proc.Stopped):
        film_proc.run([sys.executable, "-c", code])
    film_proc.STOP.clear()
    assert time.time() - t0 < 6
    size = flag.stat().st_size
    time.sleep(0.5)
    assert flag.stat().st_size == size


def test_run_reports_errors_and_passes_input():
    film_proc.STOP.clear()
    assert film_proc.run([sys.executable, "-c", "import sys; sys.stderr.write(sys.stdin.read())"], input="你好") == "你好"
    with pytest.raises(RuntimeError, match="boom"):
        film_proc.run([sys.executable, "-c", "raise SystemExit('boom')"])


def test_long_films_drop_to_720p(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(film_proc, "run", lambda cmd, **kw: seen.append(cmd) or "")
    f = tmp_path / "film.mp4"
    f.write_bytes(b"x" * 3_000_000)
    monkeypatch.setattr(config, "SITE_FILM_MB", 2)
    assert sf.web_copy(f, 8, tmp_path / "web.mp4")["height"] == 1080 and sf.web_copy(f, 20, tmp_path / "web.mp4")["height"] == 720
    monkeypatch.setattr(config, "SITE_FILM_MB", 4)
    assert sf.web_copy(f, 8, tmp_path / "web.mp4")["file"] == f and len(seen) == 4


def test_the_chosen_style_is_passed_on(room):
    # 2026-12-16 사용자: 成片 전에 화면 스타일을 고른다. 예전 DB(스타일 칸 없음)에서 온 일은 霓虹 (test_a_film_is_uploaded…)
    assert sf.run_film(FakeDB(), job(style="variety"), lambda: None) == "done"
    assert room[-1] == ("make", "m-young", None, "variety")


def test_the_chosen_music_is_used_and_credited(room):
    # 2026-12-15 사용자: 成片 전에 음악을 고른다. 예전 DB(음악 칸 없음)에서 온 일은 Crypto
    db = FakeDB()
    assert sf.run_film(db, job(music="heroic"), lambda: None) == "done"
    assert room[-1] == ("make", "m-young", None, "heroic")
    assert "“Heroic Age” Kevin MacLeod (incompetech.com)" in db.last("finish_film")["p_result"]["credits_zh"]
