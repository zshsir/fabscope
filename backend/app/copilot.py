"""自然语言孪生副驾：把一句中文翻译成「镜头 + 标记 + 假设推演」。

为什么默认走规则引擎而不是直接叫大模型：

1. **可复现**。演示、截图、面试现场都不能依赖线上模型的随机性——同一句问句必须
   永远落到同一组动作上，否则讲不清楚「它为什么动了」。
2. **不出网**。产线数据、良率、在制明细在真实 Fab 里是敏感资产，默认路径不许把
   它们发给第三方；要走大模型是显式配置 apiKey 之后的自选动作（见 llm.py）。
3. **契约稳定**。前端只认下面这套 ops DSL，不关心是规则写的还是模型写的。
   模型只负责「出 DSL」，渲染层不认识自然语言——这条边界让两半可以各自替换。

DSL（前端 web/src/App.vue 的 execOps 逐条执行，动作落到 TwinView 暴露的方法上）：

    {"op": "camera",   "mode": "overview"|"top"|"zone"|"tool", "target": "litho"|"ETCH-03"}
    {"op": "select",   "tool": "ETCH-03" | null}
    {"op": "highlight","tools": [...], "steps": [...], "lots": [...],
                       "level": "error"|"warn"|"info", "label": "..."}
    {"op": "scenario", "id": "...", "label": "...", "detail": "...",
                       "tools": [...], "steps": [...], "level": "error"|"warn"}
    {"op": "scenario_clear"}
    {"op": "route",    "value": "RT-40HV"}
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import mean

from . import llm

# 分区别名：按「最长匹配」取，避免 "刻蚀" 被 "蚀" 这种子串误伤；
# 同义词覆盖口语（光刻机 / 曝光）、工程师黑话（CMP / 平坦化）和英文缩写。
ZONE_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    ("litho", ("光刻", "曝光", "涂胶", "显影", "litho")),
    ("etch", ("刻蚀", "蚀刻", "干法", "etch")),
    ("depo", ("沉积", "薄膜", "镀膜", "栅氧", "cvd", "pvd", "depo")),
    ("implant", ("离子注入", "注入", "掺杂", "implant")),
    ("cmp", ("研磨", "抛光", "平坦化", "cmp")),
    ("clean", ("清洗", "湿法", "clean")),
    ("metro", ("量测", "检测", "测试", "缺陷", "膜厚", "metro")),
]

GROUP_TO_KIND = {
    "LITHO": "litho",
    "ETCH": "etch",
    "DEPO": "depo",
    "IMPL": "implant",
    "CMP": "cmp",
    "CLEAN": "clean",
    "METRO": "metro",
}

GROUP_CN = {
    "LITHO": "光刻", "ETCH": "刻蚀", "DEPO": "薄膜沉积", "IMPL": "离子注入",
    "CMP": "研磨", "CLEAN": "清洗", "METRO": "量测",
}

STATE_CN = {"run": "运行", "idle": "空闲", "setup": "换型", "pm": "保养", "down": "停机"}
PRIO_CN = {"hot": "热批", "normal": "常规", "low": "低优"}
LEVEL_OF_STATE = {"down": "error", "pm": "warn", "setup": "info", "idle": "info", "run": "info"}

WAFERS_PER_LOT = 25.0
DEFAULT_HOURS = 4.0


@dataclass
class Reply:
    question: str
    intent: str
    answer: str
    ops: list[dict] = field(default_factory=list)
    cards: list[dict] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    followups: list[str] = field(default_factory=list)
    engine: str = "rule"

    def as_dict(self) -> dict:
        return {
            "question": self.question,
            "intent": self.intent,
            "answer": self.answer,
            "ops": self.ops,
            "cards": self.cards,
            "trace": self.trace,
            "followups": self.followups,
            "engine": self.engine,
        }


# ---------------------------------------------------------------- 文本解析


def _norm(text: str) -> str:
    """小写 + 去掉空白，让 "ETCH - 03" 和 "etch-03" 走同一条分支。"""
    return re.sub(r"\s+", "", text or "").lower()


def _match_zone(text: str, zones: list[dict]) -> str | None:
    low = _norm(text)
    active = {z["kind"] for z in zones if z.get("active")}
    best: tuple[int, str] | None = None
    for kind, words in ZONE_ALIASES:
        for w in words:
            if w in low:
                score = len(w) + (5 if kind in active else 0)
                if best is None or score > best[0]:
                    best = (score, kind)
    return best[1] if best else None


def _match_tool(text: str, tools: list[dict]) -> str | None:
    """先按机台号精确匹配，再退回「口头描述」。

    "RT-28LP" 这种路线号也长得像机台号，所以只用数据里真实存在的机台码做对照，
    不做通配——宁可认不出来（回落到分区），也不能把路线号当成机台。
    """
    low = _norm(text)
    codes = {t["code"].lower(): t["code"] for t in tools}
    for m in re.finditer(r"[a-z]{3,6}-\d{1,2}", low):
        hit = codes.get(m.group(0))
        if hit:
            return hit
    # "第三台刻蚀机" / "刻蚀 3 号" 这类说法：拿到分区后挑该组里序号最接近的
    zone = _match_zone(text, [])
    if zone:
        group = next((g for g, k in GROUP_TO_KIND.items() if k == zone), None)
        if group:
            same = sorted(t["code"] for t in tools if t["group"] == group)
            num = re.search(r"(?:第)?\s*([1-9])\s*(?:台|号)", text)
            if num and same:
                idx = int(num.group(1)) - 1
                if 0 <= idx < len(same):
                    return same[idx]
    return None


def _match_group(text: str, tools: list[dict]) -> str | None:
    low = _norm(text)
    for group in sorted({t["group"] for t in tools}):
        if group.lower() in low or GROUP_CN.get(group, "\0") in low:
            return group
    zone = _match_zone(text, [])
    if zone:
        return next((g for g, k in GROUP_TO_KIND.items() if k == zone), None)
    return None


def _match_hours(text: str) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:个)?\s*(?:小时|钟头|h(?![a-z]))", text)
    if m:
        return max(0.5, min(48.0, float(m.group(1))))
    if "半天" in text:
        return 4.0
    return DEFAULT_HOURS


def _fmt(x: float, nd: int = 1) -> str:
    return f"{x:.{nd}f}".rstrip("0").rstrip(".") if nd else f"{x:.0f}"


# ---------------------------------------------------------------- 数据切片


def _steps_of_group(steps: list[dict], group: str) -> list[dict]:
    return [s for s in steps if s["eq_group"] == group]


def _lots_at(lots: list[dict], step_codes: set[str]) -> list[dict]:
    return [l for l in lots if l["step_code"] in step_codes]


def _zone_stats(data: dict, kind: str) -> dict:
    zone = next((z for z in data["zones"] if z["kind"] == kind), None)
    if zone is None:
        return {}
    tools = [t for t in data["tools"] if t["group"] == zone["group"]]
    steps = [s for s in data["steps"] if s["kind"] == kind]
    lots = _lots_at(data["lots"], {s["code"] for s in steps})
    return {
        "zone": zone,
        "tools": tools,
        "steps": steps,
        "lots": lots,
        "run": sum(1 for t in tools if t["state"] == "run"),
        "down": sum(1 for t in tools if t["state"] == "down"),
        "util": mean([t["utilization"] for t in tools]) if tools else 0.0,
        "wip": sum(s["wip"] for s in steps),
    }


def _down_tools(data: dict) -> list[dict]:
    return [t for t in data["tools"] if t["state"] == "down"]


def _busiest(steps: list[dict]) -> dict | None:
    return max(steps, key=lambda s: s["ratio"]) if steps else None


# ---------------------------------------------------------------- 回答构造


def _zone_reply(q: str, data: dict, kind: str) -> Reply:
    st = _zone_stats(data, kind)
    if not st:
        return _fallback(q, data, "没能在当前路线里找到这个工艺区。")
    z = st["zone"]
    busiest = _busiest(st["steps"])
    lines = [
        f"{z['name']}（{z['group']}）共 {len(st['tools'])} 台机台：运行 {st['run']}、停机 {st['down']}，"
        f"组内平均利用率 {_fmt(st['util'])}%。",
        f"本区 {len(st['steps'])} 道工步、在制 {st['wip']} 片",
    ]
    if busiest:
        lines[1] += f"，最紧张的是 {busiest['code']} {busiest['name']}（{busiest['wip']}/{busiest['wip_cap']} 片，占 {_fmt(busiest['ratio'] * 100, 0)}%）。"
    else:
        lines[1] += "。"
    if st["down"]:
        down = [t["code"] for t in st["tools"] if t["state"] == "down"]
        lines.append(f"停机机台：{'、'.join(down)}，恢复前该区单位产能下降约 {_fmt(100 / len(st['tools']) * len(down))}%。")

    rows = [[t["code"], STATE_CN.get(t["state"], t["state"])] for t in st["tools"]]
    cards = [
        {"title": f"{z['name']} · 机台状态", "rows": rows},
        {
            "title": "工步缓存区占用",
            "bars": [
                {
                    "label": f"{s['code']} {s['name']}",
                    "value": f"{s['wip']}/{s['wip_cap']}",
                    "ratio": min(1.0, s["ratio"]),
                    "color": "#dc3557" if s["ratio"] >= 1 else "#e8a33d" if s["ratio"] >= 0.85 else "#3b6fd4",
                }
                for s in sorted(st["steps"], key=lambda x: x["seq"])
            ],
        },
    ]
    ops = [
        {"op": "camera", "mode": "zone", "target": kind},
        {
            "op": "highlight",
            "tools": [t["code"] for t in st["tools"]],
            "level": "error" if st["down"] else "info",
            "label": f"{z['name']} {len(st['tools'])} 台",
        },
    ]
    if busiest and busiest["ratio"] >= 0.85:
        ops.append({"op": "highlight", "steps": [busiest["code"]], "level": "warn", "label": f"{busiest['code']} 接近满载"})
    follow = [
        f"{busiest['code']} 停机 4 小时会怎样？" if busiest else "",
        f"{z['name']}里哪台机最忙？",
        "现在全厂的瓶颈在哪？",
    ]
    return Reply(
        q, "zone_focus", "\n".join(lines), ops, cards,
        trace=[f"匹配分区 {kind} → {z['name']}",
               f"组内机台 {len(st['tools'])} 台，状态分布 " + "/".join(f"{STATE_CN.get(t['state'], t['state'])}×1" for t in st["tools"])],
        followups=[f for f in follow if f],
    )


def _tool_reply(q: str, data: dict, code: str) -> Reply:
    tool = next((t for t in data["tools"] if t["code"] == code), None)
    if tool is None:
        return _fallback(q, data, f"当前路线场景里没有 {code} 这台机台。")
    kind = GROUP_TO_KIND.get(tool["group"], "")
    steps = _steps_of_group(data["steps"], tool["group"])
    lots = _lots_at(data["lots"], {s["code"] for s in steps})
    mine = [l for l in lots if l["step_code"] in {s["code"] for s in steps}]
    hot = [l for l in mine if l["priority"] == "hot"]
    busiest = _busiest(steps)

    lines = [
        f"{code}（{tool['name']}，{tool['chambers']} 腔，{tool['vendor']}）当前{STATE_CN.get(tool['state'], tool['state'])}，"
        f"24h 利用率 {_fmt(tool['utilization'])}%。"
    ]
    if steps:
        lines.append(
            f"它承接 {'、'.join(s['code'] for s in steps)}，在本路线上对应在制 {sum(s['wip'] for s in steps)} 片"
            + (f"，其中热批 {len(hot)} 个。" if hot else "。")
        )
    if busiest:
        flag = "已阻塞" if busiest["ratio"] >= 1 else "接近满载" if busiest["ratio"] >= 0.85 else "仍有缓冲"
        lines.append(f"最吃紧的工步是 {busiest['code']} {busiest['name']}：{busiest['wip']}/{busiest['wip_cap']} 片，占 {_fmt(busiest['ratio'] * 100, 0)}%，{flag}。")

    cards = [
        {"title": code, "rows": [
            ["设备组", f"{tool['group']}（{GROUP_CN.get(tool['group'], '')}）"],
            ["状态", STATE_CN.get(tool["state"], tool["state"])],
            ["24h 利用率", f"{_fmt(tool['utilization'])}%"],
            ["腔体 / 厂商", f"{tool['chambers']} / {tool['vendor']}"],
        ]},
    ]
    if mine:
        cards.append({
            "title": f"该组在制 {len(mine)} 批",
            "chips": [f"{l['lot_no']}·{l['step_code']}" for l in mine[:10]],
        })

    ops = [
        {"op": "camera", "mode": "tool", "target": code},
        {"op": "select", "tool": code},
        {"op": "highlight", "tools": [code], "level": LEVEL_OF_STATE.get(tool["state"], "info"), "label": code},
    ]
    return Reply(
        q, "tool_focus", "\n".join(lines), ops, cards,
        trace=[f"机台码 {code} 命中 equipment", f"设备组 {tool['group']} → 工艺区 {kind or '—'}"],
        followups=[f"{code} 停机 4 小时会怎样？", f"{GROUP_CN.get(tool['group'], '')}区整体情况？", "现在全厂的瓶颈在哪？"],
    )


def _group_reply(q: str, data: dict, group: str) -> Reply:
    """设备组视角：「IMPL 组怎么样」。

    刻意和 _zone_reply 分开：区是用户在地面上看到的那块地，组是设备台账里的编制。
    两者机台集合通常相同，但组的回答要带组内负载差（n 台里最忙/最闲差多少），
    因为组内不均衡是工程师真正要处理的事。
    """
    gt = [t for t in data["tools"] if t["group"] == group]
    if not gt:
        return _fallback(q, data, f"当前路线没有 {group} 组机台。")
    steps = _steps_of_group(data["steps"], group)
    name = GROUP_CN.get(group, group)
    down = [t["code"] for t in gt if t["state"] == "down"]
    util = [t["utilization"] for t in gt]
    wip = sum(s["wip"] for s in steps)
    cap = sum(s["wip_cap"] for s in steps) or 1
    busiest = _busiest(steps)
    hot = sum(1 for l in _lots_at(data["lots"], {s["code"] for s in steps}) if l["priority"] == "hot")

    lines = [
        f"{name}组共 {len(gt)} 台：运行 {sum(1 for t in gt if t['state'] == 'run')}、停机 {len(down)}，"
        f"平均利用率 {_fmt(sum(util) / len(util))}%（组内最高 {_fmt(max(util))}%、最低 {_fmt(min(util))}%）。"
    ]
    if steps:
        lines.append(
            f"承接 {len(steps)} 道工步，在制 {wip} 片，总占用 {_fmt(wip / cap * 100, 0)}%"
            + (f"，其中热批 {hot} 个。" if hot else "。")
        )
    if busiest:
        lines.append(f"组内最紧的是 {busiest['code']} {busiest['name']}：{busiest['wip']}/{busiest['wip_cap']} 片（{_fmt(busiest['ratio'] * 100, 0)}%）。")
    load = max(util) - min(util)
    if load >= 15:
        lines.append(f"组内负载差 {_fmt(load)} 个百分点，改派空间就在这——把批往利用率低的 {min(gt, key=lambda t: t['utilization'])['code']} 挪。")

    ops = [
        {"op": "camera", "mode": "zone", "target": GROUP_TO_KIND.get(group, "")},
        {
            "op": "highlight",
            "tools": [t["code"] for t in gt],
            "level": "error" if down else "info",
            "label": f"{name}组 {len(gt)} 台",
        },
    ]
    if busiest and busiest["ratio"] >= 0.85:
        ops.append({"op": "highlight", "steps": [busiest["code"]], "level": "warn", "label": f"{busiest['code']} 接近满载"})

    return Reply(
        q, "group_focus", "\n".join(lines), ops,
        [
            {"title": f"{name}组 · 机台", "rows": [[t["code"], f"{STATE_CN.get(t['state'], t['state'])} · {_fmt(t['utilization'])}%"] for t in gt]},
            {"title": "组内工步占用", "bars": [
                {"label": f"{s['code']} {s['name']}", "value": f"{s['wip']}/{s['wip_cap']}", "ratio": min(1.0, s["ratio"]),
                 "color": "#dc3557" if s["ratio"] >= 1 else "#e8a33d" if s["ratio"] >= 0.85 else "#3b6fd4"}
                for s in sorted(steps, key=lambda x: x["seq"])
            ]},
        ],
        trace=[f"匹配设备组 {group} → {name}组，{len(gt)} 台", f"负载差 {_fmt(load)}pt"],
        followups=[f"{gt[0]['code']} 停机 4 小时会怎样？" if gt else "", f"{name}组里哪台机最忙？", "现在全厂的瓶颈在哪？"],
    )


def _busiest_reply(q: str, data: dict) -> Reply:
    """「哪台机最忙」——机台级排位。瓶颈回答是工步级的，两者不能互相顶替：
    工步堵说明排队在哪，机台忙说明人在哪台前面等。"""
    tools = sorted(data["tools"], key=lambda t: -t["utilization"])
    if not tools:
        return _fallback(q, data, "当前场景没有机台数据。")
    top = tools[0]
    rest = tools[1:3]
    busiest = _busiest(_steps_of_group(data["steps"], top["group"]))
    lines = [
        f"最忙的是 {top['code']}（{top['name']}，{GROUP_CN.get(top['group'], top['group'])}组），"
        f"24h 利用率 {_fmt(top['utilization'])}%，当前{STATE_CN.get(top['state'], top['state'])}。"
    ]
    if rest:
        lines.append("紧随其后：" + "、".join(f"{t['code']} {_fmt(t['utilization'])}%" for t in rest) + "。")
    if busiest:
        lines.append(f"它所在组的瓶颈工步是 {busiest['code']} {busiest['name']}（{busiest['wip']}/{busiest['wip_cap']} 片）。")
    ops = [
        {"op": "camera", "mode": "tool", "target": top["code"]},
        {"op": "highlight", "tools": [t["code"] for t in tools[:3]],
         "level": "warn" if top["utilization"] >= 85 else "info", "label": f"利用率前三 · {top['code']}"},
    ]
    return Reply(
        q, "busiest", "\n".join(lines), ops,
        [{"title": "机台利用率 Top 5", "rows": [[t["code"], f"{_fmt(t['utilization'])}%"] for t in tools[:5]]}],
        trace=["按 utilization 降序排列 equipment"],
        followups=[f"{top['code']} 停机 4 小时会怎样？", "现在全厂的瓶颈在哪？", f"{GROUP_CN.get(top['group'], '')}组整组停机 8 小时呢？"],
    )


def _scenario_reply(q: str, data: dict, *, tool: str | None, group: str | None, hours: float) -> Reply:
    """停机推演。

    模型刻意做得简单，但每一步都能被工程师验算：
    - 产能：组内 n 台，停 1 台 → 产能 −1/n；
    - 延后：新增积压在 n−1 台之间摊，平均每批延后 H/(n−1) 小时；
    - 爆仓：受影响工步里当前占用率最高的那道最先顶到容量上限。
    真实排产要跑离散事件仿真，这里给的是「量级判断」，回答里把假设写明。
    """
    if tool:
        t = next((x for x in data["tools"] if x["code"] == tool), None)
        if t is None:
            return _fallback(q, data, f"没找到 {tool} 这台机台。")
        group = t["group"]
    if not group:
        return _fallback(q, data, "这句话里没识别出要停哪台机台或哪个设备组。")

    group_tools = [t for t in data["tools"] if t["group"] == group]
    n = len(group_tools)
    if n == 0:
        return _fallback(q, data, f"{GROUP_CN.get(group, group)}组当前没有机台。")
    down_code = tool or group_tools[0]["code"]
    steps = _steps_of_group(data["steps"], group)
    if not steps:
        return _fallback(q, data, f"{GROUP_CN.get(group, group)}组在本路线没有工序，推演不适用。")
    codes = {s["code"] for s in steps}
    lots = _lots_at(data["lots"], codes)
    cycle = mean([s["cycle_time_h"] for s in steps])
    wip = sum(s["wip"] for s in steps)
    remain = max(1, n - 1)
    delay_per_lot = hours / remain
    # 积压量：停机期间本组少处理的批数，恢复后要靠剩下的机台补回来
    backlog_lots = hours / cycle
    busiest = _busiest(steps)
    hot = sum(1 for l in lots if l["priority"] == "hot")
    blocked = [s for s in steps if s["ratio"] >= 0.85]
    seq_first = min(s["seq"] for s in steps)
    upstream = next((s for s in data["steps"] if s["seq"] == seq_first - 1), None)

    head = f"{down_code} 停机 {_fmt(hours)} 小时" if tool else f"{GROUP_CN.get(group, group)}组整组停机 {_fmt(hours)} 小时"
    if tool:
        lines = [f"{head}：该组 {n} 台降到 {n - 1} 台，产能 −{_fmt(100 / n)}%。"]
    else:
        lines = [f"{head}：{n} 台全部停摆，该工序段产能归零，属于产线级事件。"]

    lines.append(
        f"受影响工步 {len(steps)} 道、在制 {wip} 片（≈{_fmt(wip / WAFERS_PER_LOT)} 批，热批 {hot} 个）；"
        f"按平均节拍 {_fmt(cycle)} h/批 估算，恢复后每批平均延后 {_fmt(delay_per_lot)} 小时，"
        f"需额外消化 {_fmt(backlog_lots)} 批积压。"
    )
    if busiest:
        after = busiest["ratio"] + (hours * (1 / cycle) if not tool else 0) / max(1.0, busiest["wip_cap"] / WAFERS_PER_LOT)
        flag = "先爆仓" if busiest["ratio"] >= 0.85 else "最先承压"
        lines.append(
            f"{flag}：{busiest['code']} {busiest['name']}（{busiest['wip']}/{busiest['wip_cap']} 片，占 "
            f"{_fmt(busiest['ratio'] * 100, 0)}%），停机期间占用率预计推到约 {_fmt(min(140, after * 100), 0)}%。"
        )
    if upstream:
        gap = max(0.0, upstream["wip_cap"] - upstream["wip"])
        eta = gap / WAFERS_PER_LOT * cycle
        lines.append(
            f"上游 {upstream['code']} {upstream['name']} 还剩 {gap} 片空位，按节拍约 {_fmt(eta)} 小时后顶到容量上限。"
        )
    lines.append(
        "建议：" + "；".join(
        [
            f"把 {down_code} 上的热批改派到同组其余 {remain} 台" if tool and hot else "锁定该组热批，禁止跨组改派",
            f"把 {busiest['code']} 的常规批压到恢复后夜间" if busiest else "暂缓上游投料",
            "推演口径为排队近似，正式排产需跑离散事件仿真",
        ]
        ) + "。"
    )

    ops = [
        {"op": "camera", "mode": "tool" if tool else "zone", "target": tool or GROUP_TO_KIND.get(group, "")},
        {
            "op": "scenario",
            "id": f"down:{down_code}:{_fmt(hours)}h",
            "label": head,
            "detail": f"产能 −{_fmt(100 / n if tool else 100)}% · 在制 {wip} 片 · 每批延后 {_fmt(delay_per_lot)} h",
            "tools": [down_code] if tool else [t["code"] for t in group_tools],
            "steps": [s["code"] for s in steps],
            "level": "error" if tool else "error",
        },
    ]
    if hot:
        ops.append({"op": "highlight", "lots": [l["lot_no"] for l in lots if l["priority"] == "hot"], "level": "warn", "label": "热批"})
        # 只把热批标出来还不够：工程师下一步一定会问"其余常规批去哪了"，
        # 所以把全部受影响批次一并落坐标，图例里区分热批/常规。
        ops.append({
            "op": "highlight",
            "lots": [l["lot_no"] for l in lots if l["priority"] != "hot"],
            "level": "info",
            "label": "其余受影响批次",
        })

    cards = [
        {"title": "影响面", "rows": [
            ["停机机台", down_code if tool else f"整组 {n} 台"],
            ["产能变化", f"−{_fmt(100 / n if tool else 100)}%"],
            ["受影响在制", f"{wip} 片 / {len(lots)} 批"],
            ["其中热批", f"{hot} 个"],
            ["平均延后", f"{_fmt(delay_per_lot)} h/批"],
        ]},
        {
            "title": "受影响工步",
            "bars": [
                {
                    "label": f"{s['code']} {s['name']}",
                    "value": f"{s['wip']}/{s['wip_cap']}",
                    "ratio": min(1.0, s["ratio"]),
                    "color": "#dc3557" if s["ratio"] >= 1 else "#e8a33d" if s["ratio"] >= 0.85 else "#3b6fd4",
                }
                for s in sorted(steps, key=lambda x: x["seq"])
            ],
        },
    ]
    return Reply(
        q, "scenario", "\n".join(lines), ops, cards,
        trace=[
            f"设备组 {group}：{n} 台 → 可用 {n - 1 if tool else 0} 台",
            f"受影响工步 {len(steps)} 道，平均节拍 {_fmt(cycle)} h/批",
            f"延后 = H ÷ (n−1) = {_fmt(hours)} ÷ {remain if tool else 1} = {_fmt(delay_per_lot)} h",
        ],
        followups=[
            f"{busiest['code']} 停机 8 小时呢？" if busiest else "",
            "现在全厂的瓶颈在哪？",
            "恢复后先放行哪些批次？",
        ],
    )


def _overview_reply(q: str, data: dict) -> Reply:
    k = data["kpi"]
    bottleneck = data["bottlenecks"][0] if data["bottlenecks"] else None
    down = _down_tools(data)
    hot = [l for l in data["lots"] if l["priority"] == "hot"]
    lines = [
        f"全厂在制 {k['wip_pcs']} 片 / {k['lot_total']} 批，近 7 日良率 {_fmt(k['avg_yield'], 2)}%"
        f"（环比 {k['yield_delta']:+.2f}pt），设备综合利用率 {_fmt(k['utilization'])}%，停机 {k['down_tools']} 台。"
    ]
    if bottleneck:
        lines.append(
            f"当前头号瓶颈是 {bottleneck['code']} {bottleneck['name']}，缓存区 {bottleneck['wip']}/{bottleneck['cap']} 片、"
            f"占用 {_fmt(bottleneck['ratio'] * 100, 0)}%——它决定上游投料节奏。"
        )
    if down:
        lines.append("停机机台：" + "、".join(f"{t['code']}（{GROUP_CN.get(t['group'], '')}）" for t in down) + "。")
    if hot:
        lines.append(f"热批 {len(hot)} 个在制，集中在 {'、'.join(sorted({l['step_code'] for l in hot})[:4])}。")

    ops: list[dict] = []
    if bottleneck:
        kind = next((z["kind"] for z in data["zones"] if bottleneck["code"] in z["step_codes"]), "")
        if kind:
            ops.append({"op": "camera", "mode": "zone", "target": kind})
        ops.append({"op": "highlight", "steps": [bottleneck["code"]], "level": "warn", "label": "瓶颈工步"})
    if down:
        ops.append({"op": "highlight", "tools": [t["code"] for t in down], "level": "error", "label": "停机"})

    cards = [
        {"title": "产线指标", "rows": [
            ["在制 WIP", f"{k['wip_pcs']} 片"],
            ["批次", f"{k['lot_total']} 批（热批 {k['hot_lots']}）"],
            ["近 7 日良率", f"{_fmt(k['avg_yield'], 2)}%"],
            ["综合利用率", f"{_fmt(k['utilization'])}%"],
            ["停机机台", f"{k['down_tools']} 台"],
        ]},
        {
            "title": "瓶颈 Top5",
            "bars": [
                {"label": f"{b['code']} {b['name']}", "value": f"{_fmt(b['ratio'] * 100, 0)}%",
                 "ratio": min(1.0, b["ratio"]),
                 "color": "#dc3557" if b["ratio"] >= 1 else "#e8a33d" if b["ratio"] >= 0.85 else "#3b6fd4"}
                for b in data["bottlenecks"]
            ],
        },
    ]
    return Reply(
        q, "overview", "\n".join(lines), ops, cards,
        trace=["口径：/api/overview 与 /api/twin 同源，KPI 为全厂、场景为该路线在制"],
        followups=["现在全厂的瓶颈在哪？", "哪几台机停机了？", "热批都堆在哪些工序？"],
    )


def _bottleneck_reply(q: str, data: dict) -> Reply:
    bs = data["bottlenecks"]
    if not bs:
        return _fallback(q, data, "当前没有占用率异常的工步。")
    top = bs[0]
    lines = [f"按「在制 ÷ 缓存区容量」排序，头号瓶颈是 {top['code']} {top['name']}：{top['wip']}/{top['cap']} 片，占 {_fmt(top['ratio'] * 100, 0)}%。"]
    if len(bs) > 1:
        lines.append("紧随其后：" + "、".join(f"{b['code']}（{_fmt(b['ratio'] * 100, 0)}%）" for b in bs[1:4]) + "。")
    lines.append("占用率 >100% 会向上游回压，派工上通常先做「同级机台改派 + 热批优先」，再考虑临时加开设备。")
    kind = next((z["kind"] for z in data["zones"] if top["code"] in z["step_codes"]), "")
    ops = [{"op": "highlight", "steps": [b["code"] for b in bs[:3]], "level": "warn", "label": "瓶颈"}]
    if kind:
        ops.insert(0, {"op": "camera", "mode": "zone", "target": kind})
    cards = [{
        "title": "瓶颈工序 Top5",
        "bars": [
            {"label": f"{b['code']} {b['name']}", "value": f"{b['wip']}/{b['cap']}",
             "ratio": min(1.0, b["ratio"]),
             "color": "#dc3557" if b["ratio"] >= 1 else "#e8a33d" if b["ratio"] >= 0.85 else "#3b6fd4"}
            for b in bs
        ],
    }]
    return Reply(
        q, "bottleneck", "\n".join(lines), ops, cards,
        trace=["聚合口径：同一工步代码跨路线合并后再比较，避免两条路线的同名工步各算一份"],
        followups=[f"{top['code']} 停机 4 小时会怎样？", "热批都堆在哪些工序？", "哪几台机停机了？"],
    )


def _down_reply(q: str, data: dict) -> Reply:
    down = _down_tools(data)
    if not down:
        return Reply(
            q, "down", "当前 17 台机台没有停机记录，全线按计划运行。",
            [{"op": "camera", "mode": "overview"}],
            [{"title": "机台状态", "rows": [["运行", str(sum(1 for t in data['tools'] if t['state'] == 'run'))],
                                            ["保养", str(sum(1 for t in data['tools'] if t['state'] == 'pm'))],
                                            ["停机", "0"]]}],
            trace=["数据源：/api/equipment 24h 时间轴的最后一段状态"],
            followups=["现在全厂的瓶颈在哪？", "热批都堆在哪些工序？"],
        )
    lines = [f"当前 {len(down)} 台机台停机，平均已拉低该组产能约 {_fmt(100 / len(data['tools']) * len(down))}%。"]
    for t in down:
        steps = _steps_of_group(data["steps"], t["group"])
        b = _busiest(steps)
        tail = f"，连带 {b['code']} 占用 {_fmt(b['ratio'] * 100, 0)}%" if b else ""
        lines.append(f"{t['code']} {t['name']}：{GROUP_CN.get(t['group'], t['group'])}组，24h 利用率 {_fmt(t['utilization'])}%{tail}。")
    lines.append("停机期间该组在制只能压在剩余机台上，建议先把热批改派到同组其余机台。")
    ops = [{"op": "camera", "mode": "zone", "target": GROUP_TO_KIND.get(down[0]["group"], "")},
           {"op": "highlight", "tools": [t["code"] for t in down], "level": "error", "label": "停机"}]
    cards = [{"title": "停机机台", "rows": [[t["code"], f"{STATE_CN.get(t['state'], t['state'])} · {_fmt(t['utilization'])}%"] for t in down]}]
    return Reply(
        q, "down", "\n".join(lines), ops, cards,
        trace=[f"命中 {len(down)} 台 state=down 的机台"],
        followups=[f"{down[0]['code']} 停机 4 小时会怎样？", "现在全厂的瓶颈在哪？"],
    )


def _hot_reply(q: str, data: dict) -> Reply:
    hot = [l for l in data["lots"] if l["priority"] == "hot"]
    if not hot:
        return Reply(q, "hot", "当前路线没有在制热批。", [], [], trace=["筛选 lots.priority == hot"])
    by_step: dict[str, list[dict]] = {}
    for l in hot:
        by_step.setdefault(l["step_code"], []).append(l)
    order = sorted(by_step.items(), key=lambda kv: -len(kv[1]))
    step_names = {s["code"]: s["name"] for s in data["steps"]}
    lines = [f"当前 {len(hot)} 个热批在制，分布在 {len(by_step)} 道工步上：" +
             "、".join(f"{c} {step_names.get(c, '')} {len(v)} 个" for c, v in order[:4]) + "。"]
    late = [l for l in hot if l["progress"] < 0.5]
    if late:
        lines.append(f"其中 {len(late)} 个还停在前半段（进度 <50%），是最容易拖期的一批。")
    kinds = sorted({l["kind"] for l in hot})
    ops = [
        {"op": "camera", "mode": "overview"},
        {"op": "highlight", "lots": [l["lot_no"] for l in hot], "level": "warn", "label": "热批"},
    ]
    cards = [{"title": "热批分布", "rows": [[c, f"{len(v)} 个"] for c, v in order[:8]]}]
    return Reply(
        q, "hot", "\n".join(lines), ops, cards,
        trace=[f"筛选 priority=hot，涉及工艺区 {len(kinds)} 个"],
        followups=["热批集中在哪个区？", "现在全厂的瓶颈在哪？", "恢复后先放行哪些批次？"],
    )


def _yield_reply(q: str, data: dict) -> Reply:
    k = data["kpi"]
    delta = k["yield_delta"]
    trend = "小幅上升" if delta > 0.15 else "小幅回落" if delta < -0.15 else "基本持平"
    down = _down_tools(data)
    bs = data["bottlenecks"][:2]
    lines = [
        f"近 7 日良率 {_fmt(k['avg_yield'], 2)}%，环比{trend}（{delta:+.2f}pt）。",
    ]
    if bs:
        lines.append(
            "归因排序（按证据强度）：① " + "、".join(f"{b['code']} 占用 {_fmt(b['ratio'] * 100, 0)}%" for b in bs)
            + "，缓存区压力会拉长等待时间；" +
            (f"② 停机 {len(down)} 台（{'、'.join(t['code'] for t in down)}），该段工艺稳定性受影响；" if down else
             "② 无停机机台，设备侧暂不构成归因项；") +
            f"③ 热批 {k['hot_lots']} 个，插单会打乱正常节拍。"
        )
    lines.append("这是基于当前在制与设备状态的**相关性**排序，不是因果结论——真正的归因要把「工步 × 设备 × 时段」与良率下降做逐项对比。")
    ops = [{"op": "camera", "mode": "overview"}]
    if bs:
        ops.append({"op": "highlight", "steps": [b["code"] for b in bs], "level": "warn", "label": "良率风险"})
    cards = [{"title": "归因证据", "rows": [
        ["近 7 日良率", f"{_fmt(k['avg_yield'], 2)}%"],
        ["环比", f"{delta:+.2f} pt"],
        ["瓶颈工步", bs[0]["code"] if bs else "—"],
        ["停机机台", f"{len(down)} 台"],
        ["在制热批", f"{k['hot_lots']} 个"],
    ]}]
    return Reply(
        q, "yield", "\n".join(lines), ops, cards,
        trace=["口径：yield_daily 近 14 天，前 7 天 vs 后 7 天"],
        followups=["瓶颈工步是哪个？", "哪几台机停机了？", "画一下最近 60 天良率趋势"],
    )


def _camera_reply(q: str, data: dict) -> Reply:
    low = _norm(q)
    if any(w in low for w in ("俯视", "顶视", "top")):
        return Reply(q, "camera", "已切到俯视视角，可以按区看空间聚集。",
                     [{"op": "camera", "mode": "top"}], [],
                     trace=["camera.mode = top"], followups=["回到全景", "哪个区最堵？"])
    if any(w in low for w in ("全景", "重置", "回正", "归位", "复位")):
        return Reply(q, "camera", "已回到全景视角，并清掉场景标记。",
                     [{"op": "camera", "mode": "overview"}, {"op": "scenario_clear"}, {"op": "select", "tool": None}], [],
                     trace=["camera.mode = overview + 清标记"], followups=["现在全厂的瓶颈在哪？", "哪几台机停机了？"])
    return Reply(q, "camera", "已回到全景。", [{"op": "camera", "mode": "overview"}], [])


def _lot_reply(q: str, data: dict, lot_no: str) -> Reply:
    lot = next((l for l in data["lots"] if l["lot_no"].lower() == lot_no.lower()), None)
    if lot is None:
        return _fallback(q, data, f"当前路线在制里没有 {lot_no}。")
    step = next((s for s in data["steps"] if s["code"] == lot["step_code"]), None)
    kind = step["kind"] if step else ""
    lines = [
        f"{lot['lot_no']} 在第 {lot['step_seq']} 道 {lot['step_code']}"
        + (f" {step['name']}" if step else "")
        + f"，{lot['wafer_count']} 片，优先级 {PRIO_CN.get(lot['priority'], lot['priority'])}，"
        f"本工步进度 {_fmt(lot['progress'] * 100, 0)}%。"
    ]
    if step:
        lines.append(f"该工步缓存区 {step['wip']}/{step['wip_cap']} 片（占 {_fmt(step['ratio'] * 100, 0)}%），理论节拍 {_fmt(step['cycle_time_h'])} h/批。")
    ops = [{"op": "highlight", "lots": [lot["lot_no"]], "level": "warn", "label": lot["lot_no"]}]
    if kind:
        ops.insert(0, {"op": "camera", "mode": "zone", "target": kind})
    cards = [{"title": lot["lot_no"], "rows": [
        ["工步", f"{lot['step_seq']} · {lot['step_code']}"],
        ["片数", str(lot["wafer_count"])],
        ["优先级", PRIO_CN.get(lot["priority"], lot["priority"])],
        ["本工步进度", f"{_fmt(lot['progress'] * 100, 0)}%"],
    ]}]
    return Reply(
        q, "lot", "\n".join(lines), ops, cards,
        trace=[f"批次号精确匹配 {lot_no}"],
        followups=["现在全厂的瓶颈在哪？", "这条线还有哪些热批？"],
    )


def _fallback(q: str, data: dict, reason: str = "") -> Reply:
    k = data["kpi"]
    head = reason or "这句话还没有对应的场景动作。"
    ans = (
        head
        + "\n我能做四类事：① 把镜头推到某个工艺区/机台并下钻；② 按热批、瓶颈、停机给出现场读数；"
        "③ 做「某台机停机 N 小时」的推演并把影响面标到场景里；④ 解释一次良率波动可能的原因。"
    )
    return Reply(
        q, "fallback", ans,
        [{"op": "camera", "mode": "overview"}],
        [{"title": "你可以这么问", "rows": [
            ["定位", "把镜头推到刻蚀区"],
            ["下钻", "ETCH-03 现在什么状态？"],
            ["推演", "ETCH-03 停机 4 小时会怎样？"],
            ["归因", "良率为什么掉下来了？"],
        ]}],
        trace=["未命中规则：回落到能力说明，不猜动作"],
        followups=["把镜头推到光刻区", "ETCH-03 停机 4 小时会怎样？", "现在全厂的瓶颈在哪？"],
    )


# ---------------------------------------------------------------- 入口


def ask(question: str, data: dict, use_llm: bool = True) -> dict:
    """question → Reply.as_dict()。LLM 只做「出 DSL」，失败一律回落规则引擎。"""
    q = (question or "").strip()
    if not q:
        return _fallback(q, data, "问句是空的。").as_dict()

    if use_llm and llm.available():
        try:
            planned = llm.plan(q, _context(data))
            if planned:
                return planned
        except Exception as exc:  # noqa: BLE001 —— 模型侧的失败不该影响演示
            reply = answer_rules(q, data)
            reply.trace.append(f"LLM 规划失败，已回落规则引擎：{type(exc).__name__}")
            return reply.as_dict()

    return answer_rules(q, data).as_dict()


def answer_rules(q: str, data: dict) -> Reply:
    low = _norm(q)
    tools, steps = data["tools"], data["steps"]

    # 1) 停机推演优先级最高：「X 停机 4 小时」必须走推演而不是「查 X 的状态」
    if any(w in low for w in ("停机", "宕机", "故障", "挂了", "down", "停", "维修", "保养")) and \
            any(w in low for w in ("小时", "怎样", "会", "影响", "推演", "假设", "如果", "多久")):
        code = _match_tool(q, tools)
        group = _match_group(q, tools)
        return _scenario_reply(q, data, tool=code, group=group, hours=_match_hours(q))

    # 2) 批次号
    m = re.search(r"lot[-\s]?(\d{3,8})", low)
    if m:
        return _lot_reply(q, data, f"LOT-{m.group(1)}")

    # 3) 具体机台
    code = _match_tool(q, tools)
    if code:
        return _tool_reply(q, data, code)

    # 4) 分区；但说了「组」就以组为准——组要的是组内负载差，区只回答"这地上有几台"
    if "组" in low:
        g = _match_group(q, tools)
        if g and not any(w in low for w in ("停机", "宕机", "故障", "定位", "找")):
            return _group_reply(q, data, g)
    kind = _match_zone(q, data["zones"])
    if kind and not any(w in low for w in ("瓶颈", "热批", "良率", "停机")):
        return _zone_reply(q, data, kind)

    # 4.5) 组级追问：「IMPL 组怎么样」「光刻组现在什么情况」——说的是机台组而不是工艺区。
    # 放在分区之后：句子里同时出现区名时以区为准，区是用户眼里的那块地面。
    group = _match_group(q, tools)
    if group and not any(w in low for w in ("停机", "宕机", "故障", "定位", "找")):
        return _group_reply(q, data, group)

    # 5) 分析类
    # 「哪台最忙」是排位赛，必须在区/组之外单独认：它不带区名也不带机台码
    if any(w in low for w in ("最忙", "最闲", "最堵", "哪台", "哪一台", "排个序", "排名")):
        return _busiest_reply(q, data)
    if any(w in low for w in ("瓶颈", "堵", "满载", "爆仓", "卡")):
        return _bottleneck_reply(q, data)
    if any(w in low for w in ("热批", "急单", "优先", "插单")):
        return _hot_reply(q, data)
    if any(w in low for w in ("良率", "yield", "掉", "为什么", "归因", "原因")):
        return _yield_reply(q, data)
    if any(w in low for w in ("停机", "停了几台", "哪几台", "宕机", "故障")):
        return _down_reply(q, data)
    if any(w in low for w in ("全景", "俯视", "重置", "回正", "复位", "镜头", "视角", "看看", "回到")):
        return _camera_reply(q, data)
    if any(w in low for w in ("总览", "概览", "现在怎么样", "全厂", "情况", "状态")):
        return _overview_reply(q, data)

    return _fallback(q, data)


def _context(data: dict) -> dict:
    """给模型的上下文：只给决策需要的字段，不把 die 级数据和批次明细整包塞过去。"""
    return {
        "route": data["route"],
        "kpi": data["kpi"],
        "zones": [{"kind": z["kind"], "name": z["name"], "group": z["group"], "active": z["active"]} for z in data["zones"]],
        "tools": [{"code": t["code"], "name": t["name"], "group": t["group"], "state": t["state"],
                   "utilization": t["utilization"]} for t in data["tools"]],
        "steps": [{"code": s["code"], "name": s["name"], "kind": s["kind"], "seq": s["seq"],
                   "wip": s["wip"], "wip_cap": s["wip_cap"], "ratio": s["ratio"]} for s in data["steps"]],
        "bottlenecks": data["bottlenecks"],
        "alerts": data["alerts"],
        "lots": [{"lot_no": l["lot_no"], "step_code": l["step_code"], "priority": l["priority"],
                  "wafer_count": l["wafer_count"]} for l in data["lots"][:40]],
    }


def suggestions(data: dict) -> list[dict]:
    """开场建议：从当前数据里挑最值得问的三件事，而不是写死四句话。

    演示现场最有说服力的顺序是「先看异常 → 再推演 → 再归因」。
    """
    out: list[dict] = []
    bs = data["bottlenecks"]
    if bs:
        b = bs[0]
        out.append({"label": f"{b['code']} 停机 4 小时会怎样？", "hint": f"当前占用 {_fmt(b['ratio'] * 100, 0)}%"})
    down = _down_tools(data)
    if down:
        out.append({"label": f"{down[0]['code']} 停机 4 小时会怎样？", "hint": f"{GROUP_CN.get(down[0]['group'], '')}组正在停机"})
    kinds = [z for z in data["zones"] if z["active"]]
    if kinds:
        z = kinds[0]
        out.append({"label": f"把镜头推到{z['name']}", "hint": "镜头 + 机台标记"})
    k = data["kpi"]
    out.append({"label": "良率为什么掉下来了？", "hint": f"近 7 日 {_fmt(k['avg_yield'], 2)}% / {k['yield_delta']:+.2f}pt"})
    return out[:4]
