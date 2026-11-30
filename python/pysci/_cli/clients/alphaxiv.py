"""AlphaXiv's API-key transport and the Sciscape link request."""

from __future__ import annotations

import json
import re
import shlex
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..errors import CliError, Exit
from .http import multipart
from .index import service_result

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from ..context import Context

SCISCAPE = "https://sciscape.io"
SCISCAPE_INDEXES = (SCISCAPE, "https://test.sciscape.io")
API = "https://api.alphaxiv.org"
PAPER_ID = re.compile(r"[0-9]{4}\.[A-Za-z0-9][A-Za-z0-9._-]{0,149}")
VERSION = re.compile(r"v[1-9][0-9]{0,5}$")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


def _failure(message: str) -> CliError:
    return CliError("alphaxiv_response", message, Exit.INCOMPLETE)


def _tool(ctx: Context, name: str, args: dict[str, Any], key: str) -> Any:
    response = ctx.http.post_json(
        f"{API}/mcp/v1",
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
        headers={
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        auth=f"Bearer {key}",
        deadline=ctx.deadline(None),
        retry=False,
    )
    if response.status != 200:
        raise _failure(f"AlphaXiv {name} returned HTTP {response.status}")
    try:
        if response.content_type == "text/event-stream":
            events = re.split(r"\r?\n\r?\n", response.body.decode("utf-8"))
            messages = (
                json.loads(
                    "\n".join(
                        line[5:].lstrip() for line in event.splitlines() if line.startswith("data:")
                    )
                )
                for event in events
                if any(line.startswith("data:") for line in event.splitlines())
            )
            message = next(m for m in messages if isinstance(m, dict) and m.get("id") == 1)
        else:
            message = response.json_object("AlphaXiv response")
        result = message["result"]
        if not isinstance(result, dict) or result.get("isError"):
            raise ValueError
        if name == "publish_paper" and isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        text = "\n".join(item["text"] for item in result["content"] if item.get("type") == "text")
        return json.loads(text) if name == "publish_paper" else text
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError):
        raise _failure(f"AlphaXiv {name} did not return a usable result") from None


def upload(ctx: Context, pdf: bytes, digest: str, key: str) -> str:
    """Read the upload recipe. Execute no part of the returned shell command."""
    text = _tool(ctx, "get_upload_instructions", {}, key)
    try:
        line = next(
            line
            for line in text.replace("\\\r\n", " ").replace("\\\n", " ").splitlines()
            if line.lstrip().startswith("curl ")
        )
        tokens = shlex.split(line)
        url = next(token for token in tokens if token.startswith("https://"))
        parsed = urlsplit(url)
        if (
            parsed.netloc != "api.alphaxiv.org"
            or parsed.fragment
            or parsed.path in ("", "/", "/mcp/v1")
        ):
            raise ValueError
        binary = "--data-binary" in tokens and tokens[tokens.index("--data-binary") + 1].startswith(
            "@"
        )
        forms = [tokens[i + 1] for i, part in enumerate(tokens) if part in ("-F", "--form")]
        if binary and not forms:
            headers = {"Content-Type": "application/pdf", "X-Filename": f"{digest}.pdf"}
            body = pdf
        elif (
            not binary
            and len(forms) == 1
            and (field := re.fullmatch(r"([A-Za-z0-9_-]+)=@.+", forms[0]))
        ):
            body, content_type = multipart([(field[1], f"{digest}.pdf", pdf, "application/pdf")])
            headers = {"Content-Type": content_type}
        else:
            raise ValueError
    except (AttributeError, IndexError, StopIteration, ValueError):
        raise _failure("AlphaXiv returned an unsupported upload recipe") from None
    response = ctx.http.request(
        "POST",
        url,
        body=body,
        headers=headers,
        auth=f"Bearer {key}",
        deadline=ctx.deadline(None),
        retry=False,
    )
    if response.status not in (200, 201):
        raise _failure(f"AlphaXiv PDF upload returned HTTP {response.status}")
    pdf_id = response.json_object("AlphaXiv upload").get("pdfId")
    if not isinstance(pdf_id, str) or not UUID.fullmatch(pdf_id):
        raise _failure("AlphaXiv upload did not return a PDF ID")
    return pdf_id


def publish(
    ctx: Context, pdf_id: str, digest: str, approval: dict[str, Any], key: str
) -> tuple[str, str | None]:
    value = _tool(
        ctx,
        "publish_paper",
        {"pdf_id": pdf_id, "url_slug": f"sci-{digest}", **approval},
        key,
    )
    if not isinstance(value, dict) or not isinstance(value.get("status"), str):
        raise _failure("AlphaXiv did not return a publication status")
    url = value.get("url")
    return value["status"], url if isinstance(url, str) else None


def version_id(url: str, *, new_paper: bool = False) -> str:
    parsed = urlsplit(url)
    kind, _, paper = parsed.path.removeprefix("/").partition("/")
    if kind == "pdf":
        paper = paper.removesuffix(".pdf")
    if (
        parsed.scheme != "https"
        or parsed.netloc not in ("www.alphaxiv.org", "alphaxiv.org")
        or kind not in ("abs", "pdf")
        or not PAPER_ID.fullmatch(paper)
    ):
        raise CliError("invalid_alphaxiv_url", "Expected a public AlphaXiv paper URL")
    if not VERSION.search(paper):
        if not new_paper:
            raise CliError(
                "missing_alphaxiv_version", "Supply a versioned AlphaXiv URL ending in v1 or later"
            )
        paper += "v1"
    return paper


def register(
    ctx: Context,
    digest: str,
    paper_id: str,
    pdf_hash: str,
    key_x: str,
    signing_key: Ed25519PrivateKey,
    index: str,
) -> None:
    data = json.dumps(
        {
            "schema": "sciscape-alphaxiv-link/0.1",
            "publication_id": digest,
            "paper_id": paper_id,
            "pdf_sha256": pdf_hash,
            "key_x": key_x,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    body, content_type = multipart(
        [
            ("link.json", "link.json", data, "application/json"),
            ("link.json.sig", "link.json.sig", signing_key.sign(data), "application/octet-stream"),
        ]
    )
    response = ctx.http.request(
        "POST",
        f"{index}/api/submit/alphaxiv",
        body=body,
        headers={"Content-Type": content_type},
        deadline=ctx.deadline(None),
    )
    outcome = service_result(response, "AlphaXiv link")
    if outcome["exit_code"] != Exit.OK:
        error = outcome["error"]
        raise CliError(
            error["code"], error["message"], outcome["exit_code"], retryable=error["retryable"]
        )
