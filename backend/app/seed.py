"""确定性种子数据。

所有随机都走固定 seed，保证每次重建的数据一致、截图可复现。
良率日汇总带新鲜度校验：如果库里最新一天早于昨天，整体重建，
避免演示时看到的是几个月前的数据。
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from random import Random

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import models
from .db import SessionLocal, engine
from .wafer import wafer_stats

SEED = 20261209

ROUTES = [
    ("RT-28LP", "28nm 低功耗逻辑平台", "XC7 系列 FPGA", "28nm"),
    ("RT-40HV", "40nm 高压显示驱动", "DDIC-40 驱动芯片", "40nm"),
]

# 每条工艺路线独立定义工步序列：(代码, 名称, 类型, 单批周期 h, 缓存区容量/片)
# 逻辑平台与高压驱动是两种真实存在的工艺分支，差别不在数量而在关键工序：
# 逻辑走 LDD + 侧墙 + 源漏注入；高压要双栅氧（厚栅氧单独生长再回刻）+ 高压阱注入，
# 且没有侧墙工艺，接触孔之前多一道栅氧厚度量测作为 inline 卡点。
ROUTE_STEPS: dict[str, list[tuple[str, str, str, float, int]]] = {
    "RT-28LP": [
        ("CLEAN-01", "晶圆清洗", "clean", 1.5, 100),
        ("DEPO-01", "栅氧沉积", "depo", 2.8, 110),
        ("LITHO-01", "涂胶显影", "litho", 1.2, 120),
        ("LITHO-02", "光刻曝光", "litho", 1.8, 120),
        ("ETCH-01", "栅极刻蚀", "etch", 2.4, 130),
        ("CLEAN-02", "去胶清洗", "clean", 1.0, 100),
        ("IMPL-01", "轻掺杂注入", "implant", 2.0, 80),
        ("DEPO-02", "侧墙沉积", "depo", 2.6, 110),
        ("ETCH-02", "侧墙刻蚀", "etch", 2.2, 130),
        ("IMPL-02", "源漏注入", "implant", 2.4, 80),
        ("METRO-01", "膜厚量测", "metro", 0.8, 70),
        ("DEPO-03", "介质层沉积", "depo", 3.2, 110),
        ("CMP-01", "介质研磨", "cmp", 2.0, 90),
        ("LITHO-03", "通孔光刻", "litho", 1.6, 120),
        ("ETCH-03", "通孔刻蚀", "etch", 2.6, 130),
        ("METRO-02", "缺陷检测", "metro", 1.2, 70),
    ],
    "RT-40HV": [
        ("CLEAN-01", "晶圆清洗", "clean", 1.6, 100),
        ("DEPO-01", "垫氧层生长", "depo", 2.2, 110),
        ("LITHO-01", "高压阱光刻", "litho", 1.8, 120),
        ("IMPL-01", "高压阱注入", "implant", 2.6, 80),
        ("DEPO-02", "厚栅氧沉积", "depo", 3.6, 110),
        ("LITHO-02", "双栅氧光刻", "litho", 1.6, 120),
        ("ETCH-01", "厚栅氧回刻", "etch", 2.1, 130),
        ("IMPL-02", "阈值调整注入", "implant", 2.2, 80),
        ("METRO-01", "栅氧厚度量测", "metro", 0.9, 70),
        ("LITHO-03", "栅极光刻", "litho", 1.7, 120),
        ("ETCH-02", "栅极刻蚀", "etch", 2.4, 130),
        ("CLEAN-02", "去胶清洗", "clean", 1.0, 100),
        ("DEPO-03", "层间介质沉积", "depo", 3.0, 110),
        ("CMP-01", "介质平坦化", "cmp", 2.1, 90),
        ("METRO-02", "缺陷检测", "metro", 1.2, 70),
    ],
}

EQUIPMENT = [
    ("LITHO-01", "ASML NXT:1980Di #1", "LITHO", 1, "ASML"),
    ("LITHO-02", "ASML NXT:1980Di #2", "LITHO", 1, "ASML"),
    ("LITHO-03", "ASML NXT:2000i", "LITHO", 1, "ASML"),
    ("ETCH-01", "LAM Kiyo45 #1", "ETCH", 4, "Lam Research"),
    ("ETCH-02", "LAM Kiyo45 #2", "ETCH", 4, "Lam Research"),
    ("ETCH-03", "LAM Kiyo45 #3", "ETCH", 4, "Lam Research"),
    ("DEPO-01", "AMAT Producer GT #1", "DEPO", 2, "Applied Materials"),
    ("DEPO-02", "AMAT Producer GT #2", "DEPO", 2, "Applied Materials"),
    ("DEPO-03", "AMAT Centura", "DEPO", 1, "Applied Materials"),
    ("IMPL-01", "AMAT VIISta HCP #1", "IMPL", 1, "Applied Materials"),
    ("IMPL-02", "AMAT VIISta HCP #2", "IMPL", 1, "Applied Materials"),
    ("CMP-01", "EBARA F-REX300 #1", "CMP", 2, "Ebara"),
    ("CMP-02", "EBARA F-REX300 #2", "CMP", 2, "Ebara"),
    ("CLEAN-01", "SCREEN SU-3100 #1", "CLEAN", 2, "SCREEN"),
    ("CLEAN-02", "SCREEN SU-3100 #2", "CLEAN", 2, "SCREEN"),
    ("METRO-01", "KLA Surfscan SP7", "METRO", 1, "KLA"),
    ("METRO-02", "KLA Archer 750", "METRO", 1, "KLA"),
]

# 各工步的在制压力系数，用来制造"瓶颈工序"的视觉效果
LOAD_PATTERN = [0.32, 0.58, 0.79, 0.93, 0.44, 0.67, 0.88, 0.26,
                0.97, 0.36, 0.61, 0.84, 0.47, 0.72, 0.95, 0.29]

PATTERN_POOL = ["cluster", "edge", "scratch", "center", "random", "ring"]


def _build_all(session: Session, rng: Random) -> None:
    now = datetime.now().replace(minute=0, second=0, microsecond=0)

    # ---------- 路线与工步 ----------
    routes: list[models.Route] = []
    for code, name, product, node in ROUTES:
        route = models.Route(code=code, name=name, product=product, tech_node=node)
        session.add(route)
        session.flush()
        for seq, (scode, sname, kind, ct, cap) in enumerate(ROUTE_STEPS[code], start=1):
            session.add(
                models.Step(
                    route_id=route.id,
                    seq=seq,
                    code=scode,
                    name=sname,
                    kind=kind,
                    eq_group=kind.upper(),
                    cycle_time_h=ct,
                    wip_cap=cap,
                )
            )
        routes.append(route)
    session.flush()

    # ---------- 设备 ----------
    for code, name, group, chambers, vendor in EQUIPMENT:
        session.add(
            models.Equipment(
                code=code, name=name, eq_group=group, chambers=chambers, vendor=vendor
            )
        )
    session.flush()

    # ---------- 批次与晶圆 ----------
    lot_seq = 1
    for route in routes:
        steps = session.scalars(
            select(models.Step).where(models.Step.route_id == route.id).order_by(models.Step.seq)
        ).all()
        for idx, step in enumerate(steps):
            ratio = max(0.0, min(1.18, LOAD_PATTERN[idx] + rng.uniform(-0.1, 0.1)))
            lot_count = round(ratio * step.wip_cap / 25)
            for _ in range(lot_count):
                lot_no = f"{route.code[-4:]}-{now:%y%m%d}-{lot_seq:03d}"
                lot_seq += 1
                priority = "hot" if rng.random() < 0.12 else ("low" if rng.random() < 0.18 else "normal")
                if ratio >= 1.0:
                    status, reason = "hold", "缓存区满，等待下游设备"
                elif rng.random() < 0.08:
                    status, reason = "waiting", "等待量测结果放行"
                else:
                    status, reason = "running", None

                lot = models.Lot(
                    lot_no=lot_no,
                    route_id=route.id,
                    step_id=step.id,
                    wafer_count=25,
                    priority=priority,
                    status=status,
                    hold_reason=reason,
                    entered_at=now - timedelta(hours=rng.randint(1, 76)),
                    due_at=now + timedelta(hours=rng.randint(10, 120)),
                )
                session.add(lot)
                session.flush()

                # 缺陷模式按批次聚集：一个批次出现工艺异常时，多数晶圆共享同一形态
                lot_pattern = "none"
                if rng.random() < 0.3:
                    lot_pattern = PATTERN_POOL[rng.randrange(len(PATTERN_POOL))]

                for w in range(1, 26):
                    pattern = lot_pattern if rng.random() < 0.78 else "none"
                    seed = rng.randint(1, 2**31 - 1)
                    total, good, y = wafer_stats(seed, pattern)
                    session.add(
                        models.Wafer(
                            lot_id=lot.id,
                            wafer_no=w,
                            seed=seed,
                            pattern=pattern,
                            yield_pct=y,
                            die_total=total,
                            die_good=good,
                        )
                    )

    # ---------- 良率日汇总 ----------
    today = date.today()
    for route in routes:
        base = 96.9 if route.code == "RT-28LP" else 96.2
        for offset in range(89, -1, -1):
            day = today - timedelta(days=offset)
            drift = (89 - offset) * 0.011
            wave = math.sin(offset / 5.2) * 0.34
            noise = rng.gauss(0, 0.22)
            excursion = -1.9 if 52 <= offset <= 55 and route.code == "RT-40HV" else 0.0
            y = round(base + drift + wave + noise + excursion, 2)
            session.add(
                models.YieldDaily(
                    day=day,
                    route_code=route.code,
                    yield_pct=y,
                    target_pct=97.5,
                    wafer_count=rng.randint(520, 980),
                    scrap_pct=round((100 - y) * 0.31, 2),
                )
            )

    session.commit()


def _route_step_counts(session: Session) -> dict[str, int]:
    rows = session.execute(
        select(models.Route.code, func.count(models.Step.id))
        .join(models.Step, models.Step.route_id == models.Route.id)
        .group_by(models.Route.code)
    ).all()
    return {code: int(total) for code, total in rows}


def ensure_data() -> None:
    """启动时调用：无数据、数据过期、或工艺路线变更时重建。

    工艺路线是种子数据里唯一会随代码演进的部分（工步增删、路线拆分），
    所以额外比对一次每条路线的工步数；对不上说明是旧库，直接重建，
    否则会出现「流程图少一道工序但数据库不知道」的脏状态。
    """
    models.Base.metadata.create_all(engine)
    expected = {code: len(ROUTE_STEPS[code]) for code, *_ in ROUTES}
    with SessionLocal() as session:
        newest = session.scalar(select(func.max(models.YieldDaily.day)))
        stale_routes = _route_step_counts(session) != expected
        if newest is None or (date.today() - newest).days > 1 or stale_routes:
            for table in (
                models.Wafer,
                models.Lot,
                models.Step,
                models.Route,
                models.YieldDaily,
                models.Equipment,
            ):
                session.execute(delete(table))
            session.commit()
            _build_all(session, Random(SEED))
