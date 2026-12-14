"""9 素材: 페이지에서 그림 찾기, 추리기, 镜头 배정 검사 (네트워크·API 키 없음)."""
import io
import json
import socket
import threading
import urllib.error
from types import SimpleNamespace as NS

import pytest
from PIL import Image, ImageDraw

from bili_agent import config
from bili_agent.agents.workers import w9_material as mt
from bili_agent.contracts import BiliTask
from bili_agent.tools import web_images as wi
from bili_agent.tools.alias_store import AliasStore
from bili_agent.workspace import Workspace

PAGE = """<html><head><title>Rainy Day Fund guide</title><meta property="og:image" content="/up/house-1024x576.png"></head><body>
<header><img src="/up/logo-400.webp" width="400" height="210"></header>
<article><h1>Jason's House</h1><p>An unclosed paragraph
<figure><img width="1920" height="1080" src="/up/box.jpg" alt="The open cashbox"><figcaption>Take the <b>envelope</b> first</figcaption></figure>
<h2>Where is Dolores</h2><img width="1024" height="576" src="data:image/svg+xml,x" data-src="/up/snake-1024x576.png" data-srcset="/up/snake-1024x576.png 1024w, /up/snake-300x169.png 300w" alt="Dolores and her eggs">
<a href="/w/File:X"><img src="/images/thumb/Stash-GTAVI-RainyDayFund.png/300px-Stash-GTAVI-RainyDayFund.png?70347" width="300" height="169"></a>
<img src="/up/me.jpg" width="50" height="50"><img src="/up/strip.jpg" width="1920" height="200"></article>
<aside><img width="768" height="432" src="/up/other-game-768x432.jpg" alt="Another game"></aside></body></html>"""
BASE = "https://guide.example/post"


def jpeg(w=1920, h=1080, seed=0):
    im = Image.new("RGB", (w, h), (20, 20, 20))
    d = ImageDraw.Draw(im)
    for i in range(6):
        x = (seed * 137 + i * 211) % 900 / 1000
        d.rectangle([x * w, i * h / 6, (x + 0.1) * w, (i + 1) * h / 6], fill=(250 - seed * 9 % 200, 200, 40 * i))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class Web:
    """Fetcher 자리에 끼우는 가짜 웹."""

    def __init__(self, files):
        self.files, self.asked, self.lock, self.refused, self.ok = files, [], threading.Lock(), {}, set()

    def get(self, url, limit):
        with self.lock:
            self.asked.append(url)
        host = url.split("/")[2]
        if host in self.refused:
            raise wi.Blocked("x")
        if self.files.get(url) == 403:
            self.refused[host] = "HTTP 403"
        if not isinstance(self.files.get(url), tuple):
            raise urllib.error.HTTPError(url, 404, "x", {}, None)
        kind, data = self.files[url]
        if kind.startswith("image/"):
            self.ok.add(host)
        return url, kind, data


# ── 페이지 읽기 ───────────────────────────────────────────

def test_page_images_carry_caption_heading_and_the_biggest_address():
    title, rows, _ = wi.images_in(BASE, PAGE)
    by = {r["name"]: r for r in rows}
    assert title == "Rainy Day Fund guide" and set(by) == {"house.png", "box.jpg", "snake.png", "2560px-Stash-GTAVI-RainyDayFund.png", "other-game.jpg"}
    assert by["box.jpg"]["caption"] == "Take the envelope first" and by["box.jpg"]["heading"] == "Jason's House"
    assert by["snake.png"]["urls"][0] == "https://guide.example/up/snake.png" and by["snake.png"]["heading"] == "Where is Dolores"
    assert by["2560px-Stash-GTAVI-RainyDayFund.png"]["urls"][0].endswith("/thumb/Stash-GTAVI-RainyDayFund.png/2560px-Stash-GTAVI-RainyDayFund.png")
    assert by["other-game.jpg"]["side"] and by["house.png"]["lead"] and not by["box.jpg"]["side"]


