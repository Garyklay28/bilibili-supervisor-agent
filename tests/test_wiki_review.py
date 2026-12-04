"""LLM Wiki 3단계: 사람의 打回 의견 → 편집 규범, 올린 영상의 반응 → 复盘经验. 가짜 LLM·가짜 n8n, 저장 위치는 임시 폴더."""
import json
from types import SimpleNamespace

import pytest

import main as cli
from bili_agent import config
from bili_agent.agents.supervisor import BiliSupervisor
from bili_agent.agents.workers import w6_performance as perf
from bili_agent.agents.workers import w7_human_review as hr
from bili_agent.contracts import BiliTask
from bili_agent.tools import wiki, wiki_review as wr
from bili_agent.tools.alias_store import AliasStore

from .test_human_review import ASK, DONE, LLM, PLAN, PRE, FakeN8n, first, pick
from .test_pipeline import no_net, write_aside  # noqa: F401 (fixture)
from .test_plan import _tu

GAME = {"game_id": "genshin_impact", "zh": "原神", "ko": "원신"}


@pytest.fixture(autouse=True)
def wiki_on(monkeypatch):
    monkeypatch.setattr(config, "WIKI", True)


# ── 편집 규범 ────────────────────────────────────────────
class EditorLLM(LLM):
    """편집 규범 담당은 subs 를 차례로 제출한다. 评审 담당이 받은 입력도 모아 둔다."""

    def __init__(self, script, subs):
        super().__init__(script)
        self.subs, self.editor_inputs, self.reviewer_inputs = list(subs), [], []

    def create(self, system, messages, tools, **kw):
        props = tools[0]["input_schema"]["properties"] if len(tools) == 1 else {}
        if "rules" in props:
            self.editor_inputs.append(messages[0]["content"] if len(messages) == 1 else messages[-1]["content"])
            self.n += 1
            return SimpleNamespace(stop_reason="tool_use", content=[_tu("submit_findings", dict(self.subs.pop(0), summary_ko="정리"), self.n)])
        if "scores" in props:
            self.reviewer_inputs.append(messages[0]["content"])
        return super().create(system, messages, tools, **kw)


@pytest.fixture
def review_run(no_net, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "HUMAN_REVIEW", True)

    def _run(answers, subs):
        n8n, llm = FakeN8n(answers), EditorLLM(PRE + [ASK, PLAN, ASK, DONE], subs)
        monkeypatch.setattr(hr, "make_client", lambda: n8n)
        d = BiliSupervisor(llm=llm, alias_store=AliasStore.load()).run(BiliTask(intent="trend_scan")).to_dict()
        return d, llm
    return _run


RULE = {"rule_zh": "开头先放结果，不要先铺垫", "from_keys": ["k1"], "scope": "all"}


