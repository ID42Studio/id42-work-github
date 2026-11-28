"""Repository allow-list. Anything not listed is refused before HTTP."""

import re

from id42_work_github.errors import GithubConfigError, GithubParamsError

_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_MAX_OWNER = 39
_MAX_NAME = 100


def normalize_repository(value: str) -> str:
    """Return ``owner/name`` or raise ``GithubConfigError``."""
    text = value.strip()
    if _REPOSITORY_RE.fullmatch(text) is None:
        msg = "repository must be owner/name using letters, digits, '.', '_' or '-'"
        raise GithubConfigError(msg)
    owner, name = text.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        msg = "repository must not use '.' or '..' as a path segment"
        raise GithubConfigError(msg)
    if len(owner) > _MAX_OWNER or len(name) > _MAX_NAME:
        msg = "repository owner or name is longer than GitHub allows"
        raise GithubConfigError(msg)
    return text


class RepositoryAllowList:
    """Case-insensitive match against the repositories named in configuration.

    The configured spelling is what the connector sends to GitHub. ``Acme/Widgets``
    and ``acme/widgets`` are the same repository and cannot both be listed.
    """

    def __init__(self, names: tuple[object, ...]) -> None:
        if not names:
            msg = "repository allow-list must not be empty"
            raise GithubConfigError(msg)
        by_fold: dict[str, str] = {}
        for name in names:
            if not isinstance(name, str):
                msg = "repository allow-list entries must be strings"
                raise GithubConfigError(msg)
            canonical = normalize_repository(name)
            fold = canonical.casefold()
            existing = by_fold.get(fold)
            if existing is not None:
                msg = f"repository {canonical} repeats {existing}"
                raise GithubConfigError(msg)
            by_fold[fold] = canonical
        self._by_fold = by_fold

    @property
    def canonical(self) -> tuple[str, ...]:
        """Configured spellings, in the order they were given."""
        return tuple(self._by_fold.values())

    def require(self, value: object) -> str:
        """Return the configured spelling or raise ``GithubParamsError``."""
        if not isinstance(value, str):
            msg = "repository must be a string 'owner/name'"
            raise GithubParamsError(msg)
        try:
            canonical = normalize_repository(value)
        except GithubConfigError as exc:
            raise GithubParamsError(exc.message) from None
        found = self._by_fold.get(canonical.casefold())
        if found is None:
            msg = f"repository {canonical!r} is not in the allow-list"
            raise GithubParamsError(msg)
        return found
