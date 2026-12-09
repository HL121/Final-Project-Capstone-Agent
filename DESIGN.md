# User story
As a business or data analyst, I'm looking for the reason a metric changed to aid in my business decisions. I need a clear report explaining this, and I don't want to write any SQL or Python code.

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

## MCP tools and memory

Metrics MCP provides read-only access to theLook data. The agents can use `get_metric` to look up a metric definition and `query_metric` to fetch values by date, with optional grouping and filters. The Query Agent can also use `run_sql` to run a read-only query against allowed tables. 

Events MCP uses `search_events` to find business events by date and, when needed, by group, such as sales channel.

When conversation memory is on, the app stores short summaries so it can understand follow-up questions. The hosted app stores these summaries in Firestore, and the query log keeps the evidence that users can open from report links.

## Agents

### Planner Agent

The first, and 'front door' agent is the Planner agent. This agent parses the user’s metric of interest and dates. If user memory is enabled, it searches previous chat logs. It then delegates the question to either the Query Agent or the Attribution Agent. If more clarity is needed, the Planner Agent will ask the user for additional details.

### Query Agent

The input of the Query agent is a re-write data question as produced by the Planner. The Query agent then uses the metric definitions and data schema to generate the SQL. It runs the query via Metrics MCP, returns the results and the SQL. If it cannot answer, then it returns a status and a message.

### Attribution Agent

The Attribution agent investigates the cause of a change in metric value. It retrieves data from Metrics MCP and aligns the metric's current value with a baseline. By default, the baseline is the average of four prior equivalent weekday periods. It then evaluates the contribution of different factors and groups to the change, and checks matching business events through Events MCP. Finally, it returns results, including the current and baseline values, abnormal groups, and candidate events. If the evidence is too weak to explain the change, the result is flagged as inconclusive.

### Report Agent

The Report agent builds on reports provided by other agents. It gathers the user question, all prior results, and supporting evidence to write a report with key findings. Visualization elements like charts will be included if it thinks appropriate. If the Critic asks for changes, then this agent revises the report in accordance with that feedback.

### Critic Agent

The Critic agent reviews draft reports for accuracy in numbers and units, and if the statements in the report are supported by evidence. It gives a pass/revise decision with suggestions. Based on these suggestions, the Report Agent can update its draft.

# Evaluation

## Evaluation dataset construction

We are interested in exploring DeltaLens' potential to answer user story questions. We used the theLook e-commerce dataset and created fake business events to simulate metric fluctuations. We developed 33 test cases for 25 different scenarios, some containing multiple events, some containing bugs and minor issues.

For each eval case, we specified a metric and date range. We provided the question in 3 different ways to evaluate the agent's flexibility in handling different phrasing. We have also developed an answer key specifying what task should be run, with target numbers and event tags.

## Evaluation task & metrics

Our eval harness sends the questions to the Planner Agent, traces the agent's execution and records the output to compare to the answer key. This means we can re-evaluate past runs without actually running the agents again.

We evaluate the system at two levels:

1. Individual steps. For each of Planner Agent’s tasks, we check accuracy of intent, metric and date range. FWe compare the current value, baseline, change, and available breakdowns with the reference values. For event attribution we look at recall (total correct predictions divided by total events) and precision (correct predictions of a specific class divided by total predicted events of that class).

2. End-to-end results. We check whether the agent follows the required steps, completes the intended task, and produces a report whose numbers match the source data. We also review whether the explanation given in the final report addresses the question and stays within what the evidence supports. In the event a reason cannot be identified, the agent should inform the user. Additionally, we also track median and 95th percentile task time, total model calls, tool calls, and model timeouts.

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
