# SmartVoyage · 多智能体旅行助手

基于 **A2A（Agent-to-Agent）+ MCP（Model Context Protocol）** 构建的多智能体旅行服务。用户用一句自然语言描述需求，系统自动识别意图、拆解任务、调度对应智能体与工具，返回天气、票务、行程、景点等信息，并支持多轮上下文与个性化偏好。

> 三个智能体、十三个工具、九张业务表，一次提问可跨域并行处理。

`Python 3.12` · `FastAPI` · `LangChain` · `A2A` · `MCP` · `Qwen` · `MySQL` · `Milvus` · `SSE`

---

## 项目概览

旅行咨询的特点是**需求跨度大、信息源分散**：查天气要接第三方 API，查票要查业务库，推荐旅游团要语义匹配，还要支持边聊边改需求。

传统做法是写一个巨型 `if-else` 把所有逻辑塞进一个服务，改一处动全身。SmartVoyage 换了个思路：

- **按业务域拆智能体**（天气 / 票务 / 行程），每个智能体通过 **A2A 协议**对外声明自己的能力（AgentCard），主服务按能力发现自动路由；
- **按数据能力拆工具**，每个智能体背后的数据访问统一封装成 **MCP 工具**，用标准化入参暴露，智能体不直接碰 SQL；
- **主服务只负责理解与编排**：意图识别、查询改写、复杂度判定、ReAct 调度、结果汇总、记忆管理。

这样新增一个业务域（比如"签证"）只需再加一个 MCP 工具和一张 AgentCard，主控逻辑不用改。

---

## 功能清单

### 对话理解与任务编排

| 能力 | 说明 |
|---|---|
| 意图识别 | 识别 11 类意图：`weather` `flight` `train` `concert` `order` `car_rental` `tour_group` `insurance` `trip_order` `attraction` `out_of_scope`，支持一次提问带多个意图 |
| 查询改写 | 结合对话历史与用户偏好，把「明天」「那边」「便宜点的团」这类简写补全为完整查询，再交给下游 |
| 复杂度判定 | 单意图直接路由；多意图且存在前后依赖时进入规划流程，避免无谓的多一次模型调用 |
| 任务规划（ReAct） | 把复杂请求拆成带 `depends_on` 的有序步骤，同层无依赖步骤并行执行，求解依赖拓扑而非固定顺序 |
| 结果汇总 | 多步骤结果整合成一段连贯回复，多意图结果按空行分隔，避免不同业务的内容粘连 |
| 追问澄清 | 信息不足时反问（如完全没提目的地），信息足够时直接执行，追问与执行结果可同时返回 |
| 边界兜底 | 超出能力范围时给出能力说明与引导，而不是报错或空回复 |

### 天气服务

- 双数据源：默认走和风天气 API 实时获取，配置 `WEATHER_SOURCE=db` 时改查本地 `weather_data` 表；
- 数据本地化：`utils/spider_weather.py` 按计划任务定时抓取预报写入 `weather_data`，`db` 模式下无需实时调用外部接口；
- 支持城市 + 日期区间查询，返回最高/最低温、昼夜天气、湿度、风向风力、降水量等结构化字段；
- 景点推荐前会先查目的地天气，让推荐结果与真实天气一致，不凭空描述气候。

### 票务服务

| 类型 | 查询 | 预订 |
|---|---|---|
| 火车票 | 出发城市 / 到达城市 / 日期 / 座位类型 | 日期 + 车次 + 座位 + 张数 |
| 航班机票 | 出发城市 / 到达城市 / 日期 / 舱位 | 日期 + 航班号 + 舱位 + 张数 |
| 演唱会票 | 城市 / 日期 / 歌手 / 票档 | 日期 + 歌手 + 场馆 + 票档 + 张数 |

覆盖车次/航班号、起降时间、历时、余票、价格等字段，支持按座位类型与舱位筛选。

### 行程服务

- **租车**：取车城市 / 还车城市 / 日期 / 车型，支持异地还车；
- **旅游团**：基于 Milvus 向量检索做语义搜索（详见下文 RAG），支持城市过滤与 Top-K 召回；
- **保险**：按险种查询，支持下单；
- 三个业务都提供查询与预订两类工具。

