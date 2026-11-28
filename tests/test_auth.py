"""Token resolution never echoes the credential and refuses loose files."""

import os
from pathlib import Path

import pytest
from pydantic import SecretStr
from tests.helpers import CREDENTIAL, assert_secret_absent, config

from id42_work_github.auth import assert_private_file, read_token_file, resolve_token
from id42_work_github.errors import GithubConfigError


def _private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def test_explicit_token_wins_over_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "from-env-not-used")
    assert resolve_token(config()) == CREDENTIAL


def test_token_file_is_one_private_line(tmp_path: Path) -> None:
    path = tmp_path / "github.token"
    _private(path, f"  {CREDENTIAL}\n")
    assert resolve_token(config(token=None, token_file=str(path))) == CREDENTIAL


def test_environment_is_used_when_nothing_else_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", CREDENTIAL)
    assert resolve_token(config(token=None)) == CREDENTIAL


def test_custom_env_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORK_GITHUB_TOKEN", CREDENTIAL)
    assert resolve_token(config(token=None, token_env="WORK_GITHUB_TOKEN")) == CREDENTIAL


def test_blank_environment_is_not_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "   ")
    with pytest.raises(GithubConfigError, match="no GitHub token"):
        resolve_token(config(token=None))


def test_disabled_env_with_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(GithubConfigError, match="no GitHub token"):
        resolve_token(config(token=None, token_env=None))


def test_token_and_file_together_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "github.token"
    _private(path, CREDENTIAL)
    with pytest.raises(GithubConfigError, match="not both"):
        resolve_token(config(token_file=str(path)))


@pytest.mark.parametrize(
    "value",
    ["", "   ", "one two", "line\nbreak", "x" * 4097],
)
def test_explicit_token_must_be_one_line(value: str) -> None:
    with pytest.raises(GithubConfigError) as exc:
        resolve_token(config(token=SecretStr(value)))
    assert_secret_absent(str(exc.value))


def test_token_file_rejects_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "real"
    _private(target, CREDENTIAL)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(GithubConfigError, match="symlink"):
        read_token_file(link)


def test_token_file_rejects_group_readable(tmp_path: Path) -> None:
    path = tmp_path / "github.token"
    _private(path, CREDENTIAL)
    path.chmod(0o640)
    with pytest.raises(GithubConfigError, match="group or others"):
        read_token_file(path)


def test_token_file_rejects_a_different_owner(tmp_path: Path) -> None:
    path = tmp_path / "github.token"
    _private(path, CREDENTIAL)
    with pytest.raises(GithubConfigError, match="owned by the current user"):
        assert_private_file(path, owner_uid=0 if os.getuid() != 0 else 1)


def test_token_file_rejects_a_directory(tmp_path: Path) -> None:
    with pytest.raises(GithubConfigError, match="regular file"):
        assert_private_file(tmp_path)


def test_token_file_disappears_after_the_permission_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "github.token"
    _private(path, CREDENTIAL)
    real_open = os.open
    calls = 0

    def flaky(file: int | str | bytes, flags: int, *args: object) -> int:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError("gone")
        return real_open(file, flags, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", flaky)
    with pytest.raises(GithubConfigError, match="cannot open token file"):
        read_token_file(path)


def test_missing_token_file(tmp_path: Path) -> None:
    with pytest.raises(GithubConfigError, match="cannot open"):
        read_token_file(tmp_path / "missing")


def test_token_file_rejects_two_words(tmp_path: Path) -> None:
    path = tmp_path / "github.token"
    _private(path, "alpha beta")
    with pytest.raises(GithubConfigError, match="single token line"):
        read_token_file(path)
