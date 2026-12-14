"""11 录像: 자유 이용 녹화만, 맞는 순간만, 모자라지 않게. (네트워크·비용 없음: 가짜 모델과 가짜 YouTube)"""
import json
import subprocess
from types import SimpleNamespace as NS

import pytest
from PIL import Image, ImageDraw

from bili_agent import config, site_film
from bili_agent.agents.workers import w11_clips as wc
from bili_agent.contracts import BiliTask
from bili_agent.tools import clip_source as cs
from bili_agent.tools import film_page as fp
from bili_agent.tools import film_proc
from bili_agent.tools.alias_store import AliasStore
from bili_agent.tools.film_voice import script
from bili_agent.workspace import Workspace

SHOTS = [{"no": 1, "source": "游戏画面", "line_zh": "起飞后臭猿苏醒，击落直升机，所有人死于坠机。", "visual_zh": "直升机坠毁"},
         {"no": 2, "source": "游戏画面", "line_zh": "臭猿扯下柯克的头，把尸体拖进沼泽，同样没有钱。", "visual_zh": "柯克被拖走"},
         {"no": 3, "source": "图示", "line_zh": "评论区说说你的选择。", "visual_zh": ""}]
PLAN = {"titles": ["臭猿三种结局"], "shots": SHOTS}
VIDEOS = {"A": {"seconds": 600.0}, "B": {"seconds": 60.0}}


def at(time, video="A"):
    return {"video": video, "at": time, "shows_zh": "直升机爆炸"}


def shot(no, *options, rest=None, none=""):
    """rest = (말, 후보들): 대사 중간에 일이 바뀔 때."""
    parts = [{"from": "", "options": list(options)}] if options else []
    return {"no": no, "parts": parts + ([{"from": rest[0], "options": rest[1]}] if rest else []), "none_zh": none}


def answer(*shots, spare=()):
    return {"summary_ko": "", "outline": [{"video": "A", "start": "4:00", "end": "9:00", "what_zh": "第一种结局"}], "shots": list(shots), "spare": list(spare)}


# ── 출처 ─────────────────────────────────────────────────

def info(**k):
    video = {"format_id": "137", "protocol": "https", "vcodec": "avc1.64", "width": 1920, "height": 1080, "url": "https://r1.googlevideo.com/v"}
    board = {"format_id": "sb0", "width": 320, "height": 180, "fps": 0.1, "fragments": [{"url": "https://i.ytimg.com/sb"}]}
    return dict({"license": "Creative Commons Attribution license (reuse allowed)", "age_limit": 0, "duration": 100, "title": "T", "channel": "C", "formats": [video, board]}, **k)


def test_only_recordings_marked_for_reuse_are_taken(monkeypatch):
    monkeypatch.setattr(cs.YouTube, "gap", 0)
    monkeypatch.setattr(cs, "_yt", lambda *a: info())
    assert cs.YouTube().look("abcdefghijk")["board"]["width"] == 320
    ultra = [dict(info()["formats"][0], width=2560)] + info()["formats"][1:]
    for bad in ({"license": None}, {"license": "YouTube Standard"}, {"age_limit": 18}, {"formats": ultra}, {"formats": info()["formats"][:1]}):
        monkeypatch.setattr(cs, "_yt", lambda *a, bad=bad: info(**bad))
        with pytest.raises(cs.Unusable):
            cs.YouTube().look("abcdefghijk")


def test_a_closed_door_stops_the_search_and_other_hosts_are_refused(monkeypatch):
    def run(msg):
        def go(*a, **k):
            raise RuntimeError(msg)
        return go
    monkeypatch.setattr(film_proc, "run", run("ERROR: Sign in to confirm you're not a bot"))
    with pytest.raises(cs.Blocked):
        cs._yt("x")
    monkeypatch.setattr(film_proc, "run", run("ERROR: Sign in to confirm your age"))
    with pytest.raises(cs.Unusable):
        cs._yt("x")
    with pytest.raises(cs.Unusable):
        cs._own("https://evil.example/googlevideo.com")


def test_sheets_hold_every_tile():
    got = cs.sheets([("A 0:%02d" % i, Image.new("RGB", cs.TILE, (90, 20, 20))) for i in range(50)])
    assert len(got) == 2 and got[0][:2] == b"\xff\xd8"


# ── 제출 검사 ─────────────────────────────────────────────

