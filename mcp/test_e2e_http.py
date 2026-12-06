"""End-to-end test over real Streamable HTTP: starts server.py as a
subprocess with OBGL_TRANSPORT=http and connects the real MCP Python client
to its /mcp endpoint. With no sign-in, an agent gets the documents and the
heads-up rules, and none of the heads-up play tools the six-seat table
replaced (test_e2e.py checks the same over stdio).

Needs the live table at http://localhost:9777/poker/ for rules(). Run with
a venv that has the `mcp` package (see requirements.txt):

  python -m pytest mcp/test_e2e_http.py -q
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from table_client import TableClient
from test_e2e import _refused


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


@pytest.fixture
def http_server(run_server):
    """The MCP endpoint URL of a server.py started on a free port
    (conftest.run_server); the table URL stays at its default, the
    live table at localhost:9777/poker/."""
    with run_server() as base:
        yield f"{base}/mcp"


@pytest.mark.asyncio
async def test_http_serves_the_docs_and_rules_and_no_heads_up_play(http_server):
    from mcp import Client

    async with Client(http_server) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {"docs", "rules", "table_results"}, tools
        assert _payload(await client.call_tool("rules", {}))["bigBlind"] == 100
        for tool in ("table", "state", "act", "next_hand", "score"):
            assert await _refused(client, tool), tool
