"""
票务查询 A2A 服务测试用例。

包含：
1. 单元测试：parse_agent_output 对票务场景追问/结果的判定。
2. 状态映射测试：mock 掉 query_tickets（不访问 MCP/LLM），验证 handle_task
   在 success + need_more_info / success 结果 / error 三种情况下的 TaskState。
3. 集成测试（可选）：若 5006 服务可用则实际请求，否则打印 SKIP。

运行方式（项目根目录 D:\\Heima_Study\\Project\\SmartVoyage）：
    python smart_voyage/tests/test_ticket_a2a.py
    python smart_voyage/tests/test_ticket_a2a.py http://127.0.0.1:5006
"""

import asyncio
import os
import sys
import uuid

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import requests
from python_a2a import Task

from smart_voyage.utils.followup import parse_agent_output
import smart_voyage.a2a_server.ticket_server as ticket_module


def run_parse_tests():
    """单元测试：票务场景的追问判定。"""
    cases = [
        ("结构化JSON_缺少出发城市",
         '{"need_more_info": true, "message": "请问您要从哪个城市出发？"}',
         True, "请问您要从哪个城市出发？"),
        ("结构化JSON_查询结果",
         '{"need_more_info": false, "message": "为您查询到北京到上海的高铁：G1次，二等座553元。"}',
         False, "为您查询到北京到上海的高铁：G1次，二等座553元。"),
        ("显式标记_追问", "[追问]请补充到达城市和出行日期。", True, "请补充到达城市和出行日期。"),
        ("关键词兜底_请问您", "请问您想查询哪一天的机票？", True, "请问您想查询哪一天的机票？"),
        ("成功回复_含问号但不是追问",
         "已为您查询到该车次，请问是否需要为您预定？", False,
         "已为您查询到该车次，请问是否需要为您预定？"),
        ("错误提示_未找到数据", "未找到相关票务数据，请确认或修改查询条件。", True,
         "未找到相关票务数据，请确认或修改查询条件。"),
    ]

    print("=" * 78)
    print("【单元测试】parse_agent_output —— 票务追问判定")
    print("=" * 78)
    passed = 0
    for idx, (name, text, exp_need, exp_msg) in enumerate(cases, 1):
        need, msg = parse_agent_output(text)
        ok = (need == exp_need) and (msg == exp_msg)
        passed += ok
        print(f"{idx}. {name}")
        print(f"   输入   : {text!r}")
        print(f"   输出   : need_more_info={need}, message={msg!r}")
        print(f"   结果   : {'PASS' if ok else 'FAIL'}  (期望 need_more_info={exp_need})")
        print("-" * 78)
    print(f"\n单元测试小结：{passed}/{len(cases)} 通过")
    return passed, len(cases)


def make_task(text: str) -> Task:
    return Task(message={"role": "user", "content": {"text": text}})


def run_handle_task_tests():
    """状态映射测试：mock query_tickets，验证 handle_task 的状态设置。"""
    original = ticket_module.query_tickets
    server = ticket_module.TicketQueryServer()
    cases = [
        # (用例名, stub 返回, 期望 state, 期望结果文本位置)
        ("缺参追问", {"status": "success", "need_more_info": True,
                     "message": "请问您要从哪个城市出发？"},
         "input-required", "status.message"),
        ("查询成功", {"status": "success", "need_more_info": False,
                     "message": "G1次列车，北京南→上海虹桥，二等座553元。"},
         "completed", "artifacts"),
        ("查询失败", {"status": "error", "message": "票务 MCP 查询出错：连接超时"},
         "failed", "status.message"),
    ]

    print("\n" + "=" * 78)
    print("【状态映射测试】handle_task（mock query_tickets，不访问 MCP/LLM）")
    print("=" * 78)
    passed = 0
    try:
        for idx, (name, stub_result, exp_state, exp_location) in enumerate(cases, 1):
            async def fake_query(conversation, _r=stub_result):
                return _r

            ticket_module.query_tickets = fake_query
            task = server.handle_task(make_task("北京到上海 2026-11-08 的火车票"))
            state = task.status.state.value

            # 提取文本，校验结果所在位置
            if exp_location == "artifacts":
                texts = [p.get("text", "") for a in task.artifacts for p in a.get("parts", [])]
                text = texts[0] if texts else ""
                location_ok = bool(task.artifacts)
            else:
                msg = (task.status.message or {}).get("content", {})
                text = msg.get("text", "") if isinstance(msg, dict) else ""
                location_ok = isinstance(task.status.message, dict)

            ok = (state == exp_state) and (text == stub_result["message"]) and location_ok
            passed += ok
            print(f"{idx}. {name}")
            print(f"   stub   : {stub_result}")
            print(f"   state  : {state}  (期望 {exp_state})")
            print(f"   文本   : {text[:120]!r}")
            print(f"   结果   : {'PASS' if ok else 'FAIL'}")
            print("-" * 78)
    finally:
        ticket_module.query_tickets = original

    print(f"\n状态映射测试小结：{passed}/{len(cases)} 通过")
    return passed, len(cases)


def run_integration_test(base_url: str):
    """集成测试：服务可用时实际请求 5006。"""
    endpoint = f"{base_url.rstrip('/')}/tasks/send"
    print("\n" + "=" * 78)
    print(f"【集成测试】{endpoint}")
    print("=" * 78)
    try:
        resp = requests.get(f"{base_url.rstrip('/')}/agent.json",
                            headers={"Accept": "application/json"}, timeout=3)
        if resp.status_code != 200:
            raise requests.ConnectionError(f"HTTP {resp.status_code}")
    except Exception as e:
        print(f"SKIP：服务不可用（{type(e).__name__}: {e}），跳过集成测试")
        return None, None

    cases = [
        ("缺少日期", "北京到上海的高铁", "input-required"),
        ("完整查询", "北京到成都 2026-11-08 的高铁", "completed"),
    ]
    passed = 0
    for idx, (name, query, exp_state) in enumerate(cases, 1):
        payload = {
            "jsonrpc": "2.0", "id": 1, "method": "tasks/send",
            "params": {"id": str(uuid.uuid4()),
                       "message": {"role": "user", "content": {"text": query}}},
        }
        print(f"{idx}. {name}  查询: {query!r}")
        try:
            data = requests.post(endpoint, json=payload, timeout=180).json()
            result = data.get("result") or {}
            state = (result.get("status") or {}).get("state")
            texts = [p.get("text", "") for a in (result.get("artifacts") or [])
                     for p in a.get("parts", [])]
            if not texts:
                msg = ((result.get("status") or {}).get("message") or {}).get("content") or {}
                texts = [msg.get("text", "")] if isinstance(msg, dict) else []
            ok = (state == exp_state)
            passed += ok
            print(f"   -> state = {state}  (期望 {exp_state})")
            print(f"   -> text  = {(texts[0] if texts else '')[:160]}")
            print(f"   -> 结果  : {'PASS' if ok else 'FAIL'}")
        except Exception as e:
            print(f"   -> 异常  : {type(e).__name__}: {e}")
        print("-" * 78)
    print(f"\n集成测试小结：{passed}/{len(cases)} 通过")
    return passed, len(cases)


if __name__ == "__main__":
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5006"
    p1, t1 = run_parse_tests()
    p2, t2 = run_handle_task_tests()
    p3, t3 = run_integration_test(base_url)

    print("\n" + "=" * 78)
    print("总体结果")
    print(f"  单元测试      : {p1}/{t1}")
    print(f"  状态映射测试  : {p2}/{t2}")
    print(f"  集成测试      : {'SKIP' if p3 is None else f'{p3}/{t3}'}")
    print("=" * 78)
