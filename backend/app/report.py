"""周报 / 月报：多维度汇总 + 分级标记 + 导出。

设计取舍：
- 报表不是"把大屏上的数字抄一遍"。大屏看的是此刻，报表要比的是**这一周和上一周**，
  所以每个维度都带环比：没有对照的绝对值涨了跌了都读不出来。
- 阈值写死在模块顶部一张表里，不散落到各处判断。运营看到红色标记时会问"线在哪"，
  答案必须是一行数字，不是"经验上偏低了"。
- 导出走服务端渲染（Markdown / XLSX），不用前端拼 HTML 再转 PDF：
  同一份数据在页面上和报表里必须是同一套口径，否则用户会发现两个地方数字不一样。
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import equipment, models
from .wafer import PATTERN_LABEL

# ---------- 周期 ----------
PERIODS: dict[str, tuple[int, str]] = {
    "week": (7, "周报"),
    "month": (30, "月报"),
}

# ---------- 标记阈值（改这里就能改全站口径） ----------
# 良率相对目标的偏移（百分点）
Y_GOOD, Y_WARN = 0.30, -0.50
# 稼动率（%）
U_GOOD, U_WARN = 80.0, 60.0
# 报废率（%）
S_GOOD, S_WARN = 2.0, 4.0
# 工步在制/容量比
R_GOOD, R_WARN = 0.80, 1.00
# 超期批次（个）
D_GOOD, D_WARN = 0, 2
# 环比恶化幅度超过这个值就降一档
DELTA_DROP = 0.5

GRADE_CN = {"good": "达标", "warn": "关注", "bad": "异常", "info": "参考"}


def _grade_low(value: float, good: float, warn: float) -> str:
    """越大越好：>=good 绿，>=warn 黄，否则红。"""
    if value >= good:
        return "good"
    if value >= warn:
        return "warn"
    return "bad"


def _grade_high(value: float, good: float, warn: float) -> str:
    """越小越好：<=good 绿，<=warn 黄，否则红。"""
    if value <= good:
        return "good"
    if value <= warn:
        return "warn"
    return "bad"


def _worst(*grades: str) -> str:
    order = {"good": 0, "info": 1, "warn": 2, "bad": 3}
    return max(grades, key=lambda g: order.get(g, 0))


def _f(x: float, nd: int = 1) -> str:
    return f"{x:.{nd}f}"


def _delta(cur: float, prev: float, nd: int = 2) -> float:
    return round(cur - prev, nd)


@dataclass
class Metric:
    label: str
    value: str
    unit: str = ""
    grade: str = "info"
    delta: float | None = None
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "label": self.label,
            "value": self.value,
            "unit": self.unit,
            "grade": self.grade,
            "grade_cn": GRADE_CN.get(self.grade, self.grade),
            "delta": self.delta,
            "note": self.note,
        }


@dataclass
class Dimension:
    key: str
    name: str
    grade: str
    headline: str
    metrics: list[Metric] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "grade": self.grade,
            "grade_cn": GRADE_CN.get(self.grade, self.grade),
            "headline": self.headline,
            "metrics": [m.as_dict() for m in self.metrics],
            "findings": self.findings,
        }


# ---------------- 数据切片 ----------------


def _yield_window(session: Session, route: str, start: date, end: date) -> list[models.YieldDaily]:
    return list(
        session.scalars(
            select(models.YieldDaily)
            .where(
                models.YieldDaily.route_code == route,
                models.YieldDaily.day >= start,
                models.YieldDaily.day <= end,
            )
            .order_by(models.YieldDaily.day)
        ).all()
    )


def _clip_hours(blocks: list[dict], lo: float, hi: float) -> dict[str, float]:
    """把状态块裁到 [lo, hi) 区间后按状态累加小时。"""
    acc: dict[str, float] = {}
    for b in blocks:
        s, e = max(b["start"], lo), min(b["end"], hi)
        if e > s:
            acc[b["state"]] = acc.get(b["state"], 0.0) + (e - s)
    return acc


def _equipment_windows(hours: int) -> tuple[list[dict], list[dict]]:
    """一次生成 2 个窗口的时间轴，前半段作上期、后半段作本期。

    为什么不用两次独立生成：那两次的随机数不同，环比会变成"两份随机数据的差"，
    数字全是噪声。同一条时间轴切两段，差值才有物理意义。
    """
    rows = equipment.timeline(hours * 2)
    prev: list[dict] = []
    cur: list[dict] = []
    for r in rows:
        prev.append(
            {
                "code": r["code"],
                "name": r["name"],
                "group": r["group"],
                "current_state": r["current_state"],
                "hours": _clip_hours(r["blocks"], 0, hours),
            }
        )
        cur.append(
            {
                "code": r["code"],
                "name": r["name"],
                "group": r["group"],
                "current_state": r["current_state"],
                "hours": _clip_hours(r["blocks"], hours, hours * 2),
            }
        )
    return prev, cur


def _util_of(row: dict, hours: int) -> float:
    return row["hours"].get("run", 0.0) * 100 / hours


def _lots_at(session: Session) -> list[tuple[models.Lot, models.Step]]:
    return list(
        session.execute(
            select(models.Lot, models.Step).join(models.Step, models.Lot.step_id == models.Step.id)
        ).all()
    )


# ---------------- 各维度 ----------------


def _dim_yield(session: Session, route: str, start: date, end: date, prev_from: date) -> Dimension:
    cur = _yield_window(session, route, start, end)
    prev = _yield_window(session, route, prev_from, start - timedelta(days=1))
    if not cur:
        return Dimension("yield", "良率", "info", "窗口内没有良率日汇总数据")

    target = cur[-1].target_pct
    avg = sum(r.yield_pct for r in cur) / len(cur)
    pavg = sum(r.yield_pct for r in prev) / len(prev) if prev else avg
    low = min(cur, key=lambda r: r.yield_pct)
    hits = sum(1 for r in cur if r.yield_pct >= target)
    scrap = sum(r.scrap_pct for r in cur) / len(cur)
    # 相对目标的偏移：这是"达标/关注/异常"的唯一判据
    gap = avg - target
    grade = _grade_low(gap, Y_GOOD, Y_WARN)
    if _delta(avg, pavg) < -DELTA_DROP:
        grade = _worst(grade, "warn")

    findings: list[str] = []
    findings.append(f"日均 {_f(avg, 2)}%，目标 {_f(target, 1)}%，{len(cur)} 天里有 {hits} 天达标。")
    if prev:
        d = _delta(avg, pavg)
        findings.append(
            f"环比{'上升' if d >= 0 else '下降'} {_f(abs(d), 2)} 个百分点"
            f"（上期 {_f(pavg, 2)}%）。"
        )
    low_gap = low.yield_pct - target
    if low_gap < Y_WARN:
        findings.append(
            f"{low.day.isoformat()} 触底 {_f(low.yield_pct, 2)}%，低于目标 {_f(abs(low_gap), 2)}pt，"
            "建议回溯该日前后 24h 的设备与在制记录。"
        )
    excursion = [r for r in cur if r.yield_pct < target - 1.0]
    if excursion:
        findings.append(
            f"共 {len(excursion)} 天跌破目标 1pt 以上（{', '.join(r.day.strftime('%m-%d') for r in excursion[:5])}"
            f"{' 等' if len(excursion) > 5 else ''}），属于批次性偏移而非单点噪声。"
        )

    metrics = [
        Metric("平均良率", _f(avg, 2), "%", grade, _delta(avg, pavg) if prev else None, f"目标 {_f(target, 1)}%"),
        Metric("达标天数", f"{hits}/{len(cur)}", "天", _grade_low(hits / len(cur), 0.85, 0.6)),
        Metric("最低日", _f(low.yield_pct, 2), "%", _grade_low(low_gap, 0, -1.5), None, low.day.isoformat()),
        Metric("报废率", _f(scrap, 2), "%", _grade_high(scrap, S_GOOD, S_WARN)),
    ]
    return Dimension("yield", "良率", grade, f"日均 {_f(avg, 2)}% / 目标 {_f(target, 1)}%", metrics, findings)


def _dim_equipment(hours: int) -> Dimension:
    prev, cur = _equipment_windows(hours)
    utils = [(r["code"], _util_of(r, hours)) for r in cur]
    prev_map = {r["code"]: _util_of(r, hours) for r in prev}
    avg = sum(u for _, u in utils) / len(utils)
    pavg = sum(prev_map.values()) / len(prev_map)
    grade = _grade_low(avg, U_GOOD, U_WARN)
    if _delta(avg, pavg) < -DELTA_DROP:
        grade = _worst(grade, "warn")

    down_h = sum(r["hours"].get("down", 0.0) for r in cur)
    pm_h = sum(r["hours"].get("pm", 0.0) for r in cur)
    setup_h = sum(r["hours"].get("setup", 0.0) for r in cur)
    down_tools = [r["code"] for r in cur if r["hours"].get("down", 0.0) > 0]
    worst = sorted(utils, key=lambda x: x[1])[:3]

    findings = [
        f"{len(cur)} 台设备平均稼动 {_f(avg, 1)}%，环比{'升' if avg >= pavg else '降'} "
        f"{_f(abs(_delta(avg, pavg)), 1)}pt。",
        f"停机累计 {_f(down_h, 1)}h（{len(down_tools)} 台有停机记录），保养 {_f(pm_h, 1)}h，换型 {_f(setup_h, 1)}h。",
    ]
    if down_h > hours * 0.06 * len(cur):
        findings.append(
            f"停机占比 {_f(down_h * 100 / (hours * len(cur)), 1)}% 超过 6% 的经验线，"
            "建议核对本周的失效件更换记录。"
        )
    if worst:
        findings.append(
            "稼动最低三台：" + "、".join(f"{c} {_f(u, 1)}%" for c, u in worst) + "，可作为下一周期的改善对象。"
        )

    metrics = [
        Metric("平均稼动率", _f(avg, 1), "%", grade, _delta(avg, pavg), f"上期 {_f(pavg, 1)}%"),
        Metric("停机时长", _f(down_h, 1), "h", _grade_high(down_h, hours * 2, hours * 5) if down_h else "good"),
        Metric("保养时长", _f(pm_h, 1), "h", "info"),
        Metric("换型时长", _f(setup_h, 1), "h", _grade_high(setup_h, hours * 4, hours * 8)),
    ]
    return Dimension("equipment", "设备稼动", grade, f"平均稼动 {_f(avg, 1)}%", metrics, findings)


def _dim_throughput(session: Session, start: date, end: date, prev_from: date) -> Dimension:
    # 两条路线都算：产出是"厂级"数字，按单条路线统计会漏掉另一半产线
    rows = list(
        session.scalars(
            select(models.YieldDaily)
            .where(models.YieldDaily.day >= start, models.YieldDaily.day <= end)
        ).all()
    )
    prev = list(
        session.scalars(
            select(models.YieldDaily)
            .where(models.YieldDaily.day >= prev_from, models.YieldDaily.day < start)
        ).all()
    )
    wafers = sum(r.wafer_count for r in rows)
    pwafers = sum(r.wafer_count for r in prev)
    days = max(1, len({r.day for r in rows}))

    pairs = _lots_at(session)
    live = [(lot, st) for lot, st in pairs if lot.status != "done"]
    now = datetime.now()
    overdue = [(lot, st) for lot, st in live if lot.due_at < now]
    hold = [(lot, st) for lot, st in live if lot.status == "hold"]
    wip = sum(lot.wafer_count for lot, _ in live)
    hot = [lot for lot, _ in live if lot.priority == "hot"]

    grade = _grade_high(len(overdue), D_GOOD, D_WARN)
    if _grade_high(len(hold), 0, 1) == "bad":
        grade = _worst(grade, "warn")

    findings = [
        f"窗口内产出 {wafers:,} 片，日均 {wafers / days:,.0f} 片，环比 {_f((wafers - pwafers) * 100 / pwafers if pwafers else 0, 1)}%。",
        f"在制 {wip:,} 片 / {len(live)} 批，其中热批 {len(hot)} 批。",
    ]
    if overdue:
        findings.append(
            "超期未完成 "
            + "、".join(f"{lot.lot_no}（{st.code}，超 {(now - lot.due_at).days} 天）" for lot, st in overdue[:4])
            + "，建议列入本周交付风险清单。"
        )
    if hold:
        findings.append(
            "挂起批次：" + "、".join(f"{lot.lot_no}（{lot.hold_reason or '未填原因'}）" for lot, _ in hold[:4]) + "。"
        )

    metrics = [
        Metric("产出片数", f"{wafers:,}", "片", "good" if wafers >= pwafers else "warn", wafers - pwafers),
        Metric("日均产出", f"{wafers / days:,.0f}", "片/天", "info"),
        Metric("在制", f"{wip:,}", "片", "info", None, f"{len(live)} 批"),
        Metric("超期批次", str(len(overdue)), "批", grade),
        Metric("挂起批次", str(len(hold)), "批", _grade_high(len(hold), 0, 1)),
    ]
    return Dimension("throughput", "产出与在制", grade, f"产出 {wafers:,} 片 / 超期 {len(overdue)} 批", metrics, findings)


def _dim_quality(session: Session, start: date, end: date) -> Dimension:
    rows = list(
        session.scalars(
            select(models.YieldDaily)
            .where(models.YieldDaily.day >= start, models.YieldDaily.day <= end)
        ).all()
    )
    scrap = sum(r.scrap_pct for r in rows) / len(rows) if rows else 0.0
    grade = _grade_high(scrap, S_GOOD, S_WARN)

    wafers = list(session.scalars(select(models.Wafer)).all())
    total = len(wafers)
    bad = [w for w in wafers if w.pattern != "none"]
    ratio = len(bad) * 100 / total if total else 0.0
    by_pattern: dict[str, int] = {}
    for w in bad:
        by_pattern[w.pattern] = by_pattern.get(w.pattern, 0) + 1
    top = sorted(by_pattern.items(), key=lambda kv: -kv[1])[:3]

    findings = [
        f"报废率日均 {_f(scrap, 2)}%，阈值 {_f(S_GOOD, 1)}%（达标）/ {_f(S_WARN, 1)}%（关注）。",
        f"抽检 {total} 片晶圆中 {len(bad)} 片检出缺陷图谱（{_f(ratio, 1)}%）。",
    ]
    if top:
        findings.append(
            "主要失效模式："
            + "、".join(f"{PATTERN_LABEL.get(k, k)} {v} 片" for k, v in top)
            + "，可优先从对应工序的颗粒与刻蚀均匀性入手。"
        )
    pairs = _lots_at(session)
    hold = [(lot, st) for lot, st in pairs if lot.status == "hold"]
    if hold:
        findings.append(f"当前 {len(hold)} 批处于挂起状态，原因集中在工艺判定与来料异常。")

    metrics = [
        Metric("报废率", _f(scrap, 2), "%", grade),
        Metric("缺陷片占比", _f(ratio, 1), "%", _grade_high(ratio, 30.0, 45.0)),
        Metric("主要失效", (PATTERN_LABEL.get(top[0][0], "—") if top else "无"), "", "info"),
        Metric("挂起批次", str(len(hold)), "批", _grade_high(len(hold), 0, 1)),
    ]
    return Dimension("quality", "质量异常", grade, f"报废 {_f(scrap, 2)}%", metrics, findings)


def _dim_bottleneck(session: Session) -> Dimension:
    pairs = _lots_at(session)
    cap: dict[str, int] = {}
    wip: dict[str, int] = {}
    for lot, st in pairs:
        if lot.status == "done":
            continue
        cap[st.code] = st.wip_cap
        wip[st.code] = wip.get(st.code, 0) + lot.wafer_count
    if not cap:
        return Dimension("bottleneck", "瓶颈压力", "info", "没有在制数据")
    ratios = sorted(((c, wip[c] / max(1, v)) for c, v in cap.items()), key=lambda kv: -kv[1])
    top_code, top_ratio = ratios[0]
    grade = _grade_high(top_ratio, R_GOOD, R_WARN)
    pressure = [c for c, r in ratios if r >= R_GOOD]
    blocked = [c for c, r in ratios if r >= R_WARN]

    findings = [
        f"最紧的工步是 {top_code}，在制 {wip[top_code]:,} 片 / 容量 {cap[top_code]:,} 片，占用 {_f(top_ratio * 100, 1)}%。",
    ]
    if blocked:
        findings.append(f"已超容量的工步 {len(blocked)} 道（{'、'.join(blocked[:5])}），会直接堵住上游投片。")
    elif pressure:
        findings.append(f"接近容量的工步 {len(pressure)} 道，需要提前腾出缓冲。")
    else:
        findings.append("所有工步都在容量 80% 以下，当前节拍健康。")

    metrics = [
        Metric("瓶颈工步", top_code, "", grade),
        Metric("容量占用", _f(top_ratio * 100, 1), "%", grade),
        Metric("承压工步", str(len(pressure)), "道", _grade_high(len(pressure), 4, 8)),
        Metric("超容工步", str(len(blocked)), "道", _grade_high(len(blocked), 0, 1)),
    ]
    return Dimension("bottleneck", "瓶颈压力", grade, f"{top_code} 占用 {_f(top_ratio * 100, 0)}%", metrics, findings)


# ---------------- 汇总 ----------------


def build_report(session: Session, period: str = "week", route: str = "RT-28LP") -> dict:
    days, title = PERIODS.get(period, PERIODS["week"])
    today = date.today()
    start = today - timedelta(days=days - 1)
    prev_from = start - timedelta(days=days)
    hours = days * 24

    dims = [
        _dim_yield(session, route, start, today, prev_from),
        _dim_equipment(hours),
        _dim_throughput(session, start, today, prev_from),
        _dim_quality(session, start, today),
        _dim_bottleneck(session),
    ]
    overall = _worst(*[d.grade for d in dims])
    flagged = [d for d in dims if d.grade in ("warn", "bad")]
    return {
        "period": period,
        "title": title,
        "route": route,
        "window": {"start": start.isoformat(), "end": today.isoformat(), "days": days},
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "overall": overall,
        "overall_cn": GRADE_CN.get(overall, overall),
        "summary": (
            f"{title}覆盖 {start.isoformat()} 至 {today.isoformat()} 共 {days} 天，"
            f"{len(flagged)} 个维度需要关注。"
            if flagged
            else f"{title}覆盖 {start.isoformat()} 至 {today.isoformat()} 共 {days} 天，全部维度达标。"
        ),
        "thresholds": {
            "yield_gap": {"good": Y_GOOD, "warn": Y_WARN},
            "utilization": {"good": U_GOOD, "warn": U_WARN},
            "scrap": {"good": S_GOOD, "warn": S_WARN},
            "step_ratio": {"good": R_GOOD, "warn": R_WARN},
            "overdue": {"good": D_GOOD, "warn": D_WARN},
        },
        "dimensions": [d.as_dict() for d in dims],
    }


# ---------------- 导出：Markdown ----------------


def to_markdown(rep: dict) -> str:
    icon = {"good": "🟢", "warn": "🟡", "bad": "🔴", "info": "⚪"}
    out: list[str] = []
    out.append(f"# FabScope {rep['title']}（{rep['route']}）")
    out.append("")
    out.append(f"- 统计窗口：{rep['window']['start']} ~ {rep['window']['end']}（{rep['window']['days']} 天）")
    out.append(f"- 生成时间：{rep['generated_at']}")
    out.append(f"- 总体评级：{icon.get(rep['overall'], '')} **{rep['overall_cn']}**")
    out.append("")
    out.append(rep["summary"])
    out.append("")
    out.append("## 维度总览")
    out.append("")
    out.append("| 维度 | 评级 | 结论 |")
    out.append("| --- | --- | --- |")
    for d in rep["dimensions"]:
        out.append(f"| {d['name']} | {icon.get(d['grade'], '')} {d['grade_cn']} | {d['headline']} |")
    out.append("")
    for d in rep["dimensions"]:
        out.append(f"## {d['name']}　{icon.get(d['grade'], '')} {d['grade_cn']}")
        out.append("")
        out.append("| 指标 | 数值 | 环比 | 标记 | 说明 |")
        out.append("| --- | --- | --- | --- | --- |")
        for m in d["metrics"]:
            delta = "" if m["delta"] is None else f"{m['delta']:+.2f}"
            out.append(
                f"| {m['label']} | {m['value']}{m['unit']} | {delta} | {icon.get(m['grade'], '')} {m['grade_cn']} | {m['note']} |"
            )
        out.append("")
        for f in d["findings"]:
            out.append(f"- {f}")
        out.append("")
    out.append("---")
    out.append("")
    out.append("标记规则：" + "；".join(
        [
            f"良率相对目标 ≥ +{Y_GOOD}pt 达标 / ≥ {Y_WARN}pt 关注 / 其余异常",
            f"稼动率 ≥ {U_GOOD}% 达标 / ≥ {U_WARN}% 关注",
            f"报废率 ≤ {S_GOOD}% 达标 / ≤ {S_WARN}% 关注",
            f"工步占用 ≤ {int(R_GOOD * 100)}% 达标 / ≤ {int(R_WARN * 100)}% 关注",
            f"超期批次 ≤ {D_GOOD} 达标 / ≤ {D_WARN} 关注",
        ]
    ))
    out.append("")
    return "\n".join(out)


# ---------------- 导出：Excel ----------------

GRADE_FILL = {"good": "E7F6EC", "warn": "FFF4DA", "bad": "FDE7E9", "info": "EEF2F7"}


def to_xlsx(rep: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    head_font = Font(bold=True, color="FFFFFF", size=11)
    head_fill = PatternFill("solid", fgColor="1F3A5F")
    thin = Side(style="thin", color="D5DEE8")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def sheet(title: str, headers: list[str], widths: list[int]):
        ws = wb.create_sheet(title)
        ws.append(headers)
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
        for c in ws[1]:
            c.font = head_font
            c.fill = head_fill
            c.alignment = Alignment(horizontal="center", vertical="center")
        ws.freeze_panes = "A2"
        return ws

    # 概览
    ws = wb.active
    ws.title = "概览"
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 12
    ws.column_dimensions["D"].width = 62
    ws.append([f"FabScope {rep['title']}", rep["route"]])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["统计窗口", f"{rep['window']['start']} ~ {rep['window']['end']}", "", f"{rep['window']['days']} 天"])
    ws.append(["生成时间", rep["generated_at"], "", ""])
    ws.append(["总体评级", rep["overall_cn"], "", rep["summary"]])
    ws.append([])
    row0 = ws.max_row + 1
    ws.append(["维度", "评级", "结论", "要点"])
    for c in ws[row0]:
        c.font = head_font
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center")
    for d in rep["dimensions"]:
        ws.append([d["name"], d["grade_cn"], d["headline"], "；".join(d["findings"][:2])])
        gc = ws.cell(row=ws.max_row, column=2)
        gc.fill = PatternFill("solid", fgColor=GRADE_FILL.get(d["grade"], "FFFFFF"))
        gc.alignment = Alignment(horizontal="center")
        ws.cell(row=ws.max_row, column=4).alignment = Alignment(wrap_text=True, vertical="top")

    # 明细
    for d in rep["dimensions"]:
        ws = sheet(d["name"], ["指标", "数值", "环比", "标记", "说明"], [18, 18, 10, 10, 40])
        for m in d["metrics"]:
            ws.append([m["label"], f"{m['value']}{m['unit']}", m["delta"], m["grade_cn"], m["note"]])
            gc = ws.cell(row=ws.max_row, column=4)
            gc.fill = PatternFill("solid", fgColor=GRADE_FILL.get(m["grade"], "FFFFFF"))
            gc.alignment = Alignment(horizontal="center")
        ws.append([])
        ws.append(["结论"])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
        for f in d["findings"]:
            ws.append([f])
            ws.merge_cells(start_row=ws.max_row, start_column=1, end_row=ws.max_row, end_column=5)
            ws.cell(row=ws.max_row, column=1).alignment = Alignment(wrap_text=True, vertical="top")
        for row in ws.iter_rows(min_row=2, max_row=ws.max_row, max_col=5):
            for c in row:
                c.border = border

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
