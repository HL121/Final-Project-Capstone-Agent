# ChatBI 2.0：智能归因分析与自动化报表 Agent

> 不只回答"指标是多少"，还要回答"指标为什么变了"，而且算得准、讲得清、越用越懂业务。

## Motivation

- 企业里最耗时的数据工作不是取数，而是排查指标异动：GMV 跌了，分析师要花半天到两天下钻排查。
- 现有 ChatBI（Copilot 类产品）主要解决的是"自然语言取数和出图"，问到"为什么"时，LLM 往往会编一个看似合理的原因，报告里的数字也可能和真实数据对不上。
- 只看内部数据，最多能定位到"哪个维度跌了"，无法关联发版、营销活动这些外部事件，所以回答不了"为什么"。

## 价值

| 痛点 | 我们的做法 |
|---|---|
| LLM 编造归因 | 归因由 sandbox 中的代码**计算**，LLM 只负责规划下钻路径和解释结果 |
| 报告数字不可信 | Critic 核对报告中的每个数字，使其可追溯到 SQL 查询结果或归因计算结果 |
| 只知道"哪里跌"，不知道"为什么跌" | 通过 MCP 接入发版记录、营销日历等外部事件做**事件归因** |
| 追问时要重复上下文 | Memory 记住对话和过去的分析，「那订单量呢？」「上次那个分析换成订单量」都能接上 |

## 架构

### Core Workflow（核心分析流程）

```mermaid
flowchart TD
    A[用户提问 / 自动异常检测] --> B[Planner Agent]

    B --> C[Text2SQL<br/>数据查询]
    B --> D[Attribution Engine<br/>统计归因与下钻]
    B --> E[Event MCP<br/>业务事件检索]

    C --> F[Report Generator]
    D --> F
    E --> F

    F --> G[Critic Agent]
    G --> H[可视化归因报告]
    G -. 核验失败重试 .-> B

    H ~~~ I[Evaluation Harness<br/>独立评估整个 Agent 的分析表现]
```

### 执行逻辑

1. **任务触发与规划**：用户提问后，Planner（含 Router 职责）结合 Memory 把追问补全为独立问题，再判断是取数、归因还是报表任务。
2. **数据查询与统计归因**：Planner 通过 Text2SQL 和 Metrics MCP 获取数据，调用 Attribution Engine 计算指标贡献度，并根据中间结果自主选择下一轮下钻方向。简单取数任务可跳过不必要的归因步骤。
3. **业务事件关联**：根据异常时间窗口及受影响维度，通过 Events MCP 和 GitHub MCP 并行检索相关事件，形成有证据支持的候选原因；时间吻合不等同于因果关系。
4. **报告生成与核验**：Generator 整合数据、计算结果、事件证据和图表；Critic 检查数字及结论。若缺少证据或计算有误，返回 Planner 限次重试；若只是报告表述有误，则返回 Generator 修改。重试后仍证据不足时，明确标注不确定性。
5. **结果交付与业务闭环**：输出可视化归因报告。创建 GitHub Issue 等写操作需要人工审批。每次请求的摘要写入 Memory，供后续追问使用。

**Evaluation Harness** 独立于在线分析流程，使用注入异常的 gold 数据集评估整个 Agent 的表现，不向 Agent 暴露标准答案。

## 模块说明

### Phase 2：子 Agent 分工

Query 负责取数，Attribution 负责找原因，Report 负责写成报告。Query 和 Attribution 是并列的，都通过 Metrics MCP 取数；Report 只读它们的结果，不自己取数。

**各 agent 如何使用 Metrics MCP**

| Agent | `get_metric` | `query_metric` | `run_sql` |
|---|---|---|---|
| Query Agent | 问题涉及已定义的指标时，先查口径再写 SQL | 不用 | 执行自己写的 SQL |
| Attribution Agent | 每拆一层查一次，拿到可拆的因子和允许的维度 | 取各因子、各切片的数 | 不直接用；registry 以外的数后续交给 Query Agent |
| Report Agent | 不用 | 不用 | 不用 |

Report Agent 不调用 Metrics MCP，只读 Query 和 Attribution 的输出，所以报告里不会出现新算的数字。

