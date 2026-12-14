"""5 기획안 · 资料 조사: 창작자가 방향을 정한 작업 (네트워크·API 키 없음)."""
import json
from types import SimpleNamespace as NS

import pytest

from bili_agent import config
from bili_agent.agents.workers import w5_planner as w5
from bili_agent.agents.workers import w5_researcher as rs
from bili_agent.contracts import BiliTask
from bili_agent.tools.alias_store import AliasStore
from bili_agent.workspace import Workspace

from .test_plan import _tu
from .test_plan_loop import ws_ready

TOPIC = "第三章的杰森露西娅如何去健身维持肌肉"
GTA = {"game_id": "gta6", "zh": "侠盗猎车手6", "ko": "GTA 6", "en": "Grand Theft Auto VI", "aliases": ["GTA6", "GTA 6"]}
TEXT = ("In Chapter 1, the equipment is behind Jason's house. Three exercises is often enough for a day. Membership costs $1,800. "
        "The game launched on 19 November 2026. Press L2 + R2 to lift.")
U = "https://guide.example/gym"
WHERE = {"claim_zh": "第1章就能在杰森家屋后用器材", "url": U, "quote": "In Chapter 1, the equipment is behind Jason's house", "question_id": "Q2",
         "corrects_zh": "创作者说第三章，其实第1章就能练"}
HOW = {"claim_zh": "每天练3个动作通常就够", "url": U, "quote": "Three exercises is often enough for a day", "question_id": "Q1"}
PRICE = {"claim_zh": "GTA6 最贵的会员要1800美元", "url": U, "quote": "Membership costs $1,800", "question_id": "Q3"}
QS = [("Q1", rs.FOUND), ("Q2", rs.FOUND), ("Q3", rs.FOUND)]


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(config, "PLAN_RESEARCH", True)
    monkeypatch.setattr(config, "WIKI", False)
    monkeypatch.setattr(config, "TOPIC_MIN_FACTS", 3)  # 분량·출처 수 요구는 아래 전용 테스트에서만 켠다
    monkeypatch.setattr(config, "TOPIC_MIN_SITES", 1)


def searched(*queries, pages=0):
    out = [NS(type="server_tool_use", name="web_search", id="s%d" % i, input={"query": q}) for i, q in enumerate(queries)]
    for i in range(pages):
        url = U if i == 0 else "%s/%d" % (U, i)
        out += [NS(type="server_tool_use", name="web_fetch", id="f%d" % i, input={"url": url}),
                NS(type="web_fetch_tool_result", tool_use_id="f%d" % i, content=NS(type="web_fetch_result", url=url, retrieved_at="2026-12-13", content=NS(
                    type="document", title="Gym", source=NS(type="text", data=TEXT))))]
    return out


def answer(*facts, qs=QS, kind=rs.FACTUAL, before=(), **kw):
    body = {"summary_ko": "조사", "kind": kind, "topic_zh": "怎么健身保持肌肉", "angle_zh": "a", "alternatives_zh": [],
            "questions": [{"id": i, "question_zh": "问题" + i, "status": s, "answer_zh": "答"} for i, s in qs], "facts": [dict(f) for f in facts], **kw}
    return NS(stop_reason="tool_use", content=list(before) + [_tu("submit_findings", body, 900)])


class Model:
    def __init__(self, *turns):
        self.turns, self.calls = list(turns), []

    def create(self, system, messages, tools, **kw):
        self.calls.append((system, [dict(m) for m in messages], tools))
        return self.turns.pop(0)


def run(*turns, ws=None, comments=()):
    ws = ws or ws_ready()
    ws.task.topic, ws.requested_game = TOPIC, GTA
    llm = Model(*turns)
    return rs.research(ws, llm, w5.research_brief(ws, GTA, "풀에 健身 0건, 다른 선제 추천"), GTA, list(comments)), ws, llm


ENOUGH = searched("GTA6 健身", "GTA6 肌肉 下降", "GTA 6 workout", "GTA 6 strength decay", "GTA 6 gym", pages=4)
NONE = [("Q1", rs.MISSING), ("Q2", rs.MISSING), ("Q3", rs.MISSING)]


