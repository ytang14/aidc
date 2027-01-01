#!/usr/bin/env python3
"""每周刷新 AI 算力看板数据。

流程：
  1. 调用 Claude（带 web_search / web_fetch 服务端工具）检索当天中美 GPU 租赁价、
     购买价、监管动态，产出带来源的研究笔记。
  2. 再调用一次 Claude，用 JSON Schema 结构化输出把笔记整理成 data/latest.json 的格式。
  3. 写入 data/latest.json，并归档到 data/history/YYYY-MM-DD.json，更新 data/history/index.json。
  4. 政策时间线：单独检索一次政策与监管动态，按条目 id 累积到 data/policy.json，
     标出当天新增和有进展的条目，并列出接下来的日期。这一步出错不影响前三步的数据。

用法：
  export ANTHROPIC_API_KEY=...        # 或已执行 `ant auth login`
  pip install anthropic
  python3 refresh.py                  # 定时见 vercel.json：每周一早上（北京时间）

只依赖 anthropic 一个包。上一日数据会作为参照传给模型，用于判断涨跌和发现异常。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import sys
import time

import anthropic

ROOT = pathlib.Path(__file__).resolve().parent
DATA = ROOT / "public" / "data"
HIST = DATA / "history"
POLICY = DATA / "policy.json"
MODEL = "claude-opus-5-5"

POLICY_KEEP_DAYS = 120      # 时间线保留多久
POLICY_BOOTSTRAP_MIN = 12   # 条目少于这个数时回看 14 天补齐，之后看 POLICY_LOOKBACK_DAYS 天
POLICY_LOOKBACK_DAYS = 8     # 每周跑一次，回看 8 天，和上一期重叠一天
POLICY_SKIP_AFTER_S = 18 * 60  # 主流程超过这个时长就跳过政策检索，给提交数据留时间

ITEM_PROPS = {
    "source": {"type": "string", "description": "来源名称"},
    "url": {"type": "string"},
    "as_of": {"type": "string", "description": "来源标注的日期 YYYY-MM-DD"},
    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    "note": {"type": "string"},
}
REQ = ["source", "url", "as_of", "confidence", "note"]

GPU_KEYS = ["GB300", "GB200", "B300", "B200", "H200", "H100", "H800", "H20", "A100", "A800",
            "MI300X", "MI355X", "910C", "910B", "RTX 4090", "RTX 5090", "RTX PRO 6000", "other"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["updated_at", "sofr", "sofr_as_of", "sofr_source", "sofr_url", "fx_usdcny", "fx_as_of", "fx_source", "fx_url", "headline", "rental", "purchase", "regulation", "opportunities", "routes", "contracts"],
    "properties": {
        "updated_at": {"type": "string"},
        "sofr": {"type": "number", "description": "最新 SOFR 年化百分比，如 3.92"},
        "sofr_as_of": {"type": "string"}, "sofr_source": {"type": "string"}, "sofr_url": {"type": "string"},
        "fx_usdcny": {"type": "number", "description": "人民币兑美元中间价"},
        "fx_as_of": {"type": "string"}, "fx_source": {"type": "string"}, "fx_url": {"type": "string"},
        "headline": {"type": "array", "items": {"type": "string"}, "description": "今日 3-5 条要点，中文，每条不超过 40 字"},
        "rental": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["region", "gpu", "gpu_key", "price", "low", "high", "unit"] + REQ,
            "properties": {
                "region": {"type": "string", "enum": ["US", "CN"]},
                "gpu": {"type": "string"},
                "gpu_key": {"type": "string", "enum": GPU_KEYS},
                "price": {"type": "number", "description": "代表价：优先成交指数，其次挂牌中位"},
                "low": {"type": "number", "description": "市场地板价：最便宜的 neocloud/spot/marketplace"},
                "high": {"type": "number", "description": "超大云（AWS/Azure/GCP）按需价；无则取最高挂牌"},
                "unit": {"type": "string", "enum": ["USD/GPU·h", "CNY/卡·h"]},
                **ITEM_PROPS}}},
        "purchase": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["region", "item", "gpu", "cards", "price", "unit", "channel"] + REQ,
            "properties": {
                "region": {"type": "string", "enum": ["US", "CN", "Global"]},
                "item": {"type": "string", "description": "如 H200 8卡整机 / B200 单卡"},
                "gpu": {"type": "string", "enum": GPU_KEYS + ["other"]},
                "cards": {"type": "integer", "description": "这个价格包含几张卡；未知填 0"},
                "price": {"type": "number"},
                "unit": {"type": "string", "enum": ["USD", "CNY"]},
                "channel": {"type": "string", "description": "官方/OEM 报价、渠道价、灰色市场等"},
                **ITEM_PROPS}}},
        "regulation": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["date", "jurisdiction", "title", "summary", "impact", "direction", "source", "url"],
            "properties": {
                "date": {"type": "string"},
                "jurisdiction": {"type": "string", "enum": ["US", "CN", "Other"]},
                "title": {"type": "string"}, "summary": {"type": "string"},
                "impact": {"type": "string", "description": "对价格/供给的影响"},
                "direction": {"type": "string", "enum": ["tighten", "loosen", "neutral"]},
                "source": {"type": "string"}, "url": {"type": "string"}}}},
        "contracts": {"type": "array", "description": "长协价格：1/3/5 年，实测与估算分开", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["region", "gpu_key", "term", "price", "low", "high", "unit", "channel", "basis", "method", "source", "url", "as_of", "confidence"],
            "properties": {
                "region": {"type": "string", "enum": ["US", "CN"]},
                "gpu_key": {"type": "string", "enum": GPU_KEYS},
                "term": {"type": "string", "enum": ["1y", "3y", "5y"]},
                "price": {"type": "number", "description": "折算为每卡每小时"},
                "low": {"type": "number", "description": "区间下限，无区间则等于 price"}, "high": {"type": "number"},
                "unit": {"type": "string", "enum": ["USD/GPU·h", "CNY/卡·h"]},
                "channel": {"type": "string", "enum": ["market", "hyperscaler"], "description": "hyperscaler=AWS/Azure/GCP 承诺价，其余为市场价"},
                "basis": {"type": "string", "enum": ["published", "deal", "estimate"],
                          "description": "published=公开价目/报价，deal=由披露合同金额折算，estimate=推算"},
                "method": {"type": "string", "description": "一句话写明怎么得到/折算的，含公式和假设"},
                "source": {"type": "string"}, "url": {"type": "string"}, "as_of": {"type": "string"},
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]}}}},
        "routes": {"type": "array", "description": "算力倒卖通道状态，每条一句话", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["route", "status", "since", "note", "url"],
            "properties": {"route": {"type": "string"},
                           "status": {"type": "string", "enum": ["open", "license", "closed"]},
                           "since": {"type": "string"}, "note": {"type": "string", "description": "不超过 30 字"},
                           "url": {"type": "string"}}}},
        "opportunities": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["title", "detail", "basis"],
            "properties": {"title": {"type": "string"}, "detail": {"type": "string"},
                           "basis": {"type": "string", "description": "依据哪条价格或监管数据"}}}},
    },
}

RESEARCH_PROMPT = """今天是 {today}。你是 AI 算力市场分析师。请用 web_search / web_fetch 检索最新数据：

