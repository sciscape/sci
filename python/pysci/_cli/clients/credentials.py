"""Provider credentials for GitHub, Hugging Face, and AlphaXiv."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from ..errors import CliError, Exit
from ..storage.files import atomic_write_bytes

Runner = Callable[[Sequence[str], float], "str | None"]


def github_token(env: Mapping[str, str], runner: Runner) -> str:
    """``GH_TOKEN``, ``GITHUB_TOKEN``, or the token from ``gh auth token``."""
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = env.get(name, "").strip()
        if value:
            return value
    token = runner(["gh", "auth", "token"], 15.0)
    if token:
        return token
    raise CliError(
        "missing_credentials",
        "GitHub credentials not found: run `gh auth login` or set GH_TOKEN",
        Exit.USAGE,
    )


def huggingface_token(env: Mapping[str, str]) -> str:
    """``HF_TOKEN``, or the token stored by ``hf auth login``."""
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        value = env.get(name, "").strip()
        if value:
            return value
    candidates: list[Path] = []
    if env.get("HF_TOKEN_PATH"):
        candidates.append(Path(env["HF_TOKEN_PATH"]).expanduser())
    if env.get("HF_HOME"):
        candidates.append(Path(env["HF_HOME"]).expanduser() / "token")
    home = env.get("HOME")
    if home:
        candidates.append(Path(home) / ".cache" / "huggingface" / "token")
    for path in candidates:
        try:
            token = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if token:
            return token
    raise CliError(
        "missing_credentials",
        "Hugging Face credentials not found: run `hf auth login` or set HF_TOKEN",
        Exit.USAGE,
    )


def _checked_alphaxiv_token(value: str) -> str:
    token = value.strip()
    if not re.fullmatch(r"[!-~]{1,1024}", token):
        raise CliError("invalid_alphaxiv_key", "Expected an AlphaXiv API key")
    return token


def save_alphaxiv_token(home: Path, value: str) -> None:
    token = _checked_alphaxiv_token(value)
    path = home / "alphaxiv" / "api-key"
    try:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        atomic_write_bytes(path, (token + "\n").encode("ascii"), mode=0o600)
    except OSError:
        raise CliError("credential_write_failed", "Could not save the AlphaXiv API key") from None


def alphaxiv_token(env: Mapping[str, str], home: Path) -> str:
    if value := env.get("ALPHAXIV_API_KEY"):
        return _checked_alphaxiv_token(value)
    path = home / "alphaxiv" / "api-key"
    try:
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or (os.name == "posix" and mode & 0o077):
            raise CliError(
                "credential_permissions", "Run sci auth alphaxiv to replace the key file"
            )
        with path.open(encoding="ascii") as file:
            return _checked_alphaxiv_token(file.read(1026))
    except FileNotFoundError:
        raise CliError(
            "alphaxiv_key_missing", "Run sci auth alphaxiv or set ALPHAXIV_API_KEY"
        ) from None
    except (OSError, UnicodeError):
        raise CliError("credential_unreadable", "Could not read the AlphaXiv API key") from None
