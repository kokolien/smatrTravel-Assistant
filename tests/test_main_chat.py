"""
主程序（api_server :8080）端到端测试用例。

针对「用户最常问的旅行问题」设计用例，真实请求运行中的主服务，
校验回复是否正常（非空、无异常话术、包含期望关键词），并打印每条结果。

运行方式（任意目录均可，服务需已启动）：
    python smart_voyage/tests/test_main_chat.py                # 全量
    python smart_voyage/tests/test_main_chat.py --quick        # 快速回归（核心 5 条 + 健康检查）
    python smart_voyage/tests/test_main_chat.py --only T03,T06 # 只跑指定用例
    python smart_voyage/tests/test_main_chat.py --full         # 打印完整回复（默认截断 240 字）
    python smart_voyage/tests/test_main_chat.py --base http://127.0.0.1:8080 --timeout 300

判定说明：
    PASS  回复非空、无异常话术、命中期望关键词
    WARN  回复正常但没命中期望关键词（大模型措辞差异，需人工看一眼）
    FAIL  空回复 / 命中异常话术 / HTTP 或连接错误

退出码：0 全部 PASS 或 WARN；1 存在 FAIL；2 服务不可用。
"""

import argparse
import json
import sys
import time

import requests

# Windows 管道下统一用 UTF-8 输出，避免中文乱码
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ============================================================
# 用例定义
#   turns        : 一轮或多轮用户输入（多轮用于验证记忆）
#   mode         : stream = /api/chat/stream（前端实际走的接口）；chat = /api/chat
#   expect_groups: 每组至少命中一个关键词才算正常（多意图场景用多组校验）
#   quick        : 是否属于快速回归集合
#   slow         : 是否耗时较长（规划 + 多步 ReAct）
# ============================================================
CASES = [
    {
        "id": "T01",
        "title": "单城市天气查询",
        "turns": ["三亚明天天气怎么样"],
        "expect_groups": [["天气", "℃", "度", "晴", "多云", "阴", "雨", "风"]],
        "quick": True,
    },
    {
        "id": "T02",
        "title": "无数据城市天气（健壮性）",
        "turns": ["雷克雅未克明天天气怎么样"],
        "expect_groups": [["天气", "暂无", "没有", "查不到", "抱歉", "未收录", "无法"]],
        "quick": False,
    },
    {
        "id": "T03",
        "title": "景点推荐（原报错场景：无天气内容输入）",
        "turns": ["厦门有什么文化气息浓厚的景点推荐"],
        "expect_groups": [["厦门", "鼓浪屿", "景点", "文化"]],
        "quick": True,
    },
    {
        "id": "T04",
        "title": "机票查询",
        "turns": ["帮我查一下明天北京到上海的机票"],
        "expect_groups": [["航班", "机票", "飞机", "元", "CA", "MU"]],
        "quick": True,
    },
    {
        "id": "T05",
        "title": "高铁票查询",
        "turns": ["后天广州到深圳的高铁票"],
        "expect_groups": [["高铁", "车次", "列车", "火车", "二等座", "元", "G"]],
        "quick": False,
    },
    {
        "id": "T06",
        "title": "演唱会票查询",
        "turns": ["上海最近有什么演唱会"],
        "expect_groups": [["演唱会", "门票", "场", "票"]],
        "quick": False,
    },
    {
        "id": "T07",
        "title": "租车查询",
        "turns": ["三亚租车一天多少钱"],
        "expect_groups": [["租车", "车型", "元", "天"]],
        "quick": False,
    },
    {
        "id": "T08",
        "title": "旅游团查询",
        "turns": ["成都出发去九寨沟的旅游团有哪些"],
        "expect_groups": [["团", "行程", "元", "天", "九寨沟"]],
        "quick": False,
    },
    {
        "id": "T09",
        "title": "旅游保险咨询",
        "turns": ["去日本旅游需要买什么保险"],
        "expect_groups": [["保险", "医疗", "保额", "元", "保障"]],
        "quick": False,
    },
    {
        "id": "T10",
        "title": "多意图：天气 + 景点推荐",
        "turns": ["三亚明天天气怎么样？顺便推荐几个好玩的景点"],
        "expect_groups": [
            ["天气", "℃", "度", "晴", "多云", "雨"],
            ["景点", "推荐", "海滩", "亚龙湾", "天涯"],
        ],
        "quick": True,
    },
    {
        "id": "T11",
        "title": "复杂任务：高铁 + 天气 + 景点（走规划与 ReAct）",
        "turns": ["明天从北京去上海，帮我查高铁和天气，再推荐两个景点"],
        "expect_groups": [
            ["高铁", "车次", "列车", "G"],
            ["天气", "℃", "度", "晴", "雨"],
            ["景点", "外滩", "推荐"],
        ],
        "quick": False,
        "slow": True,
    },
    {
        "id": "T12",
        "title": "超范围问题（应友好兜底，不报错）",
        "turns": ["帮我写一首关于春天的诗"],
        "expect_groups": [["天气", "机票", "火车", "租车", "旅游团", "保险", "景点", "行程"]],
        "quick": True,
    },
    {
        "id": "T13",
        "title": "多轮对话记忆（先说城市，再问景点）",
        "turns": ["我想去成都玩", "那边有什么必去的景点"],
        "expect_groups": [
            ["成都", "四川", "川西", "行程", "好"],
            ["成都", "景点", "宽窄", "锦里", "熊猫", "都江堰", "武侯"],
        ],
        "quick": False,
    },
    {
        "id": "T14",
        "title": "非流式接口 /api/chat（与前端流式接口对照）",
        "turns": ["杭州明天天气"],
        "mode": "chat",
        "expect_groups": [["天气", "℃", "度", "晴", "多云", "雨"]],
        "quick": False,
    },
]

