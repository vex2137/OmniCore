"""Lightweight attachment text extraction (PDF via pypdf, pdftotext, or pure-Python fallback)."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import shutil
import subprocess
import zlib

from fastapi import APIRouter
from pydantic import Field

from omnicore.schemas import WireModel
from omnicore.text.types import TextError

logger = logging.getLogger(__name__)
MAX_PDF_BYTES = 12 * 1024 * 1024
MAX_EXTRACTED_CHARS = 60_000
MAX_PDF_STREAM_DECOMPRESSED_BYTES = 2 * 1024 * 1024
MAX_PDF_TOTAL_DECOMPRESSED_BYTES = 8 * 1024 * 1024


class AttachmentExtractRequest(WireModel):
    filename: str = Field(min_length=1, max_length=512)
    content_type: str = Field(default="application/pdf", max_length=128)
    data_base64: str = Field(min_length=1, max_length=17_000_000)


class AttachmentExtractResponse(WireModel):
    filename: str
    text: str
    truncated: bool = False
    pages: int | None = None
    method: str = "fallback"
    warning: str | None = None


def _unescape_pdf_literal(raw: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(raw)
    escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while i < n:
        ch = raw[i]
        if ch == 92 and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if 48 <= nxt <= 55:  # octal
                j = i + 1
                digits = bytearray()
                while j < n and len(digits) < 3 and 48 <= raw[j] <= 55:
                    digits.append(raw[j])
                    j += 1
                out.append(int(digits.decode("ascii"), 8) & 0xFF)
                i = j
                continue
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return out.decode("utf-8", errors="replace")


def _extract_pdf_pure_python(raw: bytes) -> tuple[str, int | None]:
    chunks: list[bytes] = [raw]
    total_decompressed = 0
    for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.S):
        if total_decompressed >= MAX_PDF_TOTAL_DECOMPRESSED_BYTES:
            break
        remaining = min(
            MAX_PDF_STREAM_DECOMPRESSED_BYTES,
            MAX_PDF_TOTAL_DECOMPRESSED_BYTES - total_decompressed,
        )
        payload = match.group(1)
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                decompressor = zlib.decompressobj(wbits)
                decompressed = decompressor.decompress(payload, remaining)
                if decompressed:
                    chunks.append(decompressed)
                    total_decompressed += len(decompressed)
                break
            except zlib.error:
                continue
    pages = len(re.findall(rb"/Type\s*/Page\b", raw)) or None
    texts: list[str] = []
    paren_re = re.compile(rb"\((?:\\.|[^\\()])*\)")
    for blob in chunks:
        for bt in re.finditer(rb"BT\b(.*?)\bET", blob, re.S):
            seg = bt.group(1)
            line_parts = [_unescape_pdf_literal(m.group(0)[1:-1]) for m in paren_re.finditer(seg)]
            joined = "".join(line_parts).strip()
            if joined:
                texts.append(joined)
    text = "\n".join(texts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, pages


def extract_pdf_text(raw: bytes) -> tuple[str, int | None, str, str | None]:
    if not raw.startswith(b"%PDF"):
        raise TextError("invalid_pdf", 422, detail="File does not appear to be a valid PDF.")

    # 1. Preferred: pypdf if installed in the environment
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(io.BytesIO(raw))
        page_texts = [(page.extract_text() or "").strip() for page in reader.pages]
        combined = "\n\n".join(part for part in page_texts if part).strip()
        warning = (
            None
            if combined
            else "PDF nie zawiera warstwy tekstowej (prawdopodobnie zeskanowany obraz)."
        )
        return combined, len(reader.pages), "pypdf", warning
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("pypdf extraction failed, falling back: %s", exc)

    # 2. Secondary: system pdftotext (poppler-utils) if available, no shell
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(  # noqa: S603
                [pdftotext, "-q", "-", "-"],
                input=raw,
                capture_output=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                text = proc.stdout.decode("utf-8", errors="replace").strip()
                pages = len(re.findall(rb"/Type\s*/Page\b", raw)) or None
                warning = (
                    None
                    if text
                    else "PDF nie zawiera warstwy tekstowej (prawdopodobnie zeskanowany obraz)."
                )
                return text, pages, "pdftotext", warning
        except (OSError, subprocess.SubprocessError):
            pass

    # 3. Pure-Python FlateDecode + text-operator fallback
    text, pages = _extract_pdf_pure_python(raw)
    warning = (
        None
        if text
        else (
            "Nie udało się wyodrębnić tekstu z pliku PDF "
            "(zainstaluj pakiet 'pypdf' lub załącz plik z warstwą tekstową)."
        )
    )
    return text, pages, "fallback", warning


def routes() -> APIRouter:
    router = APIRouter(prefix="/api/v1/attachments", tags=["Attachments"])

    @router.post("/extract", response_model=AttachmentExtractResponse)
    async def extract_attachment(body: AttachmentExtractRequest):
        b64 = body.data_base64
        if "," in b64 and b64.lstrip().startswith("data:"):
            b64 = b64.split(",", 1)[1]
        try:
            raw = base64.b64decode(b64, validate=True)
        except (ValueError, TypeError):
            raise TextError(
                "invalid_attachment", 422, detail="Invalid base64 attachment."
            ) from None
        if len(raw) > MAX_PDF_BYTES:
            raise TextError("request_too_large", 413, detail="PDF exceeds 12 MB limit.")

        filename = body.filename.strip()
        is_pdf = filename.lower().endswith(".pdf") or "pdf" in body.content_type.lower()
        if is_pdf:
            text, pages, method, warning = await asyncio.to_thread(extract_pdf_text, raw)
        else:
            text = raw.decode("utf-8", errors="replace").strip()
            pages, method, warning = None, "utf8", None

        truncated = len(text) > MAX_EXTRACTED_CHARS
        if truncated:
            text = text[:MAX_EXTRACTED_CHARS]
        return AttachmentExtractResponse(
            filename=filename,
            text=text,
            truncated=truncated,
            pages=pages,
            method=method,
            warning=warning,
        )

    return router
