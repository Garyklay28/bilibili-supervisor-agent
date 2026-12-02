"""8 영상 해부 (실시간 수집 → 거르기 → 해부 → 做法手册) 오프라인 테스트: 가짜 Aside + 가짜 LLM."""
import copy
import json
import subprocess
import time
from types import SimpleNamespace

import pytest

import main as cli
from bili_agent import config
from bili_agent.agents.supervisor import BiliSupervisor
from bili_agent.agents.workers import w8_dissector as w8
from bili_agent.agents.workers.w4_analyst import h_lookup_evidence
from bili_agent.agents.workers.w5_planner import h_get_plan_context
from bili_agent.contracts import BiliTask
from bili_agent.tools import aside_live, live_crawl, playbook, team_db
from bili_agent.tools.aside_live import LiveError
from bili_agent.tools.alias_store import AliasStore
from bili_agent.workspace import Workspace

from .test_pipeline import no_net  # noqa: F401 (fixture)
from .test_plan import ScriptedLLM, _tu

NOW = int(time.time())


def bv(i):
    return "BV%010d" % i


def hit(i, title="标题", tag="原神", days=1, author=None, duration="2:0", play=None, desc=""):
    return {"bvid": bv(i), "title": title, "description": desc, "tag": tag, "play": play or 1000 * (100 - i), "like": 10, "favorites": 5,
            "review": 3, "danmaku": 20, "duration": duration, "pubdate": NOW - days * 86400, "author": author or "up%d" % i, "pic": "//i0.hdslb.com/a.jpg"}


def page(i, subtitle=True, title="标题"):
    sub = [{"from": k * 10, "to": k * 10 + 8, "text": "第%s句话说的内容" % "甲乙丙丁戊己庚辛"[k], "music": 0.1} for k in range(8)]
    return {"bvid": bv(i), "title": title, "desc": "d", "duration": 100, "pubdate": NOW, "pic": "", "author": "up%d" % i, "tags": ["原神"],
            "stat": {"view": 1000 * (i + 1), "like": 50, "coin": 20, "favorite": 10, "share": 5, "reply": 3, "danmaku": 20}, "login": True,
            "subtitle_langs": ["ai-zh"] if subtitle else [], "subtitle_lang": "ai-zh" if subtitle else None,
            "subtitle": sub if subtitle else [], "chapters": [], "frames": [{"at": 1, "jpeg_b64": "AA=="}]}


class FakeAside:
    def __init__(self, hits, pages=None, plain=None):
        self.hits, self.plain, self.pages, self.calls = hits, plain, pages or {}, []

    def __call__(self, js, params):
        self.calls.append(params["url"])
        if "search.bilibili" in params["url"]:
            rows = self.plain if (self.plain is not None and "order=click" not in params["url"]) else self.hits
            return {"ready": True, "list": copy.deepcopy(rows)}
        i = params["url"].split("/video/")[1].strip("/")
        return next((copy.deepcopy(p) for p in [self.pages.get(i) or page(int(i[2:]))]))


@pytest.fixture
def alias():
    return AliasStore.load()


@pytest.fixture
def aside(monkeypatch):
    def _use(*a, **kw):
        f = FakeAside(*a, **kw)
        monkeypatch.setattr(aside_live, "_run", f)
        return f
    return _use


# ── 수집·거르기 ─────────────────────────────────────────
def test_old_videos_are_dropped_by_code(aside):
    # 실측: 일부 키워드에서 빌리빌리가 기간 조건을 무시하고 몇 년 전 영상을 섞는다
    aside([hit(1, days=3000), hit(2)], plain=[hit(2), hit(3, play=10 ** 7)])
    assert [r["bvid"] for r in aside_live.search("原神", 14)] == [bv(3), bv(2)]


@pytest.mark.parametrize("kw,reason", [
    (dict(tag="搞笑"), "都没有这个游戏"), (dict(duration="2:30:00"), "直播回放"), (dict(author="原神"), "官方账号"),
    (dict(author="BLG电子竞技俱乐部"), "官方账号"), (dict(title="王者荣耀新英雄", tag="原神"), "标题写的是别的游戏"),
    (dict(tag="原神,我的世界"), "同时写了别的游戏")])