def test_task_keeps_the_direction_verbatim():
    t = BiliTask(intent="game_deep_dive", game="原神", topic=" 第三章的\n杰森  怎么健身 ")
    assert t.topic == "第三章的 杰森 怎么健身" and "「第三章的 杰森 怎么健身」" in t.to_prompt()
    assert "topic" not in BiliTask(intent="trend_scan").to_prompt()


def test_pages_and_searches_are_kept_without_a_direction_too():
    ws = ws_ready()
    ws.requested_game = GTA
    body = {"summary_ko": "조사", "topic_zh": "t", "angle_zh": "a", "facts": [{k: WHERE[k] for k in ("claim_zh", "url", "quote")}]}
    r = rs.research(ws, Model(NS(stop_reason="tool_use", content=searched("GTA 6 gym", pages=1) + [_tu("submit_findings", body, 900)])),
                    w5.research_brief(ws, GTA, "x"), GTA, [])
    assert r["searches"] == ["GTA 6 gym"] and [p["url"] for p in r["pages"]] == [U] and "questions" not in r


def test_direction_survives_save_and_load(tmp_path):
    ws = Workspace(BiliTask(intent="game_deep_dive", game="原神", topic=TOPIC), AliasStore.load())
    assert Workspace.load(ws.save(tmp_path / "a.json"), AliasStore.load()).task.topic == TOPIC


def test_brief_has_only_the_direction_and_today():
    _, ws, llm = run(answer(WHERE, HOW, PRICE, before=ENOUGH))
    system, messages, tools = llm.calls[0]
    msg = json.loads(messages[0]["content"])
    assert set(msg) == {"今天", "游戏", "创作者定的方向(原话)"} and msg["创作者定的方向(原话)"] == TOPIC and msg["今天"] == ws.today
    assert "다른 선제로 바꾸지 않습니다" in system and "글자 그대로" in system and "선제를 바꿉니다" not in system  # 사실 규칙은 같고, 선제를 바꾸라는 말은 없다
    assert [t["max_uses"] for t in tools[:2]] == [config.TOPIC_SEARCHES, config.TOPIC_FETCHES]


def test_result_keeps_direction_questions_and_where_it_looked():
    r, ws, _ = run(answer(WHERE, HOW, PRICE, before=ENOUGH))
    assert r["direction"] == TOPIC and r["enough"] and [q["facts"] for q in r["questions"]] == [["G2"], ["G1"], ["G3"]]
    assert r["corrections"] == [{"fact": "G1", "text_zh": WHERE["corrects_zh"]}]
    assert len(r["searches"]) == 5 and [p["url"] for p in r["pages"]] == [U, U + "/1", U + "/2", U + "/3"] and r["dropped"] == []
    assert any(t["event"] == "search" and t["detail"] == "GTA6 健身" for t in ws.trace)


def test_giving_up_after_one_search_is_sent_back():
    """2026-12-13 실제 실행: 한 번 검색하고 '근거 없음' 이라며 주제를 바꿨다."""
    r, _, llm = run(answer(qs=NONE, before=searched("GTA6 健身")), answer(WHERE, HOW, PRICE, before=ENOUGH))
    back = llm.calls[1][1][-1]["content"][0]
    assert back["is_error"] and "至少搜 5 次" in back["content"] and "中文和英文都要搜" in back["content"] and "Q1 问题Q1" in back["content"]
    assert r["enough"] and len(r["searches"]) == 6


def test_really_nothing_found_is_reported_not_replaced():
    r, _, llm = run(answer(qs=NONE, before=ENOUGH, alternatives_zh=["健身房都在哪", "", "会员值不值", "三", "四"]))
    assert len(llm.calls) == 1 and not r["enough"] and r["alternatives_zh"] == ["健身房都在哪", "会员值不值", "三"]


def test_sent_back_a_limited_number_of_times():
    lazy = [answer(qs=NONE, before=searched("GTA6 健身")) for _ in range(config.TOPIC_RETRIES + 1)]
    r, _, llm = run(*lazy)
    assert len(llm.calls) == config.TOPIC_RETRIES + 1 and not r["enough"]


def test_question_without_a_verified_fact_is_not_answered():
    fake = dict(HOW, quote="You lose strength after two days")
    r, _, _ = run(answer(WHERE, fake, PRICE, before=ENOUGH), answer(WHERE, fake, PRICE))
    assert r["questions"][0]["status"] == rs.MISSING and not r["enough"] and len(r["dropped"]) == 1


