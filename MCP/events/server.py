"""Events MCP server: exposes search_events as an MCP tool.

Run locally over stdio:          python -m MCP.events.server
Mount in the web app over HTTP:  from MCP.events.server import server; server.streamable_http_app()
"""

from mcp.server.mcpserver import MCPServer

from . import search_events as _search_events

server = MCPServer(
    name="events",
    instructions=(
        "Public business records of the e-commerce store: website releases, channel and merchandising changes, "
        "operations, fulfillment and tracking changes. Use search_events to find records that could explain a "
        "metric change in a given time range and slice. A record that matches in time and scope is a candidate "
        "cause, not proof: many records are routine and have no effect."
    ),
)


@server.tool()
def search_events(start: str, end: str, dimension: str | None = None, value: str | None = None) -> dict:
    """Find business events in [start, end) (dates YYYY-MM-DD, end exclusive).

    An event with end_at counts if it overlaps the range; an event with end_at null (a release or
    one-off change) counts if it started in the range. To see what happened shortly before a change,
    move start earlier.
    dimension, value: keep only events whose scope includes this slice (e.g. dimension='browser',
    value='Safari'), plus events with an empty scope, which affect the whole site. Dimension names are
    the same as in the metrics registry.
    Each event has event_id, event_type, title, description, start_at, end_at, recorded_at,
    scope ({dimension: [values]}), source and source_ref.
    """
    return _search_events.search_events(start, end, dimension, value)


if __name__ == "__main__":
    server.run()
