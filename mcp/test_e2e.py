"""End-to-end test: starts server.py over stdio with the real MCP Python
client and checks what an agent gets with no sign-in: the documents, the
six-seat game's rules among them, and none of the heads-up tools the
six-seat table replaced (table, state, act, next_hand, score, rules).
An agent plays the six-seat table only with sign-in (test_ring_web.py).

Run with the project's venv:

  python -m pytest mcp/test_e2e.py -q
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")
PYTHON = sys.executable
# The heads-up tools, retired: a client that still calls one gets "unknown tool".
RETIRED = {"table", "state", "act", "next_hand", "score", "rules"}


@pytest.mark.asyncio
async def test_stdio_serves_the_docs_and_no_heads_up_tools():
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(command=PYTHON, args=[SERVER_PATH])

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as client_session:
            await client_session.initialize()
            tools = {t.name for t in (await client_session.list_tools()).tools}
            assert tools == {"docs"}, tools
            assert "six-seat" in (await client_session.call_tool("docs", {"name": "agents"})).content[0].text
            assert "six seats" in (await client_session.call_tool("docs", {"name": "rules"})).content[0].text
            for tool in RETIRED:
                assert await _refused(client_session, tool), tool


async def _refused(client, tool) -> bool:
    """Whether calling tool is refused (an unknown tool: an error result or
    a protocol error, depending on the SDK)."""
    try:
        result = await client.call_tool(tool, {})
    except Exception:
        return True
    return bool(result.is_error)
