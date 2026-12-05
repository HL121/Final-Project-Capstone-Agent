# Business records and continuous-world simulation

The catalog contains nine event families and 70 English record templates (including 14 routine-background variants). Generation uses one shared source snapshot: events execute in chronological order against the current world, and overlapping events compose on the same records. Investigation windows are evaluation selections within this world, not independent database copies.

## Files

- `events/event_catalog.json`: author-only template catalog and structured mechanism contracts.
- `events/event_catalog.md`: readable template listing.
- `events/public_event.schema.json`: schema for individual public event records.
- `events/scenario.schema.json`: schema for the private generated effect configuration.
- `generate_scenarios.py`: reproducible generation, supported injections and actual-impact calculations.

## Run

```bash
uv run python data/business-records/generate_scenarios.py --plan-only
uv run python data/business-records/generate_scenarios.py --total 20 --seed 42
```

The default total means 20 investigation windows, not 20 log rows. Allocation: 8 single-business, 4 multi-business, 3 collection-failure, 3 no-effect controls and 2 insufficient-evidence windows. Active windows can overlap; no-effect controls are scheduled separately where possible. Design categories do not guarantee statistical significance or exclude linked-order spillover.

```bash
uv run python data/business-records/generate_scenarios.py \
  --total 40 --seed 123 \
  --ratios '{"single_business":0.40,"multi_business":0.20,"collection_failure":0.15,"no_anomaly":0.15,"insufficient_evidence":0.10}' \
  --min-strength 0.25 --max-strength 0.55 \
  --output data/business-records/generated-custom
```

`--start` and `--end` bound effect-window Mondays. Each effect selects eligible records in a seven-day left-closed, right-open window. Strength is a fraction of eligible mutation units, not a promised metric percentage. Output paths must not exist; source data is never overwritten.

## Output

- `records.json`: public business-event logs only. No seeds, selected IDs, design types or numeric answers are exposed. Event IDs are role-free (`event_<16 hex>`, see `MCP/events/public_records.py`) and `source_ref` is `<source>:<event_id>`.
- `event_id_map.json`: evaluation-only mapping from public event IDs to the internal IDs used in `ground_truth.json` and `simulation_config.json`. Never serve it to the agent.
- `ground_truth.json`: evaluation-only final-world measurements and ordered marginal impacts for all investigation windows.
- `simulation_config.json`: private generation settings, selected units, mechanism configuration and dataset table paths.
- Modified `orders.parquet` and `order_items.parquet` are stored directly in the output directory; modified events are stored as `events/<year>.parquet`, partitioned like `data/base/events`. Unchanged tables reference `data/base`.

Resolve `dataset.table_paths` in simulation_config.json relative to the output directory. Each path is either a parquet file or a year-partitioned events directory (generated or original). Use a changed table as a full replacement, not an append to its source. No common tables are duplicated. Keep data/base accessible.

Only records.json and authorized table query results may be exposed to the agent. Filter public records by recorded_at for a requested observation time. Private configuration and ground truth must be excluded from agent tools and context. A visibility label in JSON alone does not enforce access control.

## Evaluation readiness

The current ground truth contains 12 aggregate metrics per generated investigation window, injection deltas, previous-week deltas and private mechanism/scope information. It does not yet contain a question bank, per-query reference answers, complete slice-level truth, a scoring harness or report claim-to-evidence traces. Query accuracy requires trusted reference queries against the final injected data. Attribution accuracy needs explicit event/slice acceptance rules including multiple valid causes and insufficient evidence. Numeric hallucination scoring requires extracting report claims and checking their metric, scope, time, units and rounding against trusted results; the current aggregate answers alone are insufficient.

## Time and joint effects

Order mutations select by orders.created_at; session mutations select by session start. Selected historical changes persist, but new records after the effect window are not automatically targeted. Whole-order integrity may require modifying sibling items and linked sessions outside the target window. Shipping and return consequences may appear later. Events do not automatically undo canceled orders or restore lost sales at the window end.

Effects execute by start time, investigation identifier, then effect index for simultaneous entries. The original session-to-item mapping remains a private identity bridge even if later observation failures hide logs. Final-world ground truth is recalculated after all effects, so overlapping events appear together. Per-effect marginal impacts are measured when applied; they depend on order and are not unique causal contributions. A previous-week baseline can itself contain earlier events. Snapshot order statuses are not historical point-in-time reconstructions.