**Metrics MCP**（工具层，不是 agent，Query 和 Attribution 都依赖它；已实现，代码在 `MCP/metrics/`）

| 工具 | 输入 | 作用 |
|---|---|---|
| `get_metric` | `metric`（可选） | 不传：列出全部指标和一句话描述。传指标名：返回描述、公式、拆解（`decomposition`）、因子（`factors`）、SQL 模板及占位符说明、允许的维度（含 column 和 join） |
| `query_metric` | `metric, start, end, dimension=None, grain=None, filters=None` | 按 registry 拼 SQL 并执行，时间为 `[start, end)`。`dimension` 按维度切片；`filters` 按允许维度筛选（筛选与分组合计最多两个维度，值参数化、JOIN 去重）；`grain` 为 `day` 或 `week`（从 `start` 起每 7 天一段，天数须为 7 的倍数）。返回 `rows: [{date, dimension_value, value}]` |
| `run_sql` | `sql, limit=1000` | 执行一条只读 SELECT，最多返回 1000 行，超时 30 秒。返回 `columns`、`rows`、`truncated` |

用法：

```bash
python -m MCP.metrics.server                     # stdio，供 Claude Desktop 等本地工具连接
python -m MCP.metrics.query_metric               # 单独运行某个工具文件，打印示例结果
```

```python
from MCP.metrics.server import server
server.streamable_http_app()                      # HTTP，在 app.py 中挂载到 /mcp/metrics
```

- 除 `get_metric` 外，每次调用都返回 `query_id`；SQL、参数和结果记录在内存（`QUERY_LOG`）和 `logs/queries.jsonl` 中。
- 参数有误时返回 `{"error": "..."}`，说明哪里不对以及可用的取值，不会抛异常。
- 数据库只能读取 7 张表的 parquet 文件，内部额外构建只读查询可用的 `order_item_sessions` 派生映射；不能读其他文件、安装扩展或修改配置。该映射限制购买时间在商品时间前 0—180 秒，确定性一对一匹配，未匹配项保留 unknown。
- 环境变量：`METRIC_REGISTRY_PATH` 切换 registry；`METRICS_DATA_DIR` 指向存放改动过的表的目录（例如注入异常后的 `data/business-records/generated`），该目录中有的表用它的版本，没有的表用 `data/base/` 的。数据库只允许读取这些表的 parquet 文件，同一目录下的 `ground_truth.json` 等文件无法读取。文件必须是真实文件，不能是符号链接。
- 用的是 MCP Python SDK 2.x（`from mcp.server.mcpserver import MCPServer`），不是 1.x 的 `FastMCP`。
- **开发和部署时使用注入后的数据**：不设置 `METRICS_DATA_DIR` 时读的是原始数据，没有注入的异常。在 `.env` 和 Cloud Run 中设置 `METRICS_DATA_DIR=data/business-records/generated`。

**开发 agent 时的注意事项**

1. **异常检查、拆解和下钻必须使用同一组基线窗口。** Attribution 支持任意正天数窗口（历史数据须覆盖所选基线），自动选择四个等长、星期对齐且互不重叠的历史窗口，逐窗计算后取均值；用户指定等长历史周期时优先使用。详见 [Attribution 说明](agent/attribution_agent/README.md)。
2. **异常阈值不拦截归因。** 用户主动提问时，即使 anomaly score 未超过阈值也继续归因，但要在报告中写明 score，说明变化是否超出参考期的波动范围。
3. **时间范围。** 数据截止到 `2026-11-26`（不含），`end` 不能超过它；`net_gmv` 和 `return_rate` 在最后 14 天内不完整，不要用于判断异常。
4. **派生数字要能追溯。** 变化率、贡献度等由代码根据查询结果计算，并带上来源 `query_id`；LLM 不自己算数字。
5. **取值很多的维度要截取。** `brand` 等维度有上千个取值，下钻时只保留贡献最大的前几个切片，再交给 LLM。
6. **Query Agent 写 SQL 时**，参照 `get_metric` 返回的 SQL 模板、`sql_placeholders` 和维度的 join，保证口径和 `query_metric` 一致；结果 `truncated: true` 时，应改为先聚合，而不是取明细。
7. **连接方式。** 见下方"agent 如何接入 MCP"。

