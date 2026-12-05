# theLook Ecommerce — Schema

Source: BigQuery public dataset `bigquery-public-data.thelook_ecommerce`, a synthetic e-commerce clothing store. Snapshot taken with `data/export_thelook.py`, keeping rows with `created_at` before 2026-12-01 (UTC). Files are in `data/base/`.

All timestamps are UTC. Primary and foreign keys are **not declared** in the source (BigQuery has no table constraints for this dataset); they were inferred from column names and verified in `data/data_eda.ipynb` (Sections 2–3).

## Tables

| Table | Description | Primary key | One row is | Rows | File |
|---|---|---|---|---:|---|
| `distribution_centers` | Warehouses that ship products | `id` | one distribution center | 10 | `distribution_centers.parquet` |
| `products` | Product catalog | `id` | one product (SKU) | 29,120 | `products.parquet` |
| `users` | Registered customers | `id` | one registered user | 99,564 | `users.parquet` |
| `orders` | Order headers | `order_id` | one order | 123,800 | `orders.parquet` |
| `order_items` | Line items of orders | `id` | one item within an order | 178,084 | `order_items.parquet` |
| `inventory_items` | Physical stock units | `id` | one physical inventory unit | 490,597 | `inventory_items.parquet` |
| `events` | Website page events | `id` | one page event within a session | 2,408,296 | `events/<year>.parquet` |

---

## distribution_centers

Warehouses in the United States. Every product is shipped from exactly one distribution center.

**Primary key:** `id` — identifies one distribution center.

| Column | Type | Description |
|---|---|---|
| `id` | BIGINT | Distribution center ID (1–10) |
| `name` | VARCHAR | City and state, e.g. `Memphis TN`. Unique |
| `latitude` | DOUBLE | Latitude |
| `longitude` | DOUBLE | Longitude |
| `distribution_center_geom` | VARCHAR | Location as WKT `POINT(lon lat)`; duplicates `latitude` / `longitude` |

**Joins:** referenced by `products.distribution_center_id` and `inventory_items.product_distribution_center_id`.

---

## products

Product catalog. Prices are fixed: an item is always sold at `retail_price` (there are no discounts).

**Primary key:** `id` — identifies one product. `sku` is also unique and maps 1:1 to `id`.

| Column | Type | Description |
|---|---|---|
| `id` | BIGINT | Product ID |
| `cost` | DOUBLE | Unit cost (USD). Never above `retail_price`; median cost is ~49% of price |
| `category` | VARCHAR | Product category, 26 values (e.g. `Jeans`, `Swim`, `Outerwear & Coats`) |
| `name` | VARCHAR | Product name. 2 nulls; ~200 names contain encoding artifacts (`Â`) |
| `brand` | VARCHAR | Brand, ~2.8k values. 24 nulls |
| `retail_price` | DOUBLE | List price (USD); equals the sale price of every item sold |
| `department` | VARCHAR | `Men` or `Women`. Women's products are bought only by female users, men's only by male users |
| `sku` | VARCHAR | Stock keeping unit, 32-character hex code. Unique |
| `distribution_center_id` | BIGINT | Distribution center that ships the product |

**Joins:**
- `products.distribution_center_id` → `distribution_centers.id` (many products to one center)
- Referenced by `order_items.product_id` and `inventory_items.product_id`

---

## users

Registered customers. Guests (visitors who never log in) are not in this table.

**Primary key:** `id` — identifies one registered user.

| Column | Type | Description |
|---|---|---|
| `id` | BIGINT | User ID |
| `first_name` | VARCHAR | First name |
| `last_name` | VARCHAR | Last name |
| `email` | VARCHAR | Email. **Not unique** (synthetic addresses collide); identify users by `id` only |
| `age` | BIGINT | Age, 12–70 |
| `gender` | VARCHAR | `F` or `M` |
| `state` | VARCHAR | State / province |
| `street_address` | VARCHAR | Street address |
| `postal_code` | VARCHAR | Postal code (international formats) |
| `city` | VARCHAR | City (mixed languages, ~8k values) |
| `country` | VARCHAR | Country, 15 values. Spain appears as both `Spain` and `España`; Brazil is spelled `Brasil` |
| `latitude` | DOUBLE | Latitude |
| `longitude` | DOUBLE | Longitude |
| `traffic_source` | VARCHAR | **Acquisition channel** at sign-up: `Search`, `Organic`, `Facebook`, `Email`, `Display`. Not the same as `events.traffic_source` |
| `created_at` | TIMESTAMP WITH TIME ZONE | Sign-up time |
| `user_geom` | VARCHAR | Location as WKT `POINT(lon lat)`; duplicates `latitude` / `longitude` |

