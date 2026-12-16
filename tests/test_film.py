"""10 剪辑: 읽는 말, 시각, 연출 검사, 카메라, 카드 (네트워크·API 키·배음 프로그램 없음)."""
import json
import math
import struct
import subprocess
import wave

import pytest
from PIL import Image, ImageDraw

from bili_agent import config, film_maker
from bili_agent.agents.workers import w10_director as di
from bili_agent.contracts import BiliTask
from bili_agent.tools import film_page as fp
from bili_agent.tools import film_voice as fv
from bili_agent.tools.alias_store import AliasStore
from bili_agent.workspace import Workspace

NONE = {"type": "无"}


# ── 읽는 말 ───────────────────────────────────────────────

@pytest.mark.parametrize("text, said", [
    ("就剩这 $5,000", "就剩这五千美元"), ("$15,000", "一万五千美元"), ("小保底55%", "小保底百分之五十五"), ("但有10%几率触发", "但有百分之十的几率触发"),
    ("2026年", "二零二六年"), ("GTA6", "GTA6"), ("10086", "一万零八十六"), ("20010", "二万零一十"), ("105", "一百零五"), ("1.5 倍", "一点五倍"),
    ("做完《What's in the bag?》后", "做完 What's in the bag 后"), ("50%+5%=55%", "百分之五十加百分之五等于百分之五十五")])
def test_numbers_are_read_in_chinese(text, said):
    assert fv.speak(text) == said


def test_lines_are_grouped_for_one_breath_and_keep_their_place():
    line = "怎么取：进卧室，找到床边松动的地板，PS 按三角，Xbox 按 Y，打开藏匿处。"
    parts = fv.clauses(line)
    assert all(line[c["at"]:].startswith(c["show"]) for c in parts)
    rows = fv.script([{"no": 1, "line_zh": line}])
    assert rows[0]["say"].startswith("怎么取？") and all(fv.weight(r["say"]) <= fv.LONG + 1 for r in rows)
    assert "".join(c["show"] for r in rows for c in r["parts"]) == "".join(c["show"] for c in parts)
    assert fv.script([{"no": 7, "line_zh": line}])[0]["id"] == rows[0]["id"]  # 같은 말이면 다시 읽지 않는다


def test_western_marks_are_read_like_chinese_ones():
    """2026-12-14 완성본: 대사가 영어식 쉼표라 한 덩어리로 읽혀 말 중간이 0.9초씩 비었다."""
    assert fv.full("先说结论:想要1,000美元,好吗?") == "先说结论：想要1,000美元，好吗？" and fv.full("3:30 见!") == "3:30 见！"
    say = [r["say"] for r in fv.script([{"no": 1, "line_zh": "射柯克,或者谁也不射,选择决定奖励。"}])]
    assert say == ["射柯克，或者谁也不射，选择决定奖励。"]
    assert "bag 后房子开放" in fv.script([{"no": 1, "line_zh": "做完《What's in the bag?》后房子开放。"}])[0]["say"]


def test_no_scrap_is_read_alone():
    """'四、' 만 따로 읽으면 다른 사람 목소리처럼 들렸다."""
    line = "四、臭猿其实叫哈里·谢里克，十年前失踪，被沼泽孢子毁容，柯克明知如此仍追捕他。"
    rows = fv.script([{"no": 1, "line_zh": line}])
    assert rows[0]["say"].startswith("第四，臭猿") and rows[0]["parts"][0]["show"] == "四"  # 화면 글은 그대로
    assert all(fv.weight(r["say"]) >= fv.SHORT for r in rows)


def test_clause_times_snap_to_real_pauses():
    t = fv.split_times([5, 5], 4.0, [(1.8, 2.1)])
    assert t == [(0.0, 1.8), (2.1, 4.0)]
    assert fv.split_times([5, 5], 4.0, [(0.3, 0.4)]) == [(0.0, 2.0), (2.0, 4.0)]  # 멀리 있는 쉼에는 붙이지 않는다


# ── 연출 검사 ─────────────────────────────────────────────