# 出现这些内容说明链路出了问题（命中即 FAIL）
ERROR_PATTERNS = [
    "处理失败",
    "意图识别JSON解析失败",
    "服务暂时不可用",
    "暂时不可用，请稍后重试",
    "暂不支持此意图",
    "ChatPromptTemplate",
    "Input to ChatPromptTemplate",
    "Traceback",
    "KeyError",
    "JSONDecodeError",
    "Agent card not available",
]


# ============================================================
# HTTP 工具
# ============================================================
def _post_clear(base, timeout=15):
    """清空会话记忆，保证用例之间互不污染。"""
    try:
        requests.post(f"{base}/api/memory/clear", timeout=timeout)
    except Exception as exc:
        print(f"  [warn] 清空记忆失败：{exc}")


def _call_stream(base, message, timeout):
    """请求流式接口，拼接所有 chunk。返回 (文本, 总耗时, 首字耗时)。"""
    start = time.time()
    first_token_at = None
    chunks = []

    with requests.post(
        f"{base}/api/chat/stream",
        json={"message": message},
        stream=True,
        timeout=(10, timeout),
    ) as resp:
        resp.raise_for_status()
        for raw in resp.iter_lines(decode_unicode=True):
            if not raw:
                continue
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            chunk = obj.get("chunk", "")
            if chunk:
                if first_token_at is None:
                    first_token_at = time.time() - start
                chunks.append(chunk)

    return "".join(chunks), time.time() - start, first_token_at


def _call_chat(base, message, timeout):
    """请求非流式接口。"""
    start = time.time()
    resp = requests.post(
        f"{base}/api/chat", json={"message": message}, timeout=(10, timeout)
    )
    resp.raise_for_status()
    data = resp.json()
    elapsed = time.time() - start
    return data.get("message", ""), elapsed, elapsed


# ============================================================
# 断言
# ============================================================
def _check(reply, case):
    """返回 (状态, 说明)。"""
    text = (reply or "").strip()
    if not text:
        return "FAIL", "回复为空"

    for pat in ERROR_PATTERNS:
        if pat in text:
            return "FAIL", f"命中异常话术：{pat}"

    if text == "{}":
        return "FAIL", "回复是空字典 {}（user_queries 回退失效）"

    missing = []
    for idx, group in enumerate(case.get("expect_groups", []), start=1):
        if not any(kw.lower() in text.lower() for kw in group):
            missing.append(f"第{idx}组({group[0]}等)")

    if missing:
        return "WARN", "未命中关键词：" + "、".join(missing)
    return "PASS", "回复正常且命中期望关键词"