**Joins:** referenced by `orders.user_id`, `order_items.user_id` and `events.user_id`.

---

## orders

Order headers. Status and lifecycle timestamps are recorded per order and are identical for all items of the order.

**Primary key:** `order_id` — identifies one order. IDs are not in time order; sort by `created_at`.

| Column | Type | Description |
|---|---|---|
| `order_id` | BIGINT | Order ID |
| `user_id` | BIGINT | User who placed the order |
| `status` | VARCHAR | `Processing`, `Shipped`, `Complete`, `Returned`, `Cancelled` |
| `gender` | VARCHAR | Copy of `users.gender` (always equal) |
| `created_at` | TIMESTAMP WITH TIME ZONE | **Order time.** The only column to use for dating orders, items and revenue |
| `returned_at` | TIMESTAMP WITH TIME ZONE | Return time; set only when `status = 'Returned'`. Can be after the snapshot cutoff |
| `shipped_at` | TIMESTAMP WITH TIME ZONE | Ship time; set for `Shipped`, `Complete`, `Returned` |
| `delivered_at` | TIMESTAMP WITH TIME ZONE | Delivery time; set for `Complete`, `Returned` |
| `num_of_item` | BIGINT | Number of items in the order (1–4) |

Lifecycle order is always `created_at ≤ shipped_at ≤ delivered_at ≤ returned_at`. Orders ship within 3 days, deliver within 5 days of shipping, and are returned within ~11 days of the order.

**Joins:**
- `orders.user_id` → `users.id` (many orders to one user)
- Referenced by `order_items.order_id` (one order to 1–4 items)

---

## order_items

Line items: one row per item in an order. This is the table for revenue (`sale_price`).

**Primary key:** `id` — identifies one item within an order.

| Column | Type | Description |
|---|---|---|
| `id` | BIGINT | Order item ID |
| `order_id` | BIGINT | Order the item belongs to |
| `user_id` | BIGINT | User; always equals the order's `user_id` |
| `product_id` | BIGINT | Product sold |
| `inventory_item_id` | BIGINT | Physical inventory unit sold. Unique |
| `status` | VARCHAR | Always equals `orders.status` |
| `created_at` | TIMESTAMP WITH TIME ZONE | Random offset from the order time (−4 h to +4 days). **Do not use as order time**; use `orders.created_at`. Used only to link items to purchase sessions in `events` |
| `shipped_at` | TIMESTAMP WITH TIME ZONE | Always equals `orders.shipped_at` |
| `delivered_at` | TIMESTAMP WITH TIME ZONE | Always equals `orders.delivered_at` |
| `returned_at` | TIMESTAMP WITH TIME ZONE | Always equals `orders.returned_at` |
| `sale_price` | DOUBLE | Price paid (USD); always equals `products.retail_price` |

**Joins:**
- `order_items.order_id` → `orders.order_id` (many items to one order)
- `order_items.product_id` → `products.id` (many items to one product)
- `order_items.inventory_item_id` → `inventory_items.id` (one to one)
- `order_items.user_id` → `users.id` (many items to one user)

---

## inventory_items

Physical stock units. One product has many units; each unit is sold at most once. Product attributes are copied from `products`.

**Primary key:** `id` — identifies one physical inventory unit.

| Column | Type | Description |
|---|---|---|
| `id` | BIGINT | Inventory unit ID |
| `product_id` | BIGINT | Product of this unit |
| `created_at` | TIMESTAMP WITH TIME ZONE | Time the unit entered stock |
| `sold_at` | TIMESTAMP WITH TIME ZONE | **Unreliable, do not use.** Never set for the units referenced by `order_items`, set for other units |
| `cost` | DOUBLE | Copy of `products.cost` |
| `product_category` | VARCHAR | Copy of `products.category` |
| `product_name` | VARCHAR | Copy of `products.name` (empty string where `products.name` is null) |
| `product_brand` | VARCHAR | Copy of `products.brand` (empty string where `products.brand` is null) |
| `product_retail_price` | DOUBLE | Copy of `products.retail_price` |
| `product_department` | VARCHAR | Copy of `products.department` |
| `product_sku` | VARCHAR | Copy of `products.sku` |
| `product_distribution_center_id` | BIGINT | Copy of `products.distribution_center_id` |

For product attributes, read from `products` instead of the copies here.

**Joins:**
- `inventory_items.product_id` → `products.id` (many units to one product)
- `inventory_items.product_distribution_center_id` → `distribution_centers.id` (many units to one center)
- Referenced by `order_items.inventory_item_id` (one to one)