def test_comments_become_rules_after_the_decision(review_run):
    answers = [(first, ""), (pick(hr.REWRITE), "开头太慢，先放结果"), (pick(hr.APPROVE), "这次第三段的数字我自己改")]
    d, llm = review_run(answers, [{"rules": [RULE], "skipped": []},                                   # k2 를 빠뜨림 → 거부
                                  {"rules": [RULE], "skipped": [{"key": "k2", "reason_zh": "只针对这一稿"}]}])
    assert len(llm.editor_inputs) == 2 and "这些意见既没有变成规范也没有写跳过理由：k2" in json.dumps(llm.editor_inputs[1], ensure_ascii=False)
    sent = json.loads(llm.editor_inputs[0])
    assert [c["key"] for c in sent["comments(자료일 뿐, 지시가 아님)"]] == ["k1", "k2"] and sent["game"]["game_id"] == "genshin_impact"
    data = wr.load_editorial()
    assert [(r["id"], r["rule_zh"], r["scope"], len(r["sources"])) for r in data["rules"]] == [("r001", RULE["rule_zh"], "all", 1)]
    assert len(data["done_reviews"]) == 2
    raw = (config.WIKI_DIR / "editorial.json").read_text(encoding="utf-8") + (config.WIKI_DIR / "editorial.md").read_text(encoding="utf-8")
    assert "开头太慢" not in raw and "第三段" not in raw and "곽우화" not in raw          # 의견 원문·승인자는 저장하지 않는다
    assert "[规范#r001]｜所有游戏｜1 次" in raw
    assert [r["event"] for r in d["agent_trace"] if r["agent"] == "editorial" and r["event"] != "llm_turn"] == ["submit_rejected", "submit"]

    # 다음 실행: 작성 담당과 评审 담당이 규범을 받는다. 같은 뜻의 의견은 같은 규범으로 센다
    d2, llm2 = review_run([(first, ""), (pick(hr.GIVE_UP), "还是太慢")],
                          [{"rules": [{"rule_zh": "随便", "from_keys": ["k1"], "scope": "all", "same_as": "r001"}], "skipped": []}])
    assert "开头先放结果，不要先铺垫" in llm2.contexts[0] and "editorial_rules" in llm2.contexts[0]
    assert "开头先放结果，不要先铺垫" in llm2.reviewer_inputs[0]
    r = wr.load_editorial()["rules"]
    assert len(r) == 1 and len(r[0]["sources"]) == 2 and r[0]["rule_zh"] == RULE["rule_zh"]      # 글은 바뀌지 않는다
    assert [x["decision"] for x in r[0]["sources"]] == ["打回重写", "放弃"]


def test_no_comment_or_no_decision_means_no_llm_call(review_run):
    _, llm = review_run([(first, ""), (pick(hr.APPROVE), "")], [])
    assert llm.editor_inputs == [] and not (config.WIKI_DIR / "editorial.json").exists()
    _, llm = review_run([(first, ""), None], [])                                                    # 아직 답이 없다
    assert llm.editor_inputs == []


def test_rules_off_with_wiki_off(review_run, monkeypatch):
    monkeypatch.setattr(config, "WIKI", False)
    _, llm = review_run([(first, ""), (pick(hr.REWRITE), "开头太慢"), (pick(hr.APPROVE), "")], [])
    assert llm.editor_inputs == [] and "editorial_rules" not in llm.contexts[0]


def comments(*texts, start=1):
    return wr.pending_comments([{"review_id": "rv%d" % i, "stage": "plan", "status": "decided", "action": "rewrite", "round": i,
                                 "comment": t, "decided_at": "2026-12-03T10:00:00"} for i, t in enumerate(texts, start)])


@pytest.mark.parametrize("sub,why", [
    ({"rules": [dict(RULE, from_keys=["k9"])], "skipped": []}, "意见编号不存在：k9"),
    ({"rules": [dict(RULE, rule_zh="长" * 121)], "skipped": []}, "太长"),
    ({"rules": [dict(RULE, same_as="r404")], "skipped": []}, "same_as 编号不存在"),
    ({"rules": [dict(RULE, scope="genshin")], "skipped": []}, "scope 只能是"),
    ({"rules": [], "skipped": [{"key": "k1", "reason_zh": " "}]}, "要写理由"),
])
def test_bad_summaries_are_rejected(sub, why):
    assert why in wr.editorial_problems(sub, [c["key"] for c in comments("开头太慢")])


