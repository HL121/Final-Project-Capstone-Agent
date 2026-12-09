# User story
As a business or data analyst, I want to find out why a metric changed and share a clear report by asking questions in natural language without writing SQL/Python code or performing complex data analysis manually.

Our BI agent, DeltaLens, lets users look up metrics, investigate anomalous fluctuations, identify potential root causes, and ask follow-up questions. A structured analytical report with quantitative evidence and qualitative interpretations is its final deliverable. Meanwhile, to improve the reliabiltiy of its findings, our agent can verify the analytical procedures and quantitative results, as well as communicate uncertainties when lack of evidence.

# Design

```mermaid
flowchart TD
    User["User question"] --> Planner["Planner Agent"]
    Planner <-->|"when enabled"| Memory["Conversation memory"]
    Planner -->|"look up data"| Query["Query Agent"]
    Planner -->|"explain a metric change"| Attribution["Attribution Agent"]

    Query -->|"when requested"| Report["Report Agent"]
    Attribution -->|"by default"| Report
    Report -->|"draft"| Critic["Critic Agent"]
    Critic -->|"revise if needed"| Report
    Critic -->|"review complete"| Output["Report with charts and evidence links"]

    Eval["Evaluation Harness"] -.-> Planner
```
## Agents

### Planner Agent

The Planner works as an orchestrator. It splits user questions and sends each part to Query or Attribution, asking for clarification when needed.

- **Input**: the user question, the metric registry, the dates covered by the data, and relevant chat context if memory is on
- **Output**: A query question or an attribution task with a metric, dates, and optional baseline. The Planner returns the results and any report to the user

### Query Agent

The Query writes and runs read-only SQL through Metrics MCP.

- **Input**: A data question, metric definitions, and the data schema
- **Output**: Result rows and columns, the SQL, and a query ID. If the agent cannot answer, it returns a status and message

### Attribution Agent

The Attribution agent reads metrics directly from Metrics MCP and compares them with a baseline. By default, it uses four earlier periods aligned to the same weekdays. It measures which factors and groups drove the change, then uses Events MCP to find candidate events that match the group and timing.

- **Input**: The original question, metric, date range, and optional baseline
- **Output**: Current and baseline values, the change and anomaly result, driver slice, candidate events, and query IDs. The agent will mark the result inconclusive if the evidence is weak

### Report Agent

The Report agent writes a report by default unless the user declines it. 

- **Input**: The user question, results, and their evidence. Revisions also use the previous draft and the Critic's notes
- **Output** — A draft with findings, optional charts, caveats, and links to the source queries

### Critic Agent

The Critic Agent checks the report's numbers, units, scope, and claims against the evidence.

- **Input**: The draft report and its supporting evidence
- **Output**: A `pass` or `revise_report` verdict, number checks, and suggested fixes. The Report Agent would use the notes to revise the draft

## MCP tools and storage

**Metrics MCP** provides read-only access to theLook data. `get_metric` returns a metric definition, `query_metric` returns values by date and optional group or filter, and `run_sql` runs one read-only query against allowed tables.

**Events MCP** uses `search_events` to find business events by date and optional group, such as sales channel.

**Conversation memory** stores short per-user summaries for follow-up questions when enabled. The hosted app uses Firestore. The **query log** stores evidence linked from reports.

# Evaluation

## Evaluation dataset construction

We used the theLook e-commerce dataset and designed simulated events with effects on data. The evaluation covered 33 cases across 25 scenarios, including single and multiple events, small changes, tracking failures, and cases with no event or too little evidence to identify a cause.

Each case specifies a metric and date range. We wrote three versions of each question to test whether different wording changes how the agent understands the task. A separate answer key records the expected task, metric values, and event labels.

## Evaluation task & metrics

The Evaluation Harness runs questions through the Planner, saves the answers and execution traces, and scores the results using the answer key. It can also rescore saved runs.

Here are several things we measured through evaluation:

- **Execution and routing**: Does the task complete, and does the Planner pick the right intent, metric, and dates?
- **Numbers and contributions**: Does the metric value, baseline, change, and breakdowns match the available reference value?
- **Event recall and precision**: How many expected events did the agent find, and how many of its links with known labels were correct?
- **Report evidence and workflow**: Do the report's figures match their sources, and did the agent follow the required steps?
- **Performance**: Track median and 95th percentile task time, timeouts, and average model/tool calls.
- **End-to-end quality**: Check whether the final answer completes the task, uses correct figures, supports its claims, and explains uncertainty.

## Evaluation result

For those interested in the evaluation results, please refer to `evaluation/report.md`

# Token cost

Across all runs, recorded model cost was about **$0.46 per trial**, and an average trial recorded about **120,000 input tokens** and **32,000 output tokens**.

# Metrics

See [Evaluation Task & Metrics](#evaluation-task--metrics) for the core quality and performance metrics. At higher traffic, we would also track:

- **Queue time and throughput**: How long tasks wait to start and how many finish per minute at peak load.
- **User completion and feedback**: How often users leave before getting a report, rephrase a question, or flag an unhelpful answer.

# Risks

Here are several potential risks for our current DeltaLens:

- Attribution accuracy: The agent can miss relevant events or link a change to the wrong event. 
- Sensitivity to wording: Under the same configuration but different user questions, Planner have different pass rate.
- Metric definitions： Each business must define and maintain its formulas, included records, time windows, and valid breakdowns. An unclear definition can point to the wrong driver.
- Complex events: The agent still needs more tests on sophisticated cases, such as overlapping events, delayed effects, and incomplete event logs.
- Competing explanations: Seasonality, a change in customer structure, or a tracking issue can all affect a metric. A short baseline and a nearby event provide limited evidence for taking action.
