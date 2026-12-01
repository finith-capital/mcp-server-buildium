"""Buildium credentials that arrive with each request from the Finith MCP gateway.

With ``BUILDIUM_CREDENTIAL_SOURCE=gateway`` this server keeps no Buildium key of its own. The gateway
(finith-mcp-platform) checks the agent's token, looks up the connection's key in AWS Secrets Manager
and sends it on every call in one header, ``X-Fmcp-Credential``: base64url-encoded JSON such as
``{"client_id": "...", "client_secret": "...", "base_url": "https://api.buildium.com"}``.

Only the gateway may reach this server in that mode (a private container network, no published
port), because whoever can reach it chooses the key it uses.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field

from fastmcp.server.dependencies import get_http_headers

CREDENTIAL_HEADER = "x-fmcp-credential"
_MAX_HEADER_CHARS = 8192


class CredentialError(ValueError):
    """Raised when a request has no usable gateway credential. The message is safe to show."""


@dataclass(frozen=True)
class RequestCredential:
    client_id: str
    client_secret: str = field(repr=False)

    def headers(self) -> dict[str, str]:
        return {
            "x-buildium-client-id": self.client_id,
            "x-buildium-client-secret": self.client_secret,
        }


def normalise_base_url(url: str) -> str:
    return url.strip().rstrip("/").removesuffix("/v1")


def decode(raw: str, expected_base_url: str) -> RequestCredential:
    """Turn the header value into a credential, or raise CredentialError.

    The base URL is fixed by this server's own settings; a credential meant for another Buildium
    address (the sandbox, say) is refused instead of being sent to the wrong place.
    """
    if not raw or len(raw) > _MAX_HEADER_CHARS:
        raise CredentialError("No Buildium credential came with this request.")
    try:
        padded = raw + "=" * (-len(raw) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (binascii.Error, UnicodeError, ValueError):
        raise CredentialError("The Buildium credential on this request is not readable.") from None
    if not isinstance(data, dict):
        raise CredentialError("The Buildium credential on this request is not readable.")
    client_id, client_secret = data.get("client_id"), data.get("client_secret")
    if (
        not isinstance(client_id, str)
        or not client_id
        or not isinstance(client_secret, str)
        or not client_secret
    ):
        raise CredentialError("The Buildium credential on this request is incomplete.")
    base_url = data.get("base_url")
    if base_url is not None and (
        not isinstance(base_url, str)
        or normalise_base_url(base_url) != normalise_base_url(expected_base_url)
    ):
        raise CredentialError(
            "This Buildium connection points at a different Buildium address than this server."
        )
    return RequestCredential(client_id=client_id, client_secret=client_secret)


def from_current_request(expected_base_url: str) -> RequestCredential:
    """The credential of the MCP request being handled right now."""
    return decode(get_http_headers().get(CREDENTIAL_HEADER, ""), expected_base_url)