### 景点推荐

- 意图 `attraction` 由主服务直接生成，不经过智能体；
- 生成前先抽取目的地并查询天气，推荐内容与当地实际天气匹配；
- 输出包含景点名称、特色、适合时段等可执行信息，而不是泛泛而谈。

### 记忆与个性化

| 层级 | 内容 | 生命周期 |
|---|---|---|
| 短期记忆 | 最近 10 轮对话原文 | 会话内，落库 `short_term_messages` |
| 用户偏好 | 座位偏好、舱位、预算等键值对 | 长期，落库 `user_profiles`，参与意图改写 |
| 任务实体 | 出发地 / 目的地 / 日期等关键实体 | 长期，落库 `query_history`，多轮指代时复用 |

三层记忆都会参与意图识别：说到「那边」能接上上一轮的城市，说「还是二等座」能沿用偏好。

### 前端交互

- 流式对话：SSE 逐字输出，带打字指示器；
- 智能体状态面板：实时展示三个智能体的在线状态、能力描述与技能列表；
- 记忆面板：可视查看当前偏好与实体，支持在线增删改并保存。

---

## 系统架构

### 分层架构

```mermaid
flowchart TB
    subgraph Client["客户端"]
        Web["Web 对话界面<br/>SSE 流式渲染"]
        Rest["REST API<br/>/api/chat · /api/chat/stream"]
    end

    subgraph Main["主控服务 · FastAPI :8080"]
        Intent["意图识别<br/>+ 查询改写"]
        Plan["复杂度判定<br/>+ 任务规划"]
        Exec["ReAct 执行器<br/>依赖分组 · 并行调度"]
        Memory["三层记忆<br/>短期 / 偏好 / 实体"]
        Agg["结果汇总"]
    end

    subgraph AgentLayer["A2A 智能体层 · AgentCard 能力发现"]
        WA["WeatherQueryAssistant<br/>:5005"]
        TA["TicketAssistant<br/>:5006"]
        TRA["TripAssistant<br/>:5007"]
    end

    subgraph ToolLayer["MCP 工具层 · 13 个工具"]
        WT["天气工具 :8002"]
        TT["票务工具 :8001"]
        TRT["行程工具 :8003"]
    end

    subgraph Data["数据层"]
        MySQL[("MySQL<br/>9 张业务表")]
        Milvus[("Milvus<br/>旅游团向量库")]
        QW["和风天气 API"]
    end

    Web --> Rest
    Rest --> Intent
    Intent --> Plan
    Intent --> Memory
    Plan --> Exec
    Exec --> Agg
    Exec --> WA
    Exec --> TA
    Exec --> TRA
    WA --> WT
    TA --> TT
    TRA --> TRT
    WT --> MySQL
    WT --> QW
    TT --> MySQL
    TRT --> MySQL
    TRT --> Milvus
    Agg --> Rest
```

各层职责与解耦点：

| 层 | 职责 | 解耦方式 |
|---|---|---|
| 主控服务 | 理解需求、编排流程、管理记忆、组织输出 | 不关心业务细节，只调度能力 |
| 智能体层 | 领域决策：选哪个工具、参数怎么填、结果怎么组织 | 能力通过 AgentCard 声明，主服务按卡片路由 |
| 工具层 | 数据访问：SQL、向量检索、外部 API | 标准化入参，智能体不写 SQL |
| 数据层 | 业务数据、向量、外部数据源 | 可替换，不影响上层协议 |