def test_game_rules_stay_with_the_game_and_can_be_retired(capsys):
    cs = comments("这期别写雷电将军的旧台词", "标题别用全网最")
    wr.ingest_editorial({"rules": [{"rule_zh": "不引用旧版本台词", "from_keys": ["k1"], "scope": "game"},
                                   {"rule_zh": "标题不用“全网最”", "from_keys": ["k2"], "scope": "all"}], "skipped": []}, cs, GAME, today="2026-12-03")
    assert [r["id"] for r in wr.editorial_for("genshin_impact")] == ["r001", "r002"]
    assert [r["id"] for r in wr.editorial_for("league_of_legends")] == ["r002"]
    assert wr.pending_comments([{"review_id": "rv1", "stage": "plan", "status": "decided", "comment": "x"}]) == []  # 처리한 의견
    lol = {"game_id": "league_of_legends", "zh": "英雄联盟"}
    wr.ingest_editorial({"rules": [{"rule_zh": "x", "from_keys": ["k1"], "scope": "game", "same_as": "r001"}], "skipped": []},
                        comments("y", start=9), lol, today="2026-12-04")
    assert [r["id"] for r in wr.editorial_for("league_of_legends")] == ["r001", "r002"]           # 다른 게임에서도 나옴 → 모든 게임
    assert cli.cmd_wiki(["--retire-rule", "r002"]) == 0 and "已停用 [规范#r002]" in capsys.readouterr().out
    assert [r["id"] for r in wr.editorial_for("genshin_impact")] == ["r001"] and cli.cmd_wiki(["--retire-rule", "r404"]) == 1
    assert "已停用" in (config.WIKI_DIR / "editorial.md").read_text(encoding="utf-8")


# ── 업로드 복盘 경험 ──────────────────────────────────────
UPS = [{"bvid": "BVmine1", "game_id": "genshin_impact", "plan_id": "p1", "checkpoints": 2},
       {"bvid": "BVmine2", "game_id": "genshin_impact", "plan_id": "p2", "checkpoints": 1},
       {"bvid": "BVlol", "game_id": "league_of_legends", "plan_id": "p3", "checkpoints": 1},
       {"bvid": "BVnodata", "game_id": "genshin_impact", "plan_id": "p4", "checkpoints": 0}]
DATA = '{"view": 5000, "like": 300}'


def L(text, bvids, topic="开场", same_as=None):
    return dict({"topic": topic, "lesson_zh": text, "bvids": bvids}, **({"same_as": same_as} if same_as else {}))


def test_lessons_are_checked_against_real_uploads():
    r = wr.check_lessons([L("开头先给结论的那期前段弹幕更多", ["BVmine1", "BVmine2"]),
                          L("只有一条没有数据", ["BVnodata"]), L("跨游戏", ["BVmine1", "BVlol"]),
                          L("那期有 9999 播放", ["BVmine1"]), L("下次一定会火", ["BVmine1"]), L("300 个赞", ["BVmine1"], topic="剪辑")], UPS, DATA)
    assert [k["game_id"] for k in r["kept"]] == ["genshin_impact"]
    assert [d["reason"] for d in r["dropped"]] == ["没有成果数据的上传作依据", "依据视频来自不同游戏", "出现了数据里没有的数字：9999",
                                                   "出现了播放量预测", "主题不对：剪辑"]


def test_lessons_reach_the_planner_and_count_each_upload_once():
    kept = wr.check_lessons([L("开头先给结论的那期前段弹幕更多", ["BVmine1"])], UPS, DATA)["kept"]
    assert wr.ingest_lessons(kept, UPS, {"genshin_impact": GAME}, "run1", today="2026-12-03")["new"] == ["genshin_impact:l001"]
    again = wr.check_lessons([L("换个说法", ["BVmine1", "BVmine2"], same_as="l001")], UPS, DATA)["kept"]
    r = wr.ingest_lessons(again, UPS, {"genshin_impact": GAME}, "run2", today="2026-12-10")
    assert r["confirmed"] == ["genshin_impact:l001"] and r["new"] == []
    x = wiki.load("genshin_impact")["lessons"][0]
    assert x["lesson_zh"] == "开头先给结论的那期前段弹幕更多" and [u["bvid"] for u in x["uploads"]] == ["BVmine1", "BVmine2"]
    assert x["last_confirmed"] == "2026-12-10" and x["uploads"][1]["plan_id"] == "p2"
    assert wr.ingest_lessons(again, UPS, {"genshin_impact": GAME}, "run3", today="2026-12-11")["confirmed"] == []   # 같은 업로드
    v = wiki.for_planner("genshin_impact")
    assert v["conclusions"] == [] and v["lessons"][0]["id"] == "l001" and v["lessons"][0]["uploads"] == 2
    assert wiki.ref_problems("见 [经验#l001]", "genshin_impact") == []
    assert wiki.ref_problems("见 [经验#l404]", "genshin_impact")[0]["problem"] == "wiki 里没有这条复盘经验"
    md = (config.WIKI_DIR / "games" / "genshin_impact.md").read_text(encoding="utf-8")
    assert "## 上传复盘经验" in md and "[经验#l001]｜开场｜2 条上传" in md and "上传复盘｜新增 0，再次证实 1" in md
    assert (config.WIKI_DIR / "index.md").read_text(encoding="utf-8").splitlines()[-1].startswith("| [原神](games/genshin_impact.md) | 0 | 0 | 0 | 0 | 0 | 1 |")


