"""
公共模块：A2A 服务器追问消息识别工具

设计背景：
    项目中有多个 A2A 服务器（weather_server / ticket_server / trip_server），
    都需要判断 LLM 返回的文本是"查询结果"还是"追问用户补充信息"，
    进而设置不同的 TaskState（COMPLETED / INPUT_REQUIRED）。

    最初每个服务器都自己写了一套关键词判断：
      - weather:  if "请提供" in text or "请确认" in text:
      - ticket:   if "缺少" in output:
      - trip:     if "请提供" in text or "请确认" in text:
    这种纯关键词匹配非常脆弱：
      - 漏判：LLM 实际追问不含这些词，被错判为 COMPLETED
      - 误判：正常回复（如错误提示）含这些词，被错判为 INPUT_REQUIRED

解决方案 —— 按可靠性从高到低的三层判断策略：
    第 1 层（最可靠）：LLM 按 prompt 约定输出结构化 JSON：
                       {"need_more_info": true/false, "message": "..."}
    第 2 层：LLM 在追问开头输出 [追问] 显式标记
    第 3 层（启发式兜底）：关键词匹配；对未使用 JSON/标记的模型保底

    推荐新代码统一使用 parse_agent_output()（同时覆盖以上三层）；
    is_followup_message() 保留兼容旧的标记/启发式调用方式。

使用方式：
    1. 在各 A2A 服务器的 system prompt 中约定 JSON 输出格式
    2. 在 handle_task 中调用 parse_agent_output() 得到 (need_more_info, message)
    3. 按 need_more_info 设置 TaskState.INPUT_REQUIRED / COMPLETED

示例：
    from smart_voyage.utils.followup import parse_agent_output

    need_more_info, clean_text = parse_agent_output(result_text)
    if need_more_info:
        task.status = TaskStatus(state=TaskState.INPUT_REQUIRED, ...)
    else:
        task.artifacts = [{"parts": [{"type": "text", "text": clean_text}]}]
        task.status = TaskStatus(state=TaskState.COMPLETED)
"""

import json
import re

# 追问标记常量
# LLM 按 prompt 约定：追问消息必须在开头输出此标记
# 选择 [追问] 而非其他符号的原因：
#   - 中括号包裹，LLM 不会在正常回复中误用
#   - 中文直观，便于调试时肉眼识别
FOLLOWUP_MARKER = "[追问]"

# 启发式兜底中需要排除的"成功/错误回复"关键词
# 这些词出现在正常查询结果或错误提示中，不是追问
_SUCCESS_REPLY_KEYWORDS = (
    "为您查询",
    "查询到",
    "预定成功",
    "预订成功",
    "报名成功",
    "购买成功",
)

_ERROR_REPLY_KEYWORDS = (
    "未找到",
    "未查到",
    "查询出错",
    "查询失败",
)

# 关键词兜底：覆盖 LLM 常见的追问/缺参表达。
# 注意：不要放入可能出现在正常结果里的字段名（如“出发城市”“具体日期”），
# 否则会把成功回复误判为追问。
FOLLOW_UP_KEYWORDS = (
    # 明确要求用户补充/确认
    "请提供", "请确认", "请告诉我", "请补充", "请指定", "请输入",
    "请说明", "请告知", "请选择", "请回复",
    "需要您提供", "需要您补充", "需要你提供", "需要你补充",
    "需要以下信息", "信息不足", "必要信息缺失",
    # 缺少/无法处理
    "缺少", "未提供", "没有提供", "无法查询", "无法确定",
    "无法为您", "暂时无法", "需要先",
    # 典型追问句式
    "请问您", "请问你", "哪个城市", "什么城市", "哪一天", "哪个日期",
    "什么时候", "哪个艺人", "哪一趟", "哪个车次", "哪个航班",
    # 无数据提示（需要用户确认/修改条件）
    "未找到", "未查到", "暂未找到",
)