**Events MCP**（工具层，只有 Attribution 使用；已实现，代码在 `MCP/events/`）

| 工具 | 输入 | 作用 |
|---|---|---|
| `search_events` | `start, end, dimension=None, value=None` | 返回 `[start, end)` 内的公开业务事件。有 `end_at` 的事件只要与范围重叠就返回；`end_at` 为空的事件（发版、一次性改动）只在开始时间落在范围内时返回。传入切片（如 `dimension="browser", value="Safari"`）时，只返回 `scope` 包含该切片的事件和 `scope` 为空（影响全站）的事件 |

事件来自 `data/business-records/generated/records.json`（可用环境变量 `EVENTS_PATH` 切换），字段原样返回：

```json
{"event_id": "...", "event_type": "website_release", "title": "...", "description": "...",
 "start_at": "2025-01-20T00:00:00Z", "end_at": null, "recorded_at": "2025-01-20T00:05:00Z",
 "scope": {"browser": ["Chrome"]}, "source": "deployment_log", "source_ref": "..."}
```

- 只返回 `recorded_at` 早于数据截止日的事件。
- 启动方式与 Metrics MCP 相同：`python -m MCP.events.server`。
- Events MCP 只读取 `records.json`；`ground_truth.json`、`simulation_config.json` 等文件只用于评估，agent 无法访问。
- 大部分事件是例行变更或干扰事件，没有实际影响。Attribution 要结合下钻结果判断：时间和范围吻合只是候选原因，不等于因果。
- `event_id` 是无角色含义的稳定编号（`event_<16 位十六进制>`），`source_ref` 为 `<source>:<event_id>`。规则统一在 `MCP/events/public_records.py`：生成脚本写 `records.json` 和 Events MCP 返回结果都用它。原始编号映射只写在评估侧的 `event_id_map.json`，角色仍在 `simulation_config.json` / `ground_truth.json`。

**工具层后续待做**

| 内容 | 时间 |
|---|---|
| token 鉴权、在日志中记录调用的 agent、在 `app.py` 中挂载 HTTP 路径 | 写 `app.py` 时 |
| `get_query(query_id)`：按 `query_id` 查询记录，供 Critic 核对数字 | Phase 3 |
| GitHub MCP：用户确认后开 issue | Phase 4 |

**agent 如何接入 MCP**

agent 用 OpenAI Agents SDK 自带的 MCP client 连接 server，并用 `tool_filter` 只开放该 agent 需要的工具（对照上面的表）。开发时用 stdio：SDK 会自动启动 server 子进程。以下代码已经测试过：

```python
import os, sys
from agents import Agent
from agents.mcp import MCPServerStdio, create_static_tool_filter

def mcp_server(module, tools):
    return MCPServerStdio(
        name=module.split(".")[1],
        params={"command": sys.executable, "args": ["-m", module], "cwd": PROJECT_ROOT,
                "env": {**os.environ, "METRICS_DATA_DIR": "data/business-records/generated"}},
        tool_filter=create_static_tool_filter(allowed_tool_names=tools),
        cache_tools_list=True,
        client_session_timeout_seconds=60,   # 默认 5 秒；run_sql 最长可执行 30 秒
    )

metrics = mcp_server("MCP.metrics.server", ["get_metric", "query_metric"])
events = mcp_server("MCP.events.server", ["search_events"])

async with metrics, events:                  # 连接在 async with 内有效
    attribution_agent = Agent(
        name="attribution",
        instructions=ATTRIBUTION_PROMPT,
        model=MODEL,                         # 如 LitellmModel("vertex_ai/gemini-3.5-flash")
        mcp_servers=[metrics, events],
    )
    result = await Runner.run(attribution_agent, task)
```

- Query Agent 通过同一个 Metrics MCP 会话查口径和执行 SQL。Report Agent 接收子 Agent 的结构化结果。
- 工具结果是 JSON 文本；出错时为 `{"error": "..."}`，agent 应根据提示修改参数后重试。
- 不经过 LLM、直接测试工具时，可以调用 `await metrics.call_tool("query_metric", {...})`，或直接 import 函数，例如 `from MCP.metrics.query_metric import query_metric`。
- 部署时改用 `MCPServerStreamableHttp` 连接 `app.py` 中挂载的 HTTP 路径，工具和参数不变。