1. 美国 GPU 租赁价（USD/GPU·小时）：H100 SXM、H200、B200、GB200、B300、GB300、A100、MI300X。
   区分指数/中位价、超大云厂商按需价与 neocloud 低价。优先 Ornn OCPI、computecensus、
   gpurentalprices、savrn.com/ai-index、gpueconomy、各云厂商官网价目。
   同一型号的代表价、长协价要尽量用同一口径（零售挂牌 vs 批发大单不要混在一起比较）。
   做合理性检查：新一代（GB300 > GB200 > H200 > H100，B300 > B200）同口径下通常更贵，
   若出现倒挂，先核对是否口径不同，并在 note 里写明原因。
2. 中国 GPU 租赁价（元/卡·小时）：H100/H800、H20、A100/A800、4090、昇腾 910B/910C。
3. 购买价：H200/B200/B300 单卡与 8 卡整机（美国渠道价、中国渠道价与灰色市场价）、GB200/GB300 NVL72 整柜（cards=72）、H20、昇腾 910C。
   每条都填 gpu 和 cards（整机卡数），看板用它算每卡持有成本。上一期的采购条目没有更新来源时可以沿用。
4. 监管：近 30 天美国出口管制（BIS 规则、许可、远程访问）、中国进口/国产替代/数据中心与算力政策、
   其他影响供给的规定。