def test_one_bad_fact_is_dropped_without_another_paid_round():
    """2026-12-13 실측: 조사 한 번에 세 번 다시 써서 $0.44. 답이 남으면 틀린 사실은 버리기만 한다."""
    r, _, llm = run(answer(WHERE, HOW, PRICE, dict(HOW, claim_zh="一天要练9次"), before=ENOUGH))
    assert len(llm.calls) == 1 and r["enough"] and len(r["facts"]) == 3 and len(r["dropped"]) == 1


def test_answered_direction_is_not_sent_back_for_a_search_quota():
    few = searched("GTA6 健身", "GTA 6 workout", pages=3)
    r, _, llm = run(answer(WHERE, HOW, PRICE, before=few, qs=[("Q1", rs.FOUND), ("Q2", rs.PARTLY), ("Q3", rs.FOUND)]))
    assert len(llm.calls) == 1 and r["enough"] and r["questions"][1]["status"] == rs.PARTLY


def test_all_reasons_come_back_at_once():
    fake = dict(HOW, quote="You lose strength after two days")
    _, _, llm = run(answer(WHERE, fake, before=searched("GTA6 健身", pages=1)), answer(WHERE, HOW, PRICE, before=ENOUGH))
    back = llm.calls[1][1][-1]["content"][0]["content"]
    assert len(llm.calls) == 2 and "还没查够" in back and "对不上原文" in back


def test_thin_answer_is_sent_back_once_to_use_what_was_read(monkeypatch):
    """2026-12-13 사용자 의견 「资料还不够」: 읽은 페이지에 버튼·완료 표시·경고가 다 있었는데 12개로 줄여 냈다."""
    monkeypatch.setattr(config, "TOPIC_MIN_FACTS", 12)
    monkeypatch.setattr(config, "TOPIC_MIN_SITES", 2)
    r, _, llm = run(answer(WHERE, HOW, PRICE, before=ENOUGH), answer(WHERE, HOW, PRICE))
    back = llm.calls[1][1][-1]["content"][0]["content"]
    assert "只有 3 条" in back and "Q1 只有 1 个网站" in back
    assert len(llm.calls) == 2 and r["enough"] and r["questions"][0]["sites"] == 1  # 한 번 더 시켜도 없으면 있는 것으로 간다
    llm = run(answer(qs=NONE, kind=rs.CREATIVE, before=ENOUGH))[2]
    assert len(llm.calls) == 1


def test_accepted_facts_are_kept_and_not_written_again():
    """돌려보내도 통과한 사실은 남는다: 두 번째 제출에는 새 사실만 낸다."""
    r, _, llm = run(answer(WHERE, qs=[("Q1", rs.FOUND), ("Q2", rs.FOUND), ("Q3", rs.FOUND)], before=ENOUGH), answer(HOW, PRICE))
    back = llm.calls[1][1][-1]["content"][0]["content"]
    assert "已经收下 1 条事实，不用再交" in back and "Q1 问题Q1" in back
    assert [f["claim_zh"] for f in r["facts"]] == [WHERE["claim_zh"], HOW["claim_zh"], PRICE["claim_zh"]] and r["enough"]


def test_page_seen_only_in_search_results_must_be_opened():
    """2026-12-13 실측: 35개 중 16개가 열지 않은 페이지를 인용해 버려졌다."""
    other = "https://other.example/app"
    app = {"claim_zh": "在健身App里看窗口", "url": other, "quote": "Press L2 + R2 to lift", "question_id": "Q3"}
    opened = [NS(type="web_fetch_tool_result", tool_use_id="z", content=NS(type="web_fetch_result", url=other, retrieved_at=None, content=NS(
        type="document", title="t", source=NS(type="text", data=TEXT))))]
    r, _, llm = run(answer(WHERE, HOW, PRICE, app, before=ENOUGH), answer(app, before=opened))
    back = llm.calls[1][1][-1]["content"][0]["content"]
    assert "web_fetch" in back and other in back and "已经收下 3 条" in back
    assert len(r["facts"]) == 4 and r["dropped"] == []
    r, _, llm = run(answer(WHERE, HOW, PRICE, app, before=ENOUGH), answer(app))  # 끝내 열지 못하면 그 사실만 버린다
    assert len(llm.calls) == 2 and len(r["facts"]) == 3 and [d["claim_zh"] for d in r["dropped"]] == [app["claim_zh"]]


