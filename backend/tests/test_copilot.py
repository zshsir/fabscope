"""孪生副驾（一句中文 → 回答 + 场景动作）的行为测试。

这里守的不是措辞，而是三类会立刻被演示现场抓包的退化：
1. 意图路由打架：问「哪台机最忙」不能只回一段话不给镜头，问「刻蚀区什么情况」
   不能把整条线都圈一遍；说「组」的时候要按组答，不能答成区。
2. 推演算错：产能 −1/n、每批延后 H/(n−1)、影响面里的批次必须刚好是该组工步上的
   全部批次（少一个就是漏标，多一个就是乱标）。
3. 动作契约：ops 是前端 switch 的输入，字段名或取值拼错，前端会静默什么都不做。

所以断言尽量落在"能被工程师验算"的量上，而不是固定文案。
"""
import pytest
from fastapi.testclient import TestClient

from app import copilot
from app.main import app

client = TestClient(app)
ROUTES = ["RT-28LP", "RT-40HV"]
OPS = {"camera", "highlight", "scenario", "scenario_clear", "select", "route"}
CAMERA_MODES = {"overview", "top", "zone", "tool"}
LEVELS = {"info", "warn", "error"}


def _twin(route: str = "RT-28LP") -> dict:
    return client.get(f"/api/twin?route={route}").json()


def _ask(q: str, route: str = "RT-28LP") -> dict:
    r = client.post("/api/copilot/ask", json={"question": q, "route": route})
    assert r.status_code == 200, r.text
    return r.json()


def _ops_of(reply: dict, name: str) -> list[dict]:
    return [o for o in reply["ops"] if o["op"] == name]


# ------------------------------------------------------------------ 契约


@pytest.mark.parametrize("route", ROUTES)
def test_every_route_answers_the_four_core_questions(route):
    """四条主干问句在两条路线上都必须给出动作，不能只在常用的那条上跑通。"""
    data = _twin(route)
    tool = data["tools"][0]["code"]
    step = data["steps"][0]
    cases = {
        f"{tool} 停机 4 小时会怎样？": "scenario",
        "现在全厂的瓶颈在哪？": "bottleneck",
        "现在有几台停机？": "down",
        "良率为什么掉下来了？": "yield",
    }
    for q, want in cases.items():
        r = _ask(q, route)
        assert r["intent"] == want, (route, q, r["intent"])
        assert r["ops"], f"{route} / {q} 没有任何场景动作"
        assert r["engine"] == "rule"          # 未配置 Key 时必须走离线规则引擎
    assert step["code"]                    # 防止后面 step 相关断言在空数据上假通过


@pytest.mark.parametrize("route", ROUTES)
def test_ops_respect_the_frontend_contract(route):
    """前端 execOps 是 switch(op.op)：名字拼错就等于这条动作被扔掉。"""
    data = _twin(route)
    questions = [
        f"{data['tools'][0]['code']} 停机 4 小时会怎样？",
        "现在全厂的瓶颈在哪？",
        "热批都堆在哪些工序？",
        "刻蚀区现在什么情况？",
        "哪台机最忙",
        "给我一个全景视角",
        "这句话应该没有对应动作",
    ]
    for q in questions:
        r = _ask(q, route)
        for op in r["ops"]:
            assert op["op"] in OPS, f"{q} 产出了未知动作 {op['op']}"
            if op["op"] == "camera":
                assert op["mode"] in CAMERA_MODES, op
            if op["op"] == "highlight":
                # 一条 highlight 如果不带任何对象，前端只会清场一次然后什么都不标
                assert op.get("tools") or op.get("steps") or op.get("lots"), op
                assert op.get("level") in LEVELS, op
            if op["op"] == "select":
                # tool=None 是"取消选中"的合法写法（回到全景时用），前端按 null 处理
                assert op.get("tool") is None or op["tool"] in {t["code"] for t in data["tools"]}, op


def test_empty_question_is_rejected_before_it_reaches_the_engine():
    assert client.post("/api/copilot/ask", json={"question": "", "route": "RT-28LP"}).status_code == 422
    # 直接调引擎也要兜住空白串，而不是抛异常
    r = copilot.ask("   ", _twin(), use_llm=False)
    assert r["intent"] == "fallback"


