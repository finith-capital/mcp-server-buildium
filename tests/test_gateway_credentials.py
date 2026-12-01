# ruff: noqa: S106 -- every client_secret here is a fake value for offline tests
"""Gateway mode: the Buildium key arrives with each request instead of living on this server."""

import base64
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from pydantic import ValidationError

from mcp_server_buildium import gateway_credentials
from mcp_server_buildium.buildium_client import BuildiumClient
from mcp_server_buildium.config import BuildiumConfig
from mcp_server_buildium.gateway_credentials import CredentialError, decode
from mcp_server_buildium.server import create_server

from .conftest import Recorder

LIVE = "https://api.buildium.com"


def header(**values: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(values).encode()).decode()


@pytest.fixture
def gateway_config(monkeypatch: pytest.MonkeyPatch) -> BuildiumConfig:
    for name in (
        "BUILDIUM_CLIENT_ID",
        "BUILDIUM_CLIENT_SECRET",
        "BUILDIUM_BASE_URL",
        "BUILDIUM_CATEGORIES",
    ):
        monkeypatch.delenv(name, raising=False)
    return BuildiumConfig(
        _env_file=None, credential_source="gateway", base_url=LIVE, confirm_writes=False
    )


# ---------------------------------------------------------------- settings


def test_gateway_mode_needs_no_key_on_the_server(gateway_config: BuildiumConfig) -> None:
    assert gateway_config.uses_gateway_credentials
    assert gateway_config.client_id == ""


def test_env_mode_still_requires_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BUILDIUM_CLIENT_ID", "BUILDIUM_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValidationError, match="client_id must not be empty"):
        BuildiumConfig(_env_file=None)


def test_unknown_source_is_refused() -> None:
    with pytest.raises(ValidationError, match="credential_source"):
        BuildiumConfig(_env_file=None, credential_source="file", client_id="a", client_secret="b")


# ---------------------------------------------------------------- decoding


def test_decode_reads_the_gateway_header() -> None:
    cred = decode(
        header(client_id="cid", client_secret="sek", base_url="https://api.buildium.com/"), LIVE
    )
    assert cred.headers() == {"x-buildium-client-id": "cid", "x-buildium-client-secret": "sek"}
    assert "sek" not in repr(cred)


def test_decode_accepts_unpadded_base64() -> None:
    assert decode(header(client_id="c", client_secret="s").rstrip("="), LIVE).client_id == "c"


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "No Buildium credential"),
        ("x" * 9000, "No Buildium credential"),
        ("%%%not-base64", "not readable"),
        (base64.urlsafe_b64encode(b"[1, 2]").decode(), "not readable"),
        (header(client_id="c"), "incomplete"),
        (header(client_id="", client_secret="s"), "incomplete"),
        (
            header(client_id="c", client_secret="s", base_url="https://apisandbox.buildium.com"),
            "different Buildium",
        ),
        (header(client_id="c", client_secret="s", base_url=5), "different Buildium"),
    ],
)
def test_decode_refuses_bad_values(raw: str, message: str) -> None:
    with pytest.raises(CredentialError, match=message):
        decode(raw, LIVE)


# ---------------------------------------------------------------- the client uses the request's key


@pytest_asyncio.fixture
async def gateway_client(
    gateway_config: BuildiumConfig,
) -> AsyncIterator[tuple[BuildiumClient, Recorder]]:
    recorder = Recorder()
    client = BuildiumClient(config=gateway_config)
    client._api_client.rest_client.pool_manager = httpx.AsyncClient(
        transport=httpx.MockTransport(recorder)
    )
    try:
        yield client, recorder
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_sdk_calls_carry_the_request_key(
    gateway_client: tuple[BuildiumClient, Recorder], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, recorder = gateway_client
    monkeypatch.setattr(
        gateway_credentials,
        "get_http_headers",
        lambda: {"x-fmcp-credential": header(client_id="req-id", client_secret="req-secret")},
    )
    await client.rentals_api.external_api_rentals_get_all_rentals(limit=1, offset=0)
    (request,) = recorder.requests
    assert request.headers["x-buildium-client-id"] == "req-id"
    assert request.headers["x-buildium-client-secret"] == "req-secret"


@pytest.mark.asyncio
async def test_sdk_call_without_a_key_is_refused(
    gateway_client: tuple[BuildiumClient, Recorder], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, recorder = gateway_client
    monkeypatch.setattr(gateway_credentials, "get_http_headers", lambda: {})
    with pytest.raises(CredentialError):
        await client.rentals_api.external_api_rentals_get_all_rentals(limit=1, offset=0)
    assert recorder.requests == []  # nothing reached Buildium


@pytest.mark.asyncio
async def test_raw_requests_carry_the_request_key(
    gateway_config: BuildiumConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    def mock_client(*, base_url: str, timeout: float) -> httpx.AsyncClient:
        return real_client(
            transport=httpx.MockTransport(answer), base_url=base_url, timeout=timeout
        )

    monkeypatch.setattr(httpx, "AsyncClient", mock_client)
    monkeypatch.setattr(
        gateway_credentials,
        "get_http_headers",
        lambda: {"x-fmcp-credential": header(client_id="raw-id", client_secret="raw-secret")},
    )
    client = BuildiumClient(config=gateway_config)
    assert await client.raw_request("GET", "/v1/rentals") == {"items": [], "count": 0}
    assert seen[0].headers["x-buildium-client-id"] == "raw-id"
    assert seen[0].headers["x-buildium-client-secret"] == "raw-secret"


# ---------------------------------------------------------------- end to end over MCP HTTP


@pytest.mark.asyncio
async def test_header_reaches_buildium_through_mcp_http(gateway_config: BuildiumConfig) -> None:
    """A real MCP session over streamable HTTP: the credential header on the HTTP request is the key
    that the tool's Buildium call uses."""
    recorder = Recorder()
    recorder.respond = lambda _req: httpx.Response(200, json=[{"Id": 7, "Name": "Maple Court"}])
    client = BuildiumClient(config=gateway_config)
    client._api_client.rest_client.pool_manager = httpx.AsyncClient(
        transport=httpx.MockTransport(recorder)
    )
    app = create_server(config=gateway_config, client=client).http_app(path="/mcp")

    def in_process(**kwargs: Any) -> httpx.AsyncClient:
        # The client talks to the app in this process. (The MCP library passes more keyword
        # arguments at run time than its McpHttpClientFactory type lists.)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)

    async with app.router.lifespan_context(app):
        transport = StreamableHttpTransport(
            "http://mcp-buildium/mcp",
            headers={
                "X-Fmcp-Credential": header(
                    client_id="e2e-id", client_secret="e2e-secret", base_url=LIVE
                )
            },
            httpx_client_factory=in_process,  # type: ignore[arg-type]
        )
        async with Client(transport) as mcp:
            tools = {t.name for t in await mcp.list_tools()}
            name = next(n for n in sorted(tools) if n.startswith("list_") and "rental" in n)
            await mcp.call_tool(name, {}, raise_on_error=False)

    assert recorder.requests, "the tool never called Buildium"
    assert recorder.requests[0].headers["x-buildium-client-id"] == "e2e-id"
    assert recorder.requests[0].headers["x-buildium-client-secret"] == "e2e-secret"
