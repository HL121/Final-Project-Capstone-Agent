# User story
As a business or data analyst, I would be interested in figuring out why a metric changed and getting a clear report without writing SQL/Python code or performing complex data analysis manually.

Our BI agent, DeltaLens, is designed for this need. It lets users look up metrics, investigate anomalous fluctuations, identify potential root cause, and ask follow-up questions. A structured analytical report with quantitative evidence and qualitative interpretations is its final deliverable. Meanwhile, to improve the reliabiltiy of its findings, our agent can verify the analytical procedures and quantitative results, as well as communicate uncertainties when there is insufficient evidence.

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

The Planner is an orchestrator. It splits user questions and routes each part to Query or Attribution, asking for clarification when needed.

- **Input**: the user question, the metric registry, the dates covered by the data, and relevant chat context if memory is on
- **Output**: a query question or an attribution task. The Planner returns the results and any report to the user

### Query Agent

The Query writes and runs read-only SQL through Metrics MCP.

- **Input**: a data question, metric definition, and the data schema
- **Output**: the SQL, a query ID, and the result dataframe. If the agent cannot answer, it returns a status and message

### Attribution Agent

The Attribution agent reads metrics directly from Metrics MCP and compares them with a baseline. By default, it uses four earlier periods aligned to the same weekdays. It measures which factors and groups cause the change, then uses Events MCP to find candidate events that match the group and timing.

- **Input**: the user question, metric, date range, and optional baseline
- **Output**: current and baseline values, the change and anomaly result, driver slice, candidate events, and query IDs. The agent will mark the result inconclusive if the evidence is weak

### Report Agent

The Report agent gathers all precceding results w/ evidence and writes a report by default unless the user declines it. 

- **Input**: the user question, results, and their evidence. Revisions also use the previous draft and the Critic's notes
- **Output**: key insights, optional charts, caveats, and links to the source queries

### Critic Agent

The Critic agent checks the report's numbers, units, scope, and claims against the evidence.

- **Input**: the draft report and its supporting evidence
- **Output**: a `pass` or `revise_report` decision, number checks, and suggested fixes. The Report Agent would use the notes to revise

## MCP tools and memory

- Metrics MCP provides read-only access to theLook data. `get_metric` returns a metric definition, `query_metric` returns values by date and optional group or filter, and `run_sql` runs one read-only query against allowed tables.

- Events MCP uses `search_events` to find business events by date and optional group, such as sales channel.

- Conversation memory stores short per-user summaries for follow-up questions when enabled. The hosted app uses Firestore. The **query log** stores evidence linked from reports.

# Evaluation

## Evaluation dataset construction

We used the theLook e-commerce dataset and simulated real-world business events with effects on data. The evaluation dataset we designed coveres 33 cases across 25 scenarios, including single and multiple events, small metric changes, tracking failures, and cases with no injected event or weak evidence to identify a cause.

For each eval case, we specified a metric and date range. To test whether the agent can recognize the same intent across different phrasings, we wrote three versions of each question. A separate answer key records the expected task, metric values, and event labels.

## Evaluation task & metrics

The Evaluation Harness runs questions through the Planner, saves the answers and execution traces, and scores the results using the answer key. It can also rescore saved runs.

Here are several things we measured:

- Execution and routing: Does the task complete, and does the Planner pick the right intent, metric, and dates
- Numbers and contributions: Compare the current value, baseline, change, and breakdowns with the reference values
- Event recall and precision: Recall is the percentage of expected events the agent found. Precision is the share of its proposed event links that were correct among those with known labels
- Report evidence and workflow: Check whether the report's numbers match their sources and if the agent follows the required analysis steps
- Performance: Track median and 95th percentile task time, timeouts, and average model/tool calls
- End-to-end quality: Check the completeness of final answer and wheter it uses correct figures, supports its claims, and explains uncertainty.

## Evaluation result

For those interested in the evaluation results, please refer to `evaluation/report.md`

# Token cost

Across all runs, recorded model cost was about **$0.46 per trial**, and an average trial recorded about **120,000 input tokens** and **32,000 output tokens**.

# Metrics

See [Evaluation Task & Metrics](#evaluation-task--metrics) for the core quality and performance metrics. At higher traffic, we would also track:

- the Queue time and throughput: How long a task wait to start and how many finish per min at peak load.
- user completion and feedback: the avg time or frequency of users' leaving before getting a report, rephrase a question, or flag an unhelpful answer.

# Risks

Here are several potential risks for our current DeltaLens:

- Attribution accuracy: The agent can miss relevant events or link a change to the wrong event. 
- Sensitivity to wording: Under the same configuration but different user questions, Planner have different pass rate.
- Metric definitions required： The human specialist must define and maintain the metrics formulas and valid breakdowns. An unclear definition can lead to the wrong driver.
- More complex events: We still needs furthur tests on harder or real-world cases, such as overlapping events, delayed effects, and incomplete event logs. A metric can be affected by various signals. When several things affect a metric at once, it can be hard for the agent to contribute to the real cause.