def test_irrelevant_videos_are_excluded_with_reason(alias, kw, reason):
    g = alias.resolve("原神")
    assert reason in live_crawl.exclude_reason(aside_live._search_row(hit(1, **kw)), g, alias)
    assert live_crawl.exclude_reason(aside_live._search_row(hit(1, title="没有游戏名", tag="原神")), g, alias) is None


def test_two_per_author_cache_and_widening(aside, alias, monkeypatch):
    g = alias.resolve("原神")
    f = aside([hit(i, author="同一人") for i in range(1, 6)])
    r = live_crawl.find(g, alias)
    assert len(r["candidates"]) == 2 and not r["enough"] and r["days"] == config.LIVE_WIDE_DAYS  # 부족하면 30일로 넓힘
    n = len(f.calls)
    assert live_crawl.find(g, alias)["from_cache"] and len(f.calls) == n
    assert not live_crawl.find(g, alias, refresh=True)["from_cache"] and len(f.calls) > n
    monkeypatch.setattr(config, "LIVE_CACHE_H", 0)
    assert not live_crawl.find(g, alias)["from_cache"]


def test_no_result_is_reported(aside, alias):
    aside([])
    with pytest.raises(LiveError) as e:
        live_crawl.find(alias.resolve("原神"), alias)
    assert e.value.kind == "empty"


def _cli(monkeypatch, stdout="", exc=None):
    seen = {}

    def run(cmd, **kw):
        seen["cmd"], seen["js"] = cmd, open(cmd[-1], encoding="utf-8").read()
        if exc:
            raise exc
        return SimpleNamespace(stdout=stdout, stderr="")
    monkeypatch.setattr(aside_live.shutil, "which", lambda n: "/x/aside")
    monkeypatch.setattr(aside_live.subprocess, "run", run)
    return seen


@pytest.mark.parametrize("stdout,exc,kind", [
    ("", None, "not_running"), (aside_live.MARK + "{broken", None, "bad_output"),
    (aside_live.MARK + '{"risk": true, "r": {}}', None, "risk"), (aside_live.MARK + '{"error": "x"}', None, "bad_output"),
    ("", subprocess.TimeoutExpired("aside", 1), "timeout")])
def test_aside_problems_have_clear_kinds(monkeypatch, stdout, exc, kind):
    _cli(monkeypatch, stdout, exc)
    with pytest.raises(LiveError) as e:
        aside_live._run("", {"url": "x"})
    assert e.value.kind == kind


def test_not_installed():
    with pytest.raises(LiveError) as e:
        aside_live.search("原神", 14)
    assert e.value.kind == "not_installed"


def test_game_name_cannot_become_code(monkeypatch):
    seen = _cli(monkeypatch, aside_live.MARK + '{"r": {"ready": true, "list": []}}')
    with pytest.raises(LiveError):
        aside_live.search('"; alert(1); //` ${x} $(rm -rf ~)', 14)
    first = next(x for x in seen["js"].splitlines() if x.startswith("const P"))
    url = json.loads(first[len("const P = "):-1])["url"]
    assert " " not in url and '"' not in url and "`" not in url and "$" not in url
    assert len(seen["cmd"]) == 4 and seen["cmd"][1:3] == ["repl", "--file"]


def test_cover_only_from_bilibili_image_host(monkeypatch):
    monkeypatch.undo()
    assert aside_live.cover_image("http://127.0.0.1/a.jpg") is None
    assert aside_live.cover_image("https://evil.com/i0.hdslb.com.jpg") is None


