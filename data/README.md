# Data

| File | Content |
|---|---|
| `export_thelook.py` | Downloads the BigQuery dataset `thelook_ecommerce` to `base/` (parquet) |
| `data_eda.ipynb` | EDA; Section 8 lists every decision behind the metrics |
| `schema.md` | Tables, columns, primary keys, foreign keys and how to join them |
| `metric_registry.json` | Machine-readable metric definitions used by the agent |

## Metrics

Notation: `Σ x` = sum of x, `# x` = number of distinct x. Orders are dated by `orders.created_at`, sessions by their first event, users by `users.created_at`. Only data before `2026-11-26` is used.

| 指标 | Formula |
|---|---|
| 支付 GMV | `paid_gmv = Σ order_items.sale_price where orders.status ≠ 'Cancelled'` |
| 净 GMV | `net_gmv = paid_gmv − Σ order_items.sale_price where orders.status = 'Returned'` |
| 订单数 | `orders = # orders.order_id where orders.status ≠ 'Cancelled'` |
| 流量 | `sessions = # events.session_id` |
| 转化率 | `conversion_rate = # events.session_id with a purchase event / sessions` |
| 毛 GMV | `gross_gmv = Σ order_items.sale_price` |
| 每件价值 | `value_per_item = gross_gmv / # order_items.id` |
| 取消率 | `cancel_rate = Σ order_items.sale_price where orders.status = 'Cancelled' / gross_gmv` |
| 退货率 | `return_rate = (paid_gmv − net_gmv) / paid_gmv` |
| 客单价 | `aov = paid_gmv / orders` |
| 每单件数 | `items_per_order = # order_items.id where orders.status ≠ 'Cancelled' / orders` |
| 每件支付金额 | `paid_value_per_item = paid_gmv / # order_items.id where orders.status ≠ 'Cancelled'` |
| 毛利 | `gross_margin = Σ (order_items.sale_price − products.cost) where orders.status ≠ 'Cancelled'` |
| 毛利率 | `margin_rate = gross_margin / paid_gmv` |
| 新用户数 | `new_users = # users.id` |
| 下单用户数 | `buyers = # orders.user_id where orders.status ≠ 'Cancelled'` |
| 复购率 | `repeat_purchase_rate = # buyers with an order after their first non-cancelled order / buyers` |

Returns count only if `orders.returned_at < 2026-11-26`, so net GMV and return rate are not final for the last 14 days.

## How a metric change is explained

Any metric can be the starting point. A change is explained in two ways:

**1. By formula**, for metrics that are a product of other metrics:

```
paid_gmv     = gross_gmv × (1 − cancel_rate)
net_gmv      = paid_gmv × (1 − return_rate)
gross_gmv    = sessions × conversion_rate × value_per_item      (within ~1% per week)
aov          = items_per_order × paid_value_per_item
gross_margin = paid_gmv × margin_rate
```

**2. By dimension**, for every metric: split it by each allowed dimension (`dimensions` in the registry) and find where the change is concentrated. For counts and sums (e.g. `sessions`, `orders`, `new_users`) the slices add up to the change. For rates (e.g. `conversion_rate`, `return_rate`, `margin_rate`) the change of each slice is split into a rate effect (the slice's own rate moved) and a mix effect (the slice's share moved).

Examples: a drop in `new_users` is split by `acquisition_channel`; a rise in `return_rate` is split by `category` or `distribution_center`; a drop in `margin_rate` is split by `category` to see whether low-margin products gained share.

## How the registry is used

Each metric in `metric_registry.json` has a `description`, a `formula`, a `sql`, a `decomposition` and the `dimensions` it may be split by. Each SQL has placeholders:

- `{start}`, `{end}`: the time range.
- `{dimension}`, `{joins}`, `{group_by}`: empty for a total. To split by a dimension, take `dimensions[<dimension>][<metric base>]` and fill in its column, its join and `GROUP BY 1`.

The agent never writes metric SQL itself: it picks a metric, a time range and a dimension, and the SQL is assembled from the registry. Every number is therefore computed the same way.

**Drill-down example: "Why did GMV drop last week?"**

1. **Detect.** Run `paid_gmv` for last week and for the 4 weeks before: −10.6%.
2. **Decompose.** `paid_gmv = gross_gmv × (1 − cancel_rate)`, then `gross_gmv = sessions × conversion_rate × value_per_item`. Run each factor for both periods: only `conversion_rate` dropped (−11.5%).
3. **Drill down.** `conversion_rate` may be split by `browser`, `session_channel`, `visitor_type`. Run it by `browser` for both periods: Safari fell from 0.62 to 0.43, the other browsers are flat.
4. **Explain.** Look up business events for that week and browser (e.g. a Safari release), then write the report.

Without the registry, the agent could split conversion rate by product category (meaningless), date GMV by the wrong timestamp, or join tables differently on each run.

## Tables

Table schemas, primary keys and relationships are in [schema.md](schema.md).