def scenes_of(shots=SHOTS, cards=None):
    """镜头 하나가 8초. cards = {镜头: (뜨는 초, 사라지는 초)} (그 镜头 안에서)."""
    out = []
    for k, s in enumerate(shots):
        a, parts, t = 8.0 * k, [], 0.0
        said = [c for r in script([s]) for c in r["parts"]]
        for c in said:
            parts.append((c, a + t, a + t + 7.0 / len(said)))
            t += 7.0 / len(said)
        on = (cards or {}).get(s["no"])
        out.append({"no": s["no"], "start": a, "end": a + 8, "clock": fp.Clock(s["line_zh"], parts), "card": {"on": a + on[0], "off": a + on[1]} if on else None, "shot": s, "d": {}})
    return out


@pytest.mark.parametrize("change, told", [(shot(1, at("5:00", "Z")), "没有录像 Z"), (shot(1, at("99:00")), "没有录像 A 的 99:00"), (shot(1, at("soon")), "soon"),
                                          (shot(1, at("5:00"), rest=("不存在的话", [at("6:00")])), "不在台词里"), (shot(9, at("5:00")), "没有镜头 9")])
def test_wrong_moments_are_named(change, told):
    assert told in "；".join(wc.options(answer(change, shot(2, at("6:00")), shot(3, at("7:00"))), scenes_of(), VIDEOS)[2])


def test_every_shot_is_answered_and_most_have_a_candidate(monkeypatch):
    monkeypatch.setattr(config, "CLIP_SHARE", 0.6)
    rows, none, bad = wc.options(answer(shot(1, at("5:00"), at("5:30"), at("5:50")), shot(2, none="图片更好")), scenes_of(), VIDEOS)
    assert len(rows) == 2 and none == {2: "图片更好"} and "还没写镜头 3" in bad[0] and "只有 1 个镜头有候选，至少要 2 个" in bad[1]
    assert wc.options(answer(shot(1, at("5:00")), shot(2, at("6:00")), shot(3, none="提问")), scenes_of(), VIDEOS)[2] == []


def test_the_length_comes_from_the_real_voice_and_cards_need_one_candidate():
    s = scenes_of(cards={3: (0.5, 8.0)})
    rows, _, bad = wc.options(answer(shot(1, at("5:00")), shot(2, at("6:00"), rest=("把尸体拖进沼泽", [at("8:00")])), shot(3, at("7:00"), at("7:30")), spare=[at("2:00")]), s, VIDEOS)
    cut = s[1]["clock"].at("把尸体", 0) - 0.1 - 8
    assert bad == [] and [(r["shot"], r["part"]) for r in rows] == [(1, 0), (2, 0), (2, 1), (3, 0), (0, 0)]
    assert rows[1]["need"] == wc.length(0, cut) and rows[1]["view"] == wc.length(0, 8) and rows[2]["need"] == pytest.approx(wc.length(cut, 8), abs=0.11)


def test_only_a_contradiction_or_a_covered_screen_is_refused():
    m = [{"id": "C0%d" % i, "last": 10} for i in range(1, 6)]
    row = lambda c, grade="同一场戏", **k: dict({"clip": c, "start": 4, "cover": "没有", "opposite_zh": "", "grade": grade, "marks": []}, **k)  # noqa: E731
    good, no, bad = wc.graded({"clips": [row("C01", "能当背景"), row("C02", cover="主播画面"), row("C03", start=40), row("C04", "矛盾", opposite_zh="倒下的是另一个人"), row("C05", opposite_zh="没拍到付钱")]}, m)
    assert {k: v["score"] for k, v in good.items()} == {"C01": 1, "C05": 2} and bad == ["C03 的 start 要在 0–10"]
    assert no == {"C02": "画面被挡住：主播画面", "C04": "和台词矛盾：倒下的是另一个人"}


# ── 채우기 ───────────────────────────────────────────────

def stripes(k, light=1.0):
    """번호마다 다른 무늬."""
    im = Image.new("RGB", cs.TILE)
    ImageDraw.Draw(im).rectangle(((k * 37) % 200, (k * 23) % 90 + 10, (k * 37) % 200 + 50, (k * 23) % 90 + 40), fill=tuple([int(220 * light)] * 3))
    return im


def cand(i, no, begin, score, part=0, need=7.0):
    return {"id": i, "shot": no, "part": part, "from": "", "where": 0, "video": "A", "begin": float(begin), "need": need, "view": 12.0}, {"start": 0, "score": score}


