# DeltaLens Evaluation Report

## Takeaways

- **DeltaLens is useful for a first-pass investigation.** Across 99 trials, 93 passed the execution check. All 79 trials that passed the Planner check matched the core reference values. Analysts can use those numbers and breakdowns to narrow an investigation.
- **Wording still affects routing.** Under the same configuration, Planner passes rose from 19/33 in v2 to 31/33 in v3. Twelve earlier failures recovered. Both cancellation-rate cases still went to Query in v2 and v3.
- **Event attribution needs review before business action.** The agent recovered 47 of 105 expected event links (44.8%). Of 78 predicted links with known labels, 47 were correct (60.3%). These scores measure recovery of simulator labels. Complex event patterns in production have yet to be validated.
- **End-to-end review is incomplete.** The current review found 2 confirmed passes and 24 confirmed failures. Another 73 reports still need review. There is no final end-to-end pass rate.

## Overall metrics

We evaluated 33 cases across 25 scenarios, with one trial per question version, for 99 trials. All three runs used the same benchmark. v2 and v3 used the same run configuration. v1 ran before the Router retry change. A blocked shipping-time case and a separate four-case retry validation are excluded from these totals.

| Metric | v1 | v2 | v3 | Combined |
| --- | ---: | ---: | ---: | ---: |
| Execution passed | 29/33 | 31/33 | 33/33 | 93/99 (93.9%) |
| Planner passed | 29/33 | 19/33 | 31/33 | 79/99 (79.8%) |
| Core numbers matched | 29/33 | 19/33 | 31/33 | 79/99 (79.8%) |
| Report number check passed | 29/33 | 18/33 | 31/33 | 78/99 (78.8%) |
| Workflow checks passed | 29/33 | 18/33 | 31/33 | 78/99 (78.8%) |
| Event micro recall | 17/35 | 13/35 | 17/35 | 47/105 (44.8%) |
| Event micro precision (known labels) | 17/30 | 13/25 | 17/23 | 47/78 (60.3%) |
| Event scope checks passed | 12/12 | 7/7 | 15/15 | 34/34 |
| Predicted event links / links with unknown labels | 31 / 1 | 28 / 3 | 23 / 0 | 82 / 4 |
| End-to-end review: pass / fail / awaiting review | 1 / 5 / 27 | 1 / 15 / 17 | 0 / 4 / 29 | 2 / 24 / 73 |

Core checks cover the current value, baseline, absolute and relative change, baseline standard deviation, anomaly score, anomaly rule label, and baseline windows. Event recall pools the expected labels across trials. Precision excludes predicted links with unknown labels. A trial that never enters attribution can still contribute a missed event to recall.

| Output status | v1 | v2 | v3 | Combined |
| --- | ---: | ---: | ---: | ---: |
| OK | 23 | 21 | 23 | 67 |
| Inconclusive | 5 | 1 | 9 | 15 |
| Partial | 1 | 0 | 1 | 2 |
| Needs clarification | 0 | 9 | 0 | 9 |
| Error | 4 | 2 | 0 | 6 |

### End-to-end review

Of the 99 trials, 78 passed the execution, routing, core number, and report number checks. Twenty-one failed at least one check. A report spot check confirmed two passes for the Email sessions case and three further failures where a report overstated the scope of a change or ruled out an event more broadly than the evidence allowed. This brings the total to 24 confirmed failures. The 73 remaining reports still need an independent review for supported claims, correct scope, and clear uncertainty. An inconclusive answer can pass if it explains what the evidence supports. The automated summaries still mark report semantics and end-to-end checks as uncovered.

### Cost and performance

| Metric | v1 | v2 | v3 | Combined |
| --- | ---: | ---: | ---: | ---: |
| Median / P95 task time (seconds) | 154.5 / 290.6 | 129.0 / 261.4 | 176.2 / 281.3 | 156.0 / 276.0 |
| Trial timeouts | 0 | 0 | 0 | 0 |
| Average model requests / tool attempts | 10.24 / 73.48 | 7.85 / 45.30 | 11.18 / 71.18 | 9.76 / 63.32 |
| Recorded model cost per trial | $0.49 | $0.35 | $0.54 | $0.46 |

