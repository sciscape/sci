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
from ..clients.credentials import alphaxiv_token
from ..clients.http import NetworkError
from ..clients.paper import render_pdf
from ..context import Context
from ..errors import CliError, Exit
from ..storage.files import atomic_write_bytes
from .common import signing_key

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


def crosspost(
    args: argparse.Namespace, ctx: Context, bundle: Path, digest: str, index: str
) -> tuple[str, list[str]]:
    try:
        with bundle.open("rb") as source:
            zipped = source.read(BASELINE_ZIP_LIMIT + 1)
    except OSError as exc:
        raise CliError("bundle_unreadable", f"Could not read SCI ZIP: {exc.strerror}") from None
    if len(zipped) > BASELINE_ZIP_LIMIT:
        raise CliError(
            "bundle_size", "Cross-posting requires a baseline-sized SCI ZIP", Exit.INVALID
        )
    verified = verify_zip(zipped, expected_id=digest)
    if not verified.ok or verified.manifest is None:
        raise CliError("invalid_bundle", "Expected a verified SCI ZIP", Exit.INVALID)
    manifest = verified.manifest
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
        token = alphaxiv_token(ctx.env, ctx.home)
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
    alphaxiv.register(ctx, digest, paper, pdf_hash, manifest.public_key.x, private_key, index)
    if args.published_url:
        atomic_write_bytes(receipt, state, mode=0o600)
    return f"https://www.alphaxiv.org/abs/{paper}", warnings
