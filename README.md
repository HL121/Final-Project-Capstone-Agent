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
| 每次都要重新解释口径 | Memory 记住业务口径和已确认的归因，越用越准 |
| 只能被动问答 | 巡检 agent 在后台检查核心指标，发现异动后自动归因，报告送进 inbox |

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

1. **任务触发与规划**：用户提问，或巡检 Agent 检测到指标异常后，Planner（含 Router 职责）加载 Memory，判断是取数、归因还是报表任务。
2. **数据查询与统计归因**：Planner 通过 Text2SQL 和 Metrics MCP 获取数据，调用 Attribution Engine 计算指标贡献度，并根据中间结果自主选择下一轮下钻方向。简单取数任务可跳过不必要的归因步骤。
3. **业务事件关联**：根据异常时间窗口及受影响维度，通过 Events MCP 和 GitHub MCP 并行检索相关事件，形成有证据支持的候选原因；时间吻合不等同于因果关系。
4. **报告生成与核验**：Generator 整合数据、计算结果、事件证据和图表；Critic 检查数字及结论。若缺少证据或计算有误，返回 Planner 限次重试；若只是报告表述有误，则返回 Generator 修改。重试后仍证据不足时，明确标注不确定性。
5. **结果交付与业务闭环**：输出可视化归因报告；巡检结果进入 Inbox。创建 GitHub Issue 等写操作需要人工审批。经分析师确认的归因经验可写入 Memory。

**Evaluation Harness** 独立于在线分析流程，使用注入异常的 gold 数据集评估整个 Agent 的表现，不向 Agent 暴露标准答案。

## 模块说明

### Phase 2：子 Agent 分工

Query 负责取数，Attribution 负责找原因，Report 负责写成报告。Query 和 Attribution 是并列的，都通过 Metrics MCP 取数；Report 只读它们的结果，不自己取数。

**各 agent 如何使用 Metrics MCP**

| Agent | `get_metric` | `query_metric` | `run_sql` | `detect_anomaly` |
|---|---|---|---|---|
| Query Agent | 问题涉及已定义的指标时，先查口径再写 SQL | 不用 | 执行自己写的 SQL | 不用 |
| Attribution Agent | 每拆一层查一次，拿到可拆的因子和允许的维度 | 取各因子、各切片的数 | 不直接用；registry 以外的数交给 Query Agent | 第一步确认异常 |
| Report Agent | 不用 | 不用 | 不用 | 不用 |

Report Agent 不调用 Metrics MCP，只读 Query 和 Attribution 的输出，所以报告里不会出现新算的数字。

**Metrics MCP**（工具层，不是 agent，Query 和 Attribution 都依赖它；已实现，代码在 `MCP/metrics/`）

| 工具 | 输入 | 作用 |
|---|---|---|
| `get_metric` | `metric`（可选） | 不传：列出全部指标和一句话描述。传指标名：返回描述、公式、拆解（`decomposition`）、因子（`factors`）、SQL 模板及占位符说明、允许的维度（含 column 和 join） |
| `query_metric` | `metric, start, end, dimension=None, grain=None` | 按 registry 拼 SQL 并执行，时间为 `[start, end)`。`dimension` 按维度切片；`grain` 为 `day` 或 `week`（从 `start` 起每 7 天一段，天数须为 7 的倍数）。返回 `rows: [{date, dimension_value, value}]` |
| `run_sql` | `sql, limit=1000` | 执行一条只读 SELECT，最多返回 1000 行，超时 30 秒。返回 `columns`、`rows`、`truncated` |
| `detect_anomaly` | `metric, start, end`（正好 7 天） | 本周值对比前 4 周的周均值得到变化率，再与过去 12 周的变化率比较：`score = (变化率 − 平时均值) / 平时标准差`，score 的绝对值 ≥ 3 为异常 |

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
- 数据库只能读取数据目录，不能读其他文件、安装扩展或修改配置。
- 环境变量：`METRIC_REGISTRY_PATH` 切换 registry；`METRICS_DATA_DIR` 切换数据目录（例如注入异常后的 scenario），目录里必须是真实文件，不能是符号链接。
- 用的是 MCP Python SDK 2.x（`from mcp.server.mcpserver import MCPServer`），不是 1.x 的 `FastMCP`。