def test_unknown_game_is_temporary(alias):
    ws = Workspace(BiliTask(intent="game_deep_dive", game="全新的游戏"), alias)
    g = ws.requested_game
    assert g["zh"] == "全新的游戏" and g["game_id"].startswith("custom_") and ws.alias.resolve_id(g["game_id"]) == g
    assert alias.resolve("全新的游戏") is None                                # 사전 원본은 그대로
    assert team_db._game_id(g["game_id"]) is None and team_db._game_id("genshin_impact") == "genshin_impact"
    assert live_crawl.exclude_reason(aside_live._search_row(hit(1, tag="全新的游戏")), g, ws.alias) is None


# ── 해부 검사 ───────────────────────────────────────────
def good(d_title="标题", **kw):
    r = {"summary_ko": "요약", "relevant": True, "relevance_reason_zh": "是", "video_kind": "攻略",
         "hook": {"type": "提问", "start": 0, "end": 5, "what_zh": "反问"},
         "segments": [{"role": "开场", "start": 0, "end": 10, "what_zh": "抛问题", "quote_zh": "第甲句话说的"}],
         "interaction_points": [{"at": 70, "kind": "求三连关注", "quote_zh": "第辛句话"}],
         "title_pattern_zh": "结果+疑问", "cover_notes_zh": "大字", "why_it_works": [{"claim_zh": "直接", "basis": "字幕"}]}
    r.update(kw)
    return r


def detail(i=1, **kw):
    d = {"subtitle": page(i)["subtitle"], "subtitle_lang": "ai-zh", "duration_sec": 100}
    d.update(kw)
    return d


@pytest.mark.parametrize("change,bad", [
    ({}, None),
    ({"segments": [{"role": "开场", "start": 0, "end": 10, "what_zh": "x", "quote_zh": "编出来的话"}]}, "자막에 없음"),
    ({"segments": [{"role": "开场", "start": 60, "end": 70, "what_zh": "x", "quote_zh": "第甲句话说的"}]}, "자막에 없음"),  # 다른 시각
    ({"segments": [{"role": "开场", "start": 0, "end": 300, "what_zh": "x", "quote_zh": "第甲句话说的"}]}, "벗어남"),
    ({"segments": []}, "나눠야"), ({"hook": None}, "형식"), ({"segments": [{"role": "开场"}]}, "형식"),
    ({"why_it_works": [{"claim_zh": "这样一定会火", "basis": "数据"}]}, "예측"),
    ({"relevant": False, "segments": None}, None)])
def test_dissection_must_match_subtitles(change, bad):
    r = w8.check_dissection(detail(), good(**change))
    assert (r is None) if bad is None else bad in r


def test_few_wrong_quotes_are_removed_not_rewritten():
    # 2026-12-02 실제 실행: 인용 몇 개 때문에 통째로 다시 써서 비용이 두 배가 됐다
    ok = {"role": "信息点", "start": 0, "end": 10, "what_zh": "x", "quote_zh": "第甲句话说的"}
    r = good(segments=[dict(ok), dict(ok), dict(ok, quote_zh="编出来的话")],
             interaction_points=[{"at": 70, "kind": "求三连关注", "quote_zh": "没说过"}])
    assert w8.check_dissection(detail(), r) is None
    assert w8.drop_unverified(detail(), r) == 2 and len(r["segments"]) == 2 and r["interaction_points"] == []


def test_nested_fields_sent_as_text_are_accepted():
    r = good()
    r["hook"] = json.dumps(r["hook"], ensure_ascii=False)
    r["segments"] = json.dumps(r["segments"], ensure_ascii=False)
    assert w8.check_dissection(detail(), r) is None
    assert isinstance(w8.coerce(r)["hook"], dict) and isinstance(w8.coerce(r)["segments"], list)
    assert "형식" in w8.check_dissection(detail(), good(hook="그냥 글자"))


def test_rank_word_is_not_another_game(alias):
    v = aside_live._search_row(hit(1, title="双服第一泽拉斯 2446分王者", tag="最强王者,英雄联盟,LOL"))
    assert live_crawl.exclude_reason(v, alias.resolve("英雄联盟"), alias) is None