def filled(*rows, share=0.7, n=10, cards=None, exact=(), gone=frozenset()):
    shots = [dict(SHOTS[0], no=k + 1) for k in range(n)]
    config.CLIP_SHARE, keep = share, config.CLIP_SHARE
    try:
        got = wc.choose(scenes_of(shots, cards), [c for c, _ in rows], {c["id"]: g for c, g in rows}, {k: [{"fit": "正好"}] for k in exact}, gone)
    finally:
        config.CLIP_SHARE = keep
    return [(c["shot"], c["id"]) for c in got]


def test_the_best_candidate_wins_and_true_matches_are_never_held_back():
    assert filled(cand("a", 1, 0, 2), cand("b", 1, 50, 3), cand("c", 2, 100, 2), share=0.1) == [(1, "b"), (2, "c")]
    assert filled(cand("a", 1, 0, 2), cand("b", 1, 50, 3), gone={"b"}) == [(1, "a")]
    assert filled(cand("a", 1, 0, 3), cand("b", 2, 2, 3)) == [(1, "a")]  # 같은 장면을 두 번 쓰지 않는다


def test_the_same_cutscene_from_another_recording_is_a_repeat():
    look = lambda k, light=1.0: [stripes(k + i, light) if k else Image.new("RGB", cs.TILE) for i in range(8)]  # noqa: E731
    a, same, other = (wc.faces(x) for x in (look(3), look(3, 0.6), look(40)))
    assert wc.twins(a, same) and not wc.twins(a, other) and not wc.twins(a, wc.faces(look(None)))
    one, two = cand("a", 1, 0, 3), cand("b", 2, 900, 3)
    one[0].update(faces=a), two[0].update(faces=same, video="B")
    assert filled(one, two, share=0.1) == [(1, "a")]
    two[0]["faces"] = other
    assert filled(one, two, share=0.1) == [(1, "a"), (2, "b")]


def test_backgrounds_fill_up_to_the_share_behind_cards_first():
    rows = [cand("m%d" % i, i, i * 50, 1) for i in range(1, 11)]
    got = filled(*rows, cards={9: (0, 8), 10: (0, 8)}, exact=(1, 2, 3))
    assert [s for s, _ in got] == [4, 5, 6, 7, 8, 9, 10]  # 딱 맞는 그림이 있는 1–3 은 그림으로 남는다
    assert len(filled(*rows, exact=range(1, 11))) == 7   # 그래도 모자라면 거기에도 쓴다


def test_spares_cover_what_is_still_missing():
    spare = [cand("s%d" % i, 0, 1000 + i * 50, 1, need=8.0) for i in range(4)]
    got = filled(cand("a", 1, 0, 3), *spare, share=0.4, cards={5: (0, 8), 6: (0, 8)}, exact=(2, 3))
    assert got == [(1, "a"), (4, "s2"), (5, "s0"), (6, "s1")]


def test_the_crop_leaves_out_subtitles_marks_and_black_bars():
    x, y, w = wc.box([], (0, 0))
    assert (y + w, x + w / 2) == pytest.approx((0.84, 0.5))
    assert wc.box(["左上"], (0, 0))[1] == 0.12 and wc.box([], (0.06, 0.06))[1] == 0.07
    x, y, w = wc.box([], (0.0, 0.2))
    assert y + w <= 0.8


# ── 처음부터 끝까지 ───────────────────────────────────────

class FakeLLM:
    def __init__(self, *turns):
        self.turns, self.asked = list(turns), []

    def create(self, system, messages, tools, agent="", **kw):
        self.asked.append((agent, messages[-1]["content"]))
        name, inp = self.turns.pop(0)
        return NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t%d" % len(self.asked), name=name, input=inp)], usage=NS(input_tokens=10, output_tokens=5))


class FakeTube:
    def __init__(self):
        self.got = []

    def search(self, query):
        return [{"id": "good0000001", "title": "All endings", "channel": "Player", "minutes": 10, "views": 5}, {"id": "closed00001", "title": "x", "channel": "y", "minutes": 3, "views": 1}]

    def look(self, vid):
        if vid.startswith("closed"):
            raise cs.Unusable("没有标明可以转用")
        return {"id": vid, "url": "https://www.youtube.com/watch?v=" + vid, "title": "All endings", "channel": "Player One", "seconds": 600.0}

    def tiles(self, video):
        return [(i * 10.0, Image.new("RGB", cs.TILE, (40, 90, 40))) for i in range(60)]

    def fetch(self, video, at, length, height, out):
        self.got.append((round(at, 1), length, height))
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=%dx%d:rate=30:duration=%.2f" % (height * 16 // 9, height, length), "-pix_fmt", "yuv420p", str(out)], check=True)
        return out


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "material.json").write_text(json.dumps({"images": [], "shots": [{"no": s["no"], "picks": []} for s in SHOTS]}))
    return tmp_path