### 请求处理时序

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant M as 主控服务
    participant I as 意图识别
    participant P as 任务规划
    participant A as A2A 智能体
    participant T as MCP 工具
    participant D as 数据层

    U->>M: "明天从北京去上海，查高铁和天气，再推荐两个景点"
    M->>I: 对话历史 + 用户偏好 + 当前问题
    I-->>M: intents + 改写后的 user_queries
    M->>P: 判断复杂度
    alt 多意图 / 存在依赖
        P-->>M: steps + depends_on
        M->>A: 按依赖分组调度，组内并行
    else 单意图
        M->>A: 直接路由到对应智能体
    end
    A->>T: 调用工具（city / date / 类型）
    T->>D: SQL · 向量检索 · 外部 API
    D-->>T: 结构化结果
    T-->>A: 工具返回
    A-->>M: 成文结果
    M->>M: 多步骤结果汇总
    M-->>U: SSE 流式逐字返回
```

### 智能体与工具矩阵

| 智能体（A2A） | 端口 | 承载意图 | MCP 工具 | 工具数 |
|---|---|---|---|---|
| `WeatherQueryAssistant` | 5005 | `weather` | `query_weather` | 1 |
| `TicketAssistant` | 5006 | `flight` `train` `concert` `order` | `query_train` `query_flight` `query_concert` `order_train` `order_flight` `order_concert` | 6 |
| `TripAssistant` | 5007 | `car_rental` `tour_group` `insurance` `trip_order` | `query_car_rental` `query_tour_group` `query_insurance` `order_car_rental` `order_tour_group` `order_insurance` | 6 |

---

## 核心技术实现

### 1. 意图识别与查询改写

一次识别同时产出三样东西：意图列表、**改写后的查询**、追问消息。

改写是这里最关键的一步。用户真实提问往往不完整：

```
用户：我想去成都看雪山
用户：有没有便宜的团          ← 没说城市，没说类型
```

改写后交给下游的是「成都出发看雪山的便宜旅游团」，下游智能体拿到的是完整指令，而不是原始碎片。历史里已有的信息（城市、日期、偏好）会被自动补进查询，因此**追问只在真的缺信息时才发生**。

识别结果做白名单校验，收到未定义意图时按边界情况处理；`user_queries` 缺键时回退到用户原话，不让空值流到下游。

### 2. 复杂度判定与 ReAct 规划

不是所有多意图都值得走规划。系统先用启发式规则判断：

- 单意图 → 直接执行；
- 多意图但全部是独立查询（天气、票务、景点等互不依赖）→ 直接并行执行；
- 存在顺序依赖（如「先订票再查天气」「按查询结果决定下一步」）→ 进入规划。

规划产出带 `depends_on` 的步骤表：

```json
{
  "need_plan": true,
  "steps": [
    {"step": 1, "intent": "train",     "action": "查询北京到上海高铁", "depends_on": 0},
    {"step": 2, "intent": "weather",   "action": "查询上海天气",       "depends_on": 0},
    {"step": 3, "intent": "attraction","action": "推荐上海景点",       "depends_on": 1}
  ]
}
```

执行器把步骤按 `depends_on` 分组，**同组并行、跨组串行**，天然形成依赖拓扑。步骤级异常不会中断整个流程，失败信息会作为该步结果参与最终汇总。

### 3. A2A：智能体标准化协作

每个智能体启动时注册一张 `AgentCard`：

```python
AgentCard(
    name="TicketAssistant",
    description="基于 LangChain 提供票务查询和预定服务的统一助手",
    url="http://localhost:5006",
    capabilities={"streaming": True, "memory": True},
    skills=[
        AgentSkill(name="query train tickets",  description="查询火车票信息", examples=["北京到上海的高铁 2025-10-28"]),
        AgentSkill(name="query flight tickets", description="查询航班机票信息", examples=["上海到北京的机票 10月28日"]),
        # ...
    ]
)
```

主服务通过 `/a2a/agent.json` 拉取卡片，获得名称、描述、技能与示例，既用于路由，也直接渲染到前端的状态面板。**能力是自描述的**，新增智能体不需要在主服务里硬编码。

### 4. MCP：工具即服务

所有数据访问统一封装为 MCP 工具，智能体通过 `langchain-mcp-adapters` 把工具挂到 LangChain Agent 上。工具入参是明确的结构化字段而非自然语言：

```python
@mcp.tool()
def query_train(departure_city: str, arrival_city: str, date: str, seat_type: str = None) -> str:
    """查询火车票信息"""