@pytest.mark.parametrize("small,big", [
    ("https://a.com/x-768x432.jpg", ["https://a.com/x.jpg"]),
    ("https://img1.gamersky.com/i/1_S.jpg", ["https://img1.gamersky.com/i/1.jpg"]),
    ("https://static.wikia.nocookie.net/g/images/a/ab/X.png/revision/latest/scale-to-width-down/300?cb=1", ["https://static.wikia.nocookie.net/g/images/a/ab/X.png/revision/latest?cb=1"]),
    ("https://a.com/_next/image?url=%2Fp%2Fx.png&w=640&q=75", ["https://a.com/p/x.png"]),
    ("https://a.com/x.jpg", []),
])
def test_small_addresses_become_original_ones(small, big):
    assert wi.bigger(small) == big


def test_words_split_file_names_and_chinese():
    assert {"rainy", "day", "fund", "stash"} <= wi.words("Stash-GTAVI-RainyDayFund.png") and {"杰森", "小屋"} <= wi.words("杰森的小屋")
    assert "game" not in wi.words("official game screenshot")


# ── 안전하게 받기 ─────────────────────────────────────────

@pytest.mark.parametrize("url,ip", [("http://localhost/x", "127.0.0.1"), ("https://a.com/x", "192.168.0.4"), ("https://a.com/x", "169.254.169.254"), ("https://a.com/x", "::1")])
def test_private_addresses_are_refused(monkeypatch, url, ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 443))])
    with pytest.raises(wi.Blocked):
        wi.check_public(url)


def test_only_plain_web_addresses(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("198.18.0.9", 443))])  # 프록시 프로그램의 가짜 주소는 통과
    wi.check_public("https://a.com/x")
    for bad in ("file:///etc/passwd", "ftp://a.com/x", "https://a.com:8443/x"):
        with pytest.raises(wi.Blocked):
            wi.check_public(bad)


class Reply(io.BytesIO):
    headers = {"content-type": "text/html"}

    def geturl(self):
        return BASE


def fetcher(monkeypatch, answers):
    f, asked = wi.Fetcher(), []
    monkeypatch.setattr(config, "WEB_INTERVAL_S", 0)
    monkeypatch.setattr(wi, "check_public", lambda u: None)

    def opened(req, timeout):
        asked.append(req.full_url)
        a = answers[req.full_url]
        if isinstance(a, int):
            raise urllib.error.HTTPError(req.full_url, a, "x", {}, None)
        return Reply(a)
    f.opener = NS(open=opened)
    return f, asked


def test_robots_and_refusals_are_respected(monkeypatch):
    f, asked = fetcher(monkeypatch, {"https://a.com/robots.txt": b"User-agent: *\nDisallow: /private", "https://a.com/private/1": b"x", "https://a.com/ok": b"fine",
                                     "https://b.com/robots.txt": 404, "https://b.com/1": 403, "https://b.com/2": b"x", "https://c.com/robots.txt": 403})
    assert f.get("https://a.com/ok", 99)[2] == b"fine"
    with pytest.raises(wi.Blocked):
        f.get("https://a.com/private/1", 99)
    with pytest.raises(urllib.error.HTTPError):
        f.get("https://b.com/1", 99)
    with pytest.raises(wi.Blocked):  # 한 번 거절한 사이트에는 다시 묻지 않는다
        f.get("https://b.com/2", 99)
    with pytest.raises(urllib.error.HTTPError):
        f.get("https://c.com/1", 99)
    assert "https://a.com/private/1" not in asked and "https://b.com/2" not in asked and "https://c.com/1" not in asked


def test_a_site_that_drips_data_is_dropped(monkeypatch):
    f, asked = fetcher(monkeypatch, {"https://a.com/robots.txt": 404, "https://a.com/1": b"x" * 10, "https://a.com/2": b"x"})
    now = [0.0]
    monkeypatch.setattr(wi.time, "monotonic", lambda: now.__setitem__(0, now[0] + 40) or now[0])
    with pytest.raises(TimeoutError):
        for _ in range(9):
            f.answers = f.get("https://a.com/1", 99)
    with pytest.raises(wi.Blocked):
        for _ in range(9):
            try:
                f.get("https://a.com/2", 99)
            except TimeoutError:
                pass