SHOTS = [{"no": 1, "source": "游戏画面", "line_zh": "钱都没了，就剩这 $5,000。", "screen_text_zh": "只剩 $5,000", "visual_zh": "信封", "start_sec": 0, "end_sec": 4},
         {"no": 2, "source": "图示", "line_zh": "终章会清空随身现金、活期余额和地板下存款。", "screen_text_zh": "终章：全清空", "visual_zh": "三张卡片", "start_sec": 4, "end_sec": 10},
         {"no": 3, "source": "游戏画面", "line_zh": "你是第二章就取了，还是等第三章？评论区说说。", "screen_text_zh": "", "visual_zh": "", "start_sec": 10, "end_sec": 15}]
IMAGES = {"I01": {"id": "I01", "file": "I01.jpg", "w": 2048, "h": 1152, "page_url": "https://www.guide.example/a"}, "I02": {"id": "I02", "file": "I02.jpg", "w": 2048, "h": 1152, "page_url": "https://wiki.example/b"}}


def pick(i, fit="正好"):
    return {"image": i, "fit": fit, "shows_zh": "x", "focus": [0.3, 0.3, 0.2, 0.2], "mark": "无"}


PICKS = {1: [pick("I01"), pick("I02")], 2: [], 3: [pick("I02", "背景")]}


def shot(no, pictures=(), card=NONE, **k):
    return dict({"no": no, "section": False, "pictures": list(pictures), "card": card, "keywords": [], "mood": "无"}, **k)


def good():
    return {"shots": [shot(1, [{"image": "I01", "from": "钱都没了", "label": "信封", "box": [300, 200, 420, 300]}], keywords=["$5,000", "没有的词"]),
                      shot(2, card={"type": "并列", "title": "终章会清空", "from": "会清空", "items": [{"text": "随身现金", "from": "随身现金", "state": "划掉", "note": "清空"}, {"text": "活期余额", "from": "活期余额"}]}, section=True),
                      shot(3, [{"image": "I02", "from": "", "label": "", "box": []}], {"type": "二选一", "title": "", "from": "你是", "items": [{"text": "第二章就取"}, {"text": "等第三章"}]})]}


def test_a_good_direction_passes_untouched():
    rows, bad = di.clean(good(), SHOTS, PICKS, IMAGES)
    assert bad == []
    assert rows[0]["keywords"] == ["$5,000"] and rows[0]["pictures"][0]["focus"][0] < 300 / 1024
    assert [r["card"]["type"] for r in rows] == ["无", "并列", "二选一"]


@pytest.mark.parametrize("change, told", [
    (lambda s: s[1]["card"]["items"][0].update(text="$9,999"), "分镜里没有这些数字：9999"),
    (lambda s: s[1]["card"]["items"][0].update(text="这是一段写得非常长的说明文字"), "太长"),
    (lambda s: s[1]["card"].update(items=[]), "要有 2–4 项"),
    (lambda s: s[1].update(card=NONE), "要有卡片"),
    (lambda s: s[0]["pictures"][0].update(image="I09"), "不能用 I09"),
    (lambda s: s[0]["pictures"][0].update(box=[]), "没有 box"),
    (lambda s: s[0]["pictures"][0].update(box=[300, 200, 4000, 300]), "box 不在图里"),
    (lambda s: s[0]["pictures"].append({"image": "I02", "from": "不存在的话", "label": "", "box": []}), "不在台词里"),
    (lambda s: s.pop(), "镜头 3 没有写")])
def test_bad_parts_are_named_and_dropped_but_every_shot_survives(change, told):
    sub = good()
    change(sub["shots"])
    rows, bad = di.clean(sub, SHOTS, PICKS, IMAGES)
    assert told in "；".join(bad)
    assert [r["no"] for r in rows] == [1, 2, 3] and rows[0]["pictures"] and rows[1]["card"]["type"] != "无"


def test_plain_direction_needs_no_model():
    rows, raw = di.direct(None, None, {"shots": SHOTS}, {"shots": [{"no": n, "picks": p} for n, p in PICKS.items()], "images": list(IMAGES.values())}, None, {})
    assert raw is None and [len(r["pictures"]) for r in rows] == [2, 0, 1]
    assert rows[1]["card"] == {"type": "大字", "title": "终章", "items": [{"text": "全清空"}]}


def test_find_ignores_spaces_and_marks():
    assert di.find("就剩这 $5,000，", "$5,000") == 4
    assert di.find("做完《What's in the bag?》后", "whats in the bag") == 3
    assert di.find("abc", "") == -1