def test_interrupted_after_a_good_round_keeps_what_was_found():
    r, ws, _ = run(answer(WHERE, HOW, PRICE, dict(HOW, url="https://x.example/1"), before=ENOUGH), NS(stop_reason="refusal", content=[]))
    assert len(r["facts"]) == 3 and r["enough"] and r["topic_zh"] and not any("没有查到游戏资料" in w for w in ws.warnings)


def test_links_inside_a_sentence_do_not_break_the_quote():
    text = 'With it, you unlock **[unlimited access](https://a.example/x_(y)?q=1 "t")** to ![gym](https://img.example/a.jpg) all machines.'
    assert rs.plain("you unlock unlimited access to gym all machines") in rs.plain(text) and "example" not in rs.plain(text)


def test_direction_itself_only_partly_answered_is_pushed():
    """2026-12-13 실측: 사실 28개를 내고도 정작 '第三章' 의 헬스장은 '没能打开那一页' 로 끝냈다."""
    part = [("Q1", rs.PARTLY), ("Q2", rs.FOUND), ("Q3", rs.FOUND)]
    err = [NS(type="server_tool_use", name="web_fetch", id="e", input={"url": "https://blocked.example/a"}),
           NS(type="web_fetch_tool_result", tool_use_id="e", content=NS(type="web_fetch_tool_result_error", error_code="url_not_accessible"))]
    more = dict(WHERE, claim_zh="器材在杰森家屋后", question_id="Q1")
    r, ws, llm = run(answer(WHERE, HOW, PRICE, qs=part, before=ENOUGH + err), answer(more))
    back = llm.calls[1][1][-1]["content"][0]["content"]
    assert "Q1 是创作者直接问的" in back and "别再试：https://blocked.example/a" in back and len(llm.calls) == 2
    assert r["questions"][0]["status"] == rs.FOUND and any(t["event"] == "fetch_failed" for t in ws.trace)
    r, _, llm = run(answer(WHERE, HOW, PRICE, qs=part, before=ENOUGH), answer(qs=part))  # 새로 나온 것이 없으면 '일부만' 으로 끝낸다
    assert len(llm.calls) == 2 and r["questions"][0]["status"] == rs.PARTLY and r["enough"]


def fetch_error(url, code):
    return [NS(type="server_tool_use", name="web_fetch", id="e", input={"url": url}),
            NS(type="web_fetch_tool_result", tool_use_id="e", content=NS(type="web_fetch_tool_result_error", error_code=code))]


def test_running_out_of_fetches_is_not_an_unreachable_page():
    """2026-12-13 실측: 횟수를 다 쓴 것을 '못 여는 주소, 다시 열지 마라' 고 알려 줘서 第三章 공략을 끝내 읽지 못했다."""
    part = [("Q1", rs.PARTLY), ("Q2", rs.FOUND), ("Q3", rs.FOUND)]
    r, ws, llm = run(answer(WHERE, HOW, PRICE, qs=part, before=ENOUGH + fetch_error("https://ok.example/a", "max_uses_exceeded")))
    assert len(llm.calls) == 1 and r["enough"]  # 더 열 수 없으면 돌려보내지 않는다
    assert [t["detail"] for t in ws.trace if t["event"] == "fetch_failed"] == [rs.USED_UP]


def test_research_stops_asking_when_the_money_is_spent(monkeypatch):
    part = [("Q1", rs.PARTLY), ("Q2", rs.FOUND), ("Q3", rs.FOUND)]
    monkeypatch.setattr(config, "TOPIC_BUDGET_USD", 0.0)
    assert len(run(answer(WHERE, HOW, PRICE, qs=part, before=ENOUGH))[2].calls) == 1


def test_questions_with_trailing_text_are_still_read():
    assert rs._rows({"questions": '[{"id": "Q1"}]\n</questions>'}, "questions") == [{"id": "Q1"}]
    assert rs._rows({"questions": "nothing"}, "questions") == [] == rs._rows({}, "questions")