def test_too_big_files_are_refused(monkeypatch):
    f, _ = fetcher(monkeypatch, {"https://a.com/robots.txt": 404, "https://a.com/1": b"x" * 100})
    with pytest.raises(wi.Blocked):
        f.get("https://a.com/1", 50)


# ── 내려받기 ─────────────────────────────────────────────

def row(name, *urls, **kw):
    return dict({"urls": list(urls) or ["https://a.com/" + name], "alt": name, "caption": "", "name": name, "heading": "", "near": "", "side": False, "lead": False,
                 "page_url": BASE, "page_title": "t"}, **kw)


def test_download_falls_back_resizes_and_merges_the_same_picture(tmp_path):
    web = Web({"https://a.com/small.jpg": ("image/jpeg", jpeg(1200, 675, 1)), "https://b.com/big.jpg": ("image/jpeg", jpeg(3840, 2160, 1)),
               "https://a.com/other.jpg": ("image/jpeg", jpeg(1920, 1080, 3)), "https://a.com/tiny.jpg": ("image/jpeg", jpeg(640, 360, 4)),
               "https://a.com/fake.jpg": ("image/jpeg", b"<html>not an image")})
    got = wi.download([row("small.jpg", "https://a.com/gone.jpg", "https://a.com/small.jpg"), row("big", "https://b.com/big.jpg", page_url="https://b.com/p"),
                       row("other.jpg"), row("tiny.jpg"), row("fake.jpg")], tmp_path, web)
    assert [(r["id"], r["w"], r["url"]) for r in got] == [("I01", 2560, "https://b.com/big.jpg"), ("I02", 1920, "https://a.com/other.jpg")]
    assert got[0]["also"][0]["page_url"] == "https://b.com/p" and Image.open(tmp_path / "I01.jpg").size == (2560, 1440)
    assert json.dumps(got) and len(wi.thumb(tmp_path / "I01.jpg", 768)) < 200_000


# ── 추리기 ───────────────────────────────────────────────

def test_rank_prefers_matching_words_and_the_page_the_shot_cites():
    rows = [row("a.jpg", alt="Jason on a boat"), row("b.jpg", alt="Rainy Day Fund envelope", page_url="https://z.com/1"), row("c.jpg", alt="Rainy Day Fund envelope"),
            row("d.jpg", alt="fishing rod on the dock"), row("e.jpg", alt="Jason at the dock", side=True)]
    needs = [{"shot": 1, "want_zh": "", "keywords_en": ["Rainy Day Fund", "Jason"]}, {"shot": 2, "want_zh": "", "keywords_en": ["fishing rod", "dock"]}]
    got = [r["name"] for r in mt.rank(needs, rows, {BASE: {1}}, 4)]
    assert got[:2] == ["c.jpg", "d.jpg"] and got[2] == "b.jpg" and len(got) == 4


# ── 두 담당 + 전체 ────────────────────────────────────────
PLAN = {"plan_id": "p1", "titles": ["应急金"], "facts": [{"id": "F1", "claim_zh": "a", "url": BASE, "quote": "the envelope"}, {"id": "F2", "claim_zh": "b"}],
        "shots": [{"no": 1, "start_sec": 0, "end_sec": 6, "source": "游戏画面", "visual_zh": "信封", "line_zh": "应急金", "screen_text_zh": "", "fact_ids": ["F1"]},
                  {"no": 2, "start_sec": 6, "end_sec": 9, "source": "图示", "visual_zh": "时间线", "line_zh": "第三章", "screen_text_zh": "", "fact_ids": ["F2"]}]}
WIKI = "https://wiki.example/House"
NEEDS = [{"shot": 1, "want_zh": "信封特写", "keywords_en": ["Rainy Day Fund", "cashbox"]}, {"shot": 2, "want_zh": "房子", "keywords_en": ["house"]}]


def use(name, inp, i=1):
    return NS(type="tool_use", id="t%d" % i, name=name, input=dict({"summary_ko": "x"}, **inp))


def turn(*blocks):
    return NS(stop_reason="tool_use", content=list(blocks))


def searched(*urls):
    return [NS(type="server_tool_use", name="web_search", id="s", input={"query": "Jason House wiki"}),
            NS(type="web_search_tool_result", tool_use_id="s", content=[NS(type="web_search_result", url=u, title="t") for u in urls])]