def test_without_subtitles_no_guessing():
    d = detail(subtitle=[])
    assert w8.tier_of(d) == "B" and "비워야" in w8.check_dissection(d, good())
    assert w8.check_dissection(d, good(segments=[], interaction_points=[], why_it_works=[])) is None
    songs = [dict(s, music=1.0) for s in page(1)["subtitle"]]
    assert w8.tier_of(detail(subtitle=songs)) == "B"                          # 노래 가사는 말이 아니다
    assert w8.tier_of(detail(subtitle_lang="ai-en")) == "B"


def test_long_subtitles_say_where_they_stop():
    long = [{"from": k * 3, "to": k * 3 + 3, "text": "很长的一句话" * 10, "music": 0} for k in range(800)]
    text = w8.subtitle_text(detail(subtitle=long))
    assert len(text) < w8.MAX_SUBTITLE_CHARS + 200 and "之后的内容不要推断" in text


def test_conclusions_need_support_and_known_numbers():
    c = playbook.check_conclusions([
        {"topic": "开场", "statement_zh": "两条都先放结果", "support_bvids": ["a", "b", "ghost"]},
        {"topic": "标题", "statement_zh": "只有一条用问句", "support_bvids": ["a"]},
        {"topic": "标题", "statement_zh": "没有依据", "support_bvids": ["ghost"]},
        {"topic": "互动", "statement_zh": "互动率达到 37%", "support_bvids": ["a", "b"]},
        {"topic": "互动", "statement_zh": "这样做一定会火", "support_bvids": ["a", "b"]},
        {"topic": "结构节奏", "statement_zh": "第 12 秒进入正题", "support_bvids": ["a", "b"]}], ["a", "b"], '{"start": 12}')
    assert [(k["statement_zh"][:2], k["level"]) for k in c["kept"]] == [("两条", "共性"), ("第 ", "共性"), ("只有", "单例")]
    assert c["kept"][0]["support_bvids"] == ["a", "b"] and len(c["dropped"]) == 3


def _pb(conclusions, n=4, enough=True):
    vs = [{"bvid": bv(i), "title": "标[题]%d" % i, "author": "up%d" % i, "metrics": {"view": 10000 * i}} for i in range(1, n + 1)]
    return {"game": {"zh": "原神"}, "fetched_at": "2026-12-02T23:00:00", "days": 14, "enough": enough, "videos": vs, "conclusions": conclusions,
            "stats": {"videos": n, "duration_sec": {"median": 214}, "engagement_rate_pct": {"median": 5.22}, "in_official_activity": 2}}


def _c(topic, sup, tip="照这样做。第二句不要。"):
    return {"topic": topic, "statement_zh": "x", "how_to_use_zh": tip, "support_bvids": [bv(i) for i in sup],
            "level": "共性" if len(sup) > 1 else "单例"}


def test_summary_is_one_screen():
    sm = playbook.summary(_pb([_c("封面", [1, 2, 3]), _c("封面", [1, 2]), _c("选题", [1, 2, 3, 4]), _c("开场", [2, 3]), _c("标题", [1]),
                               _c("结构节奏", [3, 4]), _c("互动", [3, 4])]))
    assert [t["topic"] for t in sm["tips"]] == ["选题", "开场", "结构节奏", "封面"]  # 주제마다 하나, 근거 많은 순 4개, 单例 제외
    assert all(t["tip_zh"] == "照这样做。" for t in sm["tips"]) and [r["bvid"] for r in sm["references"]] == [bv(3), bv(2), bv(4)]
    same = _pb([_c("选题", [1, 2, 3, 4])])
    for v in same["videos"][1:]:
        v["author"] = "同一人"
    assert [r["bvid"] for r in playbook.summary(same)["references"]] == [bv(4), bv(1)]  # UP 주 한 명에 하나
    md = playbook.summary_markdown(sm)
    assert "3 分 34 秒" in md and "5.2%" in md and "2/4" in md and "[标题3]" in md and len(md.splitlines()) < 18