5. 基于以上数据的 3-5 个产业机会（写明依据），读者是算力倒卖者：关注进货价与售价的价差、回本周期、通道风险。
6. 长协价格（1 年 / 3 年 / 5 年）：美国查各云厂商和 neocloud 的 1 年/3 年承诺价、披露的大额合同（金额÷卡数÷年数÷8760）；中国查 Mysteel 闭口/年签月租、A股算力租赁合同公告。没有直接数据时，用同型号现货价 × 公开的期限折扣率给出 best estimate，标 basis=estimate 并写明公式；estimate 必须给出 low/high 区间，不能是单点。上一期数据里的长协条目如果没有更新的来源，可以沿用。
7. 通道状态：美国境内、海外机房→中资、H200→中国大陆、东南亚进货、第三方转租、国产卡等通道当前是开放/需许可/关闭。
租赁价每行给出三个数：代表价（成交指数优先）、市场地板价（最便宜 neocloud/spot）、超大云按需价。

每个数字必须附来源名称、URL 和来源标注的日期；找不到就不写，不要估算。
二手/自媒体来源标 confidence=low。查当日人民币兑美元中间价（中国外汇交易中心），附日期和 URL。查最新 SOFR（纽约联储），附日期和 URL。

上一期数据（用于对比涨跌，不要直接照抄）：
{previous}
"""


def research(client: anthropic.Anthropic, previous: str) -> str:
    today = dt.date.today().isoformat()
    messages = [{"role": "user", "content": RESEARCH_PROMPT.format(today=today, previous=previous)}]
    tools = [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 25},
        {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 25},
    ]
    for _ in range(6):  # pause_turn 续跑上限
        with client.messages.stream(
            model=MODEL, max_tokens=64000, messages=messages, tools=tools,
            output_config={"effort": "high"},
        ) as stream:
            resp = stream.get_final_message()
        if resp.stop_reason == "pause_turn":
            messages = [messages[0], {"role": "assistant", "content": resp.content}]
            continue
        if resp.stop_reason == "refusal":
            sys.exit("research step refused")
        return "\n".join(b.text for b in resp.content if b.type == "text")
    sys.exit("research step did not finish")


# 一次性结构化的 JSON Schema 语法太大会被 API 拒绝（compiled grammar is too large），按板块分三次调用
PARTS = [
    ["updated_at", "sofr", "sofr_as_of", "sofr_source", "sofr_url", "fx_usdcny", "fx_as_of", "fx_source", "fx_url", "headline", "rental"],
    ["purchase", "contracts"],
    ["regulation", "routes", "opportunities"],
]


def structure(client: anthropic.Anthropic, notes: str) -> dict:
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    out: dict = {}
    for keys in PARTS:
        sub = {"type": "object", "additionalProperties": False, "required": keys,
               "properties": {k: SCHEMA["properties"][k] for k in keys}}
        with client.messages.stream(
            model=MODEL, max_tokens=32000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": sub}},
            messages=[{"role": "user", "content":
                       f"把下面研究笔记中与这些字段相关的内容整理成 JSON：{', '.join(keys)}。updated_at 用 {now}。"
                       f"只收录笔记里有来源的数字，不要新增数字。文字用中文。\n\n{notes}"}],
        ) as stream:
            resp = stream.get_final_message()
        if resp.stop_reason == "refusal":
            sys.exit("structure step refused")
        out.update(json.loads(next(b.text for b in resp.content if b.type == "text")))
    return out


def carry_over(data: dict, prev: dict) -> dict:
    """新数据缺失的长协条目和采购条目沿用上一期，避免看板上的长协和成本列变空。"""
    if not prev:
        return data
    seen = {(c["region"], c["gpu_key"], c["term"], c["channel"]) for c in data.get("contracts", [])}
    for c in prev.get("contracts", []):
        if (c["region"], c["gpu_key"], c["term"], c.get("channel")) not in seen:
            data.setdefault("contracts", []).append(c)
    have = {(p["region"], p.get("gpu")) for p in data.get("purchase", [])}
    for p in prev.get("purchase", []):
        if (p["region"], p.get("gpu")) not in have:
            data.setdefault("purchase", []).append(p)
    have = {(r["region"], r.get("gpu_key")) for r in data.get("rental", [])}
    for r in prev.get("rental", []):
        if (r["region"], r.get("gpu_key")) not in have:
            r = dict(r)
            if not r.get("note", "").startswith("（沿用上期）"):
                r["note"] = "（沿用上期）" + r.get("note", "")
            data.setdefault("rental", []).append(r)
    if not data.get("routes"):
        data["routes"] = prev.get("routes", [])
    return data


# ---------- 政策时间线 ----------
POLICY_TOPICS = ["export-control", "enforcement", "congress", "vendor", "china", "third-country", "datacenter", "other"]

POLICY_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items", "calendar"],
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["id", "date", "jurisdiction", "topic", "title", "summary", "impact", "direction", "source", "url", "update_note"],
            "properties": {
                "id": {"type": "string", "description": "同一事件沿用已有条目的 id；新事件自拟：小写英文、数字和连字符"},
                "date": {"type": "string", "description": "事件发生日期 YYYY-MM-DD"},
                "jurisdiction": {"type": "string", "enum": ["US", "CN", "Other"]},
                "topic": {"type": "string", "enum": POLICY_TOPICS},
                "title": {"type": "string", "description": "不超过 30 字"},
                "summary": {"type": "string", "description": "发生了什么，写清规则原文的口径，两句以内"},
                "impact": {"type": "string", "description": "对算力租赁、转租通道或在美国建机房的影响，一句话"},
                "direction": {"type": "string", "enum": ["tighten", "loosen", "neutral"]},
                "source": {"type": "string"}, "url": {"type": "string"},
                "update_note": {"type": "string", "description": "已有条目今天的新进展，一句话；新事件填空字符串"}}}},
        "calendar": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["date", "title", "why", "source", "url"],
            "properties": {"date": {"type": "string", "description": "YYYY-MM-DD"},
                           "title": {"type": "string"},
                           "why": {"type": "string", "description": "为什么值得盯，一句话"},
                           "source": {"type": "string"}, "url": {"type": "string"}}}},
    },
}

POLICY_PROMPT = """今天是 {today}。你在为一个算力行情看板维护「政策与监管时间线」。读者在做中美之间的算力租赁，并在研究在美国建 AI 机房。
请用 web_search / web_fetch 检索过去 {days} 天的新动态，以及未来 60 天内有确定日期的事项。范围：

