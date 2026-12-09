"""晶圆 die 图的程序化生成。

设计说明：
- 300mm 晶圆、8mm × 8mm die、边缘 3mm 不计管芯（edge exclusion），实际约 1060 颗 die。
- die 级数据不落库，只存 (seed, pattern)，按需确定性重建并做 LRU 缓存。
  理由：1500 片 × 1060 die ≈ 159 万行，落库既占空间又拖慢写入，而演示与回放场景只需要
  "同一片晶圆每次打开都一样"，确定性种子正好满足。
- 七种缺陷模式对应真实失效形态：随机 / 中心 / 边缘 / 划伤 / 团聚 / 环状。
"""
from __future__ import annotations

import math
from functools import lru_cache
from random import Random

WAFER_DIAMETER_MM = 300.0
WAFER_RADIUS_MM = 150.0
DIE_MM = 8.0
EDGE_EXCLUSION_MM = 3.0

PATTERNS = ("none", "random", "center", "edge", "scratch", "cluster", "ring")

PATTERN_LABEL = {
    "none": "无异常",
    "random": "随机分布",
    "center": "中心聚集",
    "edge": "边缘失效",
    "scratch": "划伤",
    "cluster": "局部团聚",
    "ring": "环状",
}


@lru_cache(maxsize=1)
def _die_grid() -> tuple[tuple[float, float], ...]:
    """生成落在圆内的 die 中心坐标，结果缓存在进程内。"""
    span = int(WAFER_DIAMETER_MM // DIE_MM)
    half = (span - 1) / 2
    limit = WAFER_RADIUS_MM - EDGE_EXCLUSION_MM
    pts: list[tuple[float, float]] = []
    for row in range(span):
        for col in range(span):
            x = (col - half) * DIE_MM
            y = (row - half) * DIE_MM
            if math.hypot(x, y) <= limit:
                pts.append((round(x, 2), round(y, 2)))
    return tuple(pts)


def _fail_mask(pattern: str, rng: Random) -> set[int]:
    """按缺陷模式返回失效 die 的下标集合。"""
    grid = _die_grid()
    fail: set[int] = set()

    if pattern == "random":
        rate = 0.12
        return {i for i in range(len(grid)) if rng.random() < rate}

    if pattern == "center":
        sigma = 38.0
        for i, (x, y) in enumerate(grid):
            r = math.hypot(x, y)
            p = math.exp(-(r * r) / (2 * sigma * sigma)) * 0.62 + 0.012
            if rng.random() < p:
                fail.add(i)
        return fail

    if pattern == "edge":
        for i, (x, y) in enumerate(grid):
            r = math.hypot(x, y)
            if r > 112 and rng.random() < 0.46:
                fail.add(i)
        return fail

    if pattern == "ring":
        for i, (x, y) in enumerate(grid):
            r = math.hypot(x, y)
            if 66 < r < 100 and rng.random() < 0.34:
                fail.add(i)
        return fail

    if pattern == "scratch":
        # 一条过圆心的划伤带，方向随机，带宽 ±9mm
        theta = rng.uniform(0, math.pi)
        dx, dy = math.cos(theta), math.sin(theta)
        for i, (x, y) in enumerate(grid):
            dist = abs(-dy * x + dx * y)
            along = dx * x + dy * y
            if dist < 9 and abs(along) < 128 and rng.random() < 0.66:
                fail.add(i)
        return fail

    if pattern == "cluster":
        # 2~3 个局部团聚，模拟颗粒污染或腔体异常
        centers = [
            (rng.uniform(-90, 90), rng.uniform(-90, 90)) for _ in range(rng.randint(2, 3))
        ]
        radii = [rng.uniform(18, 34) for _ in centers]
        for i, (x, y) in enumerate(grid):
            for (cx, cy), rad in zip(centers, radii):
                if math.hypot(x - cx, y - cy) < rad and rng.random() < 0.72:
                    fail.add(i)
                    break
        return fail

    # none：仅少量随机失效，代表正常片
    return {i for i in range(len(grid)) if rng.random() < 0.014}


@lru_cache(maxsize=1024)
def build_wafer(seed: int, pattern: str) -> tuple[tuple[float, float, int], ...]:
    """返回 (x, y, ok) 三元组序列，ok=1 表示良品。"""
    rng = Random(seed)
    grid = _die_grid()
    fail = _fail_mask(pattern, rng)
    return tuple((x, y, 0 if i in fail else 1) for i, (x, y) in enumerate(grid))


def wafer_stats(seed: int, pattern: str) -> tuple[int, int, float]:
    """返回 (总 die 数, 良品数, 良率百分比)。"""
    dies = build_wafer(seed, pattern)
    total = len(dies)
    good = sum(1 for d in dies if d[2] == 1)
    return total, good, round(good * 100.0 / total, 2)
