"""接口与数据生成的核心行为测试。

覆盖四类容易回归的点：
1. die 图必须确定性可重建（缓存 + 种子）
2. 缺陷模式的良率必须符合物理直觉的排序
3. 聚合口径（瓶颈去重、在制计数）不能退化
4. 权限/边界之外的参数校验
"""
from fastapi.testclient import TestClient

from app.main import app
from app.wafer import PATTERNS, build_wafer, wafer_stats

client = TestClient(app)


def test_die_grid_size_and_shape():
    total, good, y = wafer_stats(12345, "none")
    assert total == 1057          # 300mm / 8mm die，边缘 3mm 排除
    assert 0 < good <= total
    assert 95 < y <= 100


def test_wafer_generation_is_deterministic():
    a = build_wafer(777, "cluster")
    b = build_wafer(777, "cluster")
    assert a == b
    c = build_wafer(778, "cluster")
    assert a != c


def test_defect_patterns_yield_ordering():
    """无异常 > 划伤 > 团聚 > 中心 > 边缘，良率应符合缺陷覆盖面积的直觉。"""
    scores = {p: wafer_stats(2026, p)[2] for p in PATTERNS}
    assert scores["none"] > 97
    assert scores["none"] > scores["scratch"]
    assert scores["scratch"] > scores["cluster"]
    assert scores["cluster"] > scores["center"]
    assert scores["center"] > scores["edge"]


def test_overview_contract():
    r = client.get("/api/overview")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"kpi", "bottlenecks", "alerts", "equipment_state"}
    assert d["kpi"]["wip_pcs"] > 0
    assert 0 < d["kpi"]["avg_yield"] <= 100


def test_bottleneck_has_no_duplicate_step_code():
    """两条工艺路线共享同一批工步代码，聚合后不能出现重复项。"""
    codes = [b["code"] for b in client.get("/api/overview").json()["bottlenecks"]]
    assert len(codes) == len(set(codes))


def test_process_flow_has_rework_edge():
    d = client.get("/api/process-flow?route=RT-28LP").json()
    assert len(d["nodes"]) == 16
    assert len(d["edges"]) == 16            # 15 条顺序边 + 1 条返工边
    assert any(e["kind"] == "rework" for e in d["edges"])
    assert d["canvas"]["height"] > 0


def test_wip_total_is_not_page_size():
    d = client.get("/api/wip?limit=2").json()
    assert len(d["items"]) == 2
    assert d["total"] > 2


def test_wip_hot_lots_sorted_first():
    items = client.get("/api/wip?limit=20").json()["items"]
    priorities = [i["priority"] for i in items]
    if "hot" in priorities:
        assert priorities[0] == "hot"


def test_wafer_detail_matches_lot_list():
    lot = client.get("/api/wip?limit=1").json()["items"][0]["lot_no"]
    wafers = client.get(f"/api/lots/{lot}/wafers").json()["items"]
    assert len(wafers) == 25

    detail = client.get(f"/api/wafer/{wafers[0]['id']}").json()
    assert len(detail["dies"]) == detail["die_total"]
    assert detail["die_good"] + detail["die_fail"] == detail["die_total"]
    assert abs(detail["yield_pct"] - wafers[0]["yield_pct"]) < 0.01


def test_equipment_timeline_covers_window():
    d = client.get("/api/equipment?hours=24").json()
    assert d["summary"]["total"] == 17
    for tool in d["tools"]:
        assert tool["blocks"][0]["start"] == 0
        assert tool["blocks"][-1]["end"] == 24
        # 时间轴不能有空洞或重叠
        for prev, nxt in zip(tool["blocks"], tool["blocks"][1:]):
            assert abs(prev["end"] - nxt["start"]) < 0.02


def test_unknown_route_returns_404():
    assert client.get("/api/process-flow?route=NOPE").status_code == 404
    assert client.get("/api/wafer/999999").status_code == 404