# ── 시각·카메라·카드 ─────────────────────────────────────

def tone(path, sec):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 5))) for i in range(int(8000 * sec))))


def voiced(tmp_path, shots=SHOTS):
    rows = fv.script(shots)
    for r in rows:
        w = [fv.weight(fv.speak(c["show"])) for c in r["parts"]]
        r["length"] = sum(w) / 4.6
        r["file"] = str(tmp_path / (r["id"] + ".wav"))
        tone(r["file"], 0.1)
        r["times"] = fv.split_times(w, r["length"], [])
    return rows


def test_cards_stay_long_enough_and_items_follow_the_voice(tmp_path):
    rows, _ = di.clean(good(), SHOTS, PICKS, IMAGES)
    scenes, length = fp.timeline(SHOTS, rows, voiced(tmp_path))
    assert scenes[0]["start"] == 0 and all(a["end"] == b["start"] for a, b in zip(scenes, scenes[1:])) and length == round(scenes[-1]["end"], 2)
    for s in scenes[1:]:
        c = s["card"]
        read, least = fp.hold(s["d"]["card"])
        assert c["off"] - c["on"] >= least and c["off"] - c["times"][-1] >= read - 0.01 and c["times"] == sorted(c["times"])
    assert scenes[1]["card"]["times"][1] > scenes[1]["card"]["times"][0] + 0.5  # 두 번째 항목은 그 말을 할 때 나온다


def test_only_cards_with_little_text_may_leave_early():
    assert fp.hold({"title": "臭猿支线奖金", "items": [{"text": "10000美元"}]}) == (fp.LIGHT_READ, fp.LIGHT_MIN)
    assert fp.hold({"title": "三种选择的奖金", "items": [{"text": "射臭猿"}, {"text": "射柯克"}, {"text": "不开枪"}]}) == (fp.READ, fp.CARD_MIN)


def test_a_card_without_a_cue_waits_for_its_words(tmp_path):
    line = {"no": 1, "source": "游戏画面", "line_zh": "先说第一个：第一章里你拿不到这个信封，游戏不给选项，回去之后才能取，别着急慢慢来就好了。", "screen_text_zh": "", "visual_zh": "", "start_sec": 0, "end_sec": 9}
    card = {"type": "大字", "title": "第一章拿不到信封", "items": []}
    d = [dict(shot(1, [{"image": "I01", "from": "", "label": "", "focus": None}], card))]
    s = fp.timeline([line], d, voiced(tmp_path, [line]))[0][0]
    said = next(a for c, a, _ in s["clock"].parts if c["show"].startswith("第一章里"))
    assert said - 0.2 <= s["card"]["on"] <= said and s["card"]["off"] < s["end"] - 1  # 그 말을 할 때 나와서, 읽고 나면 그림을 보여 준다
    told = fp.timeline([dict(line, source="图示")], d, voiced(tmp_path, [line]))[0][0]
    assert told["card"]["off"] == told["end"]  # 图示 는 카드가 내용이다


def test_progress_splits_names_from_numbers():
    html = fp.card_body({"type": "进度", "title": "攒钱", "items": [{"text": "现在 $5,000"}, {"text": "目标 $15,000"}]}, 1, [1.2, 2.0], [])
    assert html.count("目标") == 1 and "<small>现在</small>" in html and "width:33.3%" in html


def test_missing_titles_are_told_and_alarms_are_rationed():
    sub = good()
    sub["shots"][1]["card"]["title"] = ""
    for s in sub["shots"]:
        s["mood"] = "警报"
    rows, bad = di.clean(sub, SHOTS, PICKS, IMAGES)
    assert "没有 title" in "；".join(bad) and rows[1]["card"]["title"] == "终章"  # 分镜 의 화면 글에서 빌린다
    assert [r["mood"] for r in rows] == ["警报", "警报", "无"]