The runs recorded **$45.66 in model cost**, averaging about **120,000 input tokens** and **32,000 output tokens** per trial. Five trials recorded no model usage in the task output, so the estimate may miss some failed requests. Hosting and storage are separate.

Model requests can time out even when a trial finishes. v1 had four Router errors. The Router retry recovered one request timeout in v2 and two in v3. v2 still had one Query error and one Report error from timeouts. Seven v3 attribution trials saw a model timeout or a 429 and returned an inconclusive result.

## Breakdown by scenario and metric

Each scenario cell shows **Planner passes · event recall / event precision with known labels**. Each score is shown as a numerator and denominator. A dash means the score has no denominator. The last row is a subset of the multiple-business-event group.

| Scenario type | Cases | Scenarios | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- |
| Single business event | 7 | 7 | 6/7 · 5/7 / 5/8 | 1/7 · 1/7 / 1/2 | 6/7 · 4/7 / 4/4 |
| Multiple business events | 12 | 4 | 11/12 · 9/20 / 9/14 | 9/12 · 9/20 / 9/11 | 11/12 · 8/20 / 8/12 |
| Mild effect | 6 | 6 | 5/6 · 1/6 / 1/1 | 3/6 · 2/6 / 2/2 | 6/6 · 3/6 / 3/3 |
| Tracking failure | 3 | 3 | 3/3 · 2/2 / 2/2 | 2/3 · 1/2 / 1/2 | 3/3 · 2/2 / 2/2 |
| Insufficient evidence | 2 | 2 | 2/2 · — / 0/1 | 1/2 · — / — | 2/2 · — / 0/1 |
| No injected anomaly | 3 | 3 | 2/3 · — / 0/4 | 3/3 · — / 0/8 | 3/3 · — / 0/1 |
| Multiple causes for one metric (subset) | 4 | 4 | 4/4 · 3/8 / 3/4 | 4/4 · 4/8 / 4/5 | 4/4 · 3/8 / 3/5 |

Planner passes by business metric:

| Business metric | Cases | v1 | v2 | v3 |
| --- | --- | --- | --- | --- |
| `cancel_rate` | 2 | 2/2 | 0/2 | 0/2 |
| `conversion_rate` | 9 | 8/9 | 0/9 | 9/9 |
| `gross_gmv` | 3 | 2/3 | 0/3 | 3/3 |
| `net_gmv` | 4 | 4/4 | 4/4 | 4/4 |
| `paid_gmv` | 3 | 2/3 | 3/3 | 3/3 |
| `return_rate` | 3 | 3/3 | 3/3 | 3/3 |
| `sessions` | 9 | 8/9 | 9/9 | 9/9 |

## Case outcomes

Each version cell shows **final output · Planner result · event recall / event precision with known labels**. A query or compound query in this table missed the expected attribution task. The reference values and anomaly label come from the benchmark.

### Single business event

| Scenario | Case | Reference: baseline → current | Anomaly rule label | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- | --- |
| case_020 | `case_020__conversion_rate` | 33.40% → 24.23% | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |
| case_002 | `case_002__cancel_rate` | 14.08% → 21.96% | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | Compound query · ✗ · 0/1 / — | Query · ✗ · 0/1 / — |
| case_004 | `case_004__gross_gmv` | $40,428.53 → $17,405.58 | ANOMALOUS | Router error · ✗ · 0/1 / — | Query · ✗ · 0/1 / — | Inconclusive · ✓ · 0/1 / — |
| case_019 | `case_019__gross_gmv` | $38,891.13 → $26,448.84 | NORMAL | Inconclusive · ✓ · 0/1 / — | Query · ✗ · 0/1 / — | Inconclusive · ✓ · 0/1 / — |
| case_013 | `case_013__sessions` | 2,034.5 → 1,748 | ANOMALOUS | OK · ✓ · 1/1 / 1/4 | OK · ✓ · 1/1 / 1/2 | OK · ✓ · 1/1 / 1/1 |
| case_009 | `case_009__conversion_rate` | 42.01% → 38.88% | NORMAL | OK · ✓ · 1/1 / 1/1 | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |
| case_015 | `case_015__conversion_rate` | 53.04% → 43.92% | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |

### Multiple business events

| Scenario | Case | Reference: baseline → current | Anomaly rule label | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- | --- |
| case_005 | `case_005__conversion_rate` | 33.95% → 22.71% | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |
| case_005 | `case_005__return_rate` | 11.49% → 15.11% | NORMAL | OK · ✓ · 1/2 / 1/1 | OK · ✓ · 1/2 / 1/1 | OK · ✓ · 0/2 / — |
| case_005 | `case_005__net_gmv` | $26,843.00 → $18,415.66 | ANOMALOUS | OK · ✓ · 1/2 / 1/1 | OK · ✓ · 1/2 / 1/1 | Inconclusive · ✓ · 0/2 / — |
| case_012 | `case_012__return_rate` | 11.39% → 12.45% | NORMAL | OK · ✓ · 1/2 / 1/2 | OK · ✓ · 1/2 / 1/2 | Inconclusive · ✓ · 0/2 / — |
| case_012 | `case_012__sessions` | 1,892.75 → 1,570 | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 |
| case_012 | `case_012__net_gmv` | $29,805.07 → $24,708.73 | NORMAL | OK · ✓ · 1/2 / 1/1 | OK · ✓ · 1/2 / 1/1 | OK · ✓ · 1/2 / 1/1 |
| case_018 | `case_018__cancel_rate` | 17.73% → 19.62% | NORMAL | OK · ✓ · 0/2 / 0/2 | Compound query · ✗ · 0/2 / — | Query · ✗ · 0/2 / — |
| case_018 | `case_018__sessions` | 1,908.75 → 1,561 | ANOMALOUS | Router error · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/2 |
| case_018 | `case_018__net_gmv` | $30,606.69 → $24,924.23 | ANOMALOUS | Inconclusive · ✓ · 0/2 / — | OK · ✓ · 1/2 / 1/1 | Partial report · ✓ · 1/2 / 1/2 |
| case_014 | `case_014__conversion_rate` | 39.32% → 33.28% | ANOMALOUS | OK · ✓ · 1/2 / 1/2 | Baseline clarification · ✗ · 0/2 / — | OK · ✓ · 1/2 / 1/2 |
| case_014 | `case_014__sessions` | 1,996 → 1,935 | NORMAL | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 |
| case_014 | `case_014__net_gmv` | $35,628.64 → $28,696.52 | NORMAL | OK · ✓ · 1/2 / 1/2 | OK · ✓ · 1/2 / 1/2 | OK · ✓ · 1/2 / 1/2 |

### Mild effect

| Scenario | Case | Reference: baseline → current | Anomaly rule label | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- | --- |
| mild_004 | `mild_004__conversion_rate` | 39.50% → 39.91% | NORMAL | Router error · ✗ · 0/1 / — | Baseline clarification · ✗ · 0/1 / — | Inconclusive · ✓ · 0/1 / — |
| mild_003 | `mild_003__sessions` | 2,025.25 → 1,966 | NORMAL | Inconclusive · ✓ · 0/1 / — | OK · ✓ · 1/1 / 1/1 | Inconclusive · ✓ · 0/1 / — |
| mild_006 | `mild_006__conversion_rate` | 41.67% → 40.51% | NORMAL | OK · ✓ · 0/1 / — | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |
| mild_001 | `mild_001__sessions` | 2,218.25 → 2,239 | NORMAL | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 |
| mild_002 | `mild_002__conversion_rate` | 51.70% → 51.07% | NORMAL | Inconclusive · ✓ · 0/1 / — | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |
| mild_005 | `mild_005__sessions` | 2,936.5 → 2,882 | NORMAL | Inconclusive · ✓ · 0/1 / — | Inconclusive · ✓ · 0/1 / — | OK · ✓ · 0/1 / — |