class Claude:
    def __init__(self, *turns):
        self.turns, self.calls = list(turns), []

    def create(self, system, messages, tools, **kw):
        self.calls.append((list(messages), tools, kw))
        return self.turns.pop(0)


def workspace():
    return Workspace(BiliTask(intent="game_deep_dive", game="原神"), AliasStore.load())


def web():
    return Web({BASE: ("text/html; charset=utf-8", PAGE.encode()), WIKI: ("text/html", b"<img src='/w/house.jpg' alt='House after the fire' width=1920 height=1080>"),
                "https://guide.example/up/box.jpg": ("image/jpeg", jpeg(seed=1)), "https://guide.example/up/snake.png": ("image/jpeg", jpeg(seed=2)),
                "https://wiki.example/w/house.jpg": ("image/jpeg", jpeg(seed=3)), "https://guide.example/up/house.png": ("image/jpeg", jpeg(seed=4))})


def pick(image="I01", **kw):
    return dict({"image": image, "fit": "正好", "shows_zh": "盒子", "focus": [0.5, 0.5, 0.2, 0.2], "mark": "无"}, **kw)


def run(tmp_path, *turns):
    ws, llm, w = workspace(), Claude(*turns), web()
    return mt.find(ws, llm, PLAN, {"zh": "原神", "en": "Genshin"}, tmp_path, w), ws, llm, w


def test_find_goes_from_cited_pages_to_assigned_pictures(tmp_path):
    r, ws, llm, w = run(tmp_path, turn(*searched(WIKI), use("submit_findings", {"needs": NEEDS, "pages": [{"url": WIKI, "why_zh": "x"}]})),
                        turn(use("submit_findings", {"shots": [{"no": 1, "picks": [pick()], "missing_zh": ""}, {"no": 2, "picks": [pick()], "missing_zh": ""}], "bad": [{"image": "I99", "why_zh": "x"}]})))
    assert w.asked[0] == BASE and WIKI in w.asked and r["searches"] == ["Jason House wiki"]
    assert {i["alt"] for i in r["images"]} >= {"The open cashbox", "Dolores and her eggs", "House after the fire"} and r["shots"][0]["picks"][0]["image"] == "I01" and r["bad"] == []
    assert [(p["cited"], bool(p["error"])) for p in r["pages"]] == [(True, False), (False, False)]
    assert json.loads((tmp_path / "material.json").read_text(encoding="utf-8")) == json.loads(json.dumps(r)) and (tmp_path / "img" / "I01.jpg").exists()
    shown = llm.calls[1][0][0]["content"]
    assert sum(b["type"] == "image" for b in shown) == len(r["images"]) <= 100 and "信封特写" in shown[0]["text"]
    assert llm.calls[0][1][0]["name"] == "web_search" and llm.calls[0][1][0]["max_uses"] == config.MATERIAL_SEARCHES


DONE = turn(use("submit_findings", {"shots": [{"no": 1, "picks": [pick()], "missing_zh": ""}, {"no": 2, "picks": [pick()], "missing_zh": ""}], "bad": []}))
ATM = NEEDS + [{"shot": 2, "want_zh": "取款机", "keywords_en": ["ATM", "BuckMe"]}]


def feedback(llm, n):
    return llm.calls[n][0][-1]["content"][0]["content"]


def test_scout_is_told_what_is_still_missing_and_made_up_addresses_are_never_opened(tmp_path):
    first = use("submit_findings", {"needs": ATM, "pages": [{"url": "https://made.up/x", "why_zh": "x"}]})
    r, ws, llm, w = run(tmp_path, turn(first), turn(*searched("https://atm.example/1"), use("submit_findings", {"needs": [], "pages": [{"url": "https://atm.example/1", "why_zh": "x"}]})),
                        turn(use("submit_findings", {"needs": [], "pages": []})), DONE)
    assert "不在搜索结果里" in feedback(llm, 1) and "镜头 2 取款机（ATM、BuckMe）" in feedback(llm, 1) and "还没有打开这个游戏的 wiki" in feedback(llm, 1)
    assert "镜头 1" not in feedback(llm, 1) and "https://atm.example/1 HTTP 404" in feedback(llm, 2)
    assert "https://made.up/x" not in w.asked and len(r["needs"]) == 3  # 먼저 받은 needs 는 다시 내지 않아도 남는다
    assert len(llm.calls) == 4  # 새로 찾은 것이 없으면 더 돌려보내지 않는다


