"""HTTP 接口层。

约定：
- 全部返回 JSON，字段用下划线命名，前端直接消费，不做额外映射。
- 聚合类接口在服务端算好，前端只负责渲染，避免把业务口径散落到多个组件里。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from random import Random

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from . import defect, models
from .db import get_session
from .seed import SEED
from .wafer import PATTERN_LABEL, build_wafer

router = APIRouter(prefix="/api")

# ---------- 工序流程图布局参数 ----------
NODE_W, NODE_H, GAP_X, GAP_Y = 200, 68, 76, 50
COLS = 4


def _status_of(ratio: float) -> str:
    if ratio >= 1.0:
        return "blocked"
    if ratio >= 0.85:
        return "busy"
    if ratio <= 0.02:
        return "idle"
    return "normal"


def _step_counts(session: Session) -> dict[int, int]:
    """route_id -> 工步总数。用于计算批次完成度，两条路线工步数不同，不能写死 16。"""
    rows = session.execute(
        select(models.Step.route_id, func.count(models.Step.id)).group_by(models.Step.route_id)
    ).all()
    return {route_id: int(total) for route_id, total in rows}


def _wip_by_step(session: Session) -> dict[int, int]:
    rows = session.execute(
        select(models.Lot.step_id, func.sum(models.Lot.wafer_count)).group_by(models.Lot.step_id)
    ).all()
    return {step_id: int(total or 0) for step_id, total in rows}


def _equipment_timeline(hours: int = 24) -> list[dict]:
    """设备状态时间轴。

    时序数据按需生成而非落库：24h × 17 台设备的明细在真实 MES 里是千万级，
    演示环境用确定性伪数据即可，同时保证每次刷新看到的是同一份。
    """
    tools = [
        ("LITHO-01", "ASML NXT:1980Di #1", "LITHO"),
        ("LITHO-02", "ASML NXT:1980Di #2", "LITHO"),
        ("LITHO-03", "ASML NXT:2000i", "LITHO"),
        ("ETCH-01", "LAM Kiyo45 #1", "ETCH"),
        ("ETCH-02", "LAM Kiyo45 #2", "ETCH"),
        ("ETCH-03", "LAM Kiyo45 #3", "ETCH"),
        ("DEPO-01", "AMAT Producer GT #1", "DEPO"),
        ("DEPO-02", "AMAT Producer GT #2", "DEPO"),
        ("DEPO-03", "AMAT Centura", "DEPO"),
        ("IMPL-01", "AMAT VIISta HCP #1", "IMPL"),
        ("IMPL-02", "AMAT VIISta HCP #2", "IMPL"),
        ("CMP-01", "EBARA F-REX300 #1", "CMP"),
        ("CMP-02", "EBARA F-REX300 #2", "CMP"),
        ("CLEAN-01", "SCREEN SU-3100 #1", "CLEAN"),
        ("CLEAN-02", "SCREEN SU-3100 #2", "CLEAN"),
        ("METRO-01", "KLA Surfscan SP7", "METRO"),
        ("METRO-02", "KLA Archer 750", "METRO"),
    ]

    out: list[dict] = []
    for idx, (code, name, group) in enumerate(tools):
        rng = Random(SEED + idx * 97)
        blocks: list[dict] = []
        cursor = 0.0

        while cursor < hours - 0.05:
            roll = rng.random()
            if roll < 0.74:
                state = "run"
            elif roll < 0.88:
                state = "setup"
            elif roll < 0.96:
                state = "idle"
            else:
                state = "pm"
            length = min(rng.uniform(0.6, 2.6), hours - cursor)
            lot = f"LOT-{rng.randint(1000, 9999)}" if state == "run" else ""
            blocks.append({"start": round(cursor, 2), "end": round(cursor + length, 2), "state": state, "lot": lot})
            cursor += length

        # 三分之一的机台插入一次停机/保养：先按时间点切分，再把区间整体替换，
        # 避免"游标正好落在事件起点"这种依赖随机数巧合的写法。
        incident = rng.random()
        if incident < 0.26:
            inc_state = "down" if incident < 0.10 else "pm"
            inc_len = rng.uniform(1.5, 4.5)
            # 一半的异常延续到窗口末尾，这样"当前停机"才有真实可看的数据
            if rng.random() < 0.55:
                inc_end = hours
                inc_at = max(1.0, hours - inc_len)
            else:
                inc_at = rng.uniform(4, 16)
                inc_end = min(inc_at + inc_len, hours)
            cut_points = sorted({round(inc_at, 2), round(inc_end, 2)})
            for t in cut_points:
                split: list[dict] = []
                for b in blocks:
                    if b["start"] < t < b["end"]:
                        split.append({**b, "end": round(t, 2)})
                        split.append({**b, "start": round(t, 2)})
                    else:
                        split.append(b)
                blocks = split
            blocks = [
                b for b in blocks if not (b["start"] >= inc_at - 0.01 and b["end"] <= inc_end + 0.01)
            ]
            blocks.append({"start": round(inc_at, 2), "end": round(inc_end, 2), "state": inc_state, "lot": ""})
            blocks.sort(key=lambda b: b["start"])

        run_h = sum(b["end"] - b["start"] for b in blocks if b["state"] == "run")
        current = blocks[-1]["state"] if blocks else "idle"
        out.append(
            {
                "code": code,
                "name": name,
                "group": group,
                "utilization": round(run_h * 100 / hours, 1),
                "current_state": current,
                "blocks": blocks,
            }
        )
    return out


@router.get("/health")
def health() -> dict:
    return {"ok": True, "ts": datetime.now().isoformat(timespec="seconds")}


@router.get("/overview")
def overview(session: Session = Depends(get_session)) -> dict:
    wip = _wip_by_step(session)
    lot_total = session.scalar(select(func.count(models.Lot.id))) or 0
    wip_pcs = sum(wip.values())

    rows = session.scalars(
        select(models.YieldDaily).order_by(models.YieldDaily.day.desc()).limit(28)
    ).all()
    recent = [r.yield_pct for r in rows[:14]] or [0.0]
    prev = [r.yield_pct for r in rows[14:28]] or recent
    avg_7d = round(sum(recent) / len(recent), 2)
    delta = round(avg_7d - sum(prev) / len(prev), 2)

    timeline = _equipment_timeline()
    util = round(sum(t["utilization"] for t in timeline) / len(timeline), 1)
    down = [t for t in timeline if t["current_state"] == "down"]

    hot = session.scalar(
        select(func.count(models.Lot.id)).where(models.Lot.priority == "hot")
    ) or 0
    hold = session.scalar(
        select(func.count(models.Lot.id)).where(models.Lot.status == "hold")
    ) or 0

    # 瓶颈工序：按缓存区占用率排序。同一工步代码在两条路线上各有一份，
    # 必须按 code 合并后再比较，否则会出现重复项。
    steps = session.scalars(select(models.Step)).all()
    agg: dict[str, dict] = {}
    for s in steps:
        item = agg.setdefault(s.code, {"code": s.code, "name": s.name, "wip": 0, "cap": 0})
        item["wip"] += wip.get(s.id, 0)
        item["cap"] += s.wip_cap
    for item in agg.values():
        item["ratio"] = round(item["wip"] / item["cap"], 3) if item["cap"] else 0
    bottlenecks = sorted(agg.values(), key=lambda x: x["ratio"], reverse=True)[:5]

    alerts: list[dict] = []
    for b in bottlenecks[:2]:
        if b["ratio"] >= 0.9:
            alerts.append(
                {"level": "error" if b["ratio"] >= 1 else "warn",
                 "text": f"{b['code']} {b['name']} 缓存区占用 {b['ratio'] * 100:.0f}%，建议调整派工"}
            )
    for t in down:
        alerts.append({"level": "error", "text": f"{t['code']} {t['name']} 处于停机状态，影响在制流转"})
    if hot:
        alerts.append({"level": "warn", "text": f"{hot} 个热批在制，优先保障机台排程"})
    if not alerts:
        alerts.append({"level": "ok", "text": "全线运行正常，无阻塞工步"})

    return {
        "kpi": {
            "wip_pcs": wip_pcs,
            "lot_total": lot_total,
            "avg_yield": avg_7d,
            "yield_delta": delta,
            "utilization": util,
            "down_tools": len(down),
            "hot_lots": hot,
            "hold_lots": hold,
        },
        "bottlenecks": bottlenecks,
        "alerts": alerts[:5],
        "equipment_state": {
            "run": sum(1 for t in timeline if t["current_state"] == "run"),
            "idle": sum(1 for t in timeline if t["current_state"] == "idle"),
            "setup": sum(1 for t in timeline if t["current_state"] == "setup"),
            "pm": sum(1 for t in timeline if t["current_state"] == "pm"),
            "down": sum(1 for t in timeline if t["current_state"] == "down"),
        },
    }


@router.get("/process-flow")
def process_flow(route: str = "RT-28LP", session: Session = Depends(get_session)) -> dict:
    route_row = session.scalar(select(models.Route).where(models.Route.code == route))
    if route_row is None:
        raise HTTPException(404, "route not found")

    steps = session.scalars(
        select(models.Step).where(models.Step.route_id == route_row.id).order_by(models.Step.seq)
    ).all()
    wip = _wip_by_step(session)

    nodes = []
    for i, s in enumerate(steps):
        row, col = divmod(i, COLS)
        eff_col = col if row % 2 == 0 else COLS - 1 - col
        w = wip.get(s.id, 0)
        ratio = round(w / s.wip_cap, 3) if s.wip_cap else 0
        nodes.append(
            {
                "id": s.code,
                "seq": s.seq,
                "name": s.name,
                "kind": s.kind,
                "x": eff_col * (NODE_W + GAP_X),
                "y": row * (NODE_H + GAP_Y),
                "w": NODE_W,
                "h": NODE_H,
                "wip": w,
                "cap": s.wip_cap,
                "ratio": ratio,
                "status": _status_of(ratio),
                "cycle_time_h": s.cycle_time_h,
            }
        )

    edges = [
        {"source": nodes[i]["id"], "target": nodes[i + 1]["id"], "kind": "flow"}
        for i in range(len(nodes) - 1)
    ]
    # 缺陷检测不合格返工至首道清洗：工艺路线里真实存在的回流边，
    # 目标选最左上的工步，这样在蛇形图上可以沿左外沿布线，不穿过任何节点。
    # 两条路线的工步数不同，这里按节点是否存在判断，不写死长度。
    node_ids = {n["id"] for n in nodes}
    if {"METRO-02", "CLEAN-01"} <= node_ids:
        edges.append({"source": "METRO-02", "target": "CLEAN-01", "kind": "rework"})

    rows_total = COLS * NODE_W + (COLS - 1) * GAP_X
    rows_count = (len(nodes) + COLS - 1) // COLS

    return {
        "route": {
            "code": route_row.code,
            "name": route_row.name,
            "product": route_row.product,
            "tech_node": route_row.tech_node,
            "step_total": len(nodes),
        },
        "canvas": {"width": rows_total, "height": rows_count * NODE_H + (rows_count - 1) * GAP_Y},
        "nodes": nodes,
        "edges": edges,
    }


@router.get("/wip")
def wip_list(
    step: str | None = Query(None),
    status: str | None = Query(None),
    route: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(200, le=500),
    session: Session = Depends(get_session),
) -> dict:
    stmt = select(models.Lot).join(models.Step).join(models.Route)
    if route:
        stmt = stmt.where(models.Route.code == route)
    if step:
        stmt = stmt.where(models.Step.code == step)
    if status:
        stmt = stmt.where(models.Lot.status == status)
    if q:
        stmt = stmt.where(models.Lot.lot_no.contains(q))
    # priority 是字符串，直接排序会按字母序把 normal 排在 hot 前面，这里显式映射权重
    prio_rank = case(
        (models.Lot.priority == "hot", 0),
        (models.Lot.priority == "normal", 1),
        else_=2,
    )
    lots = session.scalars(
        stmt.order_by(prio_rank, models.Lot.entered_at).limit(limit)
    ).all()

    # total 是筛选后的全量条数，不是本页条数，前端分页/计数依赖它
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = session.scalar(count_stmt) or 0

    now = datetime.now()
    counts = _step_counts(session)
    items = []
    for lot in lots:
        remain_h = round((lot.due_at - now).total_seconds() / 3600, 1)
        total_steps = counts.get(lot.route_id, 16)
        items.append(
            {
                "lot_no": lot.lot_no,
                "route": lot.route.code,
                "product": lot.route.product,
                "step": lot.step.code,
                "step_name": lot.step.name,
                "seq": lot.step.seq,
                "seq_total": total_steps,
                "progress": round(lot.step.seq / total_steps * 100, 1),
                "wafers": lot.wafer_count,
                "priority": lot.priority,
                "status": lot.status,
                "hold_reason": lot.hold_reason,
                "entered_at": lot.entered_at.isoformat(timespec="minutes"),
                "remain_h": remain_h,
                "overdue": remain_h < 0,
            }
        )
    return {"total": total, "items": items}


@router.get("/lots/{lot_no}/wafers")
def lot_wafers(lot_no: str, session: Session = Depends(get_session)) -> dict:
    lot = session.scalar(select(models.Lot).where(models.Lot.lot_no == lot_no))
    if lot is None:
        raise HTTPException(404, "lot not found")
    wafers = session.scalars(
        select(models.Wafer).where(models.Wafer.lot_id == lot.id).order_by(models.Wafer.wafer_no)
    ).all()
    return {
        "lot_no": lot.lot_no,
        "step": lot.step.code,
        "items": [
            {
                "id": w.id,
                "wafer_no": w.wafer_no,
                "yield_pct": w.yield_pct,
                "pattern": w.pattern,
                "pattern_label": PATTERN_LABEL.get(w.pattern, w.pattern),
            }
            for w in wafers
        ],
    }


@router.get("/wafer/{wafer_id}")
def wafer_detail(wafer_id: int, session: Session = Depends(get_session)) -> dict:
    w = session.get(models.Wafer, wafer_id)
    if w is None:
        raise HTTPException(404, "wafer not found")
    dies = build_wafer(w.seed, w.pattern)
    return {
        "id": w.id,
        "lot_no": w.lot.lot_no,
        "wafer_no": w.wafer_no,
        "pattern": w.pattern,
        "pattern_label": PATTERN_LABEL.get(w.pattern, w.pattern),
        "yield_pct": w.yield_pct,
        "die_total": w.die_total,
        "die_good": w.die_good,
        "die_fail": w.die_total - w.die_good,
        "dies": [{"x": d[0], "y": d[1], "ok": d[2]} for d in dies],
    }


@router.get("/equipment")
def equipment(hours: int = Query(24, le=48), session: Session = Depends(get_session)) -> dict:
    tools = _equipment_timeline(hours)
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    start = now - timedelta(hours=hours)
    return {
        "window": {"start": start.isoformat(timespec="minutes"), "end": now.isoformat(timespec="minutes"), "hours": hours},
        "tools": tools,
        "summary": {
            "avg_utilization": round(sum(t["utilization"] for t in tools) / len(tools), 1),
            "down": sum(1 for t in tools if t["current_state"] == "down"),
            "total": len(tools),
        },
    }


@router.get("/yield/trend")
def yield_trend(
    route: str = "RT-28LP", days: int = Query(60, le=90), session: Session = Depends(get_session)
) -> dict:
    rows = session.scalars(
        select(models.YieldDaily)
        .where(models.YieldDaily.route_code == route)
        .order_by(models.YieldDaily.day.desc())
        .limit(days)
    ).all()
    rows = list(reversed(rows))
    if not rows:
        raise HTTPException(404, "no data")
    values = [r.yield_pct for r in rows]
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    sigma = var ** 0.5
    return {
        "route": route,
        "target": rows[-1].target_pct,
        "points": [
            {"day": r.day.isoformat(), "yield": r.yield_pct, "wafers": r.wafer_count}
            for r in rows
        ],
        "spc": {
            "mean": round(mean, 2),
            "ucl": round(mean + 3 * sigma, 2),
            "lcl": round(mean - 3 * sigma, 2),
            "sigma": round(sigma, 3),
        },
    }


@router.get("/wafer/{wafer_id}/diagnose")
def wafer_diagnose(wafer_id: int, session: Session = Depends(get_session)) -> dict:
    """缺陷模式识别：从 die 失效分布反推工艺异常类型。"""
    w = session.get(models.Wafer, wafer_id)
    if w is None:
        raise HTTPException(404, "wafer not found")
    dies = [{"x": d[0], "y": d[1], "ok": d[2]} for d in build_wafer(w.seed, w.pattern)]
    result = defect.diagnose(dies)
    result.update(
        {
            "wafer_id": w.id,
            "wafer_no": w.wafer_no,
            "lot_no": w.lot.lot_no,
            "actual": w.pattern,
            "actual_label": PATTERN_LABEL.get(w.pattern, w.pattern),
            "predicted_label": PATTERN_LABEL.get(result["pattern"], result["pattern"]),
            "correct": result["pattern"] == w.pattern,
        }
    )
    return result


@router.get("/defect/eval")
def defect_eval(limit: int = Query(300, le=1000), session: Session = Depends(get_session)) -> dict:
    """在 N 片晶圆上跑识别，给出准确率与混淆矩阵。

    注意：这里用的是种子数据里"已知的真实缺陷模式"作对照，
    相当于用生成器的标签做验证集——它能反映特征规则的分辨能力，
    但不能替代真实产线上的盲测。
    """
    wafers = session.scalars(select(models.Wafer).limit(limit)).all()
    labels = list(PATTERN_LABEL.keys())
    confusion = {a: {b: 0 for b in labels} for a in labels}
    correct = 0
    per_pattern: dict[str, dict] = {a: {"total": 0, "correct": 0} for a in labels}

    for w in wafers:
        dies = [{"x": d[0], "y": d[1], "ok": d[2]} for d in build_wafer(w.seed, w.pattern)]
        pred = defect.diagnose(dies)["pattern"]
        confusion[w.pattern][pred] += 1
        per_pattern[w.pattern]["total"] += 1
        if pred == w.pattern:
            correct += 1
            per_pattern[w.pattern]["correct"] += 1

    total = len(wafers)
    return {
        "total": total,
        "accuracy": round(correct / total, 4) if total else 0,
        "labels": labels,
        "confusion": confusion,
        "per_pattern": {
            k: {
                "total": v["total"],
                "accuracy": round(v["correct"] / v["total"], 4) if v["total"] else None,
            }
            for k, v in per_pattern.items()
        },
    }


# ---------- 3D 数字孪生 ----------
# 车间布局由工艺路线的拓扑决定，不手写坐标：kind 决定分区，eq_group 决定机台落在哪个区，
# 工步在路线上的先后决定批次的行进路径。这样换一条路线，孪生场景跟着变，而不是画两张死图。
KIND_META = [
    ("litho", "光刻区", "LITHO", "#3b82f6"),
    ("etch", "刻蚀区", "ETCH", "#8b5cf6"),
    ("depo", "薄膜沉积区", "DEPO", "#06b6d4"),
    ("implant", "离子注入区", "IMPL", "#f59e0b"),
    ("cmp", "研磨区", "CMP", "#10b981"),
    ("clean", "清洗区", "CLEAN", "#38bdf8"),
    ("metro", "量测区", "METRO", "#f43f5e"),
]


@router.get("/twin")
def twin(route: str = "RT-28LP", session: Session = Depends(get_session)) -> dict:
    """数字孪生场景数据：分区、机台、批次位置、KPI、告警，一次返回。

    位置不在这里算——服务端只给"属于哪个区、在第几道工步、走了多少"，
    坐标交给前端，因为布局参数（区的大小、间距）属于渲染范畴。
    """
    route_row = session.scalar(select(models.Route).where(models.Route.code == route))
    if route_row is None:
        raise HTTPException(404, "route not found")

    steps = session.scalars(
        select(models.Step).where(models.Step.route_id == route_row.id).order_by(models.Step.seq)
    ).all()
    wip = _wip_by_step(session)
    timeline = _equipment_timeline()
    tools_db = {t.code: t for t in session.scalars(select(models.Equipment)).all()}

    step_payload = []
    for s in steps:
        used = wip.get(s.id, 0)
        step_payload.append(
            {
                "id": s.id,
                "seq": s.seq,
                "code": s.code,
                "name": s.name,
                "kind": s.kind,
                "eq_group": s.eq_group,
                "wip": used,
                "wip_cap": s.wip_cap,
                "ratio": round(used / s.wip_cap, 3) if s.wip_cap else 0,
                "status": _status_of(used / s.wip_cap) if s.wip_cap else "idle",
                "cycle_time_h": s.cycle_time_h,
            }
        )

    used_kinds = {s["kind"] for s in step_payload}
    zones = [
        {
            "kind": kind,
            "name": label,
            "group": group,
            "color": color,
            "active": kind in used_kinds,
            "step_codes": [s["code"] for s in step_payload if s["kind"] == kind],
        }
        for kind, label, group, color in KIND_META
    ]

    tools = []
    for t in timeline:
        db_row = tools_db.get(t["code"])
        tools.append(
            {
                "code": t["code"],
                "name": t["name"],
                "group": t["group"],
                "state": t["current_state"],
                "utilization": t["utilization"],
                "chambers": db_row.chambers if db_row else 1,
                "vendor": db_row.vendor if db_row else "",
            }
        )

    now = datetime.now()
    lots = []
    for lot in session.scalars(select(models.Lot).where(models.Lot.route_id == route_row.id)):
        step = next((s for s in steps if s.id == lot.step_id), None)
        if step is None:
            continue
        # 在这道工步上停留的比例，用于把批次摆在两个工位之间而不是叠在一个点上
        elapsed_h = max(0.0, (now - lot.entered_at).total_seconds() / 3600)
        progress = min(1.0, elapsed_h / step.cycle_time_h) if step.cycle_time_h else 0.0
        lots.append(
            {
                "lot_no": lot.lot_no,
                "step_seq": step.seq,
                "step_code": step.code,
                "kind": step.kind,
                "priority": lot.priority,
                "status": lot.status,
                "wafer_count": lot.wafer_count,
                "progress": round(progress, 3),
            }
        )

    ov = overview(session=session)
    return {
        "route": {
            "code": route_row.code,
            "name": route_row.name,
            "product": route_row.product,
            "tech_node": route_row.tech_node,
        },
        "zones": zones,
        "steps": step_payload,
        "tools": tools,
        "lots": lots,
        "kpi": ov["kpi"],
        "alerts": ov["alerts"],
        "bottlenecks": ov["bottlenecks"],
    }