```

这样做的好处是**边界清晰**：模型只负责把自然语言映射到结构化参数，SQL 拼接、参数化查询、日期编码、异常兜底都在工具内部完成，且对三个智能体保持一致。

### 5. RAG：旅游团语义检索

旅游团的卖点描述是自然语言（"雪山""亲子""小众"），关键词匹配命中率低。这里用向量检索：

1. 旅游团文本经 DashScope `text-embedding-v3` 编码为 1024 维向量，写入 Milvus 集合 `tour_groups`；
2. 用户 query 实时编码，以 `COSINE` 距离召回 Top-K（默认 5）；
3. 支持 `city` 标量过滤，把语义相似度和地域约束结合起来；
4. 返回字段包含团名、天数、价格、余位、评分、出发日期、亮点等，直接可供模型组织成推荐话术。

所以「想看雪山的地方」这类没有明确关键词的提问也能召回匹配的团。

### 6. 三层记忆

```mermaid
flowchart LR
    Q["用户输入"] --> ST["短期记忆<br/>最近 10 轮"]
    Q --> PF["用户偏好<br/>座位 / 舱位 / 预算"]
    Q --> EN["任务实体<br/>出发地 / 目的地 / 日期"]
    ST --> RE["意图识别<br/>+ 查询改写"]
    PF --> RE
    EN --> RE
    ST <--> DB1[("short_term_messages")]
    PF <--> DB2[("user_profiles")]
    EN <--> DB3[("query_history")]
```

记忆读写都走「内存 ↔ MySQL」双向同步：进程内保留热数据，落库保证重启不丢。偏好和实体在意图识别阶段就参与改写，因此个性化不需要用户重复声明。

### 7. 流式输出

主服务通过 `StreamingResponse` 输出 SSE，逐块推送 `{"chunk": "..."}` 直到 `[DONE]`。前端用 `ReadableStream` 增量解析并逐字渲染，长回复不必等生成完才显示。

### 8. 追问机制

智能体回复会被统一解析，识别「需要用户补充信息」的情况：优先识别约定的追问标记，再用启发式规则兜底（排除已成功查询、已预订等正常结果）。命中追问时，**已有的查询结果照常返回，追问追加在末尾**，而不是用一个反问把已经查到的信息覆盖掉。

---

## 技术栈

| 分层 | 技术 | 版本 | 用途 |
|---|---|---|---|
| 运行时 | Python | 3.12 | — |
| Web 服务 | FastAPI + Uvicorn | 0.116 / 0.35 | REST 接口、SSE 流式、静态页面 |
| 编排 | LangChain | 1.3 | Prompt 模板、链式调用、Agent 执行 |
| 模型接入 | langchain-openai | 0.3 | 以 OpenAI 兼容协议接入 DashScope |
| 大模型 | Qwen（`qwen3.7-plus`） | — | 意图识别、规划、生成、汇总 |
| 智能体协议 | python-a2a | 0.5.4 | AgentCard 注册、任务下发、能力发现 |
| 工具协议 | MCP + langchain-mcp-adapters | 1.18 / 0.1 | 工具服务化与挂载 |
| 关系库 | MySQL | 8 | 业务数据 + 记忆持久化（9 张表） |
| 向量库 | Milvus + pymilvus | 2.6 | 旅游团语义检索 |
| 嵌入模型 | DashScope `text-embedding-v3` | 1024 维 | 文本向量化 |
| 外部数据 | 和风天气 API | — | 实时天气 |
| 前端 | 原生 HTML/CSS/JS | — | 流式对话、状态面板、记忆面板 |

---

## 运行效果

### 对话示例

**跨域多意图（规划 + 并行执行）**

```
用户：明天从北京去上海，查高铁和天气，再推荐两个景点

助手：【高铁】明天北京→上海可选 G101（07:00-11:29）、G103（09:00-13:29）、
      G105（11:00-15:29），二等座 553 元，均有余票。
      【天气】上海明天多云，18-24℃，东南风 2 级。
      【景点】推荐外滩与豫园：外滩适合傍晚看江景与万国建筑；
      豫园适合上午游园，明天无雨，两处都适合步行。