def parse_agent_output(text: str):
    """解析 LLM 最终输出，判断是否需要用户补充信息。

    优先级（从可靠到兜底）：
        1. 结构化 JSON 的 need_more_info 字段
        2. 文本开头的 [追问] 标记
        3. 追问关键词匹配

    返回 (need_more_info: bool, message: str)。
    need_more_info 为 True 时应设置 TaskState.INPUT_REQUIRED。
    """
    message = (text or "").strip()
    need_more_info = None

    # 去掉可能的 Markdown 代码块围栏后，再尝试解析 JSON
    cleaned = re.sub(r"```(?:json)?", "", message).strip()

    candidates = [cleaned]
    match = re.search(r"\{.*?\}", cleaned, re.DOTALL)
    if match:
        candidates.append(match.group(0))

    for candidate in candidates:
        if not candidate.strip():
            continue
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
        if isinstance(data, dict):
            if "need_more_info" in data:
                need_more_info = bool(data["need_more_info"])
            if isinstance(data.get("message"), str) and data["message"].strip():
                message = data["message"].strip()
            break

    if need_more_info is not None:
        return need_more_info, message

    # 第 2 层：显式标记
    if message.startswith(FOLLOWUP_MARKER):
        return True, strip_followup_marker(message)

    # 第 3 层：关键词兜底
    return any(k in message for k in FOLLOW_UP_KEYWORDS), message


def is_followup_message(text: str) -> bool:
    """
    判断 LLM 返回的文本是否是追问消息（需要用户补充信息）

    采用两层判断策略，从最可靠到兜底：

    第 1 层：显式标记
        LLM 按 prompt 约定在追问开头输出 [追问]（最可靠，LLM 主动"声明"意图）

    第 2 层：启发式兜底
        对未遵循标记约定的情况（不同模型、temperature 高等），用以下规则捕获：
          - 以问号结尾（？或 ?）
          - 文本较短（追问通常比结果回复短）
          - 不包含已知成功/错误回复关键词（排除误判）

    参数：
        text: LLM 生成的回复文本

    返回：
        True 表示这是追问消息，应设置 TaskState.INPUT_REQUIRED
        False 表示这是正常结果，应设置 TaskState.COMPLETED

    示例：
        >>> is_followup_message("[追问]请问您要从哪个城市出发？")
        True
        >>> is_followup_message("为您查询到北京到成都的火车票...")
        False
        >>> is_followup_message("请问您想查询哪一天的天气？")  # 兜底：短+问号
        True
        >>> is_followup_message("未找到相关天气数据，请确认或修改查询条件。")  # 排除错误回复
        False
    """
    if not text:
        return False

    stripped = text.strip()

    # 第 1 层：显式标记（最可靠）
    if stripped.startswith(FOLLOWUP_MARKER):
        return True

    # 第 2 层：启发式兜底
    is_question = stripped.endswith(("？", "?"))
    is_short = len(stripped) < 100

    # 排除已知的成功回复和错误回复模式，防止误判
    is_not_success_or_error = (
        not any(kw in stripped for kw in _SUCCESS_REPLY_KEYWORDS)
        and not any(kw in stripped for kw in _ERROR_REPLY_KEYWORDS)
    )

    if is_question and is_short and is_not_success_or_error:
        return True

    return False


def strip_followup_marker(text: str) -> str:
    """
    去除追问文本开头的 [追问] 标记，返回干净的追问文本给前端展示

    参数：
        text: 可能包含 [追问] 前缀的原始文本

    返回：
        去除标记后的文本；若原本就没有标记，原样返回

    示例：
        >>> strip_followup_marker("[追问]请问您要从哪个城市出发？")
        '请问您要从哪个城市出发？'
        >>> strip_followup_marker("普通回复文本")
        '普通回复文本'
    """
    if text and text.strip().startswith(FOLLOWUP_MARKER):
        return text.replace(FOLLOWUP_MARKER, "", 1).strip()
    return text