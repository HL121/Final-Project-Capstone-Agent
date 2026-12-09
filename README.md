# DeltaLens: find out why a metric moved

**Deployed agent:** TODO: add the Cloud Run URL (sign in with a columbia.edu account)

DeltaLens is an analytics agent that answers both what a business metric is and why it changed.
Fetching a number is the easy part of analytics work. The slow part is explaining a change:
when a key metric drops, an analyst spends hours to days slicing the data and asking other teams
what they shipped. Chat-with-your-data tools stop at the number, and when asked why, an LLM tends
to invent a plausible cause with figures that do not match the data. In DeltaLens, code breaks a
change into its drivers and drills into segments, so the model never computes a figure. The
affected segment is then matched against a log of business events such as releases, campaigns
and operational changes, and events whose timing or scope does not fit are ruled out. A Critic
agent checks the report number by number before anyone sees it, every figure links to the query
behind it, and follow-up questions keep the context of earlier turns and earlier analyses.
DeltaLens is not tied to one industry. It learns the business from a metric registry
(`data/metric_registry.json`), which defines each metric's SQL, its dimensions and how it
decomposes into drivers. To use DeltaLens for a different business, write a registry for that
business's tables and connect its event log. The analysis logic does not change. Only the
business name in the agent prompts and the display labels for metrics need updating. This deployment runs on
the theLook e-commerce dataset, with known anomalies injected so that the answers can be
checked.

## Three tasks to try

Open the deployed agent and click **New analysis** before each task.

### Task 1: Query data

1. Enter: `What were the top 5 categories by paid GMV in the last 7 days?`

**Expected:**
- A ranked bar chart and a table of five product categories by paid GMV.
- The assumption note at the top states the exact 7-day period used, which ends on the last
  day of available data.
- Below the chart are the SQL, a CSV download and the query ID. Clicking the query ID opens the
  logged SQL and its rows.

### Task 2: Explain a change with a verified report

This task takes a few minutes.

1. Enter: `Why did the conversion rate drop from 2026-08-03 to 2026-08-09? Please write a report.`
2. Watch the progress steps (routing, attribution, report, Critic), then read the report.

**Expected:**
- The report header carries a **Verified by Critic** badge.
- The change is flagged as outside the usual range.
- The breakdown shows that the drop comes from fewer purchasing sessions, not from less traffic.
- The browser drilldown names **Firefox** as the main driver.
- *Related business events* shows **"Release an updated checkout form"** scoped to Firefox,
  starting the day the drop began.
- *Factors ruled out* excludes the same release for Chrome because its scope does not match.
- Clicking any underlined number opens the query it came from.

### Task 3: Follow-up questions in one conversation

Send these three messages in the same conversation:

1. `What was the conversion rate by browser from 2025-01-20 to 2025-01-26?`
2. `What about the week before?`
3. `Show sessions instead.`

**Expected:**
1. A chart of conversion rate by browser. Chrome is clearly the lowest, and there is no
   "Interpreted as" line.
2. *Interpreted as: … conversion rate by browser from 2025-01-13 to 2025-01-19.* Only the period
   changed. Chrome is back in line with the other browsers.
3. *Interpreted as: … sessions by browser from 2025-01-13 to 2025-01-19.* Only the metric
   changed, and it kept the period from message 2 rather than message 1.

## Concepts used

| Group | Concepts | What they do  | Files |
|---|---|---|---|
| Text2SQL | Text2SQL; Permissions on your data access; Generating charts | The Query Agent turns a question into SQL over governed metric definitions. The SQL tool accepts only a single read-only SELECT, with row and time limits, and can read only the business tables, so the evaluation answer key is out of reach. Each user can open only their own results and queries. The Report Agent chooses the chart type, axes and highlights for each result | `agent/query_agent/query.py`, `MCP/metrics/run_sql.py`, `MCP/metrics/db.py`, `app.py`, `agent/report_agent/report_agent.py` |
| Multi-Agent | Router pattern; Parallel fan-out; Generator/Critic pattern | The Planner routes each question to the Query or Attribution agent. A question with several parts is split up and the parts run concurrently. The Report Agent drafts the report, and the Critic audits every number and claim and returns it for revision | `agent/planner_agent/planner_routing.py`, `agent/planner_agent/planner.py`, `agent/report_agent/report_agent.py`, `agent/critic_agent/critic.py` |
| Memory and Context | Memory across sessions; Context trimming | Each finished turn is saved as a short summary of question, metrics, period and status, with no data rows, in Firestore. Follow-ups read only the last few turns of the chat. "My previous analysis" reads a few matching past analyses from other chats. The question is rewritten into a standalone one, so downstream agents never see the history | `agent/memory_feature/memory.py`, `agent/memory_feature/memory_store.py` |
| Coding Agents | Using your own MCP Server | Two MCP servers built for this project. The Metrics server serves metric definitions and runs SQL. The Events server searches the business event log. The Query Agent uses the Metrics server, and the Attribution Agent uses both | `MCP/metrics/server.py`, `MCP/events/server.py` |
| Evaluation | Offline eval suite | A benchmark of 33 cases across 25 scenarios of injected business events, each asked in three wordings, with a separate answer key the agent never sees. The harness runs every question through the Planner, records full traces of model and tool calls, and scores routing, metric values, contributions, event recall and precision, report number provenance, workflow steps, latency and cost with deterministic checks. Saved runs can be rescored without calling the model | `evaluation/runner.py`, `evaluation/scorers.py`, `evaluation/tracing.py`, `data/benchmark/benchmark.json`, `evaluation/report.md` |
| Tools and Harnesses | Structured output | Every agent returns a typed Pydantic object (route decision, SQL plan, investigation step, report draft, critic verdict), which code validates before using | `agent/planner_agent/planner_routing.py`, `agent/report_agent/report_agent.py`, `agent/critic_agent/critic.py` |

## Evaluation results

Full results are in [`evaluation/report.md`](evaluation/report.md), and the design and risks are in [`DESIGN.md`](DESIGN.md). In brief, over 99 trials (33 cases, three wordings each):

- Execution passed in 93 trials. Every trial that the Planner routed correctly also matched the reference metric values and baselines.
- The wording of a question still affects routing: Planner passes ranged from 19 to 31 of 33 across the three wordings.
- Event attribution needs human review before acting on it: 44.8% of expected event links were recovered, and 60.3% of predicted links with known labels were correct.
- Median task time was about two and a half minutes, at about $0.46 of model cost per trial.
