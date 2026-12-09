"""晶圆缺陷模式识别：从 die 失效的空间分布反推工艺异常类型。

为什么用规则而不是 CNN：
1. 工业现场要的是可解释——"为什么判成划伤"必须能说清楚，CNN 给不出；
2. 训练数据稀缺，一个 fab 一年也攒不够标注量；
3. 七类缺陷的形态差异主要体现在空间统计量上，这些量本身就足够区分。

所以这里做的是"特征工程 + 阈值分类"，输出带置信度与判定依据。
生产环境可以把这个模块换成 CNN（WM-811K 上训练），对外接口不用变。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

WAFER_R = 150.0
EDGE_INNER = 112.0
RING_INNER, RING_OUTER = 66.0, 100.0
INNER_R = 45.0

# 各分区占晶圆面积的比例，用来判断"某区失效是否异常集中"
AREA_EDGE = 0.419
AREA_RING = 0.261
AREA_INNER = 0.094


@dataclass
class Features:
    fail_count: int = 0
    fail_ratio: float = 0.0
    edge_ratio: float = 0.0
    ring_ratio: float = 0.0
    inner_ratio: float = 0.0
    linearity: float = 0.0
    minor_std: float = 0.0
    local_share: float = 0.0
    detail: dict = field(default_factory=dict)


def _pca(points: list[tuple[float, float]]) -> tuple[float, float]:
    """返回 (线性度, 次轴标准差)。

    线性度 = 主特征值 / (主+次)。次轴标准差用来区分"细长划伤"和"两个团块"：
    划伤是 18mm 宽的窄带，次轴只有 4~6mm；两个团块即使共线，次轴也有 15mm 以上。
    """
    n = len(points)
    if n < 3:
        return 0.0, 0.0
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    sxx = sum((p[0] - mx) ** 2 for p in points) / n
    syy = sum((p[1] - my) ** 2 for p in points) / n
    sxy = sum((p[0] - mx) * (p[1] - my) for p in points) / n

    tr = sxx + syy
    det = sxx * syy - sxy * sxy
    disc = max(tr * tr / 4 - det, 0.0) ** 0.5
    l1 = tr / 2 + disc
    l2 = max(tr / 2 - disc, 0.0)
    linearity = l1 / (l1 + l2) if (l1 + l2) > 0 else 0.0
    return linearity, l2 ** 0.5


def _local_share(points: list[tuple[float, float]], radius: float = 40.0) -> float:
    """以最密点为中心、半径 40mm 内的失效点占全部失效的比例。

    团聚片的失效挤在 2~3 个小区域里，该值显著偏高（实测 0.48~0.94）；
    均匀随机分布只有 0.12~0.17。比"密度比"稳定——密度比会被随机分布的
    局部起伏干扰，实测甚至出现团聚片反而更低的情况。
    """
    n = len(points)
    if n < 10:
        return 0.0
    r2 = radius * radius
    best = 0
    for i in range(n):
        xi, yi = points[i]
        c = 0
        for j in range(n):
            dx = xi - points[j][0]
            dy = yi - points[j][1]
            if dx * dx + dy * dy <= r2:
                c += 1
        if c > best:
            best = c
    return best / n


def extract_features(dies: list[dict]) -> Features:
    fails = [(d["x"], d["y"]) for d in dies if d.get("ok") == 0]
    total = len(dies)
    f = Features(fail_count=len(fails), fail_ratio=len(fails) / total if total else 0.0)
    if not fails:
        return f

    n = len(fails)
    f.edge_ratio = sum(1 for p in fails if math.hypot(*p) > EDGE_INNER) / n
    f.ring_ratio = sum(1 for p in fails if RING_INNER < math.hypot(*p) < RING_OUTER) / n
    f.inner_ratio = sum(1 for p in fails if math.hypot(*p) < INNER_R) / n
    f.linearity, f.minor_std = _pca(fails)
    f.local_share = _local_share(fails)

    f.detail = {
        "fail_count": n,
        "fail_ratio": round(f.fail_ratio, 3),
        "edge_ratio": round(f.edge_ratio, 3),
        "ring_ratio": round(f.ring_ratio, 3),
        "inner_ratio": round(f.inner_ratio, 3),
        "linearity": round(f.linearity, 3),
        "minor_std_mm": round(f.minor_std, 1),
        "local_share": round(f.local_share, 3),
    }
    return f


def classify(f: Features) -> tuple[str, float, list[str]]:
    """返回 (模式, 置信度, 判定依据)。

    判据全部用"分区失效占比"，而不是质心距离——均匀分布在圆盘上的质心
    本来就接近圆心，用质心会把随机失效误判成中心聚集。
    """
    reasons: list[str] = []

    # 1. 失效极少 —— 正常片（随机失效率 1.4%）
    if f.fail_ratio < 0.035:
        return "none", round(min(0.97, 0.85 + (0.035 - f.fail_ratio) * 3), 3), [
            f"失效占比 {f.fail_ratio:.1%}，处于随机波动区间"
        ]

    # 2. 强团聚：过半失效挤在 40mm 内，优先于所有几何判据。
    #    两个团块连线的线性度也很高，不前置就会被误判成划伤。
    if f.local_share >= 0.60 and f.fail_count >= 20:
        conf = min(0.95, 0.62 + (f.local_share - 0.60) * 0.8)
        reasons.append(f"{f.local_share:.0%} 的失效集中在半径 40mm 的局部区域内")
        return "cluster", round(conf, 3), reasons

    # 3. 划伤：高度共线，且窄方向确实很窄
    if f.linearity > 0.93 and f.minor_std < 10 and f.fail_count >= 15:
        conf = min(0.99, 0.62 + (f.linearity - 0.93) * 4)
        reasons.append(
            f"失效点主成分占比 {f.linearity:.2f}，次轴仅 {f.minor_std:.1f}mm，呈细长带状"
        )
        return "scratch", round(conf, 3), reasons

    # 4. 团聚（未过半）：排除中心型后，再看局部集中度
    if f.local_share >= 0.45 and f.fail_count >= 20 and f.inner_ratio < 0.30:
        conf = min(0.88, 0.55 + (f.local_share - 0.45) * 1.2)
        reasons.append(f"{f.local_share:.0%} 的失效集中在半径 40mm 的局部区域内")
        return "cluster", round(conf, 3), reasons

    # 5. 边缘失效：失效集中在半径 112mm 以外
    if f.edge_ratio > 0.70:
        conf = min(0.97, 0.62 + (f.edge_ratio - 0.70) * 1.1)
        reasons.append(f"{f.edge_ratio:.0%} 的失效落在边缘环带（均匀分布时应为 {AREA_EDGE:.0%}）")
        return "edge", round(conf, 3), reasons

    # 6. 环状：失效集中在中环带 66–100mm
    if f.ring_ratio > 0.60:
        conf = min(0.96, 0.6 + (f.ring_ratio - 0.60) * 0.9)
        reasons.append(f"{f.ring_ratio:.0%} 的失效落在中环带（均匀分布时应为 {AREA_RING:.0%}）")
        return "ring", round(conf, 3), reasons

    # 7. 中心聚集：内圈占比显著高于面积占比
    if f.inner_ratio > 0.30:
        conf = min(0.96, 0.6 + (f.inner_ratio - 0.30) * 1.4)
        reasons.append(f"{f.inner_ratio:.0%} 的失效落在半径 45mm 内（面积占比仅 {AREA_INNER:.0%}）")
        return "center", round(conf, 3), reasons

    # 8. 兜底：随机分布
    reasons.append(
        f"各分区占比接近面积基准（内圈 {f.inner_ratio:.0%} / 边缘 {f.edge_ratio:.0%}），无显著结构"
    )
    return "random", 0.6, reasons


def diagnose(dies: list[dict]) -> dict:
    """对外入口：给一批 die，返回模式、置信度与判定依据。"""
    f = extract_features(dies)
    pattern, confidence, reasons = classify(f)
    return {
        "pattern": pattern,
        "confidence": confidence,
        "reasons": reasons,
        "features": f.detail,
    }