def test_the_camera_never_leaves_the_picture():
    for kind in ("push", "close", "pull", "pan", "hold"):
        for f in ([0, 0, 0.1, 0.1], [0.85, 0.85, 0.15, 0.15], [0, 0, 1, 1], [0.4, 0.4, 0.05, 0.05]):
            pts, _ = fp.camera(kind, 0, 4, f, 2.5, 1)
            for _, x, y, z, _ in pts:
                assert z >= 1.04 and x - 0.5 / z >= -0.001 and x + 0.5 / z <= 1.001 and y - 0.5 / z >= -0.001 and y + 0.5 / z <= 1.001


def test_a_site_logo_is_cut_away_and_the_focus_moves_with_it(tmp_path):
    im = Image.new("RGB", (1600, 900), (90, 120, 90))
    ImageDraw.Draw(im).rectangle([0, 0, 180, 110], fill=(255, 0, 0))
    im.save(tmp_path / "a.png")
    r = fp.prepare(tmp_path / "a.png", [0.5, 0.5, 0.2, 0.2], "左上", tmp_path / "o.jpg")
    out = Image.open(tmp_path / "o.jpg")
    assert out.size == (1920, 1080) and all(out.getpixel((x, y))[0] < 200 for x in range(0, 400, 40) for y in range(0, 200, 20))
    assert r["focus"][2] == pytest.approx(0.2 / 0.85, abs=0.01)


def fake_assets(tmp_path):
    """FILM_ASSETS 대신 쓰는 가짜 효과음·음악 폴더. 진짜 파일은 저장소에 올리지 않으므로, 내려받은 사람도 테스트가 돌게 한다."""
    assets = tmp_path / "assets"
    (assets / "sounds").mkdir(parents=True), (assets / "music").mkdir()
    for n in fp.VOLUME:
        (assets / "sounds" / (n + ".mp3")).write_bytes(b"x")
    for m in fp.MUSIC:
        (assets / "music" / (m + ".mp3")).write_bytes(m.encode())
    (assets / "gsap.min.js").write_text("//")
    return assets


def test_a_recording_plays_for_its_shot_and_names_its_maker(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "FILM_ASSETS", fake_assets(tmp_path))
    (tmp_path / "img").mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=60:duration=14", "-pix_fmt", "yuv420p", str(tmp_path / "img" / "r.mp4")], check=True)
    line = {"no": 1, "source": "游戏画面", "line_zh": "臭猿被扛上直升机，柯克支付一万美元，起飞后臭猿苏醒，直升机坠毁，所有人都死在了这里。", "screen_text_zh": "", "visual_zh": "", "start_sec": 0, "end_sec": 9}
    clip = {"id": "V01", "shot": 1, "from": "", "file": "img/r.mp4", "at": 1.0, "length": 12.0, "crop": [0.1, 0.04, 0.8], "by": "YouTube @someone CC BY"}
    material = {"images": [], "shots": [{"no": 1, "picks": []}], "clips": [clip]}
    made = fp.build({"shots": [line]}, material, tmp_path / "img", [shot(1)], voiced(tmp_path, [line]), tmp_path / "p")
    assert made["length"] > fp.CUT_MAX and len(made["cuts"]) == 1  # 녹화는 길어도 같은 화면으로 다시 자르지 않는다
    frames = sorted((tmp_path / "p" / "img" / "V01_0").glob("*.jpg"))
    assert len(frames) == made["cuts"][0]["n"] >= made["length"] * fp.FPS and Image.open(frames[0]).size == (1600, 900)
    html = (tmp_path / "p" / "index.html").read_text(encoding="utf-8")
    assert "录像 YouTube @someone CC BY · AI 配音" in html and '"n": %d' % len(frames) in html and "r.mp4" not in html


def test_a_tag_avoids_the_side_with_game_text():
    im = Image.new("RGB", (1920, 1080), (80, 30, 160))
    d = ImageDraw.Draw(im)
    for x in range(760, 1160, 12):
        d.rectangle([x, 480, x + 5, 525], fill=(255, 255, 255))  # 위쪽에 글자처럼 촘촘한 무늬
    assert fp._tag_side(im, [0.4, 0.5, 0.2, 0.1]) == "below"
    assert fp._tag_side(im, [0.4, 0.2, 0.2, 0.1]) == ""
    assert fp._tag_side(im, [0.4, 0.2, 0.2, 0.6]) == "in"


