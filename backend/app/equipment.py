"""设备时序：机台状态时间轴。

时序数据按需生成而非落库：24h × 17 台设备的明细在真实 MES 里是千万级，
演示环境用确定性伪数据即可，同时保证每次刷新看到的是同一份。

为什么单独成模块：`/api/overview`、`/api/twin`、周报/月报都要用它，
放在 api.py 里会让 report.py 反向依赖路由层，形成循环。
"""
from __future__ import annotations

from random import Random

from .seed import SEED

# (机台码, 型号, 设备组)
TOOLS: list[tuple[str, str, str]] = [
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

STATES = ("run", "idle", "setup", "pm", "down")


def timeline(hours: int = 24) -> list[dict]:
    """返回每台机台在 [0, hours) 窗口内的状态块与当前状态。

    `hours` 变长时同步拉长单个状态块的时长：周报要看 168h、月报要看 720h，
    如果块长还固定在 0.6–2.6h，光一台机台就要生成上千个块，纯属自找麻烦。
    """
    scale = max(1.0, hours / 168.0)
    out: list[dict] = []
    for idx, (code, name, group) in enumerate(TOOLS):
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
            length = min(rng.uniform(0.6, 2.6) * scale, hours - cursor)
            lot = f"LOT-{rng.randint(1000, 9999)}" if state == "run" else ""
            blocks.append({"start": round(cursor, 2), "end": round(cursor + length, 2), "state": state, "lot": lot})
            cursor += length

        # 三分之一的机台插入一次停机/保养：先按时间点切分，再把区间整体替换，
        # 避免"游标正好落在事件起点"这种依赖随机数巧合的写法。
        incident = rng.random()
        if incident < 0.26:
            inc_state = "down" if incident < 0.10 else "pm"
            inc_len = rng.uniform(1.5, 4.5) * scale
            # 一半的异常延续到窗口末尾，这样"当前停机"才有真实可看的数据
            if rng.random() < 0.55:
                inc_end = hours
                inc_at = max(1.0 * scale, hours - inc_len)
            else:
                inc_at = rng.uniform(4, 16) * scale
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


def state_hours(row: dict, hours: int) -> dict[str, float]:
    """按状态汇总小时数，周报的设备维度直接吃这个。"""
    acc = {s: 0.0 for s in STATES}
    for b in row["blocks"]:
        acc[b["state"]] = acc.get(b["state"], 0.0) + (b["end"] - b["start"])
    return {k: round(v, 2) for k, v in acc.items() if v}
