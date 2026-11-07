"""
行程管家 A2A 服务测试用例。

包含：
1. 单元测试：parse_agent_output 对行程场景追问/结果的判定。
2. 状态映射测试：mock 掉 query_trip（不访问 MCP/LLM），验证 handle_task
   在 success + need_more_info / success 结果 / error 三种情况下的 TaskState。
3. 集成测试：请求运行中的行程 A2A 服务（默认 http://127.0.0.1:5007）。

运行方式（项目根目录 D:\\Heima_Study\\Project\\SmartVoyage）：
    python smart_voyage/tests/test_trip_a2a.py
    python smart_voyage/tests/test_trip_a2a.py http://127.0.0.1:5009
"""

import os
import sys
import uuid

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import requests
from python_a2a import Task

from smart_voyage.utils.followup import parse_agent_output
import smart_voyage.a2a_server.trip_server as trip_module


def run_parse_tests():
    """单元测试：行程场景的追问判定。"""
    cases = [
        ("结构化JSON_缺少租车日期",
         '{"need_more_info": true, "message": "请问您计划哪一天取车？"}',
         True, "请问您计划哪一天取车？"),
        ("结构化JSON_租车查询结果",
         '{"need_more_info": false, "message": "成都 2026-11-08 可租车型：经济型 168元/天，SUV 298元/天。"}',
         False, "成都 2026-11-08 可租车型：经济型 168元/天，SUV 298元/天。"),
        ("显式标记_追问", "[追问]请补充取车城市。", True, "请补充取车城市。"),
        ("关键词兜底_什么时候", "请问您想什么时候取车呢？", True, "请问您想什么时候取车呢？"),
        ("成功回复_无追问", "已为您查询到成都的租车信息，经济型车型余量充足。", False,
         "已为您查询到成都的租车信息，经济型车型余量充足。"),
        ("无数据提示", "未找到匹配的旅游团，请尝试其他搜索条件。", True,
         "未找到匹配的旅游团，请尝试其他搜索条件。"),
    ]

    print("=" * 78)
    print("【单元测试】parse_agent_output —— 行程追问判定")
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
    """状态映射测试：mock query_trip，验证 handle_task 的状态设置。"""
    original = trip_module.query_trip
    server = trip_module.TripQueryServer()
    cases = [
        ("缺参追问", {"status": "success", "need_more_info": True,
                     "message": "请问您计划哪一天取车？"},
         "input-required", "status.message"),
        ("查询成功", {"status": "success", "need_more_info": False,
                     "message": "成都 2026-11-08：经济型 168元/天，SUV 298元/天。"},
         "completed", "artifacts"),
        ("查询失败", {"status": "error", "message": "行程 MCP 查询出错：连接超时"},
         "failed", "status.message"),
    ]

    print("\n" + "=" * 78)
    print("【状态映射测试】handle_task（mock query_trip，不访问 MCP/LLM）")
    print("=" * 78)
    passed = 0
    try:
        for idx, (name, stub_result, exp_state, exp_location) in enumerate(cases, 1):
            async def fake_query(conversation, _r=stub_result):
                return _r

            trip_module.query_trip = fake_query
            task = server.handle_task(make_task("2026-11-08 成都租车"))
            state = task.status.state.value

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
        trip_module.query_trip = original

    print(f"\n状态映射测试小结：{passed}/{len(cases)} 通过")
    return passed, len(cases)


def run_integration_tests(base_url: str):
    """集成测试：请求运行中的行程 A2A 服务。"""
    endpoint = f"{base_url.rstrip('/')}/tasks/send"
    cases = [
        ("租车_完整参数", "2026-11-08 成都租车", "completed"),
        ("租车_缺少日期", "成都租车", "input-required"),
        ("租车_缺少城市", "2026-11-08 租车", "input-required"),
        ("保险_无需必填参数", "查询旅行保险", "completed"),
    ]

    print("\n" + "=" * 78)
    print(f"【集成测试】{endpoint}")
    print("=" * 78)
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
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5007"
    p1, t1 = run_parse_tests()
    p2, t2 = run_handle_task_tests()
    p3, t3 = run_integration_tests(base_url)

    print("\n" + "=" * 78)
    print("总体结果")
    print(f"  单元测试      : {p1}/{t1}")
    print(f"  状态映射测试  : {p2}/{t2}")
    print(f"  集成测试      : {p3}/{t3}")
    print("=" * 78)