**1. Query Agent：回答临时取数问题**

- **负责**：需要临时 SQL 的问题，比如“上周卖得最好的 5 个品类”或“Safari 的访客会话和登录会话各占多少”。
- **流程**：
  1. 理解问题，把"苹果浏览器"这类说法对应到 `browser = 'Safari'`；
  2. 如果问题涉及 registry 里的指标（比如"卖得好"指 GMV），先用 `get_metric` 查口径；再对照 `schema.md` 写 SQL；
  3. 检查是否只读；
  4. 调用 `run_sql` 执行，出错时根据报错修改后重试。
- **输入**：一个自然语言问题。
- **输出**：结果表、使用的 SQL 和 `query_id`。

**本地运行**

Query Agent 通过 Vertex AI 调用 `vertex_ai/gemini-3.5-flash`。本地需要 Google 应用默认凭据（ADC），首次设置时可运行 `gcloud auth application-default login`。通过 `VERTEXAI_PROJECT` 或 `GOOGLE_CLOUD_PROJECT` 指定项目，`VERTEXAI_LOCATION` 默认是 `global`。CLI 会读取仓库根目录的 `.env`。

```bash
uv sync --frozen --no-dev
uv run --no-dev python -m agent.query_agent.query "2026年11月19日至25日，支付 GMV 最高的 5 个品类是什么？"
```

模型可以调用 `get_metric` 查口径，应用在同一个 Metrics MCP 会话中通过 `run_sql` 执行生成的 SQL。默认使用 `data/business-records/generated` 下的注入数据。查询时间按 UTC 使用 `[start, end)`，例如 11 月 19 日至 25 日对应 `[2026-11-19, 2026-11-26)`。相对日期以数据最后一天为基准，“上周”取最近一个已结束的周一至周日，“最近 7 天”取截至数据最后一天的滚动七天。

在异步代码中使用 `from agent.query_agent.query import run_query`，调用 `await run_query(question)` 得到 Pydantic `QueryResult`。`ok` 和 `partial` 提供实际执行的 `sql`、`query_id`、`columns`、`rows` 和 `row_count`。如果仍超过工具的行数上限，返回 `partial` 和 `truncated: true`。其他状态包括 `needs_clarification`（需要澄清）、`unsupported`（超出取数范围）和 `error`（执行失败），具体说明见 `message`。

查询结果的列名应唯一，便于报告按列生成图表和核验证据。按购买会话浏览器或渠道筛选交易指标时，Query 沿用 registry 定义的 `order_item_sessions` 关联和维度表达式。

**2. Attribution Agent：解释一个指标为什么变化**

- **入口**：`await run_attribution({"metric": "paid_gmv", "start": "2026-10-12", "end": "2026-10-15"})`，从 `agent.attribution_agent` 导入。
- **输入**：指标、UTC `[start, end)`；可选指定等长历史 `baseline`、`trigger` 和 `max_steps`。
- **四步**：
  1. 根据窗口长度选择基线，使用历史窗口水平的均值和标准差做启发式异常检查；四个参考窗口不足以构成校准后的显著性检验。
  2. 按 registry 的严格交易公式拆解：正值乘积用对数法，含零/负值乘积用路径积分，加减式用差值，比率用分子分母路径积分；逐历史窗口比较后平均。近似流量公式保留为单独的诊断路径。
  3. Agent 选择允许的维度；Python 计算切片变化贡献，对比率和均值区分组内变化与结构变化。支持在第一层切片内选另一个维度下钻，代码限制最多两层；筛选同步作用于基线、分母、总量和事件趋势。
  4. 对已定位的切片检索公开事件，并取日级趋势及分母样本量，形成候选事件关联。