1. 美国：BIS 规则、FAQ、许可政策与远程访问（IaaS）规定，实体清单变动，商务部和司法部的执法与表态，
   国会法案与听证（芯片出口、云算力、数据中心）。
2. 厂商：英伟达、AMD 等的发运政策、合同条款、对 neocloud 和转租的合规要求。
3. 中国：商务部、海关、网信办、工信部、发改委关于芯片进口、国产替代、算力与数据中心的政策和反制措施。
4. 第三地：荷兰、日本、韩国、台湾、东南亚、中东、巴西的出口与转运规定。
5. 美国机房建设：并网与电力（FERC、各州公用事业委员会）、州和地方的许可、税收优惠或暂停令、涉及外资的审查。

要求：
- 每条必须有可打开的 URL 和日期。一手来源优先（federalregister.gov、bis.gov、congress.gov、政府官网、
  公司公告和财报电话会），其次是律所解读和主流媒体。找不到链接的不要写。
- 分清「规则原文怎么写」和「市场上实际怎么执行」；传闻要写明是传闻。
- 下面是时间线里已有的条目。同一事件有新进展时，写明是哪一条（给出它的 id）的进展；没有新进展的旧条目不要重复。
- 另列「接下来的日期」：听证、规则生效日、宽限期截止、征求意见截止、已排期的表决。已知的日期仍然有效就保留。
- 当天确实没有新动态就直说，不要凑数。

