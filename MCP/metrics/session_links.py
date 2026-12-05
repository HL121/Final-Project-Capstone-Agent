"""Bounded, deterministic item-to-purchase-session association.

Sessions choose their nearest eligible item; items keep their nearest session.
Unmatched collisions remain unknown, with no long-distance fallback.
"""

SESSION_LINK_SQL = """
WITH purchases AS (
    SELECT session_id, ANY_VALUE(user_id) AS user_id,
           ANY_VALUE(browser) AS browser, ANY_VALUE(traffic_source) AS session_channel,
           MAX(created_at) FILTER (WHERE event_type = 'purchase') AS purchase_at
    FROM events GROUP BY session_id
    HAVING COUNT(*) FILTER (WHERE event_type = 'purchase') = 1
), candidates AS (
    SELECT oi.id AS order_item_id, p.session_id, p.browser, p.session_channel,
           epoch(oi.created_at) - epoch(p.purchase_at) AS match_gap_seconds,
           ROW_NUMBER() OVER (
               PARTITION BY p.session_id
               ORDER BY epoch(oi.created_at) - epoch(p.purchase_at), oi.id
           ) AS session_rank
    FROM purchases p JOIN order_items oi ON oi.user_id = p.user_id
    WHERE p.purchase_at <= oi.created_at
      AND p.purchase_at >= oi.created_at - INTERVAL '180 seconds'
)
SELECT order_item_id, session_id, browser, session_channel, match_gap_seconds,
       'matched_within_180s' AS match_status
FROM candidates WHERE session_rank = 1
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY order_item_id ORDER BY match_gap_seconds, session_id
) = 1
"""