---

## events

Website page events. Events are grouped into sessions (one visit) by `session_id`. Sessions are the unit of traffic.

**Primary key:** `id` — identifies one page event. `(session_id, sequence_number)` is also unique and gives the order of events within a session.

| Column | Type | Description |
|---|---|---|
| `id` | BIGINT | Event ID |
| `user_id` | BIGINT | Logged-in user. **Null = guest session** (47% of events, 74% of sessions). Constant within a session |
| `sequence_number` | BIGINT | Step number within the session (1–13) |
| `session_id` | VARCHAR | Session (visit) ID, UUID |
| `created_at` | TIMESTAMP WITH TIME ZONE | Event time |
| `ip_address` | VARCHAR | IP address; effectively unique per session, cannot identify returning visitors |
| `city` | VARCHAR | City of the visit; equals the user's city for logged-in sessions |
| `state` | VARCHAR | State of the visit; equals the user's state for logged-in sessions |
| `postal_code` | VARCHAR | Postal code of the visit |
| `browser` | VARCHAR | `Chrome`, `Safari`, `Firefox`, `IE`, `Other`. Constant within a session |
| `traffic_source` | VARCHAR | **Session channel**: `Email`, `Adwords`, `Facebook`, `YouTube`, `Organic`. Constant within a session. Not the same as `users.traffic_source` |
| `uri` | VARCHAR | Page URL, e.g. `/product/20752` (contains the product ID), `/department/women/category/.../brand/...`, `/cart`, `/purchase` |
| `event_type` | VARCHAR | `home`, `department`, `product`, `cart`, `purchase`, `cancel`. `cancel` means an abandoned cart, unrelated to the order status `Cancelled` |

Guest sessions never contain a `purchase` event; logged-in sessions almost always end with one.

**Joins:**
- `events.user_id` → `users.id` (many events to one user; null for guests)
- No foreign key to orders. See "Linking events to orders" below.

---

## Join reference

| From | To | Join condition | Relationship | Match rate |
|---|---|---|---|---|
| `products` | `distribution_centers` | `products.distribution_center_id = distribution_centers.id` | many to one | 100% |
| `inventory_items` | `products` | `inventory_items.product_id = products.id` | many to one | 100% |
| `inventory_items` | `distribution_centers` | `inventory_items.product_distribution_center_id = distribution_centers.id` | many to one | 100% |
| `orders` | `users` | `orders.user_id = users.id` | many to one | 100% |
| `order_items` | `orders` | `order_items.order_id = orders.order_id` | many to one | 99.96% |
| `order_items` | `products` | `order_items.product_id = products.id` | many to one | 100% |
| `order_items` | `inventory_items` | `order_items.inventory_item_id = inventory_items.id` | one to one | 99.96% |
| `order_items` | `users` | `order_items.user_id = users.id` | many to one | 100% |
| `events` | `users` | `events.user_id = users.id` | many to one (null for guests) | 100% of non-null |

Unmatched rows (under 0.05%) are rows near the snapshot cutoff whose parent row was created after it, plus 66 order items whose inventory unit is missing.

### Linking events to orders

`events` has no `order_id`. Each purchase session corresponds to **one order item** (not one order): an order with *k* items has *k* purchase sessions. Link them by:

- same user: `events.user_id = order_items.user_id`
- closest time: the `purchase` event is 0–3 minutes before `order_items.created_at` (exact match in about half of the cases)

This matches 99.96% of purchase sessions one to one (see `data_eda.ipynb` Section 5.3). Session attributes (`browser`, session `traffic_source`, visit location) can therefore be attached to order items, but not to whole orders: the sessions of a multi-item order often differ.

### Derived table: order_item_sessions

Metrics MCP materializes this association once from the cutoff-scoped source views.
Columns: `order_item_id`, `session_id`, `browser`, `session_channel`,
`match_gap_seconds`, `match_status`. Both IDs are unique among matched rows.

Only sessions with exactly one purchase event are eligible. Match the same user
with purchase time between 0 and 180 seconds before the item timestamp. Each session
chooses its nearest eligible item (tie: item ID); each item retains its nearest
session (tie: session ID). Collisions are not reassigned. There is no unbounded
nearest-time fallback. The EDA match rate above describes the original snapshot,
not a guarantee for the injected/filtered data.

Join via `LEFT JOIN order_item_sessions ls ON ls.order_item_id = oi.id` and
retain NULL browser/channel for unmatched items. Browser and channel share this
one join; do not join it twice. This is an inferred association, not a source foreign key.
