"""
天气查询 A2A 服务测试用例。

包含两部分：
1. 单元测试：验证 parse_agent_output 对“是否需要追问”的判定逻辑（离线、确定性）。
   重点对比优化前（仅判断 “请提供”/“请确认”）与优化后的差异。
2. 集成测试：直接请求运行中的 A2A 天气服务（http://127.0.0.1:5005），
   验证端到端查询流程与返回的任务状态。

运行方式（在项目根目录 D:\\Heima_Study\\Project\\SmartVoyage 下）：
    python smart_voyage/tests/test_weather_a2a.py
"""

import json
import os
import sys
import uuid

# 确保能 import smart_voyage 包（项目根目录 = 本文件向上三级）
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import requests

from smart_voyage.utils.followup import parse_agent_output


# 优化前的旧逻辑，用于对比说明风险
def old_is_follow_up(text: str) -> bool:
    return "请提供" in text or "请确认" in text


def run_unit_tests():
    """单元测试：parse_agent_output 的追问判定。"""
    cases = [
        # (用例名, 输入文本, 期望 need_more_info, 期望 message)
        ("结构化JSON_需要追问", '{"need_more_info": true, "message": "请问您想查询哪个城市呢？"}',
         True, "请问您想查询哪个城市呢？"),
        ("结构化JSON_最终答复", '{"need_more_info": false, "message": "成都 2026-11-08 天气：多云，18~28℃"}',
         False, "成都 2026-11-08 天气：多云，18~28℃"),
        ("JSON被Markdown围栏包裹",
         '```json\n{"need_more_info": true, "message": "请告诉我查询日期"}\n```',
         True, "请告诉我查询日期"),
        ("纯文本追问_不含旧关键词_哪个城市", "请问你想查询哪个城市呢？", True, "请问你想查询哪个城市呢？"),
        ("纯文本追问_不含旧关键词_需要您提供", "好的，为了帮您查询，我需要您提供具体的城市。", True,
         "好的，为了帮您查询，我需要您提供具体的城市。"),
        ("纯文本最终答复_无关键词", "北京明天天气：晴，5~15℃，湿度30%。", False, "北京明天天气：晴，5~15℃，湿度30%。"),
        ("显式标记_追问", "[追问]请问您要从哪个城市出发？", True, "请问您要从哪个城市出发？"),
        ("旧关键词_请提供", "请提供查询城市。", True, "请提供查询城市。"),
        ("未查到数据_需要确认条件", "未找到相关天气数据，请确认或修改查询条件。", True,
         "未找到相关天气数据，请确认或修改查询条件。"),
        ("空字符串", "", False, ""),
    ]

    print("=" * 78)
    print("【单元测试】parse_agent_output —— 是否需要追问（INPUT_REQUIRED）判定")
    print("=" * 78)
    passed = 0
    for idx, (name, text, exp_need, exp_msg) in enumerate(cases, 1):
        need, msg = parse_agent_output(text)
        ok = (need == exp_need) and (msg == exp_msg)
        old = old_is_follow_up(text)
        passed += ok
        print(f"{idx}. {name}")
        print(f"   输入      : {text!r}")
        print(f"   优化后    : need_more_info={need}, message={msg!r}")
        print(f"   旧逻辑    : need_more_info={old}")
        print(f"   结果      : {'PASS' if ok else 'FAIL'}  (期望 need_more_info={exp_need})")
        print("-" * 78)

    print(f"\n单元测试小结：{passed}/{len(cases)} 通过")
    return passed, len(cases)


def extract_text(result: dict) -> str:
    """从 A2A 返回的 task 结果中提取文本。"""
    # COMPLETED 时结果在 artifacts
    artifacts = result.get("artifacts") or []
    for artifact in artifacts:
        for part in artifact.get("parts", []):
            if isinstance(part, dict) and part.get("type") == "text":
                return part.get("text", "")
    # INPUT_REQUIRED / FAILED 时结果在 status.message
    status = result.get("status") or {}
    msg = status.get("message") or {}
    if isinstance(msg, dict):
        content = msg.get("content") or {}
        if isinstance(content, dict):
            return content.get("text", "")
        return str(content)
    return str(msg) if msg else ""


def live_query(query: str, endpoint: str = "http://127.0.0.1:5005/tasks/send", timeout: int = 180):
    """向运行中的 A2A 天气服务发送一次查询，返回 (state, text)。"""
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tasks/send",
        "params": {
            "id": str(uuid.uuid4()),
            "message": {"role": "user", "content": {"text": query}},
        },
    }
    resp = requests.post(endpoint, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    result = data.get("result") or {}
    state = (result.get("status") or {}).get("state")
    return state, extract_text(result)


def run_integration_tests(base_url: str = "http://127.0.0.1:5005"):
    """集成测试：请求 A2A 天气服务。"""
    endpoint = f"{base_url.rstrip('/')}/tasks/send"
    # (用例名, 查询内容, 期望状态)
    cases = [
        ("明确城市+日期", "上海 2026-11-08 天气", "completed"),
        ("相对时间_明天", "明天北京天气怎么样", "completed"),
        ("缺少日期", "北京天气怎么样", "input-required"),
        ("缺少城市", "明天天气怎么样", "input-required"),
        ("缺少城市和日期", "天气怎么样", "input-required"),
    ]

    print("\n" + "=" * 78)
    print(f"【集成测试】请求 A2A 天气服务 {endpoint}")
    print("=" * 78)

    passed = 0
    for idx, (name, query, exp_state) in enumerate(cases, 1):
        print(f"{idx}. {name}  查询: {query!r}")
        try:
            state, text = live_query(query, endpoint=endpoint)
            ok = (state == exp_state)
            passed += ok
            print(f"   -> state = {state}")
            print(f"   -> text  = {text[:200]}")
            print(f"   -> 结果  : {'PASS' if ok else 'FAIL'}  (期望 {exp_state})")
        except Exception as e:
            print(f"   -> 异常  : {type(e).__name__}: {e}")
            print(f"   -> 结果  : ERROR")
        print("-" * 78)

    print(f"\n集成测试小结：{passed}/{len(cases)} 通过")
    return passed, len(cases)


if __name__ == "__main__":
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5005"
    unit_passed, unit_total = run_unit_tests()
    integration_passed, integration_total = run_integration_tests(base_url)

    print("\n" + "=" * 78)
    print("总体结果")
    print(f"  单元测试  : {unit_passed}/{unit_total}")
    print(f"  集成测试  : {integration_passed}/{integration_total}")
    print("=" * 78)
