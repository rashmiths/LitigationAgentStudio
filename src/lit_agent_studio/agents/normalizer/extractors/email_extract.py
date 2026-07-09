"""Email extractor for .eml (stdlib) and .msg (extract-msg).

Emits the header block + body as directly-read text pages, and returns each
attachment for the Normalizer to normalize recursively (tagged by origin).
"""

from __future__ import annotations

from email import message_from_bytes, policy
from email.message import EmailMessage

from ..schemas import ExtractionMethod, FileType
from .base import Attachment, ExtractionOutput, RawPage


def _header_block(msg: EmailMessage) -> str:
    fields = ["From", "To", "Cc", "Date", "Subject"]
    lines = [f"{f}: {msg[f]}" for f in fields if msg[f]]
    return "\n".join(lines)


class EmailExtractor:
    """Parse an email into body text + attachments."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        if filename.lower().endswith(".msg") or data[:8].startswith(
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        ):
            return self._extract_msg(data)
        return self._extract_eml(data)

    # ── .eml ──────────────────────────────────────────────────────────────────
    def _extract_eml(self, data: bytes) -> ExtractionOutput:
        warnings: list[str] = []
        try:
            msg: EmailMessage = message_from_bytes(data, policy=policy.default)  # type: ignore[assignment]
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.EMAIL, warnings=[f"could not parse eml ({exc})"]
            )

        body = ""
        try:
            body_part = msg.get_body(preferencelist=("plain", "html"))
            if body_part is not None:
                body = body_part.get_content()
                if body_part.get_content_subtype() == "html":
                    body = _strip_html(body)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"body extraction failed ({exc})")

        text = (_header_block(msg) + "\n\n" + (body or "")).strip()
        pages = [
            RawPage(
                origin="email_body",
                source_page_in_origin=1,
                text=text,
                method=ExtractionMethod.PARSED,
                confidence=1.0,
            )
        ]

        attachments: list[Attachment] = []
        for part in msg.iter_attachments():
            name = part.get_filename() or "attachment"
            try:
                payload = part.get_content()
                raw = payload if isinstance(payload, bytes) else str(payload).encode()
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"attachment {name!r} failed ({exc})")
                continue
            attachments.append(Attachment(filename=name, data=raw))

        return ExtractionOutput(
            file_type=FileType.EMAIL,
            pages=pages,
            attachments=attachments,
            warnings=warnings,
        )

    # ── .msg ──────────────────────────────────────────────────────────────────
    def _extract_msg(self, data: bytes) -> ExtractionOutput:
        warnings: list[str] = []
        try:
            import extract_msg
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.EMAIL,
                warnings=[f"extract-msg unavailable ({exc})"],
            )

        try:
            msg = extract_msg.openMsg(data)
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.EMAIL, warnings=[f"could not parse msg ({exc})"]
            )

        header_lines = []
        for label, value in (
            ("From", msg.sender),
            ("To", msg.to),
            ("Cc", msg.cc),
            ("Date", msg.date),
            ("Subject", msg.subject),
        ):
            if value:
                header_lines.append(f"{label}: {value}")
        text = ("\n".join(header_lines) + "\n\n" + (msg.body or "")).strip()

        pages = [
            RawPage(
                origin="email_body",
                source_page_in_origin=1,
                text=text,
                method=ExtractionMethod.PARSED,
                confidence=1.0,
            )
        ]

        attachments: list[Attachment] = []
        for att in msg.attachments:
            name = att.longFilename or att.shortFilename or "attachment"
            payload = getattr(att, "data", None)
            if isinstance(payload, bytes):
                attachments.append(Attachment(filename=name, data=payload))
            else:
                warnings.append(f"attachment {name!r}: unsupported payload")

        msg.close()
        return ExtractionOutput(
            file_type=FileType.EMAIL,
            pages=pages,
            attachments=attachments,
            warnings=warnings,
        )


def _strip_html(html: str) -> str:
    """HTML→text via BeautifulSoup (handles real email HTML); regex fallback if
    bs4 isn't available."""
    import re

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        return re.sub(r"\n{3,}", "\n\n", soup.get_text(separator="\n")).strip()
    except Exception:  # noqa: BLE001 - bs4 missing/parse error → regex fallback
        from html import unescape

        text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html)
        text = re.sub(r"(?i)<br\s*/?>", "\n", text)
        text = re.sub(r"(?i)</p>", "\n\n", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = unescape(text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()
