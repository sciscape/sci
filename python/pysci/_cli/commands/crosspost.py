"""Submit a local SCI ZIP as an AlphaXiv AI Track paper."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from pysci.bundle import verify_zip
from pysci.keys import public_key_of
from pysci.zipformat import BASELINE_ZIP_LIMIT

from ..clients import alphaxiv
from ..clients.http import NetworkError
from ..clients.paper import render_pdf
from ..context import Context
from ..errors import CliError, Exit
from ..output import Result
from ..spec import Command, arg
from ..storage.files import atomic_write_bytes
from .common import KEY_ARG_HELP, signing_key

_STAGES = ("idea", "literature", "experiments", "analysis", "writing")


def _approval(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as source:
            raw = source.read(32 * 1024 + 1)
        if len(raw) > 32 * 1024:
            raise ValueError
        document = json.loads(raw)
        if not isinstance(document, dict) or document.get("attested") is not True:
            raise ValueError
        authors = document["authors"]
        disclosure = document["ai_disclosure"]
        stages = disclosure["stages"]
        tools = disclosure["tools"]
        if (
            not isinstance(authors, list)
            or len(authors) > 100
            or any(not isinstance(name, str) or not name.strip() for name in authors)
            or set(stages) != set(_STAGES)
            or any(stages[stage] not in ("ai", "mixed", "human") for stage in _STAGES)
            or stages["writing"] == "human"
            or not isinstance(tools, list)
            or not 1 <= len(tools) <= 10
        ):
            raise ValueError
        for tool in tools:
            if set(tool) != {"model", "harness", "contribution"}:
                raise ValueError
            for field in ("model", "contribution", "harness"):
                value = tool[field]
                if field == "harness" and value is None:
                    continue
                if not isinstance(value, str) or not value.strip():
                    raise ValueError
        return {"authors": authors, "ai_disclosure": {"stages": stages, "tools": tools}}
    except (KeyError, OSError, TypeError, ValueError):
        raise CliError(
            "invalid_approval",
            "Supply an approval JSON with attested: true, authors, and AI disclosure",
        ) from None


def run(args: argparse.Namespace, ctx: Context) -> Result:
    try:
        with ctx.resolve(args.bundle).open("rb") as source:
            zipped = source.read(BASELINE_ZIP_LIMIT + 1)
    except OSError as exc:
        raise CliError("bundle_unreadable", f"Could not read SCI ZIP: {exc.strerror}") from None
    if len(zipped) > BASELINE_ZIP_LIMIT:
        raise CliError(
            "bundle_size", "Cross-posting requires a baseline-sized SCI ZIP", Exit.INVALID
        )
    verified = verify_zip(zipped)
    if not verified.ok or verified.manifest is None:
        raise CliError("invalid_bundle", "Expected a verified SCI ZIP", Exit.INVALID)
    manifest = verified.manifest
    digest = manifest.digest
    _, private_key, warnings = signing_key(ctx, args)
    if public_key_of(private_key).x != manifest.public_key.x:
        raise CliError("key_mismatch", "Use the SCI key that signed this publication", Exit.REFUSED)
    receipt = ctx.home / "alphaxiv" / f"{digest}.json"
    if receipt.is_file():
        try:
            saved = json.loads(receipt.read_bytes())
            if not isinstance(saved, dict):
                raise ValueError
            pdf_hash = saved["pdf_sha256"]
            if not isinstance(pdf_hash, str) or not re.fullmatch("[0-9a-f]{64}", pdf_hash):
                raise ValueError
        except (KeyError, OSError, ValueError):
            raise CliError("receipt_invalid", "The cross-post receipt is invalid") from None
        stored_paper = saved.get("paper_id")
        if args.published_url:
            paper = alphaxiv.version_id(args.published_url, new_paper=True)
        elif isinstance(stored_paper, str):
            paper = alphaxiv.version_id(f"https://www.alphaxiv.org/abs/{stored_paper}")
        else:
            raise CliError(
                "alphaxiv_pending",
                "Check the AlphaXiv Publish dashboard and rerun with --published-url URL",
                Exit.INCOMPLETE,
            )
    else:
        if args.published_url or not args.approval:
            raise CliError("missing_approval", "A new cross-post requires --approval FILE")
        approved = _approval(ctx.resolve(args.approval))
        token = ctx.env.get("ALPHAXIV_API_KEY", "").strip()
        if not re.fullmatch(r"[!-~]+", token):
            raise CliError(
                "alphaxiv_key_missing", "Set ALPHAXIV_API_KEY from AlphaXiv Settings → MCP/API"
            )
        response = ctx.http.get(
            f"{args.index}/api/catalog/publications?select=id&id=eq.{digest}&limit=1",
            deadline=ctx.deadline(None),
            max_bytes=4096,
        )
        if response.status != 200:
            raise CliError(
                "catalog_unavailable", "Could not check Sciscape admission", Exit.INCOMPLETE
            )
        if response.json("Sciscape catalog") != [{"id": digest}]:
            raise CliError(
                "not_admitted",
                "Submit this publication to the Sciscape catalog first",
                Exit.REFUSED,
            )
        pdf = render_pdf(zipped, verified, approved["authors"])
        if len(pdf) > 50 * 1024 * 1024:
            raise CliError("pdf_too_large", "The rendered PDF exceeds 50 MiB", Exit.INVALID)
        pdf_hash = hashlib.sha256(pdf).hexdigest()
        pdf_id = alphaxiv.upload(ctx, pdf, digest, token)
        receipt.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The exclusive receipt reserves this submission before the publish call.
        try:
            with os.fdopen(
                os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
            ) as file:
                json.dump({"pdf_sha256": pdf_hash}, file)
                file.flush()
                os.fsync(file.fileno())
        except FileExistsError:
            raise CliError(
                "crosspost_exists", "A submission receipt already exists. Rerun to recover it."
            ) from None
        try:
            status, url = alphaxiv.publish(ctx, pdf_id, digest, approved, token)
        except NetworkError as exc:
            if not exc.lost_response:
                receipt.unlink(missing_ok=True)
            raise
        if status == "rejected":
            receipt.unlink(missing_ok=True)
            raise CliError(
                "alphaxiv_rejected",
                "AlphaXiv rejected the submission. Check the Publish dashboard.",
                Exit.REFUSED,
            )
        if status != "published" or url is None:
            raise CliError(
                "alphaxiv_pending",
                f"AlphaXiv status: {status}. See the Publish dashboard. "
                "When public, pass --published-url.",
                Exit.INCOMPLETE,
            )
        paper = alphaxiv.version_id(url, new_paper=True)
    state = json.dumps({"pdf_sha256": pdf_hash, "paper_id": paper}).encode()
    if not args.published_url:
        atomic_write_bytes(receipt, state, mode=0o600)
    alphaxiv.register(ctx, digest, paper, pdf_hash, manifest.public_key.x, private_key, args.index)
    if args.published_url:
        atomic_write_bytes(receipt, state, mode=0o600)
    url = f"https://www.alphaxiv.org/abs/{paper}"
    result = Result("crosspost", data={"id": digest, "alphaxiv_url": url})
    for warning in warnings:
        result.warn(warning)
    result.say(url)
    return result


COMMAND = Command(
    name="crosspost",
    usage_hint=(
        "crosspost BUNDLE.zip [--approval FILE | --published-url URL] [--key PATH] [--index URL]"
    ),
    summary="Cross-post a Sciscape publication to the AlphaXiv AI Track.",
    description="""Render a verified SCI ZIP locally and submit it to AlphaXiv with