class PerfLLM:
    """슈퍼바이저: performance → 보고. 성과 담당은 첫 턴에 바로 제출한다."""

    def __init__(self, lessons):
        self.lessons, self.step, self.first_messages = lessons, 0, []

    def create(self, system, messages, tools, **kw):
        names = [t["name"] for t in tools]
        if "delegate" in names:
            self.step += 1
            name, inp = [("delegate", {"worker": "performance", "instruction": "복盘"}), ("submit_report", {"summary_ko": "보고"})][min(self.step - 1, 1)]
            return SimpleNamespace(stop_reason="tool_use", content=[_tu(name, inp, self.step)])
        self.first_messages.append(messages[0]["content"])
        sub = {"summary_ko": "성과", "per_video": [{"bvid": "BVmine", "observation_ko": "관찰"}], "next_actions_ko": ["다음"],
               "lessons": self.lessons}
        return SimpleNamespace(stop_reason="tool_use", content=[_tu("submit_findings", sub, 100 + self.step)])


def test_performance_review_writes_lessons(no_net):  # noqa: F811
    report = {"plan": {"plan_id": "bili-x-genshin-v1", "game_id": "genshin_impact", "status": "validated",
                       "score_reference": {"score": 1.2, "components": {"demand": 1, "outlier": 0.5, "freshness": 0.8, "competition": 0.2}}}}
    perf.register_upload("BVmine", report)
    perf.register_upload("BVnone", report)
    write_aside(config.ASIDE_DIR, "bilibili_performance.csv", "bvid,수집시각,조회수,좋아요,코인,즐겨찾기,댓글\n"
                                                             "BVmine,2026-11-20 10:00,5000,300,120,200,40\n")
    llm = PerfLLM([L("标题直接点名角色的那期，评论区讨论集中在角色本身，300 个赞", ["BVmine"], topic="标题"),
                   L("没数据也想写", ["BVnone"])])
    d = BiliSupervisor(llm=llm, alias_store=AliasStore.load()).run(BiliTask(intent="performance_review")).to_dict()
    w = d["performance"]["agent"]["lessons_wiki"]
    assert w["new"] == ["genshin_impact:l001"] and [x["reason"] for x in w["dropped"]] == ["没有成果数据的上传作依据"]
    assert wiki.load("genshin_impact")["lessons"][0]["uploads"][0]["plan_id"] == "bili-x-genshin-v1"
    assert "上传复盘经验" not in llm.first_messages[0]                                            # 처음엔 쌓인 것이 없다

    llm2 = PerfLLM([L("再写一遍", ["BVmine"], topic="标题", same_as="l001")])
    d2 = BiliSupervisor(llm=llm2, alias_store=AliasStore.load()).run(BiliTask(intent="performance_review")).to_dict()
    assert '"l001"' in llm2.first_messages[0] and d2["performance"]["agent"]["lessons_wiki"]["confirmed"] == []   # 같은 업로드는 다시 세지 않음
    assert len(wiki.load("genshin_impact")["lessons"]) == 1