def test_a_tall_thing_stays_inside_the_frame():
    f = [0.54, 0.22, 0.17, 0.7]
    pts, _ = fp.camera("push", 0, 4, f, 2.5, 1)
    assert all(f[3] * z <= 0.85 for _, _, _, z, _ in pts)


def test_sounds_are_few_and_apart():
    got = fp.choose_sounds([(t, 0.4, "impact-bass-1") for t in range(0, 60, 2)] + [(30.5, 0, "pop")], 60)
    assert len(got) <= 60 / fp.SOUND_EVERY and all(b[0] - a[0] >= fp.SOUND_GAP for a, b in zip(got, got[1:]))


def test_every_card_type_draws():
    item = {"大字": [], "数字": ["$5,000"], "进度": ["$5,000", "$15,000"], "算式": ["50%", "+", "5%", "=", "55%"], "求关注": ["点赞", "关注"], "按键": ["三角", "Y"]}
    for kind, (low, _, _, _, _) in di.CARDS.items():
        items = [{"text": t, "sub": "50%", "note": "清空", "state": "坏" if i == 1 else "划掉"} for i, t in enumerate(item.get(kind) or ["甲", "乙"])]
        items = [] if kind == "大字" else items
        hits = []
        html = fp.card_body({"type": kind, "title": "标题<b>", "items": items, "stamp": "未证实"}, 1.0, [1.5 + i for i in range(len(items))], hits)
        assert "data-fx" in html and "<b>标" not in html and "标题<b>" not in html and html.count("<div") == html.count("</div>"), kind
        assert all(name in fp.VOLUME or not name for _, _, name in hits), kind


def test_a_folder_with_everything_comes_out(tmp_path, monkeypatch):
    assets, mat = fake_assets(tmp_path), tmp_path / "mat"
    (mat / "img").mkdir(parents=True)
    for i in IMAGES:
        Image.new("RGB", (2048, 1152), (80, 90, 100)).save(mat / "img" / (i + ".jpg"))
    (mat / "material.json").write_text(json.dumps({"shots": [{"no": n, "picks": p} for n, p in PICKS.items()], "images": list(IMAGES.values())}))
    monkeypatch.setattr(config, "FILM_ASSETS", assets)
    monkeypatch.setattr(fv, "make", lambda rows, voice: tmp_path)
    monkeypatch.setattr(fv, "measure", lambda rows, folder: voiced(tmp_path))
    ws = Workspace(BiliTask(intent="game_deep_dive", game="gta6"), AliasStore.load())
    made = film_maker.make(ws, None, {"shots": SHOTS}, mat, tmp_path / "out", given=good())
    html = (tmp_path / "out" / "project" / "index.html").read_text()
    assert "AI 配音" in html and "Kevin MacLeod" in html and "guide.example" in html and "信封" in html
    assert "<b>$5,000</b>" in html and "data-fx=\"stamp\"" in html
    assert all(c["s"] <= made["length"] for c in made["cuts"]) and [c["s"] for c in made["cuts"]] == sorted(c["s"] for c in made["cuts"])
    for name in {c["img"] for c in made["cuts"]}:
        assert (tmp_path / "out" / "project" / "img" / name).exists()
    assert made["music"] == "crypto" and (tmp_path / "out" / "project" / "a" / "music.mp3").read_bytes() == b"crypto" and 'data-volume="0.24"' in html

    # 2026-12-15 사용자: 창작자가 고른 곡을 쓰고, 소리 크기를 맞추고, 곡 이름을 적는다
    made = film_maker.make(ws, None, {"shots": SHOTS}, mat, tmp_path / "loud", given=good(), music="volatile")
    html = (tmp_path / "loud" / "project" / "index.html").read_text()
    assert made["music"] == "volatile" and (tmp_path / "loud" / "project" / "a" / "music.mp3").read_bytes() == b"volatile"
    assert "Volatile Reaction" in html and "Crypto" not in html and 'data-volume="%s"' % fp.music_volume("volatile") in html
    assert fp.music_volume("volatile") < 0.1 < 0.24 < fp.music_volume("investigations") <= 0.4

    # 2026-12-16 사용자: 창작자가 고른 화면 스타일의 겉모습만 덧붙는다. 기본은 霓虹
    made = film_maker.make(ws, None, {"shots": SHOTS}, mat, tmp_path / "pop", given=good(), style="variety")
    html = (tmp_path / "pop" / "project" / "index.html").read_text()
    assert made["style"] == "variety" and fp.css("variety") in html and "综艺花字" in html and not (tmp_path / "pop" / "project" / "style.css").exists()
    assert "综艺花字" not in (tmp_path / "loud" / "project" / "index.html").read_text()