## Implemented mechanisms

Traffic reductions, purchase completion failure, whole-order cancellation and returns, category sales reweighting, shipping delay, purchase-log loss, full-session log loss and channel misclassification. Mix removes whole orders outside a featured category; it preserves prices and can affect other categories and traffic. Traffic increase, visitor mix, navigation mix, direct product substitution, basket size, delivery-only delay, duplicated page reports, registration volume and repeat-order activity remain unimplemented.

Routine no-change records provide background context. Insufficient-evidence investigations omit the primary public record. No-effect controls do not modify data; raw noise and nearby linked-order spillover can still be observed. Rich competing hypotheses, memory-linked sequences and formal anomaly scoring remain evaluation extensions.

Preexisting orphan or incomplete order records are excluded consistently before measuring injection impact, and row counts are recorded. Other source rows, including those after the fixed analysis cutoff, are retained; analyze only timestamps before 2026-11-26 UTC. Returns require mature observation windows. Implemented integrity checks cover keys, order totals, statuses, lifecycle chronology and session attribute consistency; collection-only mutations preserve the current transaction state.


## Competing event records and audit

The generator now adds one no-injected-impact competing record per investigation window: a later-onset cart release, a checkout release with a different browser scope, or a simultaneous channel creative refresh. These records do not declare themselves harmless. Their role and lack of injected effect are private metadata. Temporal, scope and mechanism checks help investigate them, but do not guarantee that observational evidence uniquely identifies the true external cause.

Run the reproducible data audit with:

```bash
uv run python data/business-records/audit_scenarios.py
```

The audit compares target-slice metrics in the final world against a cleaned source baseline, compares them against four preceding observed weeks, and checks the saved aggregate ground truth. The two-standard-deviation screen is exploratory, with only four historical points; it is not a calibrated anomaly test or agent attribution score. Audit artifacts contain private evaluation information and must not be exposed to the agent. Explicit mild-impact cases have not yet been added.

## Manual strength overrides

`--strength-overrides` accepts a JSON file mapping investigation IDs to mechanism fractions. This overrides only named mechanisms, while retaining the same seed, dates and default planning allocation. The ordinary random-strength draw is still consumed. Later random sampling within the edited investigation can change when a different number of records is selected; untouched investigations keep their independent seeds.

```bash
uv run python data/business-records/generate_scenarios.py \
  --strength-overrides data/business-records/strength_overrides.json \
  --output data/business-records/generated-custom
```

For example, `{"case_005":{"return":1.0}}` returns every currently eligible order in that case, not every order and not a 100-percentage-point return-rate increase. Overrides must lie in (0, 1]. A full override can still produce a weak aggregate signal if too few units qualify. Rerun the audit before treating the result as a clear anomaly. Overrides are stored with the generated private settings.

The strengthened three-case configuration additionally uses `--overridden-return-tail-days 12`. This explicitly allows manually overridden return cases to include orders delivered during the following observation days, leaving two days for the simulated return before the 14-day observation tail ends. Other return cases keep their original eligibility. This is a scope/precondition adjustment, not merely a stronger fraction; actual eligible counts and the delivery tail are recorded privately.


## Rich background and mild effects

For the default 20 primary investigation windows, exactly 51 routine records are rendered: 8 checks, 8 page-style changes, 8 product-information edits, 7 decorative creative changes, 7 equivalent-card merchandising maintenance records, 7 warehouse maintenance records, and 6 customer-service/registration-guide records. Counts scale for other primary totals. These are documented no-injected-impact simulation assumptions, not a claim that such changes can never affect a real business. Their roles are private.

`--mild-total` defaults to 6 additional independent time windows in the same shared world: three small traffic reductions and three small purchase-completion changes, sampled at 1.5% to 3% of eligible units. Primary dates and seeds stay fixed. Mild windows are placed at least 14 days from primary window starts to avoid direct overlap; historical baselines can still contain earlier events. Mild examples use creative-refresh or cart-release records rather than severe-failure narratives. Six mild records are added to the public log; primary distractors stay at 20. This yields 26 total investigation windows, 27 injected events (including two hidden), and 96 public records: 19 primary-impact, 6 mild-impact, 51 background, 20 distractors.

The sampling fraction does not guarantee a small aggregate effect: whole-order spillover can amplify it. Check each mild event's measured impact and the audit before using it as a negative anomaly-control label. The audit's significance screen is not the definition of mildness.
