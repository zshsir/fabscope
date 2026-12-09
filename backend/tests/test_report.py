"""周报 / 月报契约测试。

这些断言盯的是「标记口径」而不是具体数字：种子数据里的数字会随 seed 变化，
但"什么算达标、什么算异常"是产品承诺，改了就该有测试失败。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

GRADES = {"good", "warn", "bad", "info"}
DIM_KEYS = {"yield", "equipment", "throughput", "quality", "bottleneck"}


def _rep(period: str = "week", route: str = "RT-28LP") -> dict:
    r = client.get("/api/report", params={"period": period, "route": route})
    assert r.status_code == 200, r.text
    return r.json()


def test_report_shape():
    rep = _rep()
    assert rep["period"] == "week"
    assert rep["title"] == "周报"
    assert rep["overall"] in GRADES
    assert rep["window"]["days"] == 7
    assert {d["key"] for d in rep["dimensions"]} == DIM_KEYS
    for d in rep["dimensions"]:
        assert d["grade"] in GRADES
        assert d["headline"]
        assert d["metrics"], f"{d['name']} 没有任何指标"
        for m in d["metrics"]:
            assert m["grade"] in GRADES
            assert m["value"] != ""


def test_month_window_is_30_days():
    rep = _rep("month")
    assert rep["title"] == "月报"
    assert rep["window"]["days"] == 30


def test_overall_is_worst_dimension():
    """总体评级必须是五维里最差的那一个，否则"异常"会被"达标"掩盖。"""
    order = {"good": 0, "info": 1, "warn": 2, "bad": 3}
    rep = _rep()
    worst = max((d["grade"] for d in rep["dimensions"]), key=lambda g: order[g])
    assert rep["overall"] == worst


def test_every_dimension_carries_actionable_findings():
    rep = _rep()
    for d in rep["dimensions"]:
        assert d["findings"], f"{d['name']} 只给了数字，没有结论"


def test_thresholds_are_exposed():
    """前端要把阈值画成图例，所以后端必须把判定线一起给出。"""
    rep = _rep()
    for key in ("yield_gap", "utilization", "scrap", "step_ratio", "overdue"):
        assert key in rep["thresholds"]
        assert set(rep["thresholds"][key]) == {"good", "warn"}


def test_export_markdown():
    r = client.get("/api/report/export", params={"period": "week", "fmt": "md"})
    assert r.status_code == 200
    assert "text/markdown" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"]
    body = r.text
    assert body.startswith("# FabScope 周报")
    for name in ("良率", "设备稼动", "产出与在制", "质量异常", "瓶颈压力"):
        assert name in body
    assert "标记规则" in body


def test_export_xlsx_is_real_workbook():
    r = client.get("/api/report/export", params={"period": "month", "fmt": "xlsx"})
    assert r.status_code == 200
    assert "spreadsheetml" in r.headers["content-type"]
    # xlsx 是 zip，前两字节必须是 PK
    assert r.content[:2] == b"PK"
    assert len(r.content) > 4000


def test_bad_period_rejected():
    assert client.get("/api/report", params={"period": "day"}).status_code == 422


def test_second_route_differs():
    a = _rep("week", "RT-28LP")
    b = _rep("week", "RT-40HV")
    ya = next(d for d in a["dimensions"] if d["key"] == "yield")
    yb = next(d for d in b["dimensions"] if d["key"] == "yield")
    assert ya["headline"] != yb["headline"], "两条路线的良率不该完全一样"


def test_twin_carries_timeline():
    """侧栏要画"时间都去哪了"，孪生接口就得把状态块一并发过来。"""
    r = client.get("/api/twin", params={"route": "RT-28LP"})
    assert r.status_code == 200
    data = r.json()
    assert data["timeline"], "timeline 为空"
    assert len(data["timeline"]) == len(data["tools"])
    for code, blocks in data["timeline"].items():
        assert blocks, f"{code} 没有状态块"
        for b in blocks:
            assert b["end"] > b["start"]
            assert b["state"] in {"run", "idle", "setup", "pm", "down"}