def test_routes_have_different_process_flows():
    """两条工艺路线必须真的不同：工步数、顺序、名称都不能一样。

    之前两条路线共用同一套模板，切换产品时流程图完全一致，这是回归点。
    """
    a = client.get("/api/process-flow?route=RT-28LP").json()
    b = client.get("/api/process-flow?route=RT-40HV").json()

    assert a["route"]["step_total"] == 16
    assert b["route"]["step_total"] == 15
    assert [n["id"] for n in a["nodes"]] != [n["id"] for n in b["nodes"]]
    assert [n["name"] for n in a["nodes"]] != [n["name"] for n in b["nodes"]]
    # 高压路线必须有双栅氧工序，逻辑路线必须有侧墙工序
    assert any("双栅氧" in n["name"] for n in b["nodes"])
    assert any("侧墙" in n["name"] for n in a["nodes"])


def test_wip_seq_total_matches_route():
    """批次完成度要按所属路线的工步数算，不能写死 16。"""
    items = client.get("/api/wip?limit=200").json()["items"]
    for it in items:
        expected = 16 if it["route"] == "RT-28LP" else 15
        assert it["seq_total"] == expected
        assert 0 < it["progress"] <= 100


def test_defect_diagnose_scratch():
    """划伤是细长带状：线性度高、次轴窄。"""
    from app import defect
    from app.wafer import build_wafer

    # 找一片已知划伤的晶圆
    dies = [{"x": d[0], "y": d[1], "ok": d[2]} for d in build_wafer(1, "scratch")]
    f = defect.extract_features(dies)
    assert f.linearity > 0.9
    assert f.minor_std < 12


def test_defect_diagnose_center_vs_random():
    """中心聚集的内圈占比要显著高于随机分布，这是判据的基础。"""
    from app import defect
    from app.wafer import build_wafer

    center = defect.extract_features(
        [{"x": d[0], "y": d[1], "ok": d[2]} for d in build_wafer(7, "center")]
    )
    random = defect.extract_features(
        [{"x": d[0], "y": d[1], "ok": d[2]} for d in build_wafer(7, "random")]
    )
    assert center.inner_ratio > random.inner_ratio * 2
    assert center.inner_ratio > 0.30


def test_defect_eval_accuracy_baseline():
    """识别准确率是回归防线，掉下 95% 说明特征或阈值被改坏了。"""
    r = client.get("/api/defect/eval?limit=400").json()
    assert r["total"] == 400
    assert r["accuracy"] >= 0.95
    # 正常片不允许误报
    assert r["per_pattern"]["none"]["accuracy"] >= 0.99


def test_twin_scene_payload():
    """数字孪生接口：场景需要的四类对象必须齐，且能对上真实数据。"""
    d = client.get("/api/twin?route=RT-28LP").json()

    assert d["route"]["code"] == "RT-28LP"
    assert len(d["steps"]) == 16
    # 七个工艺区固定存在，但只有该路线用到的区会被点亮
    assert len(d["zones"]) == 7
    assert all(z["kind"] for z in d["zones"])
    assert sum(1 for z in d["zones"] if z["active"]) >= 5
    # 机台必须都归到某个区，否则前端会漏画
    zone_groups = {z["group"] for z in d["zones"]}
    assert all(t["group"] in zone_groups for t in d["tools"])
    assert len(d["tools"]) == 17


def test_twin_lots_only_belong_to_the_route():
    """场景里的批次必须都在本路线工步上，不能把另一条线的批次画进来。"""
    a = client.get("/api/twin?route=RT-28LP").json()
    b = client.get("/api/twin?route=RT-40HV").json()

    step_codes_a = {s["code"] for s in a["steps"]}
    step_codes_b = {s["code"] for s in b["steps"]}
    assert {l["step_code"] for l in a["lots"]} <= step_codes_a
    assert {l["step_code"] for l in b["lots"]} <= step_codes_b
    assert len(a["lots"]) != len(b["lots"])


def test_twin_rejects_unknown_route():
    assert client.get("/api/twin?route=NOPE").status_code == 404
