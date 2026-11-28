"""Host configuration for the GitHub connector."""

import re
from typing import Self, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from id42_work_github.allowlist import RepositoryAllowList
from id42_work_github.errors import GithubConfigError

_API_VERSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DEFAULT_USER_AGENT = "id42-work-github/0.1.0"
_ENV_FALLBACK = "GITHUB_TOKEN"
_MAX_USER_AGENT = 128
_MIN_PRINTABLE = 32


class GithubConfig(BaseModel):
    """How to reach GitHub and which repositories a provider may touch.

    ``token`` is excluded from repr and from ``model_dump``. Set ``token``,
    ``token_file``, or neither and let ``token_env`` (default ``GITHUB_TOKEN``)
    supply it when the provider starts. ``repositories`` is required and is the
    only set of ``owner/name`` values the provider will call.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: SecretStr | None = Field(default=None, repr=False, exclude=True)
    token_file: str | None = None
    token_env: str | None = _ENV_FALLBACK
    base_url: str = "https://api.github.com"
    api_version: str = "2022-11-28"
    repositories: tuple[str, ...] = Field(min_length=1)
    operation_log: str | None = None
    timeout_seconds: float = Field(default=30, gt=0, le=300)
    reconcile_max_pages: int = Field(default=5, ge=1, le=20)
    max_response_bytes: int = Field(default=2_000_000, ge=1024, le=8_000_000)
    user_agent: str = _DEFAULT_USER_AGENT
    trust_env: bool = False

    @field_validator("repositories", mode="before")
    @classmethod
    def _normalize_repositories(cls, value: object) -> tuple[str, ...]:
        if isinstance(value, str) or not isinstance(value, list | tuple):
            msg = "repositories must be a list of 'owner/name' strings"
            raise ValueError(msg)
        names = cast("list[object] | tuple[object, ...]", value)
        try:
            allow = RepositoryAllowList(tuple(names))
        except GithubConfigError as exc:
            raise ValueError(exc.message) from None
        return allow.canonical

    @field_validator("token_env")
    @classmethod
    def _env_name(cls, value: str | None) -> str | None:
        if value is not None and _ENV_NAME_RE.fullmatch(value) is None:
            msg = "token_env must be an environment variable name"
            raise ValueError(msg)
        return value

    @field_validator("api_version")
    @classmethod
    def _api_version(cls, value: str) -> str:
        if _API_VERSION_RE.fullmatch(value) is None:
            msg = "api_version must be a YYYY-MM-DD date"
            raise ValueError(msg)
        return value

    @field_validator("user_agent")
    @classmethod
    def _user_agent(cls, value: str) -> str:
        if (
            value.strip() == ""
            or len(value) > _MAX_USER_AGENT
            or any(ord(ch) < _MIN_PRINTABLE for ch in value)
        ):
            msg = "user_agent must be one non-empty line of at most 128 characters"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _check_url(self) -> Self:
        text = self.base_url.strip().rstrip("/")
        parsed = urlsplit(text)
        if (
            parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            msg = "base_url must be an https URL without userinfo, query, or fragment"
            raise ValueError(msg)
        if text != self.base_url:
            object.__setattr__(self, "base_url", text)
        return self

    @property
    def allow_list(self) -> RepositoryAllowList:
        """The repository allow-list built from ``repositories``."""
        return RepositoryAllowList(self.repositories)
