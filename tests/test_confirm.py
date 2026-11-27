"""Writes are open, and every create/update/delete asks the user yes or no once (confirm.py)."""

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError

from mcp_server_buildium.config import BuildiumConfig
from mcp_server_buildium.server import create_server

pytestmark = pytest.mark.asyncio
MODES = ["auto", "legacy"]  # auto = newer "input required" round trip, legacy = direct question to the client
DELETE = ("delete_inventory_asset", {"inventory_asset_id": 7})


class Recorder:
    """Stands in for the network: every raw Buildium call lands here and gets an empty 200."""

    def __init__(self):
        self.requests = []


@pytest.fixture
def raw(monkeypatch):
    rec = Recorder()

    def handler(request):
        rec.requests.append(request)
        return httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return rec


def make_server(client, **settings):
    config = BuildiumConfig(_env_file=None, client_id="id", client_secret="secret", **settings)
    return create_server(config=config, client=client)


def asker(answer, seen):
    async def handler(message, response_type, params, context):
        seen.append(message)
        if answer == "yes":
            return response_type(value=True)
        if answer == "no":
            return response_type(value=False)
        return ElicitResult(action=answer)

    return handler


def deletes(recorder):
    return [r for r in recorder.requests if r.method == "DELETE"]


async def test_writes_are_open_by_default():
    config = BuildiumConfig(_env_file=None, client_id="id", client_secret="secret")
    assert config.tool_access == "all" and config.confirm_writes is True


@pytest.mark.parametrize("mode", MODES)
async def test_yes_runs_the_write_after_one_question(recorded_client, raw, mode):
    client, recorder = recorded_client[0], raw
    seen = []
    async with Client(make_server(client), elicitation_handler=asker("yes", seen), mode=mode) as c:
        await c.call_tool(*DELETE)
    assert len(seen) == 1 and "delete_inventory_asset" in seen[0] and "7" in seen[0]
    assert len(deletes(recorder)) == 1


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("answer", ["no", "decline", "cancel"])
async def test_no_means_nothing_happens(recorded_client, raw, answer, mode):
    client, recorder = recorded_client[0], raw
    async with Client(make_server(client), elicitation_handler=asker(answer, []), mode=mode) as c:
        with pytest.raises(ToolError, match="said no"):
            await c.call_tool(*DELETE)
    assert not recorder.requests


@pytest.mark.parametrize("mode", MODES)
async def test_reads_never_ask(recorded_client, mode):
    client, recorder = recorded_client
    seen = []
    async with Client(make_server(client), elicitation_handler=asker("yes", seen), mode=mode) as c:
        await c.call_tool("list_rental_tenants", {})
    assert seen == [] and recorder.requests


async def test_client_that_cannot_ask_falls_back_to_confirmed_flag(recorded_client, raw):
    client, recorder = recorded_client[0], raw
    async with Client(make_server(client), mode="legacy") as c:
        with pytest.raises(ToolError, match="Ask the user in chat"):
            await c.call_tool(*DELETE)
        assert not recorder.requests
        await c.call_tool(DELETE[0], {**DELETE[1], "confirmed": True})
    assert len(deletes(recorder)) == 1


async def test_newer_clients_cannot_skip_the_question_with_the_flag(recorded_client, raw):
    client, recorder = recorded_client[0], raw
    async with Client(make_server(client)) as c:  # newer protocol and no way to ask the user
        with pytest.raises(Exception):  # noqa: B017
            await c.call_tool(DELETE[0], {**DELETE[1], "confirmed": True})
    assert not recorder.requests


@pytest.mark.parametrize("mode", MODES)
async def test_a_no_cannot_be_overridden_by_the_flag(recorded_client, raw, mode):
    client, recorder = recorded_client[0], raw
    async with Client(make_server(client), elicitation_handler=asker("no", []), mode=mode) as c:
        with pytest.raises(ToolError, match="said no"):
            await c.call_tool(DELETE[0], {**DELETE[1], "confirmed": True})
    assert not recorder.requests


async def test_flag_only_on_write_tools_and_questions_can_be_switched_off(recorded_client, raw):
    client, recorder = recorded_client[0], raw
    async with Client(make_server(client)) as c:
        props = {t.name: set(t.input_schema.get("properties", {})) for t in await c.list_tools()}
    assert "confirmed" in props["delete_inventory_asset"] and "confirmed" in props["create_rental_tenant"]
    assert "confirmed" not in props["list_rental_tenants"]
    async with Client(make_server(client, confirm_writes=False)) as c:
        await c.call_tool(*DELETE)
    assert len(deletes(recorder)) == 1
