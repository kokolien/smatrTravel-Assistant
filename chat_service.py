"""
需求：SmartVoyage核心对话服务，供CLI和API共同调用

架构说明：
    本模块实现了智能旅游助手的核心对话流程，采用优化的 Planning + ReAct 架构：
    1. 意图识别（intent_agent）：分析用户输入，识别出用户想做什么（查天气/查机票/查景点等）
    2. 启发式路由（_should_skip_planning）：快速判断任务复杂度
       - 单意图或独立多意图：跳过规划，直接执行（省去 1 次 LLM 调用）
       - 含依赖关系的复杂任务：调用 planning_agent 生成执行计划
    3. ReAct循环（react_loop）：针对复杂任务，逐步执行每个步骤
       - Action（行动）：直接调用对应的 agent 执行查询（跳过 Thought 推理，省去每步 1 次 LLM 调用）
       - Observation（观察）：记录执行结果，供后续步骤参考
    4. 结果汇总：所有步骤完成后，生成一条连贯的最终回复

整体流程：
    用户输入 → 意图识别 → [跳过规划 / 调用planning_agent] → [直接执行 / ReAct循环] → 返回回复

A2A架构说明：
    Agent2Agent (A2A) 是一种代理间通信协议。本系统通过 AgentNetwork 管理多个子代理：
    - WeatherQueryAssistant（天气查询代理）：运行在 localhost:5005
    - TicketAssistant（票务代理）：运行在 localhost:5006
    - TripAssistant（行程管家代理）：运行在 localhost:5007
    主助手通过 A2A 协议向子代理发送任务请求，获取查询结果后整合回复用户。

架构图：

+─────────────────────────────────────────────────────────────────────────────+
│                           ChatService  类                                   │
│                                                                             │
│  ┌────────────────── 成员变量 ──────────────────┐                           │
│  │  agent_urls{}          ── 子代理地址映射       │                           │
│  │  agent_network         ── AgentNetwork 实例   │                           │
│  │  llm                   ── ChatOpenAI (LLM)    │                           │
│  │  memory                ── ConversationMemory  │                           │
│  │  messages[]            ── 当前对话消息列表     │                           │
│  │  conversation_history  ── 完整对话字符串       │                           │
│  │  _available_tools_text ── 工具列表缓存         │                           │
│  └───────────────────────────────────────────────┘                           │
│                                                                             │
│  ┌────────────────── 方法分层 ──────────────────┐                           │
│  │                                               │                           │
│  │  [入口层]                                     │                           │
│  │  chat()               ── 标准对话入口          │                           │
│  │  chat_stream()        ── 流式对话入口          │                           │
│  │                                               │                           │
│  │  [智能决策层]                                 │                           │
│  │  intent_agent()       ── 意图识别 (LLM)       │                           │
│  │  _should_skip_planning() ── 启发式路由规则     │                           │
│  │  planning_agent()     ── 任务规划 (LLM)       │                           │
│  │                                               │                           │
│  │  [执行层]                                     │                           │
│  │  react_loop()         ── ReAct 循环 (标准)    │                           │
│  │  _react_loop_stream() ── ReAct 循环 (流式)    │                           │
│  │  execute_step()       ── 执行单个计划步骤      │                           │
│  │                                               │                           │
│  │  [代理调用层]                                 │                           │
│  │  _call_agent_intent()       ── 统一调用 (标准) │                           │
│  │  _call_agent_intent_stream() ── 统一调用 (流式)│                           │
│  │                                               │                           │
│  │  [辅助层]                                     │                           │
│  │  get_available_tools()  ── 动态工具列表        │                           │
│  │  get_agent_cards()      ── 获取代理卡片        │                           │
│  │  _init_db_and_load_memory() ── DB初始化+加载   │                           │
│  │  update_user_profile()  ── 更新用户偏好        │                           │
│  │  get_memory_state()     ── 记忆状态摘要        │                           │
│  │  clear_memory()         ── 清空所有记忆        │                           │
│  └───────────────────────────────────────────────┘                           │
└─────────────────────────────────────────────────────────────────────────────+

请求处理流程 (chat / chat_stream):

    用户输入
       │
       ▼
    ┌─────────────────┐
    │ 1. 写入记忆       │  memory.add_message("user", input)
    └────────┬────────┘
             ▼
    ┌─────────────────┐
    │ 2. 意图识别       │  intent_agent() → LLM → (intents, queries, follow_up)
    └────────┬────────┘
             ▼
    ┌──────────────────────────────────────────────┐
    │ 3. 特殊情况判断                                │
    │    out_of_scope?  → 返回追问                   │
    │    follow_up?     → 返回追问                   │
    └────────────────────┬─────────────────────────┘
                         ▼
    ┌──────────────────────────────────────────────┐
    │ 4. 任务规划                                    │
    │    _should_skip_planning()?                   │
    │      ├─ YES → plan = {need_plan: false}       │
    │      └─ NO  → planning_agent() → LLM 生成计划 │
    └────────────────────┬─────────────────────────┘
                         ▼
    ┌──────────────────────────────────────────────┐
    │ 5. 执行                                        │
    │    need_plan?                                 │
    │      ├─ YES → react_loop()                    │
    │      │         ├─ 按 depends_on 分组           │
    │      │         ├─ 组内并行 execute_step()      │
    │      │         │    → _call_agent_intent()    │
    │      │         └─ 汇总 → LLM 生成连贯回复      │
    │      │                                        │
    │      └─ NO  → 遍历 intents                    │
    │                → _call_agent_intent() 每个意图 │
    │                → 拼接所有回复                  │
    └────────────────────┬─────────────────────────┘
                         ▼
    ┌─────────────────┐
    │ 6. 写入记忆       │  memory.add_message("assistant", response)
    └────────┬────────┘
             ▼
         返回回复

_call_agent_intent() 内部路由:

    intent
       │
       ├─ attraction → attraction_prompt() + LLM → 直接生成
       │
       ├─ flight/train/concert/car_rental/...
       │     │
       │     ├─ 提取实体 → memory.extract_entities()
       │     ├─ 更新上下文 → memory.update_task_context()
       │     ├─ A2A → agent.send_task_async(task)
       │     │        ├─ WeatherQueryAssistant → summarize_weather_prompt() + LLM
       │     │        ├─ TicketAssistant/TicketQueryAssistant/TripAssistant
       │     │        │                          → summarize_ticket_prompt() + LLM
       │     │        └─ 其他 → 直接返回原始结果
       │     └─ 返回总结结果
       │
       └─ 未识别 → "暂不支持此意图"

子代理调用关系:

    ChatService (主助手 :5004)
       │
       ├── [A2A :5005] → WeatherQueryAssistant  (天气查询)
       ├── [A2A :5006] → TicketAssistant        (票务预定)
       ├── [A2A :5007] → TripAssistant          (行程管家: 租车/旅游团/保险)
       │
       └── [直连 LLM]  → attraction (景点推荐，不走子代理)

优化策略总结:

    1. 启发式路由   → 简单任务跳过 planning_agent，省 1 次 LLM 调用
    2. 省略 Thought → ReAct 循环中跳过 Thought 推理，每步省 1 次 LLM 调用
    3. 并行执行     → 无依赖步骤通过 asyncio.gather() 并发执行
    4. 工具缓存     → _available_tools_text 缓存，避免重复查询 agent card
"""