def test_summary_marks_weak_evidence():
    md = playbook.summary_markdown(playbook.summary(_pb([_c("开场", [1]), _c("标题", [1, 2])], enough=False)))
    assert "样本不足" in md and "只有 1 条视频这样做" in md
    assert "没有通过检查的结论" in playbook.summary_markdown(playbook.summary(_pb([])))


# ── 전체 흐름 ───────────────────────────────────────────
class LiveLLM(ScriptedLLM):
    """해부 담당은 bad 에 든 영상을 '무관' 으로, lie 에 든 영상은 첫 제출에서 없는 말을 인용한다."""

    def __init__(self, script=None, bad=(), lie=()):
        super().__init__()
        if script:
            self.SUPERVISOR_SCRIPT = script
        self.bad, self.lie, self.seen, self.contexts = set(bad), set(lie), [], []

    def create(self, system, messages, tools, **kw):
        names = [t["name"] for t in tools]
        props = tools[-1].get("input_schema", {}).get("properties", {}) if names[-1:] == ["submit_findings"] else {}
        if "relevant" in props:
            text = json.dumps(messages[0]["content"], ensure_ascii=False)
            b = next(x for x in (bv(i) for i in range(60)) if x in text)
            self.seen.append(b)
            sub = good(relevant=b not in self.bad)
            if b in self.lie and len(messages) == 1:
                sub["segments"][0]["quote_zh"] = "编出来的话"
            if '\\"tier\\": \\"B\\"' in text:
                sub.update(segments=[], interaction_points=[], why_it_works=[])
        elif "conclusions" in props:
            sub = {"summary_ko": "수책", "conclusions": [{"topic": "开场", "statement_zh": "先提问", "support_bvids": list(dict.fromkeys(self.seen))}]}
        else:
            if "get_plan_context" in names and len(messages) > 1:
                self.contexts.append(messages[-1]["content"][0]["content"])
            return super().create(system, messages, tools, **kw)
        self.n += 1
        return SimpleNamespace(stop_reason="tool_use", content=[_tu("submit_findings", sub, self.n)])


D = "delegate"
PRE = [(D, {"worker": w, "instruction": "x"}) for w in ("collector", "normalizer", "scorer", "analyst")]
CUT = (D, {"worker": "dissector", "instruction": "game_id=genshin_impact"})
PLAN = (D, {"worker": "planner", "instruction": "x"})
DONE = ("submit_report", {"summary_ko": "보고합니다."})


def run(script, game="原神", **kw):
    llm = LiveLLM(script, **kw)
    sup = BiliSupervisor(llm=llm, alias_store=AliasStore.load())
    return sup.run(BiliTask(intent="game_deep_dive", game=game)).to_dict(), llm, sup


def test_dissect_then_plan(no_net, aside, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "LIVE_DISSECT", True)
    aside([hit(i) for i in range(1, 15)], pages={bv(3): page(3, subtitle=False)})
    d, llm, sup = run(PRE + [PLAN, CUT, CUT, PLAN, DONE], bad=[bv(2)], lie=[bv(4)])
    bad = [r for r in d["agent_trace"] if r["event"] == "tool:delegate" and not r["ok"]]
    assert len(bad) == 2                                                      # 해부 전 planner, 두 번째 해부 → 거부
    pb = d["playbook"]
    assert [v["bvid"] for v in pb["videos"]] == [bv(i) for i in (1, 3, 4, 5, 6, 7, 8, 9)]  # 무관한 2번은 빼고 다음 후보로 채움
    assert llm.seen.count(bv(4)) == 2                                         # 없는 말을 인용 → 거부 → 다시
    assert {v["bvid"]: v["tier"] for v in pb["videos"]}[bv(3)] == "B" and pb["stats"]["tiers"] == {"A": 7, "B": 1}
    assert any(x["bvid"] == bv(2) and "无关" in x["reason"] for x in pb["skipped"])
    assert pb["conclusions"][0]["level"] == "共性" and bv(2) not in pb["conclusions"][0]["support_bvids"]
    assert "做法手册" in llm.contexts[-1]
    # 手册 영상은 모두 100초라, 60초 기획안은 H6(그 게임의 흔한 길이)에서만 걸린다
    assert {e["code"] for e in d["plan_validation"]["rule_check"]["errors"]} == {"H6"} and d["plan"]["status"] == "needs_review"
    assert list(d["agent_stages"]) == ["collector", "normalizer", "scorer", "analyst", "dissector", "planner"]
    md = playbook.to_markdown(pb)
    assert "https://www.bilibili.com/video/%s/" % bv(1) in md and "共性" in md
    json.dumps(d)
    assert pb["summary"]["tips"] and pb["summary"]["videos"] == 8


