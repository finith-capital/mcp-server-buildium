"""Buildium API client using the generated SDK."""

import logging
from collections.abc import Callable
from types import TracebackType
from typing import Any

from .config import BuildiumConfig
from .gateway_credentials import from_current_request
from .sdk_imports import (
    ApiClient,
    ApplicantsApi,
    AssociationOwnersApi,
    AssociationsApi,
    AssociationTenantsApi,
    AssociationUnitsApi,
    BankAccountsApi,
    BillsApi,
    BoardMembersApi,
    Configuration,
    FilesApi,
    LeasesApi,
    LeaseTransactionsApi,
    ListingsApi,
    OwnershipAccountsApi,
    RentalOwnersApi,
    RentalPropertiesApi,
    RentalTenantsApi,
    RentalUnitsApi,
    TasksApi,
    VendorsApi,
)

logger = logging.getLogger(__name__)


class _KeyedApiClient(ApiClient):
    """The SDK's client, with the Buildium key headers added per request rather than once at start."""

    def __init__(
        self, configuration: Configuration, key_headers: Callable[[], dict[str, str]]
    ) -> None:
        super().__init__(configuration)
        self._key_headers = key_headers

    def param_serialize(self, *args: Any, **kwargs: Any) -> Any:
        method, url, header_params, body, post_params = super().param_serialize(*args, **kwargs)
        header_params = {**(header_params or {}), **self._key_headers()}
        return method, url, header_params, body, post_params


class BuildiumClient:
    """Buildium API client using the generated SDK with API key headers authentication."""

    def __init__(self, config: BuildiumConfig | None = None):
        """Initialize the Buildium client.

        Args:
            config: Buildium configuration. If None, loads from environment.
        """
        self.config = config or BuildiumConfig.from_env()
        self._sdk_config = self._build_sdk_config()
        # Buildium authenticates with API key headers, not OAuth. They are added to each request,
        # from the settings or (gateway mode) from the request itself.
        self._api_client = _KeyedApiClient(self._sdk_config, self.key_headers)
        # Never log the default headers: they hold the client secret.
        logger.debug("Initialized Buildium client for %s", self._sdk_config.host)

        # Initialize API clients
        self.associations_api = AssociationsApi(self._api_client)
        self.leases_api = LeasesApi(self._api_client)
        self.lease_transactions_api = LeaseTransactionsApi(self._api_client)
        self.listings_api = ListingsApi(self._api_client)
        self.board_members_api = BoardMembersApi(self._api_client)
        self.ownership_accounts_api = OwnershipAccountsApi(self._api_client)
        self.rentals_api = RentalPropertiesApi(self._api_client)
        self.applicants_api = ApplicantsApi(self._api_client)
        self.rental_tenants_api = RentalTenantsApi(self._api_client)
        self.association_tenants_api = AssociationTenantsApi(self._api_client)
        self.rental_owners_api = RentalOwnersApi(self._api_client)
        self.association_owners_api = AssociationOwnersApi(self._api_client)
        self.rental_units_api = RentalUnitsApi(self._api_client)
        self.association_units_api = AssociationUnitsApi(self._api_client)
        self.vendors_api = VendorsApi(self._api_client)
        self.tasks_api = TasksApi(self._api_client)
        self.bills_api = BillsApi(self._api_client)
        self.files_api = FilesApi(self._api_client)
        self.bank_accounts_api = BankAccountsApi(self._api_client)

    async def raw_request(
        self,
        method: str,
        path: str,
        path_params: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        body: Any = None,
    ) -> dict[str, Any]:
        """Call any Buildium API path directly (used by the generated tools).

        Same host and API key headers as the SDK. Retries twice on 429 (Buildium's rate limit),
        waiting for Retry-After (at most 30 s). A list response becomes {"items": [...], "count": n};
        an empty response becomes {}. Errors raise ValueError with the status and Buildium's message;
        the API key is never included.
        """
        import asyncio

        import httpx

        url_path = path
        for key, value in (path_params or {}).items():
            url_path = url_path.replace("{" + key + "}", str(value))
        params = {k: v for k, v in (query or {}).items() if v is not None}
        headers = {**self.key_headers(), "Accept": "application/json"}
        async with httpx.AsyncClient(base_url=self._sdk_config.host, timeout=60) as http:
            for attempt in range(3):
                response = await http.request(
                    method, url_path, params=params, json=body, headers=headers
                )
                if response.status_code != 429 or attempt == 2:
                    break
                wait = min(float(response.headers.get("Retry-After", "2") or 2), 30.0)
                await asyncio.sleep(wait)
        if response.status_code >= 400:
            raise ValueError(
                f"Buildium {method} {path} failed: HTTP {response.status_code}: {response.text[:500]}"
            )
        if not response.content:
            return {}
        data = response.json()
        if isinstance(data, list):
            return {"items": data, "count": len(data)}
        return data if isinstance(data, dict) else {"result": data}

    def key_headers(self) -> dict[str, str]:
        """The Buildium key headers for the request being handled now."""
        if self.config.uses_gateway_credentials:
            return from_current_request(self._sdk_config.host).headers()
        return {
            "x-buildium-client-id": self.config.client_id,
            "x-buildium-client-secret": self.config.client_secret.get_secret_value(),
        }

    def _build_sdk_config(self) -> Configuration:
        """Build the SDK configuration.

        The SDK's generated paths already include /v1, so the host must not.
        """
        base_url = self.config.base_url.rstrip("/")
        base_url = base_url.removesuffix("/v1")
        return Configuration(host=base_url)

    async def close(self) -> None:
        """Close the API client."""
        if self._api_client:
            await self._api_client.close()

    async def __aenter__(self) -> "BuildiumClient":
        """Async context manager entry."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Async context manager exit: close the HTTP client."""
        await self.close()