def _short(text, limit, full=False):
    text = " ".join((text or "").split())
    if full or len(text) <= limit:
        return text
    return text[:limit] + f" …（共 {len(text)} 字，--full 可打印全文）"


def _bar(char="-", width=78):
    print(char * width)


# ============================================================
# 健康检查
# ============================================================
def run_health_checks(base):
    """服务可用性、代理卡片、记忆接口。返回 (通过数, 失败数)。"""
    _bar("=")
    print("【健康检查】")
    _bar("=")
    passed = failed = 0

    # 1. 首页
    try:
        r = requests.get(f"{base}/", timeout=10)
        ok = r.status_code == 200 and "<html" in r.text.lower()
        print(f"  [{'PASS' if ok else 'FAIL'}] GET /                状态码={r.status_code} 页面={len(r.text)} 字节")
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
    except Exception as exc:
        print(f"  [FAIL] GET /                异常：{exc}")
        failed += 1

    # 2. 代理卡片
    try:
        r = requests.get(f"{base}/api/agents", timeout=10)
        data = r.json().get("data", [])
        names = [a.get("name", "") for a in data]
        no_skill = [a.get("name", "") for a in data if not a.get("skills")]
        ok = len(data) >= 3 and not no_skill
        detail = "、".join(f"{n}({len(a.get('skills', []))}技能)" for n, a in zip(names, data))
        print(f"  [{'PASS' if ok else 'FAIL'}] GET /api/agents      代理数={len(data)}  {detail}")
        if no_skill:
            print(f"         缺少技能描述：{no_skill}")
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
    except Exception as exc:
        print(f"  [FAIL] GET /api/agents      异常：{exc}")
        failed += 1

    # 3. 记忆接口
    try:
        r = requests.get(f"{base}/api/memory", timeout=10)
        ok = r.status_code == 200 and r.json().get("status") == "success"
        print(f"  [{'PASS' if ok else 'FAIL'}] GET /api/memory      状态码={r.status_code}")
        passed, failed = (passed + 1, failed) if ok else (passed, failed + 1)
    except Exception as exc:
        print(f"  [FAIL] GET /api/memory      异常：{exc}")
        failed += 1

    return passed, failed


# ============================================================
# 用例执行
# ============================================================
def run_case(base, case, timeout, full=False):
    """执行一条用例，返回结果字典。"""
    cid = case["id"]
    mode = case.get("mode", "stream")
    turns = case["turns"]

    _bar()
    print(f"【{cid}】{case['title']}")
    print(f"       接口：{'/api/chat/stream' if mode == 'stream' else '/api/chat'}"
          f"　轮数：{len(turns)}" + ("　（慢用例）" if case.get("slow") else ""))

    _post_clear(base)

    replies = []
    total_elapsed = 0.0
    first_token = None

    try:
        for idx, message in enumerate(turns, start=1):
            prefix = f"  [{idx}/{len(turns)}] 用户：" if len(turns) > 1 else "  用户："
            print(f"{prefix}{message}")
            if mode == "stream":
                reply, elapsed, ft = _call_stream(base, message, timeout)
            else:
                reply, elapsed, ft = _call_chat(base, message, timeout)
            total_elapsed += elapsed
            if first_token is None:
                first_token = ft
            replies.append(reply)
            print(f"  助手：{_short(reply, 240, full)}")
            print(f"        （耗时 {elapsed:.1f}s）")

        # 只对最后一轮做断言（多轮时以最终回复为准）
        state, reason = _check(replies[-1], case)

        # 多轮场景：要求前面轮次也不能报错
        if state == "PASS" and len(replies) > 1:
            for i, rep in enumerate(replies[:-1], start=1):
                bad = [p for p in ERROR_PATTERNS if p in (rep or "")]
                if bad:
                    state, reason = "FAIL", f"第{i}轮命中异常话术：{bad[0]}"
                    break

    except requests.exceptions.ConnectionError as exc:
        state, reason = "FAIL", f"连接失败，服务未启动？{exc}"
    except requests.exceptions.Timeout:
        state, reason = "FAIL", f"请求超时（>{timeout}s）"
    except Exception as exc:
        state, reason = "FAIL", f"{type(exc).__name__}: {exc}"

    mark = {"PASS": "PASS", "WARN": "WARN", "FAIL": "FAIL"}[state]
    print(f"  结果：[{mark}] {reason}")
    if first_token:
        print(f"        （首字 {first_token:.1f}s，累计 {total_elapsed:.1f}s）")

    return {
        "id": cid,
        "title": case["title"],
        "state": state,
        "reason": reason,
        "elapsed": total_elapsed,
        "first_token": first_token,
    }