def test_unknown_route_is_404():
    assert client.post("/api/copilot/ask", json={"question": "现在怎么样", "route": "NOPE"}).status_code == 404


# ------------------------------------------------------------------ 停机推演


def test_scenario_capacity_and_delay_are_verifiable():
    """产能 −1/n、延后 H/(n−1)：这两条是回答里唯一能当场手算的数字。"""
    data = _twin()
    groups: dict[str, list[dict]] = {}
    for t in data["tools"]:
        groups.setdefault(t["group"], []).append(t)
    multi = next((g for g, ts in groups.items() if len(ts) >= 2), None)
    assert multi, "数据里至少得有一个多机台组，否则推演没有意义"
    tool = groups[multi][0]["code"]
    n = len(groups[multi])

    r = _ask(f"{tool} 停机 4 小时会怎样？")
    assert r["intent"] == "scenario"
    assert f"−{copilot._fmt(100 / n)}%" in r["answer"]
    assert f"每批平均延后 {copilot._fmt(4 / (n - 1))} 小时" in r["answer"]

    r8 = _ask(f"{tool} 停机 8 小时会怎样？")
    assert f"每批平均延后 {copilot._fmt(8 / (n - 1))} 小时" in r8["answer"]


def test_scenario_group_level_zeroes_capacity():
    """整组停机是产线级事件，不能算成 −1/n。"""
    data = _twin()
    group = data["tools"][0]["group"]
    name = copilot.GROUP_CN[group]
    r = _ask(f"{group} 组整组停机 8 小时呢")
    assert r["intent"] == "scenario"
    assert "产能归零" in r["answer"]
    assert name in r["answer"]


def test_scenario_marks_every_affected_lot_and_separates_hot():
    """影响面必须盖住该组工步上的全部批次：热批 warn、其余 info，两者不重不漏。"""
    data = _twin()
    groups: dict[str, list[dict]] = {}
    for t in data["tools"]:
        groups.setdefault(t["group"], []).append(t)
    tool = next(t for ts in groups.values() if len(ts) >= 2 and any(
        l["priority"] == "hot" for l in data["lots"]
    ) for t in ts[:1])

    r = _ask(f"{tool['code']} 停机 4 小时会影响哪些批次？")
    assert [o["op"] for o in r["ops"]][1] == "scenario"

    step_codes = {s["code"] for s in data["steps"] if s["eq_group"] == tool["group"]}
    affected = {l["lot_no"] for l in data["lots"] if l["step_code"] in step_codes}
    hot = {l["lot_no"] for l in data["lots"] if l["step_code"] in step_codes and l["priority"] == "hot"}

    marked_hot, marked_rest = set(), set()
    for op in _ops_of(r, "highlight"):
        lots = set(op["lots"])
        assert lots <= affected, "把不属于该组工步的批次标进来了"
        (marked_hot if op["level"] == "warn" else marked_rest).update(lots)

    assert marked_hot == hot, "热批漏标"
    assert marked_hot | marked_rest == affected, "影响面与数据对不上"


def test_scenario_hours_default_and_clamp():
    assert copilot._match_hours("停机 4 小时") == 4.0
    assert copilot._match_hours("停机半天") == 4.0
    assert copilot._match_hours("停机") == copilot.DEFAULT_HOURS
    assert copilot._match_hours("停机 999 小时") == 48.0
    assert copilot._match_hours("停机 0.1 小时") == 0.5


# ------------------------------------------------------------------ 定位


def test_tool_question_selects_and_frames_that_tool():
    data = _twin()
    code = data["tools"][2]["code"]
    r = _ask(f"{code} 现在什么状态？")
    assert r["intent"] == "tool_focus"
    assert _ops_of(r, "camera")[0]["target"] == code
    assert _ops_of(r, "select")[0]["tool"] == code
    assert _ops_of(r, "highlight")[0]["tools"] == [code]


def test_zone_question_marks_the_whole_zone():
    data = _twin()
    z = next(z for z in data["zones"] if z["active"])
    alias = dict(copilot.ZONE_ALIASES)[z["kind"]][0]
    n = sum(1 for t in data["tools"] if t["group"] == z["group"])
    r = _ask(f"{alias}现在什么情况？")
    assert r["intent"] == "zone_focus"
    marked = {c for op in _ops_of(r, "highlight") for c in op.get("tools", [])}
    assert len(marked) == n, f"{alias} 应该圈住 {n} 台，实际 {len(marked)} 台"


