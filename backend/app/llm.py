"""可选的大模型规划层：把问句变成同一套 ops DSL，失败一律回落规则引擎。

为什么是「可选」而不是「默认」：
- 现场演示不能赌网络与限额；没有 key 时整条链路必须照常可跑（README 里对外承诺的就是这一点）。
- 数据边界：只有显式设置 apiKey 才会把场景摘要发出去，而且发出去的是**聚合后的场景上下文**
  （机台码 / 状态 / 占用率 / 瓶颈），不含 die 图、批次明细、客户信息。

配置（环境变量，全部可选）：
    FABSCOPE_LLM_API_KEY   或 DEEPSEEK_API_KEY    —— 都没配就直接返回 None
    FABSCOPE_LLM_BASE_URL  默认 https://api.deepseek.com
    FABSCOPE_LLM_MODEL     默认 deepseek-chat
    FABSCOPE_LLM_TIMEOUT   默认 12 秒
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"

ALLOWED_OPS = {"camera", "select", "highlight", "scenario", "scenario_clear", "route"}
ALLOWED_MODES = {"overview", "top", "zone", "tool"}

SYSTEM_PROMPT = """你是半导体晶圆厂 3D 数字孪生的现场副驾。你要把工程师的一句中文，翻译成一个 JSON 对象：

{"answer": "给工程师看的中文回答，2-4 句，必须引用给定数据里的真实数字",
 "ops": [动作...],
 "followups": ["最多 3 条可以继续追问的问句"]}

动作只有这些类型（其它一律不许出现）：
{"op":"camera","mode":"overview|top|zone|tool","target":"分区kind 或 机台code"}
{"op":"select","tool":"机台code 或 null"}
{"op":"highlight","tools":["机台code"],"steps":["工步code"],"lots":["批次号"],"level":"error|warn|info","label":"短标签"}
{"op":"scenario","id":"唯一串","label":"假设名称","detail":"一句话影响","tools":["机台code"],"steps":["工步code"],"level":"error|warn"}
{"op":"scenario_clear"}

硬约束：
1. 只能使用上下文中出现过的机台 code、工步 code、分区 kind、批次号，不许编造。
2. 回答里的数字必须来自上下文，不许估算新数字（除停机推演里由停机时长推出的百分比）。
3. 用户问「某台机停机 N 小时」，必须给 scenario 动作，并在 answer 里说明产能下降比例与受影响在制。
4. 只输出 JSON，不要 markdown 代码块，不要解释。"""


def _key() -> str:
    return os.getenv("FABSCOPE_LLM_API_KEY") or os.getenv("DEEPSEEK_API_KEY") or ""


def available() -> bool:
    return bool(_key())


def _sanitize(ops: list) -> list[dict]:
    """白名单过滤：模型可以自由写，但只有这几种形状能进渲染层。

    这层校验是必要的——ops 会直接驱动 three.js 对象与 DOM，不做白名单就等于把
    任意 JSON 交给前端执行。
    """
    out: list[dict] = []
    for op in ops or []:
        if not isinstance(op, dict) or op.get("op") not in ALLOWED_OPS:
            continue
        kind = op["op"]
        if kind == "camera":
            if op.get("mode") not in ALLOWED_MODES:
                continue
            if op["mode"] in ("zone", "tool") and not isinstance(op.get("target"), str):
                continue
            out.append({"op": "camera", "mode": op["mode"], "target": str(op.get("target", ""))})
        elif kind == "select":
            out.append({"op": "select", "tool": str(op["tool"]) if op.get("tool") else None})
        elif kind == "highlight":
            out.append({
                "op": "highlight",
                "tools": [str(x) for x in op.get("tools", []) if isinstance(x, str)][:64],
                "steps": [str(x) for x in op.get("steps", []) if isinstance(x, str)][:64],
                "lots": [str(x) for x in op.get("lots", []) if isinstance(x, str)][:64],
                "level": op.get("level") if op.get("level") in ("error", "warn", "info") else "info",
                "label": str(op.get("label", ""))[:40],
            })
        elif kind == "scenario":
            out.append({
                "op": "scenario",
                "id": str(op.get("id", "llm"))[:80],
                "label": str(op.get("label", "假设"))[:60],
                "detail": str(op.get("detail", ""))[:160],
                "tools": [str(x) for x in op.get("tools", []) if isinstance(x, str)][:64],
                "steps": [str(x) for x in op.get("steps", []) if isinstance(x, str)][:64],
                "level": op.get("level") if op.get("level") in ("error", "warn") else "warn",
            })
        elif kind == "scenario_clear":
            out.append({"op": "scenario_clear"})
    return out[:8]


def plan(question: str, context: dict) -> dict | None:
    """返回 copilot.Reply 同构的 dict；模型不可用/输出不合法时返回 None。"""
    key = _key()
    if not key:
        return None

    base = os.getenv("FABSCOPE_LLM_BASE_URL", DEFAULT_BASE).rstrip("/")
    model = os.getenv("FABSCOPE_LLM_MODEL", DEFAULT_MODEL)
    timeout = float(os.getenv("FABSCOPE_LLM_TIMEOUT", "12"))

    body = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"question": question, "context": context}, ensure_ascii=False)},
        ],
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 —— 地址来自显式配置
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return None

    try:
        text = payload["choices"][0]["message"]["content"]
        data = json.loads(text)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None

    ops = _sanitize(data.get("ops", []))
    answer = str(data.get("answer", "")).strip()
    if not answer:
        return None
    followups = [str(x) for x in data.get("followups", []) if isinstance(x, str)][:3]

    return {
        "question": question,
        "intent": "llm",
        "answer": answer,
        "ops": ops,
        "cards": [],
        "trace": [f"LLM 规划：{model}", f"动作 {len(ops)} 条（已过白名单）"],
        "followups": followups,
        "engine": "llm",
    }
