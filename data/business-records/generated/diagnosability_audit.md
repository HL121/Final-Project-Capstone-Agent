# Data diagnosability audit

## Event counts

| Category | Count |
|---|---:|
| total_public_logs | 96 |
| effect_events_including_hidden | 27 |
| public_effect_events | 25 |
| hidden_effect_events | 2 |
| explicit_small_effect_events | 6 |
| primary_effect_events | 21 |
| background_group_counts | {'routine_checks': 8, 'page_styles': 8, 'product_information': 8, 'campaign_creatives': 7, 'merchandising_maintenance': 7, 'warehouse_maintenance': 7, 'customer_operations': 6} |
| no_injected_effect_public_events | 71 |
| routine_no_effect_events | 51 |
| competing_no_effect_events | 20 |
| effect_selection_fraction_range | [0.0191, 1.0] |
| scope_effects_checked | 27 |
| expected_direction_visible | 27 |
| mild_signal_visible | 6 |
| exploratory_two_std_signals | 21 |

## Scope-level signals

| Investigation | Mechanism | Metric | Clean | Final | Expected direction | Exploratory 2-SD |
|---|---|---|---:|---:|---|---|
| case_020 | conversion | conversion_rate | 0.3300 | 0.1980 | True | True |
| case_002 | cancel | cancel_rate | 0.1743 | 0.5343 | True | True |
| case_005 | conversion | conversion_rate | 0.3351 | 0.1627 | True | True |
| case_005 | return | return_rate | 0.0337 | 0.3196 | True | True |
| case_012 | traffic | sessions | 876.0000 | 564.0000 | True | True |
| case_012 | return | return_rate | 0.1026 | 0.2129 | True | True |
| case_018 | cancel | cancel_rate | 0.2578 | 0.4093 | True | True |
| case_018 | traffic | sessions | 883.0000 | 518.0000 | True | True |
| case_004 | mix | category_gross_gmv_share | 0.0389 | 0.1045 | True | True |
| case_019 | mix | category_gross_gmv_share | 0.0392 | 0.0633 | True | False |
| mild_004 | conversion | conversion_rate | 0.4075 | 0.3925 | True | False |
| mild_003 | traffic | sessions | 903.0000 | 881.0000 | True | True |
| case_014 | traffic | sessions | 225.0000 | 103.0000 | True | True |
| case_014 | conversion | conversion_rate | 0.4009 | 0.1581 | True | True |
| case_013 | traffic | sessions | 639.0000 | 359.0000 | True | True |
| mild_006 | conversion | conversion_rate | 0.4202 | 0.4098 | True | False |
| case_009 | conversion | conversion_rate | 0.4477 | 0.2955 | True | True |
| case_017 | fulfillment | mean_shipping_hours | 35.9274 | 62.4791 | True | True |
| case_006 | session_loss | sessions | 435.0000 | 232.0000 | True | True |
| mild_001 | traffic | sessions | 1039.0000 | 1008.0000 | True | False |
| case_008 | mix | category_gross_gmv_share | 0.1822 | 0.2602 | True | True |
| case_003 | purchase_loss | conversion_rate | 0.5300 | 0.2795 | True | True |
| case_010 | channel_error | sessions | 272.0000 | 125.0000 | True | True |
| mild_002 | conversion | conversion_rate | 0.5362 | 0.5171 | True | False |
| case_015 | conversion | conversion_rate | 0.5120 | 0.2470 | True | True |
| case_001 | return | return_rate | 0.0732 | 0.3494 | True | True |
| mild_005 | traffic | sessions | 1320.0000 | 1289.0000 | True | False |

## Limits

- Effect and small-effect categories refer to configured mechanisms, not significance.
- No causal confirmation is possible from a temporal event match alone.
- Scope-mismatched competitors can still share data spillover; evaluate actual slices.
- Later-onset competitors require daily onset checks; this audit does not prove they are excluded.
- No agent has been run. This is a data-readiness audit, not attribution accuracy.
