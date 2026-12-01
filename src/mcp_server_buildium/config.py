"""Configuration management for Buildium MCP Server."""

from urllib.parse import urlsplit

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_BASE_URL = "https://api.buildium.com"

# Load a .env file into the environment if one exists (found by walking up from
# this package, then the working directory). Variables already set win.
load_dotenv()


class BuildiumConfig(BaseSettings):
    """Buildium API key configuration (API key headers, not OAuth)."""

    model_config = SettingsConfigDict(
        env_prefix="BUILDIUM_",
        case_sensitive=False,
        env_file=".env",
        env_file_encoding="utf-8",
        # Ignore extra fields like the old BUILDIUM_SCOPE and BUILDIUM_TOKEN_URL.
        extra="ignore",
        # A validation error must not echo the input: it would print the client
        # secret (or a password in base_url) to stderr.
        hide_input_in_errors=True,
    )

    base_url: str = Field(
        default=DEFAULT_BASE_URL,
        description=(
            "Buildium API base URL without /v1 (prod: https://api.buildium.com, "
            "sandbox: https://apisandbox.buildium.com). The SDK adds /v1 to paths. "
            "Must use https, because every request carries the client secret."
        ),
    )
    credential_source: str = Field(
        default="env",
        description=(
            "'env' (default): the key comes from BUILDIUM_CLIENT_ID and BUILDIUM_CLIENT_SECRET. "
            "'gateway': the server holds no key; each request carries one from the Finith MCP gateway "
            "(see gateway_credentials.py). Use 'gateway' only where nothing but the gateway can reach the server."
        ),
    )
    client_id: str = Field(
        default="", description="Buildium API client ID (x-buildium-client-id header)"
    )
    client_secret: SecretStr = Field(
        default=SecretStr(""),
        description="Buildium API client secret (x-buildium-client-secret header)",
    )
    categories: str | None = Field(
        default=None,
        description=(
            "Comma-separated list of tool categories to enable "
            "(e.g., 'associations,leases,rentals'). If not set, all categories are enabled."
        ),
    )

    tool_access: str = Field(
        default="all",
        description=(
            "'all' (default): every tool, reads and writes. 'read': only get_* and list_* tools are "
            "registered, so writes do not exist on this server at all."
        ),
    )
    tool_tags: str | None = Field(
        default=None,
        description=(
            "Comma-separated Buildium API areas (the docs' tags, e.g. 'Leases,Lease Transactions,Work Orders') "
            "to keep among the generated tools. Not set: all areas. Hand-written tools are not affected."
        ),
    )

    confirm_writes: bool = Field(
        default=True,
        description=(
            "True (default): the user is asked yes or no once before every create_*, update_* or delete_* tool "
            "runs (get_* and list_* never ask). False turns the question off."
        ),
    )

    @field_validator("tool_access")
    @classmethod
    def _check_access(cls, value: str) -> str:
        value = (value or "all").strip().lower()
        if value not in ("all", "read"):
            raise ValueError("tool_access must be 'all' or 'read'")
        return value

    def allowed_tags(self) -> set[str] | None:
        """Generated-tool areas to keep (lower case), or None for all."""
        if not self.tool_tags:
            return None
        return {t.strip().lower() for t in self.tool_tags.split(",") if t.strip()}

    @field_validator("base_url", mode="before")
    @classmethod
    def _default_empty_base_url(cls, value: object) -> object:
        # Deployments that template the variable (connectorhub) set it to ""
        # when no URL is configured; treat that as unset.
        if isinstance(value, str) and not value.strip():
            return DEFAULT_BASE_URL
        return value

    @field_validator("base_url")
    @classmethod
    def _require_https(cls, value: str) -> str:
        value = value.strip()
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("base_url must be an https:// URL with a host")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("base_url must not contain credentials, a query or a fragment")
        return value

    @field_validator("credential_source")
    @classmethod
    def _check_source(cls, value: str) -> str:
        value = (value or "env").strip().lower()
        if value not in ("env", "gateway"):
            raise ValueError("credential_source must be 'env' or 'gateway'")
        return value

    @model_validator(mode="after")
    def _require_key_in_env_mode(self) -> "BuildiumConfig":
        if self.credential_source == "env":
            if not self.client_id.strip():
                raise ValueError("client_id must not be empty")
            if not self.client_secret.get_secret_value():
                raise ValueError("client_secret must not be empty")
        return self

    @property
    def uses_gateway_credentials(self) -> bool:
        return self.credential_source == "gateway"

    @classmethod
    def from_env(cls) -> "BuildiumConfig":
        """Load configuration from environment variables (and a .env file, if present)."""
        return cls()

    def get_enabled_categories(self) -> set[str] | None:
        """Get enabled categories as a set.

        Returns:
            Set of category names if categories are specified, None if all should be enabled.
        """
        names = {cat.strip().lower() for cat in (self.categories or "").split(",") if cat.strip()}
        # None means all categories; a blank or comma-only value counts as unset.
        return names or None

    def is_category_enabled(self, category: str) -> bool:
        """Check if a category is enabled.

        Args:
            category: Category name to check.

        Returns:
            True if category is enabled, False otherwise.
        """
        enabled = self.get_enabled_categories()
        if enabled is None:
            return True  # All categories enabled
        return category.lower() in enabled