### Tracking failure

| Scenario | Case | Reference: baseline → current | Anomaly rule label | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- | --- |
| case_006 | `case_006__sessions` | 2,209.5 → 1,945 | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 | OK · ✓ · 1/1 / 1/1 |
| case_003 | `case_003__conversion_rate` | 49.66% → 46.79% | ANOMALOUS | OK · ✓ · 1/1 / 1/1 | Baseline clarification · ✗ · 0/1 / — | OK · ✓ · 1/1 / 1/1 |
| case_010 | `case_010__sessions` | 2,431.75 → 2,454 | NORMAL | OK · ✓ · — / — | OK · ✓ · — / 0/1 | Inconclusive · ✓ · — / — |

### Insufficient evidence

| Scenario | Case | Reference: baseline → current | Anomaly rule label | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- | --- |
| case_008 | `case_008__gross_gmv` | $62,020.80 → $48,073.89 | ANOMALOUS | OK · ✓ · — / 0/1 | Query error · ✗ · — / — | OK · ✓ · — / 0/1 |
| case_001 | `case_001__return_rate` | 12.12% → 15.01% | NORMAL | OK · ✓ · — / — | Report error · ✓ · — / — | Inconclusive · ✓ · — / — |

### No injected anomaly

| Scenario | Case | Reference: baseline → current | Anomaly rule label | v1 | v2 | v3 |
| --- | --- | --- | --- | --- | --- | --- |
| case_011 | `case_011__paid_gmv` | $29,078.49 → $41,306.11 | NORMAL | Router error · ✗ · — / — | OK · ✓ · — / 0/4 | OK · ✓ · — / — |
| case_016 | `case_016__paid_gmv` | $56,072.48 → $53,540.90 | NORMAL | OK · ✓ · — / 0/3 | OK · ✓ · — / 0/3 | Inconclusive · ✓ · — / — |
| case_007 | `case_007__paid_gmv` | $78,780.72 → $94,169.17 | ANOMALOUS | Partial report · ✓ · — / 0/1 | OK · ✓ · — / 0/1 | OK · ✓ · — / 0/1 |

## Detailed check counts

Each cell shows **PASS / FAIL / N/A / UNCOVERED**. A dash means the run recorded no such check. Contribution rows may cover fewer than 33 trials because not all trials reached each step or had a matching reference.

