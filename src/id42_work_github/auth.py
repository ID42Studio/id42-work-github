"""Resolve a GitHub token without writing it into errors or reprs.

Accepted credentials are a fine-grained personal access token or a GitHub App
installation token. Both are sent as ``Authorization: Bearer``. This package
does not create an App JWT and does not exchange one for an installation token.
"""

import os
import stat
from pathlib import Path

from id42_work_github.config import GithubConfig
from id42_work_github.errors import GithubConfigError

_MAX_TOKEN_LENGTH = 4096


def assert_private_file(path: Path, *, owner_uid: int | None = None) -> None:
    """Refuse a symlink, a non-file, loose permissions, or a different owner."""
    if path.is_symlink():
        msg = f"{path.name} must not be a symlink"
        raise GithubConfigError(msg)
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError:
        msg = f"cannot open {path.name}"
        raise GithubConfigError(msg) from None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            msg = f"{path.name} must be a regular file"
            raise GithubConfigError(msg)
        if info.st_mode & 0o077:
            msg = f"{path.name} must not be readable by group or others"
            raise GithubConfigError(msg)
        expected = os.getuid() if owner_uid is None else owner_uid
        if info.st_uid != expected:
            msg = f"{path.name} must be owned by the current user"
            raise GithubConfigError(msg)
    finally:
        os.close(descriptor)


def read_token_file(path: Path) -> str:
    """Read a single-line token from a private file."""
    assert_private_file(path)
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError:
        msg = "cannot open token file"
        raise GithubConfigError(msg) from None
    with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
        text = handle.read(_MAX_TOKEN_LENGTH + 1)
    return _one_line_token(text, source="token file")


def resolve_token(config: GithubConfig) -> str:
    """Return the token from ``config``, its file, or the environment.

    An explicit ``token`` wins. Otherwise ``token_file`` is required when it is
    set. The environment is used only when neither was set.
    """
    if config.token is not None and config.token_file is not None:
        msg = "set token or token_file, not both"
        raise GithubConfigError(msg)
    if config.token is not None:
        return _one_line_token(config.token.get_secret_value(), source="token")
    if config.token_file is not None:
        return read_token_file(Path(config.token_file))
    env_name = config.token_env
    if env_name:
        value = os.environ.get(env_name, "")
        if value.strip():
            return _one_line_token(value, source=env_name)
    msg = "no GitHub token: pass token, token_file, or set GITHUB_TOKEN"
    raise GithubConfigError(msg)


def _one_line_token(value: str, *, source: str) -> str:
    token = value.strip()
    if not token or any(ch.isspace() for ch in token):
        msg = f"{source} must contain a single token line"
        raise GithubConfigError(msg)
    if len(token) > _MAX_TOKEN_LENGTH:
        msg = f"{source} is too large"
        raise GithubConfigError(msg)
    return token