def workspace():
    return Workspace(BiliTask(intent="game_deep_dive", game="原神"), AliasStore.load())


def grade(c, start, grade="正是这件事"):
    return {"clip": c, "start": start, "shows_zh": "坠机", "opposite_zh": "", "grade": grade, "cover": "没有", "marks": ["右下"]}


def script_of(*grades, shots=(), spare=(), videos=("good0000001",)):
    """찾기 → 훑기 → 고르기 → 판정."""
    found = ("submit_findings", {"summary_ko": "", "videos": [{"id": v, "why_zh": ""} for v in videos]})
    return [("search_recordings", {"query": "skunk ape"}), found, ("search_recordings", {"query": "all endings"}), found,  # 모자라면 한 번 더 찾게 한다
            ("submit_findings", {"summary_ko": "", "videos": [{"video": "A", "what_zh": "结局", "useful": True}]}),
            ("submit_findings", answer(*shots, spare=spare))] + [("submit_findings", {"summary_ko": "", "clips": list(g)}) for g in grades]


def test_search_look_pick_judge_and_keep_only_the_seconds_used(folder):
    shots = (shot(1, at("5:00")), shot(2, at("7:00"), rest=("把尸体拖进沼泽", [at("8:00")])), shot(3, at("9:00")))
    first = [grade("C01", 8), grade("C02", 3), grade("C04", 1, "矛盾"), grade("C05", 1, "能当背景")]
    llm = FakeLLM(*script_of(first, first + [grade("C03", 5)], shots=shots, spare=[at("2:00")], videos=("closed00001", "good0000001")))
    tube, ws = FakeTube(), workspace()
    clips = wc.find(ws, llm, PLAN, {"en": "GTA 6"}, folder, scenes_of(cards={3: (0, 8)}), tube)
    assert not ws.warnings, ws.trace
    assert [(c["id"], c["shot"], c["from"], c["grade"]) for c in clips] == [("V01", 1, "", "正是这件事"), ("V02", 2, "", "正是这件事"), ("V03", 2, "把尸体拖进沼泽", "正是这件事"), ("V04", 3, "", "能当背景")]
    assert not llm.turns and "还没写：C03" in json.dumps(llm.asked[-1][1], ensure_ascii=False)
    kept = json.loads((folder / "material.json").read_text())
    assert kept["clips"] == clips and sorted(f.name for f in (folder / "clips").iterdir()) == ["V01.mp4", "V02.mp4", "V03.mp4", "V04.mp4"]
    assert [(n["shot"], n["used"]) for n in kept["clip_notes"]] == [(1, True), (2, True), (2, True), (3, True)] and "备用" in kept["clip_notes"][-1]["why_zh"]
    told = json.loads(llm.asked[-2][1][0]["text"])
    assert told[1]["上一句"] == SHOTS[0]["line_zh"] and told[0]["这一段演的是"] == "第一种结局" and told[0]["观众看得清"] == "第 0–8 秒"
    high = sorted(g for g in tube.got if g[2] == wc.FULL)
    assert (304.0, wc.length(0, 8), wc.FULL) in high and sum(g[1] for g in high) < 0.6 * sum(g[1] for g in tube.got if g[2] == wc.SMALL)  # 296초부터 본 것의 8초째
    assert clips[0]["by"] == "YouTube @Player One CC BY" and clips[0]["length"] >= 5
    text = site_film.credits(["gta.wiki"], [clips[0]])
    assert "Player One《All endings》 https://www.youtube.com/watch?v=good0000001" in text and "CC BY 3.0" in text


def test_a_recording_that_is_not_what_its_title_says_is_left_out(folder):
    llm = FakeLLM(*script_of()[:-1])
    llm.turns[-1] = ("submit_findings", {"summary_ko": "", "videos": [{"video": "A", "what_zh": "机场跑步", "useful": False}]})
    assert wc.find(workspace(), llm, PLAN, {}, folder, scenes_of(), FakeTube()) == [] and not llm.turns