def test_group_word_wins_over_zone_when_both_present():
    """「光刻组」要的是组内负载差，「光刻区」要的是这块地上的机台——两者不能互相顶替。"""
    data = _twin()
    group = "LITHO"
    name = copilot.GROUP_CN[group]
    r = _ask(f"{name}组现在什么情况")
    assert r["intent"] == "group_focus"
    r2 = _ask(f"{name}区现在什么情况")
    assert r2["intent"] == "zone_focus"


def test_busiest_ranks_tools_not_steps():
    data = _twin()
    top = max(data["tools"], key=lambda t: t["utilization"])
    r = _ask("哪台机最忙")
    assert r["intent"] == "busiest"
    assert r["answer"].startswith(f"最忙的是 {top['code']}")
    assert _ops_of(r, "camera")[0]["target"] == top["code"]
    rows = r["cards"][0]["rows"]
    assert rows[0][0] == top["code"]
    assert float(rows[0][1].rstrip("%")) == pytest.approx(top["utilization"], abs=0.05)


def test_hot_question_labels_hot_lots_only():
    data = _twin()
    hot = {l["lot_no"] for l in data["lots"] if l["priority"] == "hot"}
    r = _ask("热批都堆在哪些工序？")
    assert r["intent"] == "hot"
    marked = {no for op in _ops_of(r, "highlight") for no in op["lots"]}
    assert marked == hot


def test_camera_word_clears_previous_scenario():
    """说「回到全景」时如果不发 scenario_clear，上一次推演的红色影响面会一直挂着。"""
    r = _ask("给我一个全景视角")
    assert r["intent"] == "camera"
    assert "scenario_clear" in [o["op"] for o in r["ops"]]


def test_unmatched_question_still_returns_guidance_not_a_guessed_action():
    r = _ask("今天食堂吃什么")
    assert r["intent"] == "fallback"
    assert [o["op"] for o in r["ops"]] == ["camera"]   # 只回正镜头，不假装懂了
    assert r["cards"][0]["rows"], "回落时至少给一份能照着问的示例"


# ------------------------------------------------------------------ 建议与状态


def test_suggestions_are_data_driven_and_all_route_somewhere():
    """开场芯片必须从当前数据长出来，而且点下去不能掉进 fallback。"""
    for route in ROUTES:
        items = client.get(f"/api/copilot/suggestions?route={route}").json()["items"]
        assert 1 <= len(items) <= 4
        for it in items:
            assert it["label"].endswith("？") or "镜头" in it["label"], it
            assert it["hint"], "建议没有 hint 就只剩一句干话"
            r = _ask(it["label"], route)
            assert r["intent"] != "fallback", f"建议「{it['label']}」点下去无动作"


def test_status_reports_the_offline_engine():
    r = client.get("/api/copilot/status").json()
    assert r["engine"] in {"rule", "llm+rule"}
    assert isinstance(r["llm"], bool)
    assert "FABSCOPE_LLM_API_KEY" in r["note"]


def test_llm_failure_falls_back_to_rules(monkeypatch):
    """模型侧抛异常不能把整个问答拖垮——演示时网断了还得能答。"""
    monkeypatch.setattr(copilot.llm, "available", lambda: True)

    def boom(*_a, **_kw):
        raise RuntimeError("upstream 502")

    monkeypatch.setattr(copilot.llm, "plan", boom)
    r = _ask("现在全厂的瓶颈在哪？")
    assert r["intent"] == "bottleneck"
    assert any("LLM 规划失败" in t for t in r["trace"]), r["trace"]


def test_llm_plan_result_is_passed_through(monkeypatch):
    """模型给出的 DSL 原样返回，规则引擎不再插手（否则两条链会各说一套）。"""
    monkeypatch.setattr(copilot.llm, "available", lambda: True)
    monkeypatch.setattr(copilot.llm, "plan", lambda q, ctx: {
        "question": q, "intent": "llm", "answer": "模型回答", "ops": [{"op": "camera", "mode": "top"}],
        "cards": [], "trace": ["plan by llm"], "followups": [], "engine": "llm",
    })
    r = _ask("帮我看看产线")
    assert r["engine"] == "llm" and r["answer"] == "模型回答"