def test_site_name_is_not_a_number():
    f = {"claim_zh": "17173 提醒：要练3个动作", "url": "https://news.17173.com/a", "quote": "Three exercises is often enough"}
    pages = {rs.url_key(f["url"]): {"norm": rs.plain(TEXT), "url": f["url"], "title": "", "retrieved_at": None}}
    assert rs.fact_problem(f, pages) is None and rs.fact_problem(dict(f, claim_zh="17173 说要练9个"), pages)


def test_second_site_counts_once_per_site():
    other = NS(type="web_fetch_tool_result", tool_use_id="z", content=NS(type="web_fetch_result", url="https://www.other.example/a", retrieved_at=None, content=NS(
        type="document", title="t", source=NS(type="text", data=TEXT))))
    two = dict(HOW, url="https://www.other.example/a", claim_zh="一天三个动作就算练完")
    r, _, _ = run(answer(WHERE, HOW, two, PRICE, before=ENOUGH + [other]))
    assert [q["sites"] for q in r["questions"]] == [2, 1, 1]
    assert rs.site_of("https://www.Other.example/b?x=1") == "other.example" and rs.site_of(None) == ""


def test_topic_prompt_asks_for_detail():
    p = rs.system_prompt(True)
    assert rs.TOPIC_COUNT in p and rs.OPEN_COUNT not in p and rs.OPEN_COUNT in rs.system_prompt(False) and "그대로 따라 할 수 있어야" in p


def test_side_facts_do_not_make_up_for_the_direction_itself():
    r, _, _ = run(answer(WHERE, PRICE, dict(HOW, question_id="Q2"), before=ENOUGH))
    assert len(r["facts"]) == 3 and r["questions"][0]["status"] == rs.MISSING and not r["enough"]


# ── 엇갈린 자료는 조사에서 판정한다 (2026-12-14 사용자: 시청자는 정해진 결론을 보러 온다) ──
def said(*facts, q3="会员1800美元", **kw):
    """Q3 의 답을 골라 쓴 제출."""
    a = answer(*facts, **kw)
    a.content[-1].input["questions"][2]["answer_zh"] = q3
    return a


FREE = {"claim_zh": "会员免费", "url": U, "quote": "Membership costs", "question_id": "Q3"}


def test_conflict_is_sent_back_to_be_settled():
    r, _, llm = run(said(WHERE, HOW, PRICE, FREE, q3="各家说法不一：有的说1800，有的说免费", before=ENOUGH),
                    said(dict(FREE, overruled_zh="和价目表的原文矛盾，是转述")))
    back = llm.calls[1][1][-1]["content"][0]["content"]
    assert "还没有定论" in back and "Q3 问题Q3" in back and "overruled_zh" in back
    assert "会员免费" not in [f["claim_zh"] for f in r["facts"]] and len(r["facts"]) == 3  # 받아 둔 사실을 뒤집었다
    assert r["overruled"] == [{"claim_zh": "会员免费", "url": U, "quote": "Membership costs", "why_zh": "和价目表的原文矛盾，是转述"}]
    assert not r["questions"][2]["unsettled"] and r["questions"][2]["facts"] == ["G3"]


def test_both_sides_overruled_leaves_the_question_unanswered():
    no = {"overruled_zh": "两边都没有实测"}
    r, _, llm = run(answer(WHERE, HOW, dict(HOW, claim_zh="三个动作就够"), dict(PRICE, **no), dict(FREE, **no), before=ENOUGH))
    assert r["questions"][2]["status"] == rs.MISSING and r["enough"] and len(r["overruled"]) == 2


def test_unsettled_after_retry_is_marked_for_the_writer():
    waver = "说法不一致"
    r, ws, llm = run(said(WHERE, HOW, PRICE, q3=waver, before=ENOUGH), said(q3=waver))
    assert len(llm.calls) == 2 and r["questions"][2]["unsettled"]
    ws.cache["game_research"] = r
    assert "没有定论" in w5.questions_view(r)[2] and "没有定论" not in w5.questions_view(r)[0]


def test_who_said_it_does_not_belong_in_a_fact():
    r, _, llm = run(answer(WHERE, HOW, PRICE, dict(HOW, claim_zh="有玩家反馈每天练3个动作"), before=ENOUGH), answer(dict(HOW, claim_zh="一天3个动作就够")))
    assert "只写事实本身" in llm.calls[1][1][-1]["content"][0]["content"]
    assert [f["claim_zh"] for f in r["facts"]][-1] == "一天3个动作就够" and len(r["facts"]) == 4