def test_candidates_are_judged_in_small_groups_and_a_lost_group_costs_only_itself(monkeypatch):
    rows = [{"id": "C%02d" % i, "shot": (i + 1) // 2, "last": 10} for i in range(1, 27)]
    parts = wc.batches(rows)
    assert [len(p) for p in parts] == [12, 12, 2] and all(a[-1]["shot"] != b[0]["shot"] for a, b in zip(parts, parts[1:]))
    monkeypatch.setattr(wc, "_judge", lambda ws, llm, scenes, part: None if part[0]["id"] == "C01" else {"clips": [grade(c["id"], 2) for c in part]})
    good, no = wc.judge(workspace(), None, [], rows)
    assert len(good) == 14 and len(no) == 12 and set(no.values()) == {"没有得到判断"}
    monkeypatch.setattr(wc, "_judge", lambda *a: None)
    with pytest.raises(RuntimeError):  # 하나도 못 받았으면 실패로 남겨 다음에 다시 한다
        wc.judge(workspace(), None, [], rows)


def test_trouble_means_pictures_only_and_another_try_next_time(folder):
    class Shut(FakeTube):
        def search(self, query):
            raise cs.Blocked("429")
    ws = workspace()
    broken = type("Broken", (), {"create": lambda *a, **k: 1 / 0})()
    assert wc.find(ws, broken, PLAN, {}, folder, scenes_of(), Shut()) == [] and "clips" not in json.loads((folder / "material.json").read_text())
    none = FakeLLM(("submit_findings", {"summary_ko": "", "videos": []}), ("search_recordings", {"query": "x"}), ("submit_findings", {"summary_ko": "", "videos": []}))
    assert wc.find(workspace(), none, PLAN, {}, folder, scenes_of(), FakeTube()) == [] and json.loads((folder / "material.json").read_text())["clips"] == []  # 찾아봤는데 없으면 다시 찾지 않는다


def test_a_failed_download_is_replaced_by_the_next_candidate(folder):
    class Shaky(FakeTube):
        def fetch(self, video, at, length, height, out):
            if height == wc.FULL and 290 < at < 320:
                raise RuntimeError("ffmpeg: 240초가 지나도 끝나지 않음")
            return super().fetch(video, at, length, height, out)

    llm = FakeLLM(*script_of([grade("C01", 3), grade("C02", 3, "同一场戏"), grade("C03", 3), grade("C04", 0, "矛盾")], shots=(shot(1, at("5:00"), at("6:00")), shot(2, at("8:00")), shot(3, at("9:00")))))
    clips = wc.find(workspace(), llm, PLAN, {}, folder, scenes_of(), Shaky())
    assert [(c["shot"], c["grade"]) for c in clips] == [(1, "同一场戏"), (2, "正是这件事")]
    assert json.loads((folder / "material.json").read_text())["clip_notes"][-1] == {"shot": 3, "used": False, "why_zh": "A 9:00 和台词矛盾：坠机"}


# ── 화면에 끼우기 ─────────────────────────────────────────

class Clock:
    def at(self, text, other):
        return {"把尸体": 14.0, "马上": 10.5}.get(text, other)


def scene(*pics):
    return {"no": 1, "start": 10.0, "end": 17.0, "card": None, "clock": Clock(), "d": {"pictures": [{"image": p, "from": "", "label": "", "focus": None} for p in pics]}}


@pytest.mark.parametrize("pics, clips, shown", [
    (["I1"], [("", 8.0)], [("V0", 10.0)]),                                        # 녹화가 镜头 전체
    (["I1"], [("", 5.0), ("把尸体", 5.0)], [("V0", 10.0), ("V1", 13.9)]),          # 말이 바뀌면 다음 녹화
    (["I1"], [("把尸体", 5.0)], [("I1", 10.0), ("V0", 13.9)]),                     # 앞은 그림
    (["I1"], [("马上", 8.0)], [("V0", 10.0)]),                                     # 앞이 너무 짧으면 처음부터
    (["I1", "I2"], [("", 4.0)], [("V0", 10.0), ("I2", 13.4)]),                     # 모자라는 뒤는 그림
    (["I1"], [("", 2.0)], [("I1", None)]),                                        # 너무 짧은 녹화는 쓰지 않는다
    ([], [("把尸体", 6.0)], [("V0", 10.0)])])
def test_recordings_take_their_place_without_freezing(pics, clips, shown):
    s = scene(*pics)
    fp.with_clips([s], [{"id": "V%d" % i, "shot": 1, "from": f, "length": n} for i, (f, n) in enumerate(clips)])
    assert [(p["image"], p.get("at")) for p in s["d"]["pictures"]] == [(i, pytest.approx(t) if t else None) for i, t in shown]