已有条目（id | 日期 | 标题）：
{known}

已知的日期（日期 | 标题）：
{calendar}
"""

POLICY_STRUCTURE_PROMPT = """把下面的政策研究笔记整理成 JSON。
items：每条一个事件。与已有条目是同一事件的，id 必须用已有 id，并在 update_note 写今天的新进展；
新事件自拟 id（小写英文、数字和连字符，如 us-bis-remote-access-rule），update_note 填空字符串。
笔记里没有 URL 的条目不要输出，不要补写笔记里没有的事实。
calendar：未来有确定日期的事项，日期写成 YYYY-MM-DD，同样必须有 URL。文字用中文。

已有条目（id | 日期 | 标题）：
{known}

研究笔记：
{notes}
"""

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ITEM_FIELDS = ("date", "jurisdiction", "topic", "title", "summary", "impact", "direction", "source", "url")


def _slug(s: str) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", (s or "").lower())).strip("-")[:80]


def _https(u: str) -> bool:
    return isinstance(u, str) and u.startswith("https://")


def research_policy(client: anthropic.Anthropic, today: str, days: int, known: str, calendar: str) -> str:
    messages = [{"role": "user", "content": POLICY_PROMPT.format(
        today=today, days=days, known=known or "（无）", calendar=calendar or "（无）")}]
    tools = [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 12},
        {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 10},
    ]
    for _ in range(4):  # pause_turn 续跑上限
        with client.messages.stream(
            model=MODEL, max_tokens=32000, messages=messages, tools=tools,
            output_config={"effort": "high"},
        ) as stream:
            resp = stream.get_final_message()
        if resp.stop_reason == "pause_turn":
            messages = [messages[0], {"role": "assistant", "content": resp.content}]
            continue
        if resp.stop_reason == "refusal":
            raise RuntimeError("policy research refused")
        return "\n".join(b.text for b in resp.content if b.type == "text")
    raise RuntimeError("policy research did not finish")


def structure_policy(client: anthropic.Anthropic, notes: str, known: str) -> dict:
    with client.messages.stream(
        model=MODEL, max_tokens=32000,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": POLICY_SCHEMA}},
        messages=[{"role": "user", "content": POLICY_STRUCTURE_PROMPT.format(known=known or "（无）", notes=notes)}],
    ) as stream:
        resp = stream.get_final_message()
    if resp.stop_reason == "refusal":
        raise RuntimeError("policy structure refused")
    return json.loads(next(b.text for b in resp.content if b.type == "text"))


def merge_policy(prev: dict, out: dict, day: str, now: str) -> dict:
    """把当天整理出的条目并进时间线。纯函数：新事件记 first_seen，旧事件只在有新进展时更新。"""
    items = {it["id"]: dict(it) for it in prev.get("items", []) if it.get("id")}
    new_ids: list[str] = []
    upd_ids: list[str] = []
    for it in out.get("items", []):
        iid = _slug(it.get("id", ""))
        if not iid or not _https(it.get("url", "")) or not _DATE.match(it.get("date", "")) or not it.get("title"):
            continue  # 没有链接、日期或标题的不收
        if iid in items:
            note = (it.get("update_note") or "").strip()
            if not note or iid in new_ids:
                continue
            old = items[iid]
            for k in ("summary", "impact", "direction", "source", "url"):
                if it.get(k):
                    old[k] = it[k]
            old["last_update"], old["update_note"] = day, note
            if iid not in upd_ids:
                upd_ids.append(iid)
        else:
            rec = {k: it.get(k, "") for k in _ITEM_FIELDS}
            rec.update(id=iid, first_seen=day, last_update=day, update_note="")
            items[iid] = rec
            new_ids.append(iid)
    cutoff = (dt.date.fromisoformat(day) - dt.timedelta(days=POLICY_KEEP_DAYS)).isoformat()
    kept = [it for it in items.values() if max(it.get("date", ""), it.get("last_update", "")) >= cutoff]
    kept.sort(key=lambda it: (it.get("date", ""), it.get("first_seen", ""), it["id"]), reverse=True)
    live = {it["id"] for it in kept}

    def clean(rows: list) -> list:
        seen, res = set(), []
        for c in rows:
            d, key = c.get("date", ""), (c.get("date", ""), c.get("url", ""))
            if _DATE.match(d) and d >= day and _https(c.get("url", "")) and c.get("title") and key not in seen:
                seen.add(key)
                res.append({k: c.get(k, "") for k in ("date", "title", "why", "source", "url")})
        return sorted(res, key=lambda c: (c["date"], c["title"]))

    cal = clean(out.get("calendar", [])) or clean(prev.get("calendar", []))  # 当天没给出日期就沿用还没过期的
    return {
        "updated_at": now, "day": day, "items": kept, "calendar": cal,
        "today": {"new": [i for i in new_ids if i in live], "updated": [i for i in upd_ids if i in live], "note": ""},
    }


def policy_stage(client: anthropic.Anthropic, day: str) -> str:
    """政策时间线：单独检索、单独结构化、累积到 policy.json。任何异常都只影响这一板块。"""
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    try:
        prev = json.loads(POLICY.read_text(encoding="utf-8")) if POLICY.exists() else {}
    except ValueError:
        prev = {}
    try:
        days = 14 if len(prev.get("items", [])) < POLICY_BOOTSTRAP_MIN else POLICY_LOOKBACK_DAYS
        known = "\n".join(f"{it['id']} | {it.get('date', '')} | {it.get('title', '')}" for it in prev.get("items", []))
        cal = "\n".join(f"{c.get('date', '')} | {c.get('title', '')}" for c in prev.get("calendar", []) if c.get("date", "") >= day)
        notes = research_policy(client, day, days, known, cal)
        merged = merge_policy(prev, structure_policy(client, notes, known), day, now)
        (HIST / f"{day}.policy.notes.md").write_text(notes, encoding="utf-8")
        status = f"{len(merged['today']['new'])} new, {len(merged['today']['updated'])} updated, {len(merged['items'])} total"
    except Exception as e:  # noqa: BLE001  政策板块出错时保留旧时间线，不让当天数据白跑
        merged = {
            "updated_at": now, "day": day, "items": prev.get("items", []),
            "calendar": [c for c in prev.get("calendar", []) if c.get("date", "") >= day],
            "today": {"new": [], "updated": [], "note": "今天的政策检索没有跑成，时间线沿用上一期。"},
        }
        status = f"failed ({e!r}); kept {len(merged['items'])} items"
    POLICY.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return status


def main() -> None:
    t0 = time.monotonic()
    HIST.mkdir(parents=True, exist_ok=True)
    latest = DATA / "latest.json"
    previous = latest.read_text(encoding="utf-8") if latest.exists() else "（无）"
    client = anthropic.Anthropic()
    notes = research(client, previous[:60000])
    data = structure(client, notes)
    try:
        data = carry_over(data, json.loads(previous))
    except ValueError:
        pass
    if len(data["rental"]) < 3:
        sys.exit("too few price rows; keeping previous data")  # 防止坏数据覆盖
    text = json.dumps(data, ensure_ascii=False, indent=2)
    day = dt.date.today().isoformat()
    (HIST / f"{day}.json").write_text(text, encoding="utf-8")
    (HIST / f"{day}.notes.md").write_text(notes, encoding="utf-8")
    latest.write_text(text, encoding="utf-8")
    days = sorted(p.stem for p in HIST.glob("????-??-??.json"))
    (HIST / "index.json").write_text(json.dumps(days), encoding="utf-8")
    print(f"ok {day}: {len(data['rental'])} rental, {len(data['purchase'])} purchase, "
          f"{len(data['regulation'])} regulation")
    if time.monotonic() - t0 > POLICY_SKIP_AFTER_S:
        print("policy: skipped, main refresh ran long")
    else:
        print(f"policy: {policy_stage(client, day)}")


if __name__ == "__main__":
    main()