```

**景点推荐结合实时天气**

```
用户：厦门有什么文化气息浓厚的景点推荐

助手：推荐您在厦门走一条文化路线。明天厦门多云、无降水，适合户外：
      1. 鼓浪屿——万国建筑博览，建议上午登岛避开人流；
      2. 南普陀寺——闽南佛教建筑，与厦大一墙之隔；
      3. 集美学村——嘉庚建筑群，傍晚光线最好。
```

**多轮指代（记忆生效）**

```
用户：我想去成都玩
助手：成都适合 3-4 天，可安排市区文化线 + 周边山水线……
用户：那边有什么必去的景点
助手：成都必去：武侯祠、杜甫草堂、宽窄巷子……（沿用上一轮的成都与已查天气）
```

**超出能力范围（边界兜底）**

```
用户：帮我写一首关于春天的诗
助手：我可以帮您查询天气、机票/火车票/演唱会票、租车、旅游团、旅行保险，
      也可以做景点与路线推荐。请问您想了解哪方面？
```

### 端到端测试

`tests/test_main_chat.py` 对运行中的主服务发真实请求，覆盖 14 条场景、11 类意图，包含健康检查、单意图、多意图、复杂规划、多轮记忆与超范围兜底：

```bash
python smart_voyage/tests/test_main_chat.py            # 全量 14 条
python smart_voyage/tests/test_main_chat.py --quick    # 核心回归
python smart_voyage/tests/test_main_chat.py --only T03 # 单条排查
```

判定分三态，避免大模型措辞差异造成误报：`FAIL` 仅由空回复、异常话术、HTTP/连接错误触发；关键词未命中降级为 `WARN`。每条用例执行前会自动清空记忆，防止用例间串台；多轮用例则刻意保留记忆以验证上下文继承。

此外还有三个智能体级测试脚本，可直接验证 A2A 链路：

```bash
python -m smart_voyage.tests.test_weather_a2a
python -m smart_voyage.tests.test_ticket_a2a
python -m smart_voyage.tests.test_trip_a2a
```

---

## 快速开始

### 环境要求

Python 3.11 或 3.12；MySQL 8；Milvus（旅游团检索需要）；DashScope API 密钥；和风天气凭据（API 模式需要）。

### 安装

服务端使用 `from smart_voyage.xxx` 的绝对包导入，**克隆时目录名必须指定为 `smart_voyage`**，否则启动会报 `ModuleNotFoundError`。

```powershell
git clone https://github.com/kokolien/smatrTravel-Assistant.git smart_voyage
cd smart_voyage

python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

编辑 `.env`，填写 `DASHSCOPE_API_KEY`、MySQL 连接信息，以及和风天气的 `QWEATHER_API_KEY` 与 `QWEATHER_API_HOST`（后者只填主机名）。示例 MySQL 端口为 `3307`，按实际部署调整。系统环境变量优先于 `.env`。

### 初始化数据

- 在 MySQL 上执行 [建表脚本](sql/create_all_tables.sql)。**脚本会删除并重建 `travel_rag` 数据库。**
- 执行 [演示数据脚本](sql/insert_may01_data.sql) 后，按其中日期查询票务与租车数据。
- 旅游团检索：启动 Milvus，从仓库的上级目录执行 `python -m smart_voyage.sql.init_tour_group_rag`。**脚本会重建同名向量集合。**

### 启动服务

MCP 与 A2A 服务以 `smart_voyage` 包的形式启动，需要在**仓库的上级目录**（执行 `cd ..` 回到 `smart_voyage` 之外）打开终端，先起三个 MCP 服务，再起三个 A2A 智能体。