# ==================== 导入依赖 ====================
import asyncio  # 异步IO库，用于并发调用多个 agent（异步网络请求）
import json  # JSON处理，用于解析大模型的JSON输出和序列化数据
import uuid  # 唯一标识符生成，用于给每个任务分配唯一ID
from datetime import datetime  # 时间处理，用于获取当前日期和时间戳
import pytz  # 时区库，用于将时间转换到 Asia/Shanghai 时区
import re  # 正则表达式，用于清理大模型返回的JSON（去掉代码块标记）
import time  # 时间戳，用于代理卡片缓存的过期判断
import requests  # HTTP 客户端，用于主动拉取子代理的 AgentCard
import mysql.connector  # MySQL 数据库驱动，用于记忆持久化

# python_a2a 是 A2A 协议的 Python 客户端库
from python_a2a import AgentNetwork, TextContent, Message, MessageRole, Task
from python_a2a.client import A2AClient
# AgentNetwork: 代理网络管理器，负责注册和获取子代理
# A2AClient: A2A 客户端，支持自定义超时
# TextContent: 消息文本内容包装
# Message: A2A 消息对象，包含角色和内容
# MessageRole: 消息角色枚举（USER/ASSISTANT）
# Task: A2A 任务对象，用于向子代理发送请求

from langchain_openai import ChatOpenAI  # LangChain 的大模型接口，兼容 OpenAI API 格式
from langchain_core.prompts import ChatPromptTemplate  # LangChain 的提示模板类

# 导入项目内部模块
from config import Config  # 配置模块（模型地址、API Key、意图映射等）
from create_logger import logger  # 日志模块，用于记录运行日志
from main_prompts import SmartVoyagePrompts  # Prompt 模板管理
from memory import ConversationMemory  # 记忆管理（短期记忆、用户偏好、任务上下文）

conf = Config()  # 全局配置实例，包含模型参数、意图映射等

# A2A 子代理调用超时（秒）
# 子代理内部是一条 LLM + MCP 工具链，耗时较长；但必须有上限，
# 否则某个子代理卡死会把主服务的请求一直挂着（前端表现为"永远加载中"）。
AGENT_TIMEOUT = 15

# 系统支持的意图白名单（用于过滤模型返回的非法意图）
SUPPORTED_INTENTS = {
    "weather", "flight", "train", "concert", "order",
    "car_rental", "tour_group", "insurance", "trip_order",
    "attraction", "complex", "out_of_scope",
}

# 可并行执行、彼此无依赖的查询类意图（命中即可跳过 planning_agent）
INDEPENDENT_INTENTS = {
    "weather", "flight", "train", "concert", "attraction",
    "car_rental", "tour_group", "insurance", "trip_order",
}