def test_an_open_wiki_is_searched_by_name_for_free(tmp_path):
    ws, llm = workspace(), Claude(turn(*searched("https://wiki.example/w/House"), use("submit_findings", {"needs": ATM, "pages": [{"url": "https://wiki.example/w/House", "why_zh": "x"}]})), DONE)
    w = web()
    head = b"<meta name='generator' content='MediaWiki 1.43'><title>House</title>"
    w.files.update({"https://wiki.example/w/House": ("text/html", head), "https://wiki.example/w/ATM": ("text/html", head + b"<img src='/i/atm.jpg' alt='An ATM' width=1920 height=1080>"),
                    "https://wiki.example/i/atm.jpg": ("image/jpeg", jpeg(seed=5))})
    r = mt.find(ws, llm, PLAN, {"zh": "原神"}, tmp_path, w)
    assert "An ATM" in {i["alt"] for i in r["images"]} and len(llm.calls) == 2
    assert {p["url"]: p["error"] for p in r["pages"]} == {BASE: "", "https://wiki.example/w/House": "", "https://wiki.example/w/ATM": ""}  # 없던 문서는 남기지 않는다


def test_wiki_names_use_the_language_of_the_wiki():
    need = [{"shot": 1, "keywords_en": ["fishing rod", "Key Lento", "dock"], "keywords_zh": ["体力"]}]
    opened = [{"wiki": "https://a.com/w/", "title": "House - Wiki"}, {"wiki": "", "title": "攻略"}]
    assert mt.wiki_guesses(need, mt.wikis({}, opened)) == ["https://a.com/w/Fishing_rod", "https://a.com/w/Key_Lento", "https://a.com/w/Dock"]
    assert mt.wiki_guesses(need, mt.wikis({}, [{"wiki": "https://b.com/ys/", "title": "角色 - 原神WIKI"}])) == ["https://b.com/ys/%E4%BD%93%E5%8A%9B"]
    assert mt.wikis({"game_id": "gta6"}, ()) == {"https://gta.wiki/w/": False} and mt.wikis({"game_id": "eggy_party"}, ()) == {}


def test_known_wikis_belong_to_games_we_support():
    assert set(config.GAME_WIKI) <= {g["game_id"] for g in AliasStore.load().games}
    assert all(base.startswith("https://") and base.endswith("/") and lang in ("zh", "en") for base, lang in config.GAME_WIKI.values())


def test_a_name_shared_by_many_shots_does_not_count_as_found():
    rows = [dict(alt="Jason's House", caption="", heading="", near="", name="", side=False, page_url="https://a.com/x", page_title="")]
    need = lambda no, *k: {"shot": no, "want_zh": "", "keywords_en": list(k), "keywords_zh": []}  # noqa: E731
    needs = [need(1, "Jason's House"), need(2, "Jason's House", "police", "red area", "minimap"), need(3, "Jason's House")]
    assert [n["shot"] for n in mt.gaps(needs, rows)] == [2] and mt.gaps(needs[:2], rows) == []


def test_empty_shots_are_asked_about_once_with_pictures_that_could_serve(tmp_path):
    empty = turn(use("submit_findings", {"shots": [{"no": 1, "picks": [], "missing_zh": "缺"}, {"no": 2, "picks": [pick()], "missing_zh": ""}], "bad": []}))
    r, ws, llm, _ = run(tmp_path, turn(use("submit_findings", {"needs": NEEDS, "pages": []})), empty, empty)
    assert "镜头 1 → I0" in feedback(llm, 2) and "镜头 2 →" not in feedback(llm, 2)
    assert len(llm.calls) == 3 and r["shots"][0]["picks"] == []  # 그래도 비우면 그대로 둔다


