"""Events MCP server: exposes search_events as an MCP tool.

Run locally over stdio:          python -m MCP.events.server
Mount in the web app over HTTP:  from MCP.events.server import server; server.streamable_http_app()
"""

from mcp.server.mcpserver import MCPServer

from . import search_events as _search_events

server = MCPServer(
    name="events",
    instructions=(
        "Business events of the e-commerce store: releases, marketing campaigns, holidays and tracking changes. "
        "Use search_events to find events that could explain a metric change in a given week and slice. "
        "An event that matches in time and slice is a candidate cause, not proof."
    ),
)


@server.tool()
def search_events(start: str, end: str, dimension: str | None = None, value: str | None = None) -> dict:
    """Find business events active during [start, end) (dates YYYY-MM-DD, end exclusive).

    dimension, value: limit to events that affect this slice (e.g. dimension='browser', value='Safari')
    or the whole site. Dimension names are the same as in the metrics registry.
    Each event has event_id, start_date, end_date (both included), type
    (release, marketing, holiday, tracking, other), title, description and affected
    ({dimension, value}, or null for the whole site).
    """
    return _search_events.search_events(start, end, dimension, value)


if __name__ == "__main__":
    server.run()
