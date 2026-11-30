"""Local PDF export for the optional AlphaXiv command."""

from __future__ import annotations

import base64
import gzip
import importlib
import io
import json
from importlib.resources import files
from urllib.parse import urljoin
from zipfile import ZipFile

from pysci.bundle import VerificationResult

from ..errors import CliError, Exit

# The renderer uses browser encoders and URL resolution for fonts. The Python
# adapter supplies just those APIs, with no filesystem or networking in JS.
_ADAPTER = """
globalThis.URL = class URL {
  constructor(ref, base) { this.href = resolveUrl(String(ref), String(base)); }
};
globalThis.TextEncoder = class TextEncoder {
  encode(text = "") { return Uint8Array.fromBase64(encodeUtf8(String(text).toWellFormed())); }
};
globalThis.TextDecoder = class TextDecoder {
  constructor(encoding = "utf-8") { this.encoding = encoding.toLowerCase(); }
  decode(input = new Uint8Array()) {
    const bytes = new Uint8Array(input.buffer, input.byteOffset, input.byteLength);
    return decodeText(bytes.toBase64(), this.encoding);
  }
};
globalThis.render = (encoded) => {
  const paper = JSON.parse(encoded);
  paper.manifest.bytes = Uint8Array.fromBase64(paper.manifest.bytes);
  paper.signature = Uint8Array.fromBase64(paper.signature);
  paper.files = new Map(Object.entries(paper.files)
    .map(([name, payload]) => [name, Uint8Array.fromBase64(payload)]));
  SciscapePaper.renderPaper(paper, {
    digest: paper.manifest.digest, signerKey: paper.manifest.publicKey.x, authors: paper.authors
  }).then(
    (bytes) => { globalThis.pdf = bytes.toBase64(); },
    (error) => { globalThis.renderError = String(error); }
  );
};
"""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _decode(data: str, encoding: str) -> str:
    encoding = {"ascii": "cp1252", "latin1": "cp1252", "utf-8": "utf-8-sig"}.get(encoding, encoding)
    return base64.b64decode(data).decode(encoding, errors="replace")


def render_pdf(zip_bytes: bytes, verified: VerificationResult, authors: list[str]) -> bytes:
    """Render from the same immutable ZIP bytes that passed complete verification."""
    assert verified.ok
    assert verified.manifest is not None
    assert verified.metadata is not None
    try:
        quickjs = importlib.import_module("quickjs")
    except ImportError:
        raise CliError(
            "renderer_missing", "Install the optional package with sci-protocol[alphaxiv]"
        ) from None
    manifest = verified.manifest
    filenames = ["sci.json", *(item.path for item in verified.metadata.display or ())]
    if "LICENSE" in manifest.files:
        filenames.append("LICENSE")
    with ZipFile(io.BytesIO(zip_bytes)) as zip_file:
        paper = {
            "authors": authors,
            "manifest": {
                "digest": manifest.digest,
                "publicKey": manifest.public_key.to_jwk(),
                "bytes": _b64(manifest.raw),
            },
            "signature": _b64(zip_file.read("manifest.json.sig")),
            "metadata": json.loads(zip_file.read("sci.json")),
            "readme": zip_file.read("README.md").decode("utf-8"),
            "files": {name: _b64(zip_file.read(name)) for name in filenames},
        }
    vm = quickjs.Context()
    vm.set_max_stack_size(5 * 1024 * 1024)
    vm.set_memory_limit(200 * 1024 * 1024)
    vm.add_callable("encodeUtf8", lambda text: _b64(text.encode("utf-8")))
    vm.add_callable("decodeText", _decode)
    vm.add_callable("resolveUrl", lambda ref, base: urljoin(base, ref))
    bundle = files("pysci").joinpath("data", "paper-renderer.js.gz").read_bytes()
    try:
        vm.eval(_ADAPTER)
        vm.eval(gzip.decompress(bundle).decode("utf-8"))
        vm.get("render")(json.dumps(paper))
        while vm.execute_pending_job():
            pass
        pdf = vm.eval("globalThis.pdf")
        diagnostic = vm.eval("globalThis.renderError")
    except quickjs.JSException as exc:
        pdf = None
        diagnostic = str(exc)
    if not isinstance(pdf, str):
        reason = diagnostic.splitlines()[0][:180] if diagnostic else "renderer produced no PDF"
        raise CliError(
            "render_failed", f"Could not render the SCI publication: {reason}", Exit.INCOMPLETE
        )
    return base64.b64decode(pdf)