def test_failure_continues_without_playbook(no_net, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "LIVE_DISSECT", True)                         # Aside 없음
    d, llm, _ = run(PRE + [CUT, PLAN, DONE])
    assert d["playbook"] is None and d["plan"]["status"] == "validated"
    assert any("실시간 수집 실패(not_installed)" in w for w in d["warnings"]) and "playbook" not in llm.contexts[-1]


def test_risk_page_stops_opening_more(aside, alias, monkeypatch):
    f = aside([hit(i) for i in range(1, 15)])

    def risky(js, params):
        if "/video/" in params["url"]:
            f.calls.append(params["url"])
            raise LiveError("risk", "验证")
        return FakeAside.__call__(f, js, params)
    monkeypatch.setattr(aside_live, "_run", risky)
    ws = Workspace(BiliTask(intent="game_deep_dive", game="原神"), alias)
    r = w8.run(ws, LiveLLM())
    assert not r["ok"] and sum("/video/" in c for c in f.calls) == 1 and "playbook" not in ws.cache


def test_few_videos_marked_insufficient(aside, alias):
    aside([hit(1), hit(2)])
    ws = Workspace(BiliTask(intent="game_deep_dive", game="原神"), alias)
    r = w8.run(ws, LiveLLM())
    assert r["ok"] and not r["enough"] and any("样本不足" in w for w in ws.warnings)
    assert "样本不足" in playbook.to_markdown(ws.cache["playbook"])
    assert h_lookup_evidence(ws, keyword=bv(1))["playbook_videos"][0]["bvid"] == bv(1)
    assert any(k.startswith("playbook") for k in h_get_plan_context(ws))


def test_off_by_default(no_net):  # noqa: F811
    d, _, _ = run(PRE + [CUT, PLAN, DONE])
    assert d["playbook"] is None and d["plan"]["status"] == "validated"
    assert sum(r["event"] == "tool:delegate" and not r["ok"] for r in d["agent_trace"]) == 1


def test_live_command(no_net, aside, monkeypatch, capsys, tmp_path):  # noqa: F811
    aside([hit(i) for i in range(1, 9)])
    assert cli.cmd_live(["--list"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["zh"]
    monkeypatch.setattr("builtins.input", lambda p: "新游戏甲")
    aside([hit(i, tag="新游戏甲") for i in range(1, 9)])
    assert cli.cmd_live([]) == 0
    out = capsys.readouterr().out
    assert "不在别名词典里" in out and "保留 8 条" in out
    monkeypatch.setattr(aside_live, "_run", lambda js, p: (_ for _ in ()).throw(LiveError("not_running", "꺼짐")))
    assert cli.cmd_live(["--game", "英雄联盟"]) == 2


def test_no_empty_playbook_file(aside, monkeypatch, tmp_path, capsys):
    # 2026-12-02 실제 실행: API 키가 거부됐는데(401) 빈 手册 파일이 만들어졌다
    aside([hit(i) for i in range(1, 9)])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "LLM", lambda: None)
    monkeypatch.setattr(w8, "_ask", lambda ws, *a, **k: ws.warnings.append("API 401"))
    assert cli.cmd_live(["--game", "原神", "--dissect"]) == 2
    assert not list(tmp_path.glob("outputs/playbook_*")) and "API 401" in capsys.readouterr().err
