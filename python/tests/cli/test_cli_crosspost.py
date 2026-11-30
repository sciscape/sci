from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import stat
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import default
from typing import Any

import pytest
from clitestkit import Cli, cli, write_draft  # noqa: F401 - cli is a fixture

from pysci._cli.clients.http import HttpRequest, RawResponse
from pysci.keys import PublicKey

PAPER = "2611.sci-fixturev1"
URL = f"https://www.alphaxiv.org/abs/{PAPER}"


@dataclass
class Provider:
    digest: str
    review: str
    admission: str = "accepted"
    calls: list[str] = field(default_factory=list)
    pdf: bytes = b""

    def send(self, request: HttpRequest, timeout: float) -> RawResponse:
        body = request.body_bytes()
        if request.url.endswith("/mcp/v1"):
            assert request.unredirected["Authorization"] == "Bearer test-key"
            call = json.loads(body)["params"]
            self.calls.append(call["name"])
            if call["name"] == "get_upload_instructions":
                recipe = "curl -X POST https://api.alphaxiv.org/upload --data-binary @file.pdf"
                event = {
                    "id": 1,
                    "result": {"content": [{"type": "text", "text": recipe}]},
                }
                return RawResponse(
                    200,
                    {"content-type": "text/event-stream"},
                    io.BytesIO(f"data: {json.dumps(event)}\n\n".encode()),
                )
            assert call["name"] == "publish_paper"
            assert call["arguments"]["url_slug"] == "sci-" + self.digest
            assert call["arguments"]["authors"] == []
            return self.reply(
                {
                    "result": {
                        "structuredContent": {"status": self.review, "url": URL.removesuffix("v1")}
                    }
                }
            )
        if request.url == "https://api.alphaxiv.org/upload":
            self.calls.append("upload")
            assert request.unredirected["Authorization"] == "Bearer test-key"
            assert body.startswith(b"%PDF-")
            self.pdf = body
            return self.reply({"pdfId": "8d0e4b6a-2c1f-4a9e-b7d3-5f6a1c2e9b40"})
        if request.url == "https://sciscape.io/.well-known/sci/index.json":
            self.calls.append("index")
            return self.reply(
                {
                    "schema": "sci-index/0.1",
                    "publication_lookup_url": "https://sciscape.io/api/publications/{id}/sources",
                    "timestamp_lookup_url": "https://sciscape.io/api/publications/{id}/timestamps",
                    "revocation_lookup_url": "https://sciscape.io/api/keys/{x}/revocation/{file}",
                    "submit_url": "https://sciscape.io/api/submit/publication",
                }
            )
        if request.url == "https://sciscape.io/api/submit/publication":
            self.calls.append("sciscape_submit")
            assert not request.unredirected
            assert json.loads(body)["id"] == self.digest
            return self.reply({"id": self.digest, "status": self.admission})
        assert request.url == "https://sciscape.io/api/submit/alphaxiv"
        assert not request.unredirected
        content_type = request.headers["Content-Type"]
        mail = BytesParser(policy=default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + body
        )
        record, sig = (part.get_payload(decode=True) for part in mail.iter_parts())
        assert isinstance(record, bytes) and isinstance(sig, bytes)
        claim = json.loads(record)
        assert claim["publication_id"] == self.digest
        assert claim["pdf_sha256"] == hashlib.sha256(self.pdf).hexdigest()
        PublicKey.from_x(claim["key_x"]).to_cryptography().verify(sig, record)
        if claim["paper_id"] != PAPER:
            self.calls.append("wrong_version")
            return RawResponse(422, {}, io.BytesIO())
        self.calls.append("register")
        return self.reply({"id": self.digest, "url": URL})

    def reply(self, value: Any) -> RawResponse:
        return RawResponse(
            200, {"content-type": "application/json"}, io.BytesIO(json.dumps(value).encode())
        )


@pytest.mark.parametrize("review", ["published", "in_review", "rejected", "not_admitted"])
def test_crosspost_renders_submits_and_registers(
    cli: Cli, review: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if importlib.util.find_spec("quickjs") is None:
        monkeypatch.setattr("pysci._cli.commands.crosspost.render_pdf", lambda *_: b"%PDF-test")
    assert cli("keygen").code == 0
    draft = write_draft(
        cli.cwd / "draft",
        readme="# Result\n\nA display equation.\n\n$$\nx^2 + y^2 = z^2\n$$\n",
    )
    local = cli("sign", str(draft), "--no-timestamp", "--output", "campaign", "--json")
    assert local.code == 0, local.stderr
    digest = local.result["publication_id"].removeprefix("sha256:")
    bundle = str(cli.cwd / "campaign" / f"{digest}.zip")
    approval = cli.cwd / "approved.json"
    approval.write_text(
        json.dumps(
            {
                "attested": True,
                "authors": [],
                "ai_disclosure": {
                    "stages": dict.fromkeys(
                        ("idea", "literature", "experiments", "analysis", "writing"), "ai"
                    ),
                    "tools": [{"model": "Mock", "harness": None, "contribution": "Test workflow"}],
                },
            }
        )
    )
    cli.stdin = "test-key\n"
    auth = cli("auth", "alphaxiv", "--key-stdin", "--json")
    assert auth.code == 0, auth.stderr
    assert "test-key" not in (auth.stdout + auth.stderr)
    token_path = cli.home / "alphaxiv" / "api-key"
    assert token_path.read_text() == "test-key\n"
    if os.name == "posix":
        assert stat.S_IMODE(token_path.stat().st_mode) == 0o600

    provider = Provider(digest, review)
    cli.transport = provider
    archive = "https://archive.example/.well-known/sci/archive.json"
    submit = ("submit", bundle, "--archive", archive, "--to", "alphaxiv.org")
    approval_args = ("--approval", str(approval))
    index_calls = ["index", "sciscape_submit"]
    alpha_calls = ["get_upload_instructions", "upload", "publish_paper"]

    if review == "not_admitted":
        provider.admission = "locations_recorded"
        result = cli(*submit, *approval_args, "--json")
        assert result.code == 5
        assert result.result["submissions"][0]["alphaxiv"]["status"] == "skipped"
        assert provider.calls == index_calls
        provider.calls.clear()
        result = cli(
            "submit", bundle, "--archive", archive, "--to", "https://sciscape.io", "--json"
        )
        assert result.code == 0
        assert "alphaxiv" not in result.result["submissions"][0]
        assert provider.calls == index_calls
        return

    result = cli(*submit, "--to", "https://sciscape.io", *approval_args, "--json")
    assert result.code == {"published": 0, "in_review": 5, "rejected": 5}[review], result.json
    if review != "published":
        assert result.result["submissions"][0]["status"] == "registered"
        assert result.json["status"] == "partial"
    if review == "rejected":
        assert not (cli.home / "alphaxiv" / f"{digest}.json").exists()
        provider.calls.clear()
        provider.review = "published"
        result = cli(*submit, *approval_args, "--json")
    if review == "in_review":
        assert provider.calls == index_calls + alpha_calls
        wrong = cli(*submit, "--published-url", URL.replace("fixture", "other"))
        assert wrong.code == 5
        result = cli(*submit, "--published-url", URL.replace("/abs/", "/pdf/") + ".pdf", "--json")
    assert result.code == 0, result.json
    assert result.result["submissions"][0]["alphaxiv"] == {"status": "linked", "url": URL}
    token_path.unlink()
    assert cli(*submit).code == 0
    assert provider.calls == (
        index_calls
        + alpha_calls
        + ([*index_calls, "wrong_version", *index_calls] if review == "in_review" else [])
        + ["register"]
        + index_calls
        + ["register"]
    )