**开发 agent 时的注意事项**

1. **和基线比较时，与 `detect_anomaly` 使用同一种算法。** 基线是前 4 周各自周值的平均，而不是前 28 天的整体值：调用 `query_metric(..., grain="week")` 取 5 周，最后一周为本周，前 4 周取平均为基线。拆解因子、下钻切片、计算贡献都按这个口径，否则同一个指标的变化率会和 `detect_anomaly` 对不上（可加指标会差 4 倍，比率指标也会有偏差）。
2. **`is_anomaly` 的阈值 3 是给巡检用的。** 用户主动提问时，即使 `|score| < 3` 也可以继续归因，但要在报告中写明 score，说明变化是否超出平时的波动范围。
3. **时间范围。** 数据截止到 `2026-11-26`（不含），`end` 不能超过它；`net_gmv` 和 `return_rate` 在最后 14 天内不完整，不要用于判断异常。
4. **派生数字要能追溯。** 变化率、贡献度等由代码根据查询结果计算，并带上来源 `query_id`；LLM 不自己算数字。
5. **取值很多的维度要截取。** `brand` 等维度有上千个取值，下钻时只保留贡献最大的前几个切片，再交给 LLM。
6. **Query Agent 写 SQL 时**，参照 `get_metric` 返回的 SQL 模板、`sql_placeholders` 和维度的 join，保证口径和 `query_metric` 一致；结果 `truncated: true` 时，应改为先聚合，而不是取明细。
7. **连接方式。** agent 使用 OpenAI Agents SDK 的 MCP client 连接，并用 `tool_filter` 只开放上表中该 agent 需要的工具。

**Events MCP**（工具层，只有 Attribution 使用；已实现，代码在 `MCP/events/`）

| 工具 | 输入 | 作用 |
|---|---|---|
| `search_events` | `start, end, dimension=None, value=None` | 返回 `[start, end)` 内发生的业务事件（发版、营销活动、节假日、埋点变更等）。传入切片（如 `dimension="browser", value="Safari"`）时，只返回影响该切片或全站的事件 |

每个事件的格式：

```json
{"event_id": "ev_017", "start_date": "2026-10-13", "end_date": "2026-10-18", "type": "release",
 "title": "...", "description": "...", "affected": {"dimension": "browser", "value": "Safari"}}
```

- `start_date` 和 `end_date` 都包含在内；`type` 取 `release`、`marketing`、`holiday`、`tracking`、`other`；`affected` 使用 registry 中的维度名和取值，影响全站时为 `null`。
- 启动方式与 Metrics MCP 相同：`python -m MCP.events.server`。
- 现在读取的是 `data/events_sample.json` 中的示例事件；异常注入完成后，用环境变量 `EVENTS_PATH` 指向真实的事件文件。
- 事件文件中只放事件；"哪个事件是真正原因"写在 Ground Truth 中，agent 看不到。事件里要包含与异常无关的干扰事件。

Attribution 在下钻找到变化最集中的切片后调用它，把时间和范围都吻合的事件作为候选原因；时间吻合不等于因果。

**1. Query Agent：回答临时取数问题**

- **负责**：registry 覆盖不到的问题，比如"上周卖得最好的 5 个品类""Safari 用户里新老访客各占多少"。
- **流程**：
  1. 理解问题，把"苹果浏览器"这类说法对应到 `browser = 'Safari'`；
  2. 如果问题涉及 registry 里的指标（比如"卖得好"指 GMV），先用 `get_metric` 查口径；再对照 `schema.md` 写 SQL；
  3. 检查是否只读；
  4. 调用 `run_sql` 执行，出错时根据报错修改后重试。
- **输入**：一个自然语言问题。
- **输出**：结果表、使用的 SQL 和 `query_id`。

**2. Attribution Agent：解释一个指标为什么变化**