- **输出**：`AttributionResult`，含 anomaly、path、root_causes、event_searches、limitations 和 query_ids；最终数字由代码附加，模型只选择证据和解释。
- **边界**：最多两层交叉下钻，不做趋势预测或因果确认；零/负值使用不依赖对数的方法，未定义的比率优先改走加减式（如有），不伪造分母为零时的比率。单个显式基线不能确定异常性。异常 score 公式与阈值保持不变，但判断改为 ANOMALOUS / NORMAL / INCONCLUSIVE：样本不足、标准差为零或基线不可靠时，只报告可计算的变化，不强行判断。未完成调查返回 inconclusive；模型/工具故障保留已取得的证据。
- **运行**：`uv run --no-dev python -m agent.attribution_agent.attribution paid_gmv 2026-10-12 2026-10-15`。
- **文件分工、方法和限制**：见 [Attribution Agent README](agent/attribution_agent/README.md)。

**3. Report Agent：把结果写成报告**

- **负责**：把 Query Agent 或 Attribution Agent 的结果整理成给业务人员看的报告。
- **流程**：
  1. 写结论；
  2. 列出数据证据，每个数字都标注 `query_id`；
  3. 选择图表，比如趋势用折线图，切片对比用条形图，拆解用瀑布图；
  4. 写已排除的原因和行动建议。
- **输入**：Attribution 的归因结果，或 Query 的结果表。
- **输出**：一份结构化的报告（JSON），由前端渲染。Phase 3 由 Critic 对照 `query_id` 逐个核对报告里的数字。

### Phase 3：Planner 编排

`from agent.planner_agent.planner import run_planner` 是统一入口。调用方式为 `await run_planner(question)`；传入 `chat_id`（和 `user_id`）时启用对话记忆，见下方 Phase 3：Memory。Planner 只处理用户提问，不做后台巡检：异常检查由 Attribution 在每次归因时完成。

| 输入 | Planner 调用顺序 |
|---|---|
| 指标问数、排名、趋势、变化幅度 | Query。用户要求报告或图表时，继续执行 Report 和 Critic。 |
| 用户询问指标变化原因 | Attribution → Report → Critic。明确只要原始分析时，在 Attribution 阶段交付结果。 |
| 一句话里问了多件事（如「上周 GMV 是多少，为什么下降？」） | 先拆成最多 3 个独立子问题，各自按上面两行并行执行，结果放在 `parts` 中；再把完成的结果合成一份报告，每个子问题一个章节。包含归因或用户要求报告时生成报告，用户明确不要报告时不生成。 |

用户归因可指定单日或多日，时间范围统一使用 UTC `[start, end)`。默认由 Attribution 选择四个对齐星期、等长且互不重叠的历史窗口。指定历史基线时，Planner 检查它与调查区间等长且无重叠。

Planner 将 Query 的 SQL、原始结果行及 `query_id`，或 Attribution 的原生结果，交给 `generate_checked_report`。该入口负责报告生成、数字审计和有限次修订。`PlannerResult` 提供请求 ID、阶段、结果状态、上游证据和报告。报告阶段出错时，已经取得的 Query 或 Attribution 结果仍可读取。复杂路由与 Query 使用同一套 Vertex AI 配置。

只有看起来包含多个问题时（如出现「另外」「还有」「and why」，或同时有取数和原因的问法）才调用一次模型拆分，普通问题不增加花费。部分子问题需要澄清或失败时，其余结果照常返回和写入报告，整体状态为 `partial`，`message` 中按 `Part N:` 列出各部分的说明。

问题可以用中文或英文提出，Planner 和各 agent 返回的提示语、澄清问题和报告统一为英文。`PlannerResult.usage` 记录本次请求的模型花费：`by_stage` 分别列出 memory、router、query、attribution、report（含 Critic）的调用次数、token 和 `cost_usd`，`total` 为合计。单价取 LiteLLM 价格表，缺失时使用 `agent/usage.py` 中的默认单价。

```bash
uv run --no-dev python -m agent.planner_agent.planner "最近 7 天，支付 GMV 最高的 5 个品类是什么？"
uv run --no-dev python -m agent.planner_agent.planner "2026年10月12日至14日，为什么支付 GMV 下降？请生成报告。"
uv run --no-dev python -m unittest discover -s tests
```

### Phase 3：Critic 核验报告