def test_a_site_that_shows_text_but_refuses_pictures_does_not_count(tmp_path):
    ws, w = workspace(), web()
    for k in [k for k in w.files if "/up/" in k]:
        w.files[k] = 403
    r = mt.find(ws, None, PLAN, {"zh": "原神"}, tmp_path, w)
    assert r is None and ws.warnings and sum("/up/" in u for u in w.asked) == 1  # 한 번 거절당하면 나머지는 묻지 않는다


def test_bad_assignments_are_sent_back_then_dropped(tmp_path):
    bad = {"shots": [{"no": 1, "picks": [pick("I77"), pick(), pick(), pick("I02", focus=[0.9, 0.2, 9, -1], fit="?", mark="?")], "missing_zh": ""}], "bad": []}
    r, ws, llm, _ = run(tmp_path, turn(use("submit_findings", {"needs": NEEDS, "pages": []})), *[turn(use("submit_findings", bad))] * 3)
    why = llm.calls[2][0][-1]["content"][0]["content"]
    assert "I77" in why and "[2]" in why
    assert [p["image"] for p in r["shots"][0]["picks"]] == ["I01", "I02"]
    assert r["shots"][0]["picks"][1]["focus"] == [0, 0, 1, 1] and r["shots"][0]["picks"][1]["fit"] == "背景" and r["shots"][0]["picks"][1]["mark"] == "无"
    assert r["shots"][1] == {"no": 2, "picks": [], "missing_zh": ""}


def test_a_shot_without_pictures_must_say_what_is_missing():
    shots = PLAN["shots"]
    empty = {"shots": [{"no": 1, "picks": [], "missing_zh": ""}, {"no": 2, "picks": [], "missing_zh": ""}]}
    assert ["镜头 1" in p for p in mt.pick_problems(empty, shots, set())] == [True]  # 图示 镜头 는 비어 있어도 된다
    many = {"shots": [{"no": 1, "picks": [pick()] * 4, "missing_zh": ""}, {"no": 2, "picks": [], "missing_zh": ""}]}
    assert mt.pick_problems(many, shots, {"I01"}) == []  # 넘친 것은 코드가 뺀다


def test_pictures_the_picker_itself_calls_wrong_are_replaced(tmp_path):
    def answer(*picks):
        return turn(use("submit_findings", {"shots": [{"no": 1, "when_zh": "烧毁后", "picks": list(picks), "missing_zh": ""}, {"no": 2, "when_zh": "", "picks": [pick()], "missing_zh": ""}], "bad": []}))
    old, german = pick("I02", clash_zh="图里房子还没烧"), pick("I03", ui="其他语言")
    r, ws, llm, _ = run(tmp_path, turn(use("submit_findings", {"needs": NEEDS, "pages": []})), answer(old, german), *[answer(pick(clash_zh="无"), german)] * 2)
    assert "I02 图里房子还没烧" in feedback(llm, 2) and "I03 菜单不是中文或英文" in feedback(llm, 2)
    assert "I02" not in feedback(llm, 2).split("这些镜头还空着")[1]  # 방금 뺀 그림을 다시 권하지 않는다
    assert [p["image"] for p in r["shots"][0]["picks"]] == ["I01"]


def test_a_picture_is_used_three_times_and_first_pictures_come_first():
    row = lambda no, *ids: {"no": no, "picks": [pick(i) for i in ids]}  # noqa: E731
    keep = mt.usable_picks([row(1, "I02", "I01"), row(2, "I01"), row(3, "I01"), row(4, "I01"), row(5, "I01")], {"I01", "I02"})
    assert [[p["image"] for p in keep[n]] for n in range(1, 6)] == [["I02"], ["I01"], ["I01"], ["I01"], []]


def test_scan_only_uses_no_model(tmp_path):
    ws, w = workspace(), web()
    r = mt.find(ws, None, PLAN, {"zh": "原神"}, tmp_path, w)
    assert r["shots"] == [] and r["images"][0]["alt"] == "The open cashbox" and WIKI not in w.asked and not ws.cache.get("usage")


def test_failed_scout_stops_with_a_warning(tmp_path):
    r, ws, _, w = run(tmp_path, NS(stop_reason="refusal", content=[]))
    assert r is None and ws.warnings and WIKI not in w.asked