class ChatService:
    """
    SmartVoyage 对话服务类

    这是整个系统的核心类，负责处理用户的所有输入并生成回复。
    内部流程为：意图识别 → 任务规划 → 执行（直接/ReAct循环）→ 返回回复

    使用示例：
        service = ChatService()          # 创建服务实例
        response = await service.chat("北京明天天气怎么样？")  # 发送用户输入
        print(response)                  # 打印助手回复
    """

    def __init__(self):
        """
        初始化 ChatService 实例

        完成以下初始化工作：
        1. 配置子代理网络（注册天气代理和票务代理）
        2. 初始化大模型连接
        3. 初始化记忆管理器
        4. 初始化对话历史和工具列表缓存
        """
        # ========== 1. 配置 A2A 代理网络 ==========
        # 记录每个子代理的访问地址
        self.agent_urls = {
            "WeatherQueryAssistant": "http://localhost:5005",  # 天气查询代理的地址
            "TicketAssistant": "http://localhost:5006",        # 票务代理的地址
            "TripAssistant": "http://localhost:5007"           # 行程管家代理的地址
        }
        # 创建代理网络实例，给它起个名字
        self.agent_network = AgentNetwork(name="旅行助手网络")
        # 向网络中注册子代理，使用自定义超时（120秒），避免子代理 LLM+MCP 调用链超时
        self.agent_network.add("WeatherQueryAssistant", A2AClient("http://localhost:5005", timeout=30))
        self.agent_network.add("TicketAssistant", A2AClient("http://localhost:5006", timeout=30))
        self.agent_network.add("TripAssistant", A2AClient("http://localhost:5007", timeout=30))

        # ========== 2. 初始化大模型连接 ==========
        # 使用 LangChain 的 ChatOpenAI 接口连接大模型
        # SiliconFlow 兼容 OpenAI API 格式，所以可以用 ChatOpenAI
        # 座椅图识别需要用到
        self.llm = ChatOpenAI(
            model=conf.model_name,     # 模型名称，如 ""
            api_key=conf.api_key,      # API 密钥
            base_url=conf.base_url,    # API 基础地址
            temperature=0.1,            # 温度参数：越小输出越确定、越稳定（0.1表示比较严谨）
            timeout = 30,  # 新增：原来没有超时
            max_retries = 1,  # 新增
            extra_body = {"enable_thinking": False},  # 新增：关键
        )

        # ========== 3. 初始化记忆和对话状态 ==========
        self.memory = ConversationMemory(short_term_limit=10)  # 短期记忆最多保留10条对话
        self.messages = []           # 对话消息列表，格式：[{"role": "user/assistant", "content": "..."}]
        self.conversation_history = ""  # 完整对话历史字符串，用于调试和展示
        self._available_tools_text = "" # 缓存的可用工具列表文本，避免重复查询
        # 代理卡片缓存：/api/agents 每次刷新都会调用，缓存 5 分钟，避免频繁请求子代理
        self._agent_card_cache = []
        self._agent_card_cache_time = 0.0

        # 城市提取 prompt，用于从景点推荐查询中提取目的地城市
        self._city_extract_prompt = ChatPromptTemplate.from_template(
"""从以下用户查询和对话历史中提取目的地城市（用于天气查询）。规则：
- 只输出城市名称，不要输出其他内容。
- 如果查询中没有明确城市，尝试从对话历史中推断。
- 如果无法确定城市，输出"未知"。

对话历史：{conversation_history}
用户查询：{query}
""")

        # ========== 4. 初始化数据库连接，加载持久化记忆 ==========
        self._init_db_and_load_memory()

    def get_available_tools(self) -> str:
        """
        从 A2A 代理网络中动态获取可用工具列表，格式化为文本

        这是 ReAct 架构的关键：告诉大模型当前有哪些工具/agent 可以调用，
        让大模型在推理时从这些工具中选择合适的。

        优势：当新增或删除 agent 时，无需修改 prompt 模板，系统自动感知变化。

        返回值：
            str: 格式化的工具列表文本，例如：
                - Agent: WeatherQueryAssistant, 查询天气信息
                  Skill: 天气查询: 根据城市查询天气
                - Agent: TicketQueryAssistant, 查询票务信息
                  Skill: 票务查询: 查询机票、火车票等
        """
        try:
            # 调用 get_agent_cards() 获取所有在线 agent 的卡片信息
            cards = self.get_agent_cards()
            lines = []
            for card in cards:
                # 每个 agent 一行，包含名称和描述
                lines.append(f"- Agent: {card['name']}, {card['description']}")
                # 每个 agent 的技能作为子项列出
                for skill in card['skills']:
                    lines.append(f"  Skill: {skill}")
            self._available_tools_text = "\n".join(lines)
        except Exception as e:
            # 如果 agent server 没有启动或网络不通，使用默认的工具列表作为降级方案
            logger.warning(f"获取可用工具列表失败: {e}")
            self._available_tools_text = (
                "- WeatherQueryAssistant: 查询天气信息\n"
                "- TicketQueryAssistant: 查询票务信息（机票/高铁票/演唱会票）\n"
                "- TicketAssistant: 预定票务\n"
                "- TripAssistant: 行程管家（租车/旅游团/保险的查询与预订）"
            )
        return self._available_tools_text

    def _init_db_and_load_memory(self):
        """
        初始化数据库连接，并从数据库加载持久化记忆

        启动流程：
        1. 创建 MySQL 连接，注入到 memory 实例
        2. 从数据库加载用户偏好、查询历史、短期对话
        """
        try:
            db_conn = mysql.connector.connect(
                host=conf.host,
                port=conf.port,
                user=conf.user,
                password=conf.password,
                database=conf.database
            )
            self.memory.set_db_connection(db_conn)
            logger.info("数据库连接初始化成功")

            # 从数据库恢复记忆数据
            self.memory.load_profile_from_db()
            self.memory.load_entities_from_db()
            self.memory.load_messages_from_db()

            # 将加载的短期消息同步到 messages 列表
            for msg in self.memory.short_term_messages:
                self.messages.append({"role": msg["role"], "content": msg["content"]})

            logger.info(f"记忆加载完成: 偏好={len(self.memory.user_profile)}项, "
                        f"历史={len(self.memory.entity_history)}条, 对话={len(self.memory.short_term_messages)}条")
        except Exception as e:
            logger.warning(f"数据库连接初始化失败: {e}")
            self.memory.set_db_connection(None)

    # ==================== 通用辅助方法 ====================

    def _history_text(self, exclude_last_user: bool = False) -> str:
        """
        把短期记忆格式化为纯文本对话历史

        参数：
            exclude_last_user (bool): 是否剔除"最后一条用户消息"。
                意图识别/规划/子代理调用的入口里，当前问题已经单独传入，
                历史中若再带一次就会重复，干扰模型理解（也浪费 token）。
        """
        msgs = list(self.memory.short_term_messages)
        if exclude_last_user and msgs and msgs[-1]["role"] == "user":
            msgs = msgs[:-1]
        return "\n".join(
            f"{'User' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in msgs
        )

    def _build_agent_input(self, query_str: str) -> str:
        """
        构造发送给子代理的输入文本

        格式：对话历史 + 当前问题，使用自然语言分隔而不是 JSON 字符串。
        原因：子代理会把这段文本直接塞进 LLM 的 user message，
        JSON 转义（\\n、引号）只会增加模型理解成本，不利于参数抽取。
        """
        history = self._history_text(exclude_last_user=True).strip()
        blocks = []
        if history:
            blocks.append(f"【对话历史】\n{history}")
        blocks.append(f"【当前问题】\n{query_str}")
        return "\n\n".join(blocks)

    def _resolve_query(self, intent: str, user_queries: dict) -> str:
        """
        取出某个意图对应的查询文本

        大模型偶尔会漏填 user_queries 里的某个 key，或返回 None。
        这里统一回退到用户最新一条输入，避免把 {} / None 传给下游（会直接报错）。
        """
        if isinstance(user_queries, dict):
            query = user_queries.get(intent)
            if isinstance(query, str) and query.strip():
                return query.strip()
        fallback = self.messages[-1]["content"] if self.messages else ""
        logger.warning(f"意图 {intent} 缺少改写查询，回退到用户原始输入: {fallback}")
        return fallback

    @staticmethod
    def _parse_llm_json(text: str) -> dict:
        """
        解析大模型返回的 JSON，兼容以下三种常见"脏输出"：
        1. ```json ... ``` 代码块
        2. JSON 前后带解释性文字
        3. 采用单引号的伪 JSON（部分小模型会这样输出）

        解析失败时抛出异常，由调用方决定重试还是降级。
        """
        if not text or not text.strip():
            raise ValueError("模型返回为空")

        cleaned = re.sub(r"```(?:json)?", "", text).strip().strip("`").strip()

        candidates = [cleaned]
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            candidates.append(cleaned[start:end + 1])

        for candidate in candidates:
            for text_candidate in (candidate, candidate.replace("'", '"')):
                try:
                    data = json.loads(text_candidate)
                    if isinstance(data, dict):
                        return data
                except (json.JSONDecodeError, ValueError, TypeError):
                    continue
        raise json.JSONDecodeError("无法从模型输出中解析出 JSON 对象", cleaned, 0)

    @staticmethod
    def _normalize_intents(intents) -> list:
        """过滤非法/重复意图，保证 intents 是干净、去重的字符串列表"""
        if not isinstance(intents, list):
            return []
        normalized = []
        for intent in intents:
            if not isinstance(intent, str):
                continue
            name = intent.strip().lower()
            if name in SUPPORTED_INTENTS and name not in normalized:
                normalized.append(name)
            elif name and name not in SUPPORTED_INTENTS:
                logger.warning(f"丢弃模型返回的未知意图: {intent}")
        return normalized

    async def _fetch_weather_for_attraction(self, query_str: str) -> str:
        """
        为景点推荐查询目的地天气，返回简要天气信息。
        如果无法确定目的地或查询失败，返回空字符串（景点推荐会降级为"不描述天气"）。

        参数：
            query_str (str): 用户的景点查询内容

        返回值：
            str: 天气信息摘要，或空字符串
        """
        try:
            # 从查询中提取目的地城市
            chain = self._city_extract_prompt | self.llm
            raw_city = chain.invoke({
                "conversation_history": self._history_text(exclude_last_user=True),
                "query": query_str
            }).content.strip()

            # 清洗模型输出：只保留第一行的城市名，去掉标点、前缀和解释性文字
            city = raw_city.splitlines()[0].strip() if raw_city else ""
            city = re.sub(r"^(目的地城市|城市|目的地)\s*[:：]\s*", "", city)
            city = city.strip("。.、,，\"'“”‘’ 　")

            if not city or city == "未知" or len(city) > 10:
                logger.info(f"无法从查询中提取目的地城市: {query_str} -> {raw_city!r}")
                return ""

            logger.info(f"从景点查询中提取到城市: {city}")

            # 通过天气代理查询该城市天气
            agent = self.agent_network.get_agent("WeatherQueryAssistant")
            if agent is None:
                logger.warning("天气代理未注册，跳过景点天气查询")
                return ""

            weather_query = f"{city}明天天气"
            msg = Message(content=TextContent(text=weather_query), role=MessageRole.USER)
            task = Task(id="task-" + str(uuid.uuid4()), message=msg.to_dict())

            # 直接 await（send_task_async 本身就是协程），
            # 不要再套 run_in_executor + asyncio.run —— 那会额外起线程和事件循环，异常也容易被吞掉
            raw_response = await asyncio.wait_for(
                agent.send_task_async(task), timeout=AGENT_TIMEOUT
            )

            if raw_response.status.state == 'completed' and raw_response.artifacts:
                return raw_response.artifacts[0]['parts'][0]['text']
            logger.info(f"景点天气查询未返回结果（state={raw_response.status.state}）")
            return ""

        except asyncio.TimeoutError:
            logger.warning(f"查询景点天气超时（>{AGENT_TIMEOUT}s），降级为不带天气")
            return ""
        except Exception as e:
            logger.warning(f"查询景点天气失败: {e}")
            return ""

    def update_user_profile(self, profile: dict):
        """
        更新用户偏好设置，由前端 API 直接调用

        参数：
            profile (dict): 用户偏好键值对，如 {"seat_type": "二等座", "cabin_type": "经济舱"}
                           会合并到现有偏好中（新增/覆盖），不会删除已有项
        """
        self.memory.update_profile(profile)
        logger.info(f"更新用户偏好: {profile}")

    def intent_agent(self, user_input: str):
        """
        意图识别：分析用户输入，判断用户想做什么

        工作流程：
        1. 将用户输入 + 对话历史 + 装用户偏好等上下文组后发送给大模型
        2. 大模型返回 JSON，包含识别到的意图列表、改写后的查询、追问消息

        支持的意图类型：
            - weather: 天气查询
            - flight: 机票查询
            - train: 高铁/火车票查询
            - concert: 演唱会票查询
            - order: 票务预定
            - attraction: 景点推荐
            - out_of_scope: 超出系统能力范围

        参数：
            user_input (str): 用户本次的输入内容

        返回值： (intents, user_queries, follow_up_message)
                - intents (list): 识别到的意图列表，如 ["weather", "flight"]
                - user_queries (dic
            tuple:t): 改写后的查询，如 {"weather": "北京明天天气", "flight": "北京到上海机票"}
                - follow_up_message (str): 追问消息，当意图不明确时用于追问用户
        """
        # 组装 Prompt 模板 + 大模型，形成完整的处理链
        chain = SmartVoyagePrompts.intent_prompt() | self.llm

        # 获取当前日期，注入到 prompt 中（用户可能说"明天"、"后天"等相对时间）
        current_date = datetime.now(pytz.timezone('Asia/Shanghai')).strftime('%Y-%m-%d')
        """
        例如：查一下明天广州去新疆的高铁票或飞机票，再查一下新疆天气
          json:{
            'intents':['train','flight','weather']
            'user_queries':{'train':'明天广州去新疆的高铁票','flight':'明天广州去新疆的飞机票',
            'weather'：'查询明天新疆的天气'}
            'follow_up_message':""
            }
        """
        payload = {
            # 历史里剔除当前这一轮，避免 query 与 history 重复
            "conversation_history": self._history_text(exclude_last_user=True),
            "query": user_input,          # 用户本次输入
            "current_date": current_date, # 当前日期
            "user_profile": self.memory.get_profile_text(),  # 用户偏好（如"二等座"、"经济舱"）
            "task_context": json.dumps(self.memory.current_task, ensure_ascii=False)  # 当前任务上下文
        }

        # 解析失败时重试一次：大模型偶尔会输出代码块+解释文字，甚至直接漏掉 JSON
        last_error = None
        for attempt in range(2):
            raw_response = chain.invoke(payload).content.strip()
            logger.info(f"意图识别原始响应(第{attempt + 1}次): {raw_response}")

            try:
                intent_output = self._parse_llm_json(raw_response)
            except (json.JSONDecodeError, ValueError) as e:
                last_error = e
                logger.warning(f"意图识别JSON解析失败(第{attempt + 1}次): {e}")
                # 在历史末尾追加系统提醒再问一次，不动 query，避免污染改写后的查询
                payload["conversation_history"] = (
                    payload["conversation_history"] + "\n\n[系统提醒] 上一次输出不是合法 JSON，"
                    "请严格只输出一个 JSON 对象，不要输出解释文字或代码块。"
                )
                continue

            intents = self._normalize_intents(intent_output.get("intents", []))
            user_queries = intent_output.get("user_queries") or {}
            if not isinstance(user_queries, dict):
                user_queries = {}
            follow_up_message = intent_output.get("follow_up_message") or ""
            if not isinstance(follow_up_message, str):
                follow_up_message = str(follow_up_message)

            logger.info(f"intents: {intents}||user_queries: {user_queries}||follow_up_message: {follow_up_message} ")
            return intents, user_queries, follow_up_message

        # 两次都拿不到合法 JSON：不抛异常让整轮对话失败，降级为追问
        logger.error(f"意图识别连续两次解析失败: {last_error}")
        return [], {}, "抱歉，我没能理解您的问题，可以换个说法再描述一次吗？"

    def _should_skip_planning(self, intents: list) -> bool:
        """
        启发式判断：是否可以跳过 planning_agent，直接执行

        判断规则（满足任一即跳过）：
        1. 单意图：只有一个意图，无需拆解
        2. 多意图但全部为独立查询类意图（weather/flight/train/concert/attraction），
           彼此之间无依赖，可以直接并行或串行执行

        需要进入 planning 的情况：
        - 包含 order（预订）等需要分步决策的意图
        - 意图之间存在明显的先后依赖（如先查天气再决定是否租车）

        优化收益：省去 1 次 LLM 调用（planning_agent），大幅降低简单请求的响应时间

        参数：
            intents (list): 识别到的意图列表

        返回值：
            bool: True 表示跳过 planning_agent，False 表示需要调用 planning_agent
        """
        # 规则0：没有识别到意图（后续会走兜底回复）或模型显式标记 complex，直接交给规划
        if not intents:
            return True
        if "complex" in intents:
            return False

        # 规则1：单意图直接跳过
        if len(intents) == 1:
            return True

        # 规则2：多意图但全部为独立查询类，无需分步规划
        for intent in intents:
            if intent not in INDEPENDENT_INTENTS:
                # 存在需要分步的意图（如 order），不跳过
                return False
        return True

    def planning_agent(self, intents: list, user_queries: dict) -> dict:
        """
        任务规划：直接进行任务的拆解

        注意：在调用此方法前会先通过 _should_skip_planning 做启发式判断，
        只有复杂任务才会进入此方法，省去不必要的 LLM 调用。

        参数：
            intents (list): 识别到的意图列表，如 ["weather", "flight", "attraction"]
            user_queries (dict): 改写后的查询字典，如 {"weather": "...", "flight": "..."}

        返回值：
            dict: 规划结果，格式为：
                - 简单任务：{"need_plan": false, "reason": "单意图，直接查询即可", "steps": []}
                - 复杂任务：{"need_plan": true, "reason": "多意图需要分步执行",
            "steps": [{"step": 1, "action": "查火车票", "intent": "train", "depends_on": 0}, ...]}
        """
        chain = SmartVoyagePrompts.planning_prompt() | self.llm

        planning_response = chain.invoke({
            "conversation_history": self._history_text(exclude_last_user=True),
            "query": self.messages[-1]["content"] if self.messages else "",
            "intents": json.dumps(intents, ensure_ascii=False),
            "user_queries": json.dumps(user_queries, ensure_ascii=False)
        }).content.strip()
        logger.info(f"规划响应: {planning_response}")

        try:
            plan = self._parse_llm_json(planning_response)
        except (json.JSONDecodeError, ValueError) as e:
            # 规划失败不阻断主流程：降级为"按意图顺序直接执行"
            logger.error(f"规划结果解析失败，降级为直接执行: {e}")
            return {"need_plan": False, "reason": "规划结果解析失败，降级为直接执行", "steps": []}

        # 清洗步骤：过滤掉缺失/非法 intent 的步骤，避免执行阶段空跑
        steps = []
        for raw_step in plan.get("steps", []) or []:
            if not isinstance(raw_step, dict):
                continue
            step_intent = str(raw_step.get("intent", "")).strip().lower()
            if step_intent not in SUPPORTED_INTENTS or step_intent in ("complex", "out_of_scope"):
                logger.warning(f"丢弃包含非法意图的计划步骤: {raw_step}")
                continue
            raw_step["intent"] = step_intent
            try:
                raw_step["depends_on"] = int(raw_step.get("depends_on", 0) or 0)
            except (TypeError, ValueError):
                raw_step["depends_on"] = 0
            steps.append(raw_step)
        plan["steps"] = steps

        if plan.get("need_plan") and not steps:
            logger.warning("规划声明需要分步，但未生成有效步骤，降级为直接执行")
            plan["need_plan"] = False
        return plan

    async def _call_agent_intent(self, intent: str, query_str: str) -> str:
        """
        统一调用 agent 的底层逻辑

        这是一个私有方法（以 _ 开头），不直接对外暴露，供以下两个场景复用：
        1. 简单任务直接执行时（chat 方法的 else 分支）
        2. ReAct 循环中的步骤执行时（execute_step 方法）

        这样做的好处：避免了代码重复，修改 agent 调用逻辑时只需改一处。

        处理逻辑说明：
        - 如果是景点推荐（attraction），直接让大模型生成，不需要调子代理
        - 如果是其他意图，通过 A2A 协议调用对应的子代理
        - 收到结果后，根据代理类型做适当的总结（天气/票务需要总结，其他直接返回）

        参数：
            intent (str): 意图类型，如 "weather"、"flight"、"attraction"
            query_str (str): 查询内容，如 "北京明天天气"

        返回值：
            str: agent 返回的结果文本
        """
        # 根据意图类型，从配置中查找对应的 agent 名称
        agent_name = conf.intent.get(intent)

        # ========== 情况1：景点推荐 ===========
        # 景点推荐不需要调用子代理，直接让大模型生成推荐内容
        # 但会先查询目的地天气，确保推荐基于真实天气而非虚构
        if intent == "attraction":
            chain = SmartVoyagePrompts.attraction_prompt() | self.llm
            weather_info = await self._fetch_weather_for_attraction(query_str)
            # weather_info 是模板必填变量：即使拿不到也必须显式传空串，
            # 否则 ChatPromptTemplate 会抛 "missing variables" 异常（流式/非流式都一样）
            return chain.invoke({"query": query_str, "weather_info": weather_info}).content.strip()

        # ========== 情况2：需要调用子代理 ===========
        elif agent_name:
            # 对于票务查询类意图，提取关键实体（城市、日期等）保存到记忆中
            # 这样后续对话可以引用这些实体（多轮对话场景）
            # extract_entities 内部已自动持久化到数据库
            if intent in ["flight", "train", "concert", "car_rental", "tour_group", "insurance"]:
                self.memory.extract_entities(intent, query_str)
                self.memory.update_task_context({"type": intent, "query": query_str})

            # 从代理网络中获取对应的 agent 实例
            # agent_network -- 服务端的管理类 ，agent--- A2AClient
            agent = self.agent_network.get_agent(agent_name)
            if agent is None:
                # agent 未注册或不可用时，返回友好提示
                logger.warning(f"未找到代理：{agent_name}")
                return f"抱歉，{agent_name} 暂时不可用，请稍后重试。"

            # 构建发送给 agent 的消息：对话历史 + 当前问题（纯文本，避免 JSON 转义干扰模型）
            agent_input = self._build_agent_input(query_str)
            msg = Message(content=TextContent(text=agent_input), role=MessageRole.USER)
            task = Task(id="task-" + str(uuid.uuid4()), message=msg.to_dict())

            # 通过 A2A 协议异步发送任务给子代理
            # send_task_async 本身是协程（内部把阻塞 HTTP 请求丢到线程池），直接 await 即可
            try:
                raw_response = await asyncio.wait_for(
                    agent.send_task_async(task), timeout=AGENT_TIMEOUT
                )
                logger.info(f"{agent_name} 原始响应: {raw_response}")
                agent_result = self._extract_task_text(raw_response)
            except asyncio.TimeoutError:
                logger.error(f"{agent_name} 调用超时（>{AGENT_TIMEOUT}s）")
                return f"{agent_name} 响应超时，请稍后重试。"
            except Exception as e:
                # agent 服务不可用（如网络不通、服务崩溃），返回友好错误提示
                logger.error(f"{agent_name} 调用异常: {str(e)}")
                return f"{agent_name} 服务暂时不可用：{str(e)}"

            # 根据代理类型，使用对应的总结 prompt 处理结果
            if agent_name == "WeatherQueryAssistant":
                chain = SmartVoyagePrompts.summarize_weather_prompt() | self.llm
                return chain.invoke({"query": query_str, "raw_response": agent_result}).content.strip()
            elif agent_name == "TicketQueryAssistant":
                chain = SmartVoyagePrompts.summarize_ticket_prompt() | self.llm
                return chain.invoke({"query": query_str, "raw_response": agent_result}).content.strip()
            elif agent_name == "TripAssistant":
                chain = SmartVoyagePrompts.summarize_ticket_prompt() | self.llm
                return chain.invoke({"query": query_str, "raw_response": agent_result}).content.strip()
            else:
                # 其他代理直接返回原始结果
                return agent_result

        # ========== 情况3：未识别的意图 ===========
        else:
            logger.warning(f"意图 {intent} 没有对应的代理，返回兜底回复")
            return (
                "抱歉，这个需求我暂时还处理不了。"
                "我可以帮您查询天气、机票/火车票/演唱会票、租车、旅游团、旅行保险，也可以做景点与路线推荐。"
            )

    @staticmethod
    def _extract_task_text(raw_response) -> str:
        """
        从 A2A 返回的 Task 中提取文本结果

        三种情况：
        1. COMPLETED + artifacts → 取 artifacts[0].parts[0].text
        2. INPUT_REQUIRED / FAILED → 取 status.message.content.text（子代理的追问或错误说明）
        3. 都没有 → 返回通用失败提示
        """
        try:
            if raw_response.status.state == 'completed' and raw_response.artifacts:
                return raw_response.artifacts[0]['parts'][0]['text']
        except (AttributeError, KeyError, IndexError, TypeError) as e:
            logger.warning(f"解析 A2A artifacts 失败: {e}")

        status_message = getattr(raw_response.status, "message", None)
        if status_message:
            if isinstance(status_message, dict):
                content = status_message.get("content", {})
                if isinstance(content, dict) and content.get("text"):
                    return content["text"]
            return str(status_message)

        return "查询失败：子代理未返回有效结果，请稍后重试或补充更明确的条件。"

    async def execute_step(self, step: dict, user_queries: dict) -> str:
        """
        执行单个计划步骤（供 ReAct 循环调用）

        这个方法负责将规划中的单个步骤转化为实际的执行：
        1. 从步骤中提取意图和查询内容
        2. 调用 _call_agent_intent 执行实际的查询

        参数：
            step (dict): 计划中的单个步骤，格式如：
                {"step": 1, "action": "查询天气", "intent": "weather", "depends_on": 0}
            user_queries (dict): 改写后的查询字典

        返回值：
            str: 该步骤的执行结果
        """
        intent = step.get("intent", "")
        # 优先从 user_queries 中获取改写后的查询，缺失时回退到用户原始输入
        query_str = self._resolve_query(intent, user_queries)
        logger.info(f"执行步骤：{step.get('action', '')}，意图：{intent}")

        # 委托给统一的 agent 调用方法
        return await self._call_agent_intent(intent, query_str)

    @staticmethod
    def _group_steps_by_dependency(steps: list) -> "OrderedDict[int, list]":
        """
        按 depends_on 把步骤分组，组内并行、组间串行

        必须按 depends_on 升序执行：大模型给出的步骤顺序不一定严格有序
        （例如 step1 依赖 step2 时先输出了 step1），按原始顺序直接分组会跑错。

        示例：
            steps = [{"step":1,"depends_on":0}, {"step":2,"depends_on":1}]
            → {0: [step1], 1: [step2]}
        """
        from collections import OrderedDict
        dep_groups = OrderedDict()
        for step in steps:
            try:
                dep = int(step.get("depends_on", 0) or 0)
            except (TypeError, ValueError):
                dep = 0
            dep_groups.setdefault(dep, []).append(step)
        return OrderedDict(sorted(dep_groups.items(), key=lambda item: item[0]))

    async def react_loop(self, steps: list, user_queries: dict) -> str:
        """
        ReAct 循环：按规划步骤逐步执行，直接行动（Action），跳过 Thought 推理

        执行流程：
        1. 按依赖关系分组步骤
        2. 无依赖的步骤并行执行
        3. 记录每步结果（Observation）
        4. 最终汇总生成连贯回复

        优化：省略 Thought LLM 调用（plan 已确定动作，Thought 无额外决策价值），
        省去每步 1 次 LLM 调用，多步骤场景下显著减少响应时间。

        参数：
            steps (list): 计划步骤列表，如：
                [{"step": 1, "action": "...", "intent": "flight", "depends_on": 0},
                 {"step": 2, "action": "...", "intent": "weather", "depends_on": 0},
                 {"step": 3, "action": "...", "intent": "weather", "depends_on": 1},
                 {"step": 4, "action": "...", "intent": "weather", "depends_on":2}]
            user_queries (dict): 改写后的查询字典

        返回值：
            str: 综合所有步骤结果的最终回复
        """
        step_results = await self._run_steps(steps, user_queries)
        observations = [item["result"] for item in step_results]

        # ========== 所有步骤完成后的最终汇总 ==========
        if len(step_results) > 1:
            # 多个步骤：使用专门的汇总 prompt，将各步骤结果整合成一条连贯回复
            summary_chain = SmartVoyagePrompts.react_summary_prompt() | self.llm
            all_obs = "\n".join([f"步骤{s['step']} ({s['description']}): {s['result']}" for s in step_results])
            final_response = summary_chain.invoke({
                "query": self.messages[-1]["content"] if self.messages else "",
                "all_observations": all_obs
            }).content.strip()
        else:
            # 只有一个步骤：直接使用该步骤的结果
            final_response = observations[0] if observations else "暂无结果"

        return final_response

    async def _run_steps(self, steps: list, user_queries: dict) -> list:
        """
        按依赖关系执行所有计划步骤（react_loop 与 _react_loop_stream 共用）

        执行规则：
        1. 按 depends_on 升序分组（组间串行）
        2. 同组内步骤无依赖关系，用 asyncio.gather 并行执行
        3. 单个步骤失败不影响其它步骤，异常被转成"执行失败：..."文本继续汇总

        返回值：
            list: [{"step": 1, "description": "...", "result": "..."}, ...]
        """
        step_results = []

        for dep_key, group_steps in self._group_steps_by_dependency(steps).items():
            if len(group_steps) > 1:
                logger.info(f"并行执行 {len(group_steps)} 个无依赖步骤")
                tasks = [self.execute_step(s, user_queries) for s in group_steps]
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for step, result in zip(group_steps, results):
                    step_num = step.get("step", 0)
                    step_desc = step.get("description") or step.get("action", "")
                    if isinstance(result, Exception):
                        logger.error(f"ReAct 步骤 {step_num} 执行异常: {result}")
                        result = f"执行失败：{result}"
                    step_results.append({"step": step_num, "description": step_desc, "result": result})
                    logger.info(f"ReAct 步骤 {step_num} 结果: {str(result)[:100]}...")
            else:
                # 单步骤，直接执行
                step = group_steps[0]
                step_num = step.get("step", 0)
                step_desc = step.get("description") or step.get("action", "")
                try:
                    result = await self.execute_step(step, user_queries)
                except Exception as e:
                    # 单步失败不应该让整个 ReAct 循环崩掉
                    logger.error(f"ReAct 步骤 {step_num} 执行异常: {e}")
                    result = f"执行失败：{e}"
                step_results.append({"step": step_num, "description": step_desc, "result": result})
                logger.info(f"ReAct 步骤 {step_num} 结果: {str(result)[:100]}...")

        return step_results

    async def chat(self, user_input: str) -> str:
        """
        处理用户输入的主方法 —— 整个对话流程的入口

        完整流程：
        1. 记录用户消息到记忆中
        2. 意图识别：判断用户想做什么
        3. 处理特殊情况（超出范围 / 需要追问）
        4. 任务规划：判断是简单任务还是复杂任务
        5. 执行：简单任务直接执行，复杂任务进入 ReAct 循环
        6. 记录回复到记忆中
        7. 返回最终回复

        参数：
            user_input (str): 用户的输入内容

        返回值：
            str: 助手的回复内容

        使用示例：
            service = ChatService()
            response = await service.chat("北京明天天气怎么样？")
        """
        # 将用户消息保存到记忆中（短期记忆、对话历史等）
        self.memory.add_message("user", user_input)
        self.messages.append({"role": "user", "content": user_input})
        self._trim_messages()
        self.conversation_history += f"\nUser: {user_input}"

        try:
            # ========== 步骤1：意图识别 ==========
            intents, user_queries, follow_up_message = self.intent_agent(user_input)

            # ========== 步骤2：处理特殊情况 ==========
            if "out_of_scope" in intents:
                # 用户输入超出系统能力范围，返回追问消息（模型没给追问时用默认话术兜底）
                response = follow_up_message or self._out_of_scope_reply()
            elif not intents:
                # 意图识别两次都失败或返回空列表：给一个可读的兜底，而不是空字符串
                response = follow_up_message or self._out_of_scope_reply()
            else:
                # ========== 步骤3：任务规划 ==========
                # 启发式判断：单意图或独立多意图跳过 planning_agent，省去1次LLM调用
                if self._should_skip_planning(intents):
                    plan = {"need_plan": False, "reason": "启发式判断：任务简单，可直接执行", "steps": []}
                    logger.info(f"跳过规划: {plan['reason']}")
                else:
                    plan = self.planning_agent(intents, user_queries)
                need_plan = plan.get("need_plan", False)
                logger.info(f"规划结果: need_plan={need_plan}, reason={plan.get('reason', '')}")

                if need_plan:
                    # ========== 复杂任务：进入 ReAct 循环 ==========
                    # 获取计划步骤，逐步执行
                    steps = plan.get("steps", [])
                    response = await self.react_loop(steps, user_queries)
                else:
                    # ========== 简单任务：直接执行 ==========
                    # 对每个识别到的意图，直接调用对应的处理逻辑
                    responses = []    # 收集每个意图的回复
                    routed_agents = []  # 记录路由到了哪些 agent

                    for intent in intents:
                        logger.info(f"处理意图：{intent}")
                        # 获取改写后的查询内容（缺失时自动回退到用户原始输入）
                        query_str = self._resolve_query(intent, user_queries)
                        # 统一调用 agent 处理
                        result = await self._call_agent_intent(intent, query_str)
                        responses.append(result)
                        # 记录路由到的 agent（景点推荐不走 agent，不记录）
                        if intent != "attraction" and conf.intent.get(intent):
                            routed_agents.append(conf.intent[intent])

                    # 将多个意图的回复用空行拼接成最终回复
                    response = "\n\n".join(responses)
                    if routed_agents:
                        logger.info(f"路由到代理：{routed_agents}")

                # 需要用户补充信息时，把追问追加在执行结果后面，而不是丢弃已完成的查询
                # 但如果回复本身已经在反问用户（结尾是问号），就不再重复追加，避免同一句话问两遍
                if self._should_append_followup(response, follow_up_message):
                    logger.info(f"在结果后追加追问: {follow_up_message}")
                    response = (response + "\n\n" + follow_up_message) if response else follow_up_message

            # 将助手回复也保存到记忆中
            self.memory.add_message("assistant", response)
            self.conversation_history += f"\nAssistant: {response}"
            self.messages.append({"role": "assistant", "content": response})
            self._trim_messages()
            return response

        except Exception as e:
            # 捕获所有异常（网络错误、服务不可用等）
            # 用户侧只看到友好提示，具体堆栈写日志，避免把 INVALID_PROMPT_INPUT 之类的内部信息暴露到界面
            logger.error(f"处理异常: {type(e).__name__}: {e}", exc_info=True)
            error_message = "抱歉，这次查询出了点问题，请稍后再试一次。"
            self.memory.add_message("assistant", error_message)
            self.messages.append({"role": "assistant", "content": error_message})
            self._trim_messages()
            return error_message

    @staticmethod
    def _out_of_scope_reply() -> str:
        """超出能力范围时的默认回复（模型没给 follow_up_message 时使用）"""
        return (
            "我可以帮您查询天气、机票/火车票/演唱会票、租车、旅游团、旅行保险，"
            "也可以做景点与路线推荐。请问您想了解哪方面？"
        )

    @staticmethod
    def _should_append_followup(response: str, follow_up_message: str) -> bool:
        """
        判断是否要把模型的追问追加到回复末尾

        跳过的情况：
        1. 没有追问
        2. 追问已经包含在回复里（子代理/汇总模型自己问过同样的内容）
        3. 回复本身就是以问句结尾（已经在向用户提问了，再追加就是重复追问）
        """
        if not follow_up_message:
            return False
        if not response:
            return True
        if follow_up_message.strip() in response:
            return False
        return not response.rstrip().endswith(("？", "?"))

    def _trim_messages(self):
        """
        限制 messages 长度

        注意：memory.short_term_messages 已有 10 条上限，但 self.messages 原本无限增长，
        长时间运行会持续占用内存，也会让后续可能的上下文拼接越来越慢。
        """
        if len(self.messages) > 20:
            self.messages = self.messages[-20:]

    def get_agent_cards(self) -> list:
        """
        获取所有代理的卡片信息

        Agent Card 是 A2A 协议中描述一个 agent 能力的方式，
        包含：名称、技能列表、描述、地址、状态等。

        返回值：
            list: 代理卡片列表，每个卡片格式为：
                {
                    "name": "WeatherQueryAssistant",
                    "skills": ["天气查询: 根据城市查询天气"],
                    "description": "天气查询助手",
                    "url": "http://localhost:5005",
                    "status": "在线"
                }

        实现说明：
            python_a2a 的 AgentNetwork.get_agent_card() 只会读 A2AClient 初始化时缓存下来的卡片，
            取不到时返回 None（表现为 description="Agent card not available"、skills=[]）。
            这里改为主动请求子代理的 /a2a/agent.json，并对结果做 5 分钟缓存：
            前端每次刷新都会调用该接口，不能每次都发 3 个 HTTP 请求。
        """
        # 命中缓存直接返回（5 分钟内不重复请求）
        if self._agent_card_cache and time.time() - self._agent_card_cache_time < 300:
            return self._agent_card_cache

        cards = []
        for agent_name, agent_url in self.agent_urls.items():
            cards.append(self._fetch_single_card(agent_name, agent_url))

        # 只要有一张卡片拿到了真实信息，就缓存（全失败说明服务没起，下次重试）
        if any(card["skills"] for card in cards):
            self._agent_card_cache = cards
            self._agent_card_cache_time = time.time()
        return cards

    def _fetch_single_card(self, agent_name: str, agent_url: str) -> dict:
        """请求单个子代理的 AgentCard，失败时返回带兜底描述 + 离线状态的卡片"""
        headers = {"Accept": "application/json"}
        for path in ("/a2a/agent.json", "/agent.json", "/.well-known/agent.json"):
            try:
                resp = requests.get(agent_url + path, headers=headers, timeout=2)
                if not resp.ok:
                    continue
                data = resp.json()
                if not isinstance(data, dict) or "name" not in data:
                    continue

                skills = []
                for skill in data.get("skills", []) or []:
                    if isinstance(skill, dict):
                        name = skill.get("name", "")
                        desc = skill.get("description", "")
                        skills.append(f"{name}: {desc}".strip(": ").strip() if name or desc else "")
                    elif isinstance(skill, str):
                        skills.append(skill)
                return {
                    "name": data.get("name", agent_name),
                    "skills": [s for s in skills if s],
                    "description": data.get("description", ""),
                    "url": agent_url,
                    "status": "在线",
                }
            except Exception as e:
                logger.debug(f"获取 {agent_name} 卡片失败（{path}）: {e}")

        logger.warning(f"无法获取 {agent_name} 的 AgentCard，返回兜底卡片")
        return {
            "name": agent_name,
            "skills": [],
            "description": "未获取到代理卡片信息（请确认子代理是否已启动）",
            "url": agent_url,
            "status": "离线",
        }

    def get_memory_state(self) -> dict:
        """
        获取当前记忆状态的摘要信息（用于调试和展示）

        返回值：
            dict: 包含以下信息：
                - short_term_messages: 最近5条对话消息
                - user_profile: 用户偏好
                - current_task: 当前任务上下文
                - entity_history: 最近5条实体记录
        """
        return {
            "short_term_messages": [
                {"role": "用户" if m["role"] == "user" else "助手", "content": m["content"], "timestamp": m["timestamp"]}
                for m in self.memory.short_term_messages[-5:]
            ],
            "user_profile": self.memory.user_profile,
            "current_task": self.memory.current_task,
            "entity_history": self.memory.entity_history[-5:]
        }

    def clear_memory(self):
        """
        清空所有记忆（短期记忆、用户偏好、任务上下文等）

        用户输入 'clear' 命令时调用，用于重置对话状态。
        memory.clear() 内部会自动清理数据库中的持久化数据。
        """
        self.memory.clear()
        self.messages.clear()
        self.conversation_history = ""

    async def chat_stream(self, user_input: str):
        """
        流式处理用户输入的主方法 —— 与普通 chat 方法流程相同，但最终回复通过 yield 逐字返回

        完整流程：
        1. 记录用户消息到记忆中
        2. 意图识别：判断用户想做什么
        3. 处理特殊情况（超出范围 / 需要追问）
        4. 任务规划：判断是简单任务还是复杂任务
        5. 执行：简单任务直接执行，复杂任务进入 ReAct 循环
        6. 最终回复通过 yield 逐字返回

        参数：
            user_input (str): 用户的输入内容

        Yields：
            str: 助手回复的文本片段
        """
        self.memory.add_message("user", user_input)
        self.messages.append({"role": "user", "content": user_input})
        self._trim_messages()
        self.conversation_history += f"\nUser: {user_input}"

        try:
            intents, user_queries, follow_up_message = self.intent_agent(user_input)

            if "out_of_scope" in intents:
                response = follow_up_message or self._out_of_scope_reply()
                yield response
            elif not intents:
                response = follow_up_message or self._out_of_scope_reply()
                yield response
            else:
                if self._should_skip_planning(intents):
                    plan = {"need_plan": False, "reason": "启发式判断：任务简单，可直接执行", "steps": []}
                    logger.info(f"跳过规划(stream): {plan['reason']}")
                else:
                    plan = self.planning_agent(intents, user_queries)
                need_plan = plan.get("need_plan", False)
                logger.info(f"规划结果: need_plan={need_plan}, reason={plan.get('reason', '')}")

                if need_plan:
                    steps = plan.get("steps", [])
                    parts = []
                    async for chunk in self._react_loop_stream(steps, user_queries):
                        parts.append(chunk)
                        yield chunk
                    response = "".join(parts)
                else:
                    responses = []
                    for index, intent in enumerate(intents):
                        logger.info(f"处理意图：{intent}")
                        query_str = self._resolve_query(intent, user_queries)
                        parts = []
                        need_separator = index > 0
                        async for chunk in self._call_agent_intent_stream(intent, query_str):
                            # 多意图之间补空行，但只在这一段真的有输出时才补，避免出现孤立的空行
                            if need_separator:
                                yield "\n\n"
                                need_separator = False
                            parts.append(chunk)
                            yield chunk
                        responses.append("".join(parts))

                    response = "\n\n".join(responses)

                # 模型认为还需要用户补充信息时，把追问追加在执行结果后面
                # （之前直接 return 追问，会把已经能执行的意图全部丢掉）
                if self._should_append_followup(response, follow_up_message):
                    logger.info(f"在结果后追加追问: {follow_up_message}")
                    suffix = ("\n\n" if response else "") + follow_up_message
                    response += suffix
                    yield suffix

            self.memory.add_message("assistant", response)
            self.conversation_history += f"\nAssistant: {response}"
            self.messages.append({"role": "assistant", "content": response})
            self._trim_messages()

        except Exception as e:
            # 统一兜底：日志留全量堆栈，用户侧只给友好提示
            logger.error(f"处理异常: {type(e).__name__}: {e}", exc_info=True)
            error_message = "抱歉，这次查询出了点问题，请稍后再试一次。"
            self.memory.add_message("assistant", error_message)
            self.messages.append({"role": "assistant", "content": error_message})
            self._trim_messages()
            yield error_message

    async def _call_agent_intent_stream(self, intent: str, query_str: str):
        """
        流式版本的 _call_agent_intent，仅在生成最终回复时使用流式输出
        调用方需要自行收集 yield 的片段拼接为完整回复

        注意：这里必须与非流式版本保持"输入变量一致"，
        之前 attraction 分支只传 query、没传 weather_info，导致
        ChatPromptTemplate 直接抛 missing variables 异常（景点类问题必崩）。
        """
        agent_name = conf.intent.get(intent)

        # ========== 情况1：景点推荐（主服务直接用 LLM 生成，先补天气上下文） ==========
        if intent == "attraction":
            chain = SmartVoyagePrompts.attraction_prompt() | self.llm
            weather_info = await self._fetch_weather_for_attraction(query_str)
            try:
                async for chunk in chain.astream({"query": query_str, "weather_info": weather_info}):
                    if hasattr(chunk, "content") and chunk.content:
                        yield chunk.content
            except Exception as e:
                # 景点推荐失败不影响整轮对话，给出可读的降级回复
                logger.error(f"景点推荐生成失败: {e}")
                yield f"抱歉，景点推荐生成失败：{e}"

        elif agent_name:
            if intent in ["flight", "train", "concert", "car_rental", "tour_group", "insurance"]:
                self.memory.extract_entities(intent, query_str)
                self.memory.update_task_context({"type": intent, "query": query_str})

            agent = self.agent_network.get_agent(agent_name)
            if agent is None:
                logger.warning(f"未找到代理：{agent_name}")
                yield f"抱歉，{agent_name} 暂时不可用，请稍后重试。"
            else:
                # 与非流式版本共用同一套输入构造逻辑（历史去重 + 当前问题）
                agent_input = self._build_agent_input(query_str)
                msg = Message(content=TextContent(text=agent_input), role=MessageRole.USER)
                task = Task(id="task-" + str(uuid.uuid4()), message=msg.to_dict())

                try:
                    raw_response = await asyncio.wait_for(
                        agent.send_task_async(task), timeout=AGENT_TIMEOUT
                    )
                    logger.info(f"{agent_name} 原始响应: {raw_response}")
                    agent_result = self._extract_task_text(raw_response)
                except asyncio.TimeoutError:
                    logger.error(f"{agent_name} 调用超时（>{AGENT_TIMEOUT}s）")
                    agent_result = f"{agent_name} 响应超时，请稍后重试。"
                except Exception as e:
                    logger.error(f"{agent_name} 调用异常: {str(e)}")
                    agent_result = f"{agent_name} 服务暂时不可用：{str(e)}"

                if agent_name == "WeatherQueryAssistant":
                    chain = SmartVoyagePrompts.summarize_weather_prompt() | self.llm
                elif agent_name in ("TicketQueryAssistant", "TicketAssistant", "TripAssistant"):
                    chain = SmartVoyagePrompts.summarize_ticket_prompt() | self.llm
                else:
                    yield agent_result
                    return

                async for chunk in chain.astream({"query": query_str, "raw_response": agent_result}):
                    if hasattr(chunk, "content") and chunk.content:
                        yield chunk.content

        else:
            logger.warning(f"意图 {intent} 没有对应的代理，返回兜底回复")
            yield (
                "抱歉，这个需求我暂时还处理不了。"
                "我可以帮您查询天气、机票/火车票/演唱会票、租车、旅游团、旅行保险，也可以做景点与路线推荐。"
            )

    async def _react_loop_stream(self, steps: list, user_queries: dict):
        """
        流式版本的 ReAct 循环，直接行动（跳过 Thought 推理），最终汇总时流式输出

        优化：与 react_loop 一致，省略 Thought LLM 调用，减少每步 1 次 LLM 请求。
        调用方需要自行收集 yield 的片段拼接为完整回复。
        """
        step_results = await self._run_steps(steps, user_queries)

        if len(step_results) > 1:
            summary_chain = SmartVoyagePrompts.react_summary_prompt() | self.llm
            all_obs = "\n".join([f"步骤{s['step']} ({s['description']}): {s['result']}" for s in step_results])
            async for chunk in summary_chain.astream({
                "query": self.messages[-1]["content"] if self.messages else "",
                "all_observations": all_obs
            }):
                yield chunk.content if hasattr(chunk, 'content') else str(chunk)
        else:
            yield observations[0] if observations else "暂无结果"
