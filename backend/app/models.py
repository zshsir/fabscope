"""领域模型：工序路线 / 工步 / 设备 / 批次 / 晶圆 / 良率日汇总。

建模要点：
- 工步（Step）挂在路线（Route）下，用 seq 表达工艺顺序，工艺路线变更时新增版本而非改原表。
- 批次（Lot）是排产与在制品的核心对象，current_step 指向它当前停留的工步。
- 晶圆（Wafer）的 die 级数据不落库，只存种子和缺陷模式，由 wafer.py 按需确定性重建，
  避免 1500 片 × 1000 die 的冗余存储（约 150 万行）。
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Route(Base):
    """工艺路线：一颗产品从前道到后道的完整工步序列。"""

    __tablename__ = "routes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(64))
    product: Mapped[str] = mapped_column(String(64))
    tech_node: Mapped[str] = mapped_column(String(16))

    steps: Mapped[list["Step"]] = relationship(
        back_populates="route", order_by="Step.seq", cascade="all, delete-orphan"
    )


class Step(Base):
    """工步：工艺路线上的一个节点，对应一类设备组。"""

    __tablename__ = "steps"

    id: Mapped[int] = mapped_column(primary_key=True)
    route_id: Mapped[int] = mapped_column(ForeignKey("routes.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    code: Mapped[str] = mapped_column(String(24), index=True)
    name: Mapped[str] = mapped_column(String(48))
    kind: Mapped[str] = mapped_column(String(16))          # litho / etch / depo / implant / cmp / clean / metro
    eq_group: Mapped[str] = mapped_column(String(16))
    cycle_time_h: Mapped[float] = mapped_column(Float)     # 单批理论周期
    wip_cap: Mapped[int] = mapped_column(Integer)          # 该工步在制品上限（缓存区容量）

    route: Mapped[Route] = relationship(back_populates="steps")


class Equipment(Base):
    """设备：一台机台，归属某个设备组。"""

    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(24), unique=True)
    name: Mapped[str] = mapped_column(String(48))
    eq_group: Mapped[str] = mapped_column(String(16), index=True)
    chambers: Mapped[int] = mapped_column(Integer, default=1)
    vendor: Mapped[str] = mapped_column(String(32))


class Lot(Base):
    """生产批次：25 片晶圆为一个标准批。"""

    __tablename__ = "lots"

    id: Mapped[int] = mapped_column(primary_key=True)
    lot_no: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    route_id: Mapped[int] = mapped_column(ForeignKey("routes.id"), index=True)
    step_id: Mapped[int] = mapped_column(ForeignKey("steps.id"), index=True)
    wafer_count: Mapped[int] = mapped_column(Integer, default=25)
    priority: Mapped[str] = mapped_column(String(8), default="normal")   # hot / normal / low
    status: Mapped[str] = mapped_column(String(12), default="running")   # running / hold / waiting / done
    hold_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entered_at: Mapped[datetime] = mapped_column(DateTime)
    due_at: Mapped[datetime] = mapped_column(DateTime)

    route: Mapped[Route] = relationship()
    step: Mapped[Step] = relationship()


class Wafer(Base):
    """晶圆：只存元数据与缺陷模式，die 图由 seed 重建。"""

    __tablename__ = "wafers"

    id: Mapped[int] = mapped_column(primary_key=True)
    lot_id: Mapped[int] = mapped_column(ForeignKey("lots.id"), index=True)
    wafer_no: Mapped[int] = mapped_column(Integer)
    seed: Mapped[int] = mapped_column(Integer)
    pattern: Mapped[str] = mapped_column(String(16))     # none / random / center / edge / scratch / cluster / ring
    yield_pct: Mapped[float] = mapped_column(Float)
    die_total: Mapped[int] = mapped_column(Integer)
    die_good: Mapped[int] = mapped_column(Integer)

    lot: Mapped[Lot] = relationship()


class YieldDaily(Base):
    """良率日汇总：用于趋势图与 SPC 控制图。"""

    __tablename__ = "yield_daily"

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    route_code: Mapped[str] = mapped_column(String(32), index=True)
    yield_pct: Mapped[float] = mapped_column(Float)
    target_pct: Mapped[float] = mapped_column(Float)
    wafer_count: Mapped[int] = mapped_column(Integer)
    scrap_pct: Mapped[float] = mapped_column(Float)