| 服务 | 启动命令 | 端口 |
|---|---|---|
| 票务 MCP | `python -m smart_voyage.mcp_server.mcp_ticket_server` | 8001 |
| 天气 MCP | `python -m smart_voyage.mcp_server.mcp_weather_server` | 8002 |
| 行程 MCP | `python -m smart_voyage.mcp_server.mcp_trip_server` | 8003 |
| 天气 A2A | `python -m smart_voyage.a2a_server.weather_server` | 5005 |
| 票务 A2A | `python -m smart_voyage.a2a_server.ticket_server` | 5006 |
| 行程 A2A | `python -m smart_voyage.a2a_server.trip_server` | 5007 |

最后另开一个终端，回到仓库根目录（`cd smart_voyage`）启动主服务：

```powershell
python api_server.py
```

访问 [对话页面](http://127.0.0.1:8080/) 或 [API 文档](http://127.0.0.1:8080/docs)。可以先试问「北京明天天气怎么样？」。

---

## 接口一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 对话页面 |
| POST | `/api/chat` | 同步对话，返回完整回复 |
| POST | `/api/chat/stream` | SSE 流式对话 |
| GET | `/api/agents` | 三个智能体的卡片信息与状态 |
| GET | `/api/memory` | 当前记忆状态（偏好 / 实体 / 短期对话） |
| POST | `/api/memory/clear` | 清空当前会话记忆 |
| POST | `/api/memory/profile` | 更新用户偏好 |
| GET | `/docs` | Swagger 接口文档 |

---

## 目录结构

```
smart_voyage/
├── api_server.py              # FastAPI 入口：对话、流式、记忆、智能体卡片
├── chat_service.py            # 主控编排：意图识别 → 规划 → ReAct 执行 → 汇总
├── main_prompts.py            # 提示词模板：意图、规划、总结、景点、ReAct
├── memory.py                  # 三层记忆：短期对话 / 偏好 / 实体，内存 ↔ MySQL
├── config.py                  # 配置加载与意图-智能体映射
├── create_logger.py           # 日志初始化
├── hefengtianqi.py            # 和风天气接口封装（地理编码 + 天气预报）
│
├── a2a_server/                # A2A 智能体层
│   ├── weather_server.py      # 天气智能体 :5005
│   ├── ticket_server.py       # 票务智能体 :5006
│   └── trip_server.py         # 行程智能体 :5007
│
├── mcp_server/                # MCP 工具层
│   ├── mcp_weather_server.py  # 天气工具 :8002
│   ├── mcp_ticket_server.py   # 票务工具 :8001
│   └── mcp_trip_server.py     # 行程工具 :8003（含 Milvus 检索）
│
├── sql/
│   ├── create_all_tables.sql  # 9 张业务表建表脚本
│   ├── insert_may01_data.sql  # 演示数据
│   └── init_tour_group_rag.py # 旅游团向量库初始化
│
├── static/index.html          # 前端：流式对话、智能体面板、记忆面板
├── tests/                     # 端到端测试与智能体测试
├── utils/                     # 追问解析、格式化、天气定时入库、工具结构转换
└── .env.example               # 环境变量模板
```

### 数据模型

`travel_rag` 库共 9 张表：

| 分类 | 表 |
|---|---|
| 业务数据 | `train_tickets` `flight_tickets` `concert_tickets` `car_rentals` `insurances` `weather_data` |
| 记忆与偏好 | `user_profiles` `query_history` `short_term_messages` |

---

## 设计取舍

**为什么让智能体再调模型，而不是主服务一次性搞定？** 领域决策（选哪个工具、参数怎么填、结果怎么组织）由领域智能体负责，主服务只做编排。换掉某个业务域的实现，主控逻辑完全不用动。

**为什么工具不直接暴露给主服务？** 智能体需要一个稳定的工具契约才能被独立替换。MCP 恰好提供了这个契约，也让工具可以被其他支持 MCP 的客户端复用。

**为什么记忆要落库？** 偏好和实体是跨会话资产。用户第二次来咨询，不应该重新问一遍「喜欢二等座还是商务座」。

---

## 说明

- 本地凭据放在 `.env`，已被 `.gitignore` 排除；仓库只保留 `.env.example`。
- 运行日志写入 `logs/app.log`，同样不入库。
- 演示数据为模拟数据，票务、租车、保险均不涉及真实交易。