def print_summary(results, health):
    _bar("=")
    print("【测试汇总】")
    _bar("=")
    print(f"{'ID':<5}{'用例':<38}{'结果':<7}{'耗时':>8}")
    _bar()
    # 中文按 2 字符宽度估算，手动补齐
    for r in results:
        title = r["title"]
        pad = 38 - sum(2 if ord(ch) > 127 else 1 for ch in title)
        print(f"{r['id']:<5}{title}{' ' * max(pad, 1)}{r['state']:<7}{r['elapsed']:>7.1f}s")

    passed = sum(1 for r in results if r["state"] == "PASS")
    warned = sum(1 for r in results if r["state"] == "WARN")
    failed = sum(1 for r in results if r["state"] == "FAIL")
    hp, hf = health

    _bar()
    print(f"用例 {len(results)} 条：PASS {passed}　WARN {warned}　FAIL {failed}"
          f"　|　健康检查：通过 {hp}　失败 {hf}")
    avg = sum(r["elapsed"] for r in results) / len(results) if results else 0
    print(f"平均单条耗时：{avg:.1f}s")

    if failed or hf:
        print("\n需要关注的用例：")
        for r in results:
            if r["state"] == "FAIL":
                print(f"  - {r['id']} {r['title']}：{r['reason']}")
        return 1
    if warned:
        print("\nWARN 用例（回复正常，但关键词未命中，建议人工确认措辞）：")
        for r in results:
            if r["state"] == "WARN":
                print(f"  - {r['id']} {r['title']}：{r['reason']}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="SmartVoyage 主程序端到端测试")
    parser.add_argument("--base", default="http://127.0.0.1:8080", help="主服务地址")
    parser.add_argument("--timeout", type=int, default=300, help="单轮请求超时秒数")
    parser.add_argument("--quick", action="store_true", help="只跑快速回归用例")
    parser.add_argument("--only", default="", help="只跑指定用例，逗号分隔，如 T03,T10")
    parser.add_argument("--full", action="store_true", help="打印完整回复")
    parser.add_argument("--no-health", action="store_true", help="跳过健康检查")
    args = parser.parse_args()

    base = args.base.rstrip("/")

    # 服务连通性预检
    try:
        requests.get(f"{base}/api/memory", timeout=5)
    except Exception as exc:
        print(f"[错误] 无法连接主服务 {base}：{exc}")
        print("       请先启动：python api_server.py")
        return 2

    # 选择用例
    cases = CASES
    if args.only:
        wanted = {x.strip().upper() for x in args.only.split(",") if x.strip()}
        cases = [c for c in CASES if c["id"].upper() in wanted]
        if not cases:
            print(f"[错误] --only 未匹配到用例：{args.only}")
            return 2
    elif args.quick:
        cases = [c for c in CASES if c.get("quick")]

    print(f"目标服务：{base}")
    print(f"用例数量：{len(cases)}（{'快速回归' if args.quick else '全量'}）")
    print(f"预计耗时：约 {len(cases) * 40}s，复杂用例更久\n")

    health = (0, 0)
    if not args.no_health:
        health = run_health_checks(base)
        print()

    results = []
    for case in cases:
        results.append(run_case(base, case, args.timeout, args.full))

    print()
    return print_summary(results, health)


if __name__ == "__main__":
    sys.exit(main())
