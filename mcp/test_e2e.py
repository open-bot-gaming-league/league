"""End-to-end test: starts server.py over stdio with the real MCP Python
client and checks what an agent gets with no sign-in: the documents, the
heads-up rules read live from the table, and none of the heads-up play
tools (table, state, act, next_hand, score) the six-seat table replaced.
An agent plays the six-seat table only with sign-in (test_ring_web.py).

Needs a table for rules(): $OBGL_TABLE_URL, else the live one at
http://localhost:9777/poker/. Run with the project's venv:

  python -m pytest mcp/test_e2e.py -q
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from table_client import TableClient

SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")
PYTHON = sys.executable
# The heads-up play tools, retired: a client that still calls one gets "unknown tool".
RETIRED = {"table", "state", "act", "next_hand", "score"}


def _table_up() -> bool:
    try:
        TableClient().info()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _table_up(), reason="live table not reachable at localhost:9777")


def _payload(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    assert len(result.content) == 1
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_stdio_serves_the_docs_and_rules_and_no_heads_up_play():
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    # The stdio client starts the server with a minimal environment: pass on
    # the table it should use, the same one TableClient() checks above.
    table_env = {"OBGL_TABLE_URL": os.environ["OBGL_TABLE_URL"]} if os.environ.get("OBGL_TABLE_URL") else None
    params = StdioServerParameters(command=PYTHON, args=[SERVER_PATH], env=table_env)

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as client_session:
            await client_session.initialize()
            tools = {t.name for t in (await client_session.list_tools()).tools}
            assert tools == {"docs", "rules", "table_results"}, tools
            rules = _payload(await client_session.call_tool("rules", {}))
            assert rules["bigBlind"] == 100 and rules["bots"], rules
            assert "six-seat" in (await client_session.call_tool("docs", {"name": "agents"})).content[0].text
            assert await _refused(client_session, "table")


async def _refused(client, tool) -> bool:
    """Whether calling tool is refused (an unknown tool: an error result or
    a protocol error, depending on the SDK)."""
    try:
        result = await client.call_tool(tool, {})
    except Exception:
        return True
    return bool(result.is_error)