Report Agent 是 Generator，负责写报告；Critic 负责在报告交给用户之前，对照原始证据核对报告，不通过就退回 Report Agent 重写。Critic 不向用户输出内容，结果记录在报告的 `quality.critic` 中。

```
Query / Attribution 结果 → Report 写报告 → Critic 核验 ─ 通过 → 交付报告
                                              └ 严重问题 → 退回 Report 重写（最多 1 轮）→ 再核验
```

- **入口**：`await generate_checked_report(report_input)`，从 `agent.critic_agent` 导入；完整执行"Report 写报告 → Critic 核验 → 必要时重写"。只核验已有报告时用 `critique(report_input, report)`。
- **两层核验**：
  1. **数字审计（代码）**：报告中每个数字按其 `query_id` 追溯来源，先查 Metrics MCP 的查询日志 `logs/queries.jsonl`，再查 Attribution 的计算结果；两处都找不到即为严重问题，并统计数字幻觉率。
  2. **结论审查（模型）**：逐句检查方向、比较、因果表述、贡献范围、状态（如未超阈值不得称为异常或正常）、证据支持和遗漏，每个问题须指明证据在输入中的位置。
- **重试**：只有严重问题（blocker）才退回 Report Agent，最多重写 1 轮；仍未解决的，报告照常输出，并在 Limitations 或数据说明中以业务语言提示"部分结论未能完全核实"。轻微问题只记录。
- **边界**：只审查模型撰写的内容（标题、结论、发现、局限、KPI、图表说明、建议），不审查代码生成的表头、数据说明和附录；派生数字（贡献、异常分数）以 Attribution 的代码结果为准，不重新计算。

### Phase 3：Memory 对话记忆

Memory 让 Planner 接上追问和过去的分析。它只作用于 Planner 的入口：把依赖上下文的问题改写成完整的独立问题，再交给拆分和路由。Query、Attribution、Report、Critic 都看不到历史，也不需要改动。

```
用户问题 → 需要上下文吗？─ 否 → 原样执行（不读历史、不调用模型）
                         └ 是 → 读相关历史 → 模型改写成独立问题 → 拆分 / 路由 / 执行 → 写入本次摘要
```

- **入口**：`await run_planner(question, chat_id=..., user_id=...)`。传 `chat_id` 才启用 Memory；不传时既不读也不写，行为与之前相同。`user_id` 默认为 `local`，部署时可用 IAP 提供的用户邮箱。
- **何时读历史**（规则判断，不调用模型）：
  1. **同一个 chat 里的追问**：本 chat 已有历史，且问题指代前文（「那…呢」「换成」「what about」），或缺少指标或时间段，或在回答上一轮的澄清问题时，读本 chat 最近 3 轮。
  2. **新 chat 里提到过去**（「上次」「之前的分析」「last time」）：读该用户最近 20 条记录，按指标和意图（问原因时只看归因）筛出最多 5 条。
  3. 其他情况一律不读，问题原样执行。
- **改写规则**：只补问题缺少、而且前文明确提供的信息（通常是指标或时间段）；用户说了的条件一律保留；话题不同时不带入之前的筛选条件和维度；时间段优先用记录里的具体日期。问题本身完整时，模型返回 `standalone`，代码使用原问题原文。有多条记录都可能是用户所指时，返回英文澄清问题，例如 "Which earlier analysis do you mean: …?"。Memory 读取或改写失败时按原问题执行。
- **记什么**：每次请求结束后写入一条摘要：问题、改写后的问题、意图、状态、`message`（前 500 字）、涉及的指标、归因时间段和报告标题。不存数据行和报告正文，所以不会把数字带进后续流程。记录 30 天后过期（`MEMORY_TTL_DAYS`）。
- **输出**：`PlannerResult.interpreted_question` 为改写后的问题（未改写时为 `null`），前端可显示为 "Interpreted as: …"；`memory_used` 列出用到的历史请求 ID；改写花费记在 `usage.by_stage.memory`，每次约 $0.01。
- **存储**：`MEMORY_BACKEND=file`（默认）时写入 `logs/memory.jsonl`，供本地开发使用；`MEMORY_BACKEND=firestore` 时写入 Firestore 的 `users/{user_id}/turns/{request_id}`，供 Cloud Run 使用。两种读取都只用单字段索引，不需要手动建索引。代码在 `agent/memory_agent/`（`memory.py` 判断与改写，`memory_store.py` 存储）。