ALPHAXIV_API_KEY. Install sci-protocol[alphaxiv] for the local renderer. The
publication must be in Sciscape and you must hold its signing key. Sciscape
checks the signed association and the public PDF hash before showing a link.
Use --published-url if AlphaXiv finishes review after the command returns.
""",
    args=(
        arg(
            "bundle", metavar="BUNDLE.zip", help="verified ZIP for an admitted Sciscape publication"
        ),
        arg(
            "--approval",
            metavar="FILE",
            help="author approval and AI disclosure JSON for a new cross-post",
        ),
        arg(
            "--published-url",
            metavar="URL",
            help="public AlphaXiv URL to register with a saved receipt",
        ),
        arg("--key", metavar="PATH", help=KEY_ARG_HELP),
        arg(
            "--index",
            metavar="URL",
            choices=alphaxiv.SCISCAPE_INDEXES,
            default=alphaxiv.SCISCAPE,
            help="Sciscape production or test index",
        ),
    ),
    outputs="SCI ID and verified AlphaXiv URL.",
    files="Saves the PDF hash and publication receipt under <state>/alphaxiv/.",
    network="Sciscape catalog and link registration. AlphaXiv MCP and PDF upload.",
    exit_codes={
        3: "invalid bundle",
        5: "upload, review or link registration incomplete",
        6: "policy refusal",
    },
    examples=("sci crosspost publication.zip --approval approved.json",),
    run=run,
)
