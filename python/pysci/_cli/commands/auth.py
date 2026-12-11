"""Save AlphaXiv credentials for SCI submissions."""

from __future__ import annotations

import argparse
import getpass
import warnings

from ..clients.credentials import save_alphaxiv_token
from ..context import Context
from ..errors import CliError
from ..output import Result
from ..spec import Command, arg


def run(args: argparse.Namespace, ctx: Context) -> Result:
    if args.key_stdin:
        token = ctx.stdin.readline(1025)
    elif ctx.interactive():
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                token = getpass.getpass(
                    "AlphaXiv API key (Settings → MCP/API): ", stream=ctx.stderr
                )
        except (EOFError, getpass.GetPassWarning):
            raise CliError("auth_input", "Use a terminal or pass the key via --key-stdin") from None
    else:
        raise CliError("auth_input", "Use a terminal or pass the key via --key-stdin")
    save_alphaxiv_token(ctx.home, token)
    result = Result("auth", data={"provider": "alphaxiv", "status": "saved"})
    result.say("Saved AlphaXiv credentials.")
    return result


COMMAND = Command(
    name="auth",
    usage_hint="auth alphaxiv [--key-stdin] [--json]",
    summary="Save an AlphaXiv API key for future submissions.",
    description="""Create an API key in AlphaXiv Settings → MCP/API. Enter it at
the hidden prompt, or use --key-stdin to read it from standard input.
ALPHAXIV_API_KEY can supply a key for a single run or a headless job.
""",
    args=(
        arg("provider", choices=("alphaxiv",), help="authentication provider"),
        arg("--key-stdin", action="store_true", help="read the API key from standard input"),
    ),
    outputs="Confirms that the credential was saved.",
    files="Writes an owner-only key file under <state>/alphaxiv/.",
    network="None.",
    exit_codes={},
    examples=("sci auth alphaxiv",),
    run=run,
)