- **负责**：找出变化的原因。
- **流程**：
  1. 用 `detect_anomaly` 确认确实异常；
  2. 用 `get_metric` 拿到 `decomposition`，用 `query_metric` 取各因子的数，找出变化最大的因子，比如 GMV 拆到转化率；
  3. 用 `get_metric` 拿到该因子允许的维度，用 `query_metric` 逐个维度下钻，计算各切片的贡献，比如找到 Safari；比率指标的变化要拆成率效应和结构效应；
  4. 用 Events MCP 的 `search_events` 查同一时间段、同一切片的业务事件，比如 Safari 版本发布。

  下一步拆什么、切哪个维度，根据上一步的结果决定。
- **取数**：直接调用 `query_metric`；只有需要 registry 以外的数时，才请 Query Agent 写临时 SQL。查事件用 `search_events`。
- **输入**：一个归因任务，包括指标、当前周期和基线周期。Phase 2 先用手写的 JSON 测试。
- **输出**：
  - 拆解和下钻的路径；
  - 根因：指标、维度、切片、贡献，以及关联的事件；
  - 已排除的原因；
  - 全部 `query_id`。

**3. Report Agent：把结果写成报告**

- **负责**：把 Query Agent 或 Attribution Agent 的结果整理成给业务人员看的报告。
- **流程**：
  1. 写结论；
  2. 列出数据证据，每个数字都标注 `query_id`；
  3. 选择图表，比如趋势用折线图，切片对比用条形图，拆解用瀑布图；
  4. 写已排除的原因和行动建议。
- **输入**：Attribution 的归因结果，或 Query 的结果表。
- **输出**：一份结构化的报告（JSON），由前端渲染。Phase 3 由 Critic 对照 `query_id` 逐个核对报告里的数字。


------------------------------------------------------------------------------------




### Agent 侧（负责思考）

- **Planner Agent（Router + Planner）**：识别用户意图，分流到取数、归因或报表流程，并根据中间结果动态选择工具及后续下钻方向。
- **Text2SQL**：根据指标定义和数据库 Schema 生成 SQL，通过 Metrics MCP 校验并执行只读查询，返回可追溯的数据结果。
- **归因引擎**：先把指标拆成因子（如 GMV = 流量 × 转化率 × 客单价），算出各因子的贡献；再在渠道、设备、地区等维度上搜索贡献最大的组合，并区分结构变化（mix）和组内变化（rate）。计算全部在 sandbox 中由代码完成。
- **事件关联**：取异动开始的时间窗口，并行查询营销事件和发版记录，找出时间上吻合的候选原因。
- **Generator / Critic**：Generator 撰写归因报告；Critic 逐条核对报告中的数字是否与查询结果一致、结论是否都有证据，不通过就打回重写。
- **巡检 agent（后台）**：由页面上的"运行巡检"按钮触发，在后台检查核心指标；发现异动后自动走一遍归因流程，报告送进 inbox。
- **Memory（跨会话，存于 Firestore）**：
  - 业务口径：例如"GMV 不含退款"，用户纠正后写入
  - 归因经验：分析师确认过的原因，以及已知的正常波动（用来抑制误报）
  - 用户偏好：常看的指标、报告格式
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
  - 同类异动第二次出现时，步骤数的下降幅度（衡量 Memory 的作用）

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
| 4 | Memory and Context | Memory across sessions | 业务口径、归因经验、用户偏好 | `agent/memory.py` |
| 5 | Evaluation | Offline eval suite | 注入异常的 gold 数据集 + 确定性检查 | `eval/` |

加分概念（确认确实用上了才写进最终 README）：

| 组 | 概念 | 在项目中的位置 |
|---|---|---|
| Text2SQL | Generating charts | 归因图表 |
| Text2SQL | Named entity matching | 把"安卓""华东"等说法映射到数据库里的维度取值 |
| Text2SQL | Permissions on your data access | metrics-mcp 的 `check_sql`：只读、限定 dataset、限制行数和扫描量 |
| Coding Agents | Including a third-party MCP Server | GitHub 官方 MCP |
| Coding Agents | Running code in a sandbox | 归因计算 |
| Multi-Agent | Inbox + background agents | 后台巡检，报告送进 inbox |
| Tools and Harnesses | Human-in-the-loop approval | 开 issue 前需要用户审批 |