def test_recordings_are_looked_for_after_the_cards_and_only_once(tmp_path, monkeypatch):
    (tmp_path / "material.json").write_text(json.dumps({"shots": [{"no": n, "picks": p} for n, p in PICKS.items()], "images": list(IMAGES.values())}))
    monkeypatch.setattr(fv, "make", lambda rows, voice: tmp_path)
    monkeypatch.setattr(fv, "measure", lambda rows, folder: voiced(tmp_path))
    monkeypatch.setattr(fp, "build", lambda plan, material, *a: {"length": 1.0, "cuts": material["clips"], "sounds": []})
    asked = []

    def clips(scenes):
        asked.append([(s["no"], bool(s["card"])) for s in scenes])
        m = json.loads((tmp_path / "material.json").read_text())
        (tmp_path / "material.json").write_text(json.dumps(dict(m, clips=["V01"])))

    for _ in range(2):
        ws = Workspace(BiliTask(intent="game_deep_dive", game="gta6"), AliasStore.load())
        assert film_maker.make(ws, None, {"shots": SHOTS}, tmp_path, tmp_path / "out", given=good(), clips=clips)["cuts"] == ["V01"]
    assert asked == [[(1, False), (2, True), (3, True)]]


# ── 연출 담당과의 대화 ───────────────────────────────────

def test_the_director_sees_the_pictures_and_gets_one_chance_to_fix(tmp_path, monkeypatch):
    for i in IMAGES:
        Image.new("RGB", (2048, 1152)).save(tmp_path / (i + ".jpg"))
    seen = {}

    def loop(llm, ws, name, system, tools, handlers, first, terminal, steps, terminal_check=None, multi_turn=None):
        wrong = good()
        wrong["shots"][1]["card"]["items"][0]["text"] = "$9,999"
        seen.update(name=name, first=first, system=system, told=terminal_check(wrong), ok=terminal_check(good()))
        return good(), []

    monkeypatch.setattr("bili_agent.agents.loop.run_tool_loop", loop)
    ws = Workspace(BiliTask(intent="game_deep_dive", game="gta6"), AliasStore.load())
    rows, raw = di.direct(ws, object(), {"shots": SHOTS, "titles": ["t"]}, {"shots": [{"no": n, "picks": [dict(p) for p in v]} for n, v in PICKS.items()], "images": list(IMAGES.values())}, tmp_path, {1: 4.0})
    assert len([c for c in seen["first"] if c["type"] == "image"]) == 2 and "1024×576" in json.dumps(seen["first"], ensure_ascii=False)
    assert "9999" in seen["told"] and seen["ok"] is None and "{{CARDS}}" not in seen["system"] and "求关注" in seen["system"]
    assert raw == good() and rows[1]["card"]["type"] == "并列"


def test_each_style_only_adds_its_own_look():
    # 2026-12-16 사용자: 成片 전에 화면 스타일을 고른다. 霓虹 은 지금 그대로이고, 나머지는 그 위에 덧붙인다
    base = fp.css()
    assert fp.css("neon") == base and fp.css("nope") == base and fp.style_of("nope") == "neon" and "综艺" not in base
    for style in fp.STYLES[1:]:
        sheet = fp.css(style)
        assert sheet.startswith(base) and "#scan { display: none; }" in sheet[len(base):], style
        assert "transform" not in sheet[len(base):], style  # 카드는 GSAP 이 움직인다. CSS transform 을 걸면 움직임이 깨진다
    assert fp.css("clean") != fp.css("variety")


def test_unknown_music_falls_back_and_credits_name_the_track():
    from bili_agent import site_film
    assert fp.music_of("nope") == "crypto" and fp.music_volume("nope") == 0.24
    assert "“Heroic Age” Kevin MacLeod (incompetech.com)，CC BY 4.0" in site_film.credits([], [], "heroic")
    assert "“Crypto” Kevin MacLeod" in site_film.credits([])