```bash
# 本地多轮对话：同一个 --chat-id 视为同一个 chat
uv run --no-dev python -m agent.planner_agent.planner "上周 GMV 是多少？" --chat-id demo
uv run --no-dev python -m agent.planner_agent.planner "那订单量呢？" --chat-id demo
uv run --no-dev python -m agent.planner_agent.planner "上次问的 GMV 那周，最高的 3 个品类是什么？" --chat-id demo2
```

**部署到 Cloud Run 前的一次性设置**（`PROJECT_ID`、`REGION`、`SERVICE` 替换为实际值）：

```bash
gcloud services enable firestore.googleapis.com --project PROJECT_ID
gcloud firestore databases create --location=REGION --type=firestore-native --project PROJECT_ID
# Cloud Run 服务账号（输出为空时为 PROJECT_NUMBER-compute@developer.gserviceaccount.com）
gcloud run services describe SERVICE --region REGION --project PROJECT_ID \
  --format='value(spec.template.spec.serviceAccountName)'
gcloud projects add-iam-policy-binding PROJECT_ID --member=serviceAccount:SERVICE_ACCOUNT --role=roles/datastore.user
gcloud run services update SERVICE --region REGION --project PROJECT_ID --update-env-vars MEMORY_BACKEND=firestore
# 可选：过期记录自动删除
gcloud firestore fields ttls update expire_at --collection-group=turns --enable-ttl --project PROJECT_ID
```


------------------------------------------------------------------------------------




### Agent 侧（负责思考）

- **Planner Agent（Router + Planner）**：识别用户意图，分流到取数、归因或报表流程，并根据中间结果动态选择工具及后续下钻方向。
- **Text2SQL**：根据指标定义和数据库 Schema 生成 SQL，通过 Metrics MCP 校验并执行只读查询，返回可追溯的数据结果。
- **归因引擎**：先把指标拆成因子（如 GMV = 流量 × 转化率 × 客单价），算出各因子的贡献；再在渠道、设备、地区等维度上搜索贡献最大的组合，并区分结构变化（mix）和组内变化（rate）。计算全部在 sandbox 中由代码完成。
- **事件关联**：取异动开始的时间窗口，并行查询营销事件和发版记录，找出时间上吻合的候选原因。
- **Generator / Critic**：Generator 撰写归因报告；Critic 逐条核对报告中的数字是否与查询结果一致、结论是否都有证据，不通过就打回重写。
- **Memory（跨会话，存于 Firestore）**：记录每次分析的摘要，把同一 chat 的追问和新 chat 里对「上次」的引用改写成独立问题；详见 Phase 3：Memory。
- **人工审批（HITL）**：开 issue、发送报告等对外写操作，需用户确认后才执行。

### MCP 侧（负责碰数据和外部系统）

| MCP Server | 类型 | 作用 |
|---|---|---|
| `metrics-mcp` | 自己写 | 指标语义层：查询指标定义、按指标和维度查数、执行只读 SQL。所有查询都要经过权限校验：只允许单条 SELECT、只能访问本公司 dataset、限制返回行数和扫描量 |
| `events-mcp` | 自己写 | 返回指定时间段内的营销活动、节假日、埋点变更等事件（数据来自 seed 脚本生成的 `events.json`） |
| GitHub MCP | 第三方 | 查询 commit、PR、release，用于发版归因；也用来开 issue 把报告交给研发 |

用 MCP 而不是在 agent 里直接写函数，原因有三：
- **数据访问受控**：agent 代码里没有数据库 client，所有查询都必须经过 MCP 层的权限校验。
- **口径可复用**：同一套指标口径可以被任意 AI 工具（如 Claude Desktop、Cursor）复用。
- **第三方即插即用**：GitHub 这类集成接一个现成的 server 就行。

## 一次请求的流程（示例）

"上周 GMV 为什么跌了 12%？"