def test_overruling_an_old_fact_does_not_reuse_its_number():
    _, ws, _ = run(answer(WHERE, HOW, PRICE, before=ENOUGH))
    new = dict(HOW, claim_zh="三个动作就够")
    r, _, _ = run(answer(dict(PRICE, overruled_zh="过时"), dict(new, quote="Three exercises is often enough"), qs=QS, before=searched(pages=1)), ws=ws, comments=["会员别写了"])
    assert [f["id"] for f in r["facts"]] == ["G1", "G2", "G4"] and [o["why_zh"] for o in r["overruled"]] == ["过时"]


def test_debate_direction_keeps_both_sides(monkeypatch):
    monkeypatch.setattr("tests.test_research_topic.TOPIC", "健身房会员免费的传闻是真的吗")
    r, _, llm = run(said(WHERE, HOW, PRICE, dict(FREE, claim_zh="有玩家说会员免费"), q3="说法不一", before=ENOUGH))
    assert len(llm.calls) == 1 and len(r["facts"]) == 4 and not r["questions"][2]["unsettled"]


def test_creative_direction_needs_no_facts():
    r, _, _ = run(answer(qs=NONE, kind=rs.CREATIVE, before=ENOUGH))
    assert r["enough"] and r["kind"] == rs.CREATIVE


def test_rewrite_keeps_direction_and_does_not_force_new_searches():
    _, ws, _ = run(answer(WHERE, HOW, PRICE, before=ENOUGH))
    r, _, llm = run(answer(qs=QS), ws=ws, comments=["语气活泼一点"])
    msg = json.loads(llm.calls[0][1][0]["content"])
    assert msg["创作者定的方向(原话)"] == TOPIC and "语气活泼一点" in str(msg) and len(msg["上次拆的问题(编号接着用)"]) == 3
    assert len(llm.calls) == 1 and r["enough"] and len(r["facts"]) == 3 and len(r["searches"]) == 5 and len(r["pages"]) == 4


# ── 숫자 대조: 옮기면서 모양이 바뀐 것은 맞고, 없는 것은 틀리다 ──────
@pytest.mark.parametrize("claim, quote, extra", [
    ("GTA6 于2026年11月19日发售", "launched on 19 November 2026", []),          # 실제 실행에서 잘못 버려진 사실 (6, 11)
    ("2025年5月2日公布", "revealed on May 2, 2025", []),
    ("GTA 6 的 PS5 版", "on PS5 and Xbox", []),
    ("会员费1800美元", "Membership costs $1,800", []),
    ("会员费1,800美元", "costs 1800", []),
    ("一天练3个动作", "Three exercises is enough", []),
    ("一天练4个动作", "Three exercises is enough", ["4"]),
    ("5天不练就会掉", "you may lose strength", ["5"]),                          # may 는 5월이 아니다
    ("最高240点", "体力上限为280点", ["240"]),
    ("第06关", "level 6", []),
])
def test_number_check(claim, quote, extra):
    assert rs.extra_numbers(claim, quote, rs.game_names(GTA)) == extra


def test_redirected_page_is_found_by_the_requested_address():
    pages = {}
    asked, final = "https://a.example/?p=1", "https://a.example/gym-guide"
    block = NS(type="web_fetch_tool_result", tool_use_id="x", content=NS(type="web_fetch_result", url=final, retrieved_at=None, content=NS(
        type="document", title="t", source=NS(type="text", data=TEXT))))
    rs.collect_pages(NS(content=[NS(type="server_tool_use", name="web_fetch", id="x", input={"url": asked}), block]), pages)
    assert pages[rs.url_key(asked)] is pages[rs.url_key(final)] and rs.fact_problem(dict(HOW, url=asked), pages) is None


def test_without_direction_nothing_changes():
    ws = ws_ready()
    assert set(w5.research_brief(ws, GTA, "写")) == {"游戏", "指示", "分析", "官方活动", "手册"}
    assert rs.system_prompt(False).startswith("당신은") and "선제를 바꿉니다" in rs.system_prompt(False)
