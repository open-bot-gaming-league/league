"""End-to-end test over real Streamable HTTP: starts server.py as a
subprocess with OBGL_TRANSPORT=http and connects the real MCP Python client
to its /mcp endpoint. With no sign-in, an agent gets the documents, the
six-seat game's rules among them, and none of the heads-up tools the
six-seat table replaced (test_e2e.py checks the same over stdio).

Run with a venv that has the `mcp` package (see requirements.txt):

  python -m pytest mcp/test_e2e_http.py -q
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from test_e2e import RETIRED, _refused


@pytest.fixture
def http_server(run_server):
    """The MCP endpoint URL of a server.py started on a free port
    (conftest.run_server)."""
    with run_server() as base:
        yield f"{base}/mcp"


@pytest.mark.asyncio
async def test_http_serves_the_docs_and_no_heads_up_tools(http_server):
    from mcp import Client

    async with Client(http_server) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {"docs"}, tools
        assert "six seats" in (await client.call_tool("docs", {"name": "rules"})).content[0].text
        for tool in RETIRED:
            assert await _refused(client, tool), tool