1. 查 GMV 的口径，并把 GMV 拆成流量、转化率、客单价，发现主要是转化率下降。
2. 对转化率按维度下钻，发现下跌集中在安卓端。
3. 并行查询事件：没有营销变化；GitHub 显示周三发布了 Android v2.3，下跌也从周三开始。
4. 生成报告并通过 Critic 核验后输出；用户批准后，在 GitHub 上开一个 issue。

## 评估

- **数据**：BigQuery 公开数据集 `thelook_ecommerce`，复制所需数据到自有 dataset 后**人为注入已知异常**（渠道流量腰斩、发版导致转化率下跌、价格变化引起结构变化、埋点故障等），形成 gold 归因数据集。
- **指标**：
  - 归因 Top-1 / Top-3 准确率，与"LLM + SQL 工具"的基线对比
  - 数字幻觉率
  - 平均归因耗时
  - 单份报告的 token 成本
  - 追问改写的准确率；开启 / 关闭 Memory 时独立问题的结果一致（衡量 Memory 不拖累表现）

## 部署

按课程流程，通过 Developer Connect 从 GitHub 持续部署到 Cloud Run（buildpack，前面有 IAP，仅限 columbia.edu 账号访问）。**整个系统只有 1 个 Cloud Run 服务**：

| 组件 | 部署方式 |
|---|---|
| Agent + 前端 | Cloud Run 服务，入口 `uvicorn app:app --host 0.0.0.0 --port $PORT` |
| metrics-mcp / events-mcp | 由 `app.py` 挂载在同一个服务的 `/mcp/metrics`、`/mcp/events` |
| GitHub MCP | 不需要部署，由 GitHub 托管（`api.githubcopilot.com/mcp/`） |
| 数据 / Memory | BigQuery / Firestore |

- **容器内通信**：agent 通过 `http://127.0.0.1:$PORT/mcp/...` 以标准 MCP 协议连接自建 server。这些请求不出容器、不经过 IAP；MCP 路由计划通过显式访问控制拒绝未授权外部请求，不能仅依赖同容器部署实现隔离。
- **以后拆分很容易**：要把某个 MCP server 拆成独立服务，server 代码不用改，只需要修改 agent 里的连接地址。
- **本地复用**：两个 server 也可以单独以 stdio 方式运行（`python -m mcp_servers.metrics.server`），供 Claude Desktop 等外部 AI 工具接入。
- **环境变量**：`BQ_DATASET`、`GITHUB_PAT`（从 Secret Manager 引用）。服务账号需要 BigQuery Data Viewer 和 BigQuery Job User 两个角色。

## 课程概念对应

核心 5 个概念，每组各取一个，共覆盖 5 个组：

| # | 组 | 概念 | 在项目中的位置 | 文件（规划） |
|---|---|---|---|---|
| 1 | Text2SQL | Text2SQL | agent 写 SQL，由 metrics-mcp 的 `run_sql` 校验后执行；`query_metric` 按口径模板生成 SQL | `mcp_servers/metrics/server.py` |
| 2 | Coding Agents | Using your own MCP Server | 自建 metrics-mcp、events-mcp，由 `app.py` 挂载 | `mcp_servers/`、`app.py` |
| 3 | Multi-Agent | Generator/Critic pattern | 报告生成后，由 Critic 核验数字和证据 | `agent/report.py` |
| 4 | Memory and Context | Memory across sessions | 同一 chat 的追问 + 跨会话的分析历史（Firestore） | `agent/memory_agent/` |
| 5 | Evaluation | Offline eval suite | 注入异常的 gold 数据集 + 确定性检查 | `eval/` |

加分概念（确认确实用上了才写进最终 README）：

| 组 | 概念 | 在项目中的位置 |
|---|---|---|
| Text2SQL | Generating charts | 归因图表 |
| Text2SQL | Named entity matching | 把"安卓""华东"等说法映射到数据库里的维度取值 |
| Text2SQL | Permissions on your data access | metrics-mcp 的 `check_sql`：只读、限定 dataset、限制行数和扫描量 |
| Coding Agents | Including a third-party MCP Server | GitHub 官方 MCP |
| Coding Agents | Running code in a sandbox | 归因计算 |
| Tools and Harnesses | Human-in-the-loop approval | 开 issue 前需要用户审批 |