| Check | v1 | v2 | v3 |
| --- | --- | --- | --- |
| `execution` | 29 / 4 / 0 / 0 | 31 / 2 / 0 / 0 | 33 / 0 / 0 / 0 |
| `planner.intent` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `planner.metric` | 29 / 0 / 0 / 4 | 19 / 12 / 0 / 2 | 31 / 2 / 0 / 0 |
| `planner.start` | 29 / 0 / 0 / 4 | 19 / 12 / 0 / 2 | 31 / 2 / 0 / 0 |
| `planner.end` | 29 / 0 / 0 / 4 | 19 / 12 / 0 / 2 | 31 / 2 / 0 / 0 |
| `planner.baseline_start` | 29 / 0 / 0 / 4 | 31 / 0 / 0 / 2 | 33 / 0 / 0 / 0 |
| `planner.baseline_end` | 29 / 0 / 0 / 4 | 31 / 0 / 0 / 2 | 33 / 0 / 0 / 0 |
| `planner.report_requested` | 29 / 0 / 0 / 4 | 31 / 0 / 0 / 2 | 33 / 0 / 0 / 0 |
| `planner.report_declined` | 29 / 0 / 0 / 4 | 31 / 0 / 0 / 2 | 33 / 0 / 0 / 0 |
| `numeric.current_value` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.baseline_value` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.absolute_change` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.change_pct` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.baseline_sd` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.score` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.anomaly_rule` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `numeric.baseline_windows` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `contribution.step1` | 27 / 0 / 0 / 0 | 17 / 0 / 0 / 1 | 29 / 0 / 0 / 1 |
| `contribution.step2` | 13 / 0 / 0 / 14 | 7 / 0 / 0 / 11 | 13 / 0 / 0 / 17 |
| `contribution.step3` | 11 / 0 / 0 / 14 | 4 / 0 / 0 / 10 | 9 / 0 / 0 / 15 |
| `contribution.step4` | 1 / 0 / 0 / 16 | 1 / 0 / 0 / 9 | 3 / 0 / 0 / 17 |
| `localization.hit_at_k` | 0 / 0 / 33 / 0 | 0 / 0 / 33 / 0 | 0 / 0 / 33 / 0 |
| `events.synthetic_recall` | 11 / 16 / 6 / 0 | 7 / 20 / 6 / 0 | 13 / 14 / 6 / 0 |
| `events.labelled_precision` | 13 / 8 / 12 / 0 | 10 / 7 / 16 / 0 | 13 / 6 / 14 / 0 |
| `events.association_scope` | 12 / 0 / 16 / 5 | 7 / 0 / 20 / 6 | 15 / 0 / 16 / 2 |
| `query.result` | 0 / 0 / 33 / 0 | 0 / 0 / 33 / 0 | 0 / 0 / 33 / 0 |
| `report.structured_numbers` | 29 / 4 / 0 / 0 | 18 / 15 / 0 / 0 | 31 / 2 / 0 / 0 |
| `schedule.trace_integrity` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.tool_permissions` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.agent_route` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `schedule.report_stage` | 29 / 4 / 0 / 0 | 18 / 15 / 0 / 0 | 31 / 2 / 0 / 0 |
| `schedule.critic_stage` | 29 / 4 / 0 / 0 | 18 / 15 / 0 / 0 | 31 / 2 / 0 / 0 |
| `schedule.parameters` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.metric_definition_first` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.baseline_check` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `schedule.baseline_queries` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `schedule.reported_steps_traced` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.slice_before_event_evidence` | 27 / 0 / 6 / 0 | 18 / 0 / 15 / 0 | 30 / 0 / 3 / 0 |
| `schedule.scope_consistency` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.efficiency` | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 | 33 / 0 / 0 / 0 |
| `schedule.overall` | 29 / 4 / 0 / 0 | 18 / 15 / 0 / 0 | 31 / 2 / 0 / 0 |
| `planner.overall` | 29 / 4 / 0 / 0 | 19 / 14 / 0 / 0 | 31 / 2 / 0 / 0 |
| `report.semantic` | 0 / 0 / 0 / 33 | 0 / 0 / 0 / 33 | 0 / 0 / 0 / 33 |
| `end_to_end` | 0 / 0 / 0 / 33 | 0 / 0 / 0 / 33 | 0 / 0 / 0 / 33 |
| `contribution.step5` | 0 / 0 / 0 / 5 | 1 / 0 / 0 / 2 | 0 / 0 / 0 / 5 |
| `contribution` | 0 / 4 / 2 / 0 | 0 / 14 / 1 / 0 | 0 / 2 / 1 / 0 |
| `contribution.step6` | 1 / 0 / 0 / 1 | — | 1 / 0 / 0 / 0 |
| `contribution.step7` | 0 / 0 / 0 / 1 | — | 0 / 0 / 0 / 1 |

## Sources and limits

- Each question version was run once. The same-configuration v2/v3 comparison tests changes in wording. It does not estimate repeatability for the same question.
- Anomaly-rule checks measure agreement with the implemented rule. Simulator event scores leave open whether the agent can establish a cause from real business evidence.
- See the [benchmark](../data/benchmark/benchmark.json) and the aggregate summaries for [v1](runs/v1/summary.json), [v2](runs/v2/summary.json), and [v3](runs/v3/summary.json).
