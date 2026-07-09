"""ZIP archive extractor.

Unpacks a `.zip` into its entries and returns them as attachments — the
Normalizer's existing recursion (`_gather`) then normalizes each entry, tagged by
origin. Uses only stdlib `zipfile` (no new dependency). Light zip-bomb guards.
"""

from __future__ import annotations

import zipfile
from io import BytesIO

from ..schemas import FileType
from .base import Attachment, ExtractionOutput

_MAX_ENTRIES = 2000
_MAX_ENTRY_BYTES = 200 * 1024 * 1024  # 200 MB/entry — sanity cap vs zip bombs
_SKIP_PREFIXES = ("__MACOSX/",)
_SKIP_BASENAMES = (".DS_Store",)


class ZipExtractor:
    """Turn a zip archive into attachments for recursive normalization."""

    def extract(self, data: bytes, filename: str) -> ExtractionOutput:
        warnings: list[str] = []
        try:
            zf = zipfile.ZipFile(BytesIO(data))
        except Exception as exc:  # noqa: BLE001
            return ExtractionOutput(
                file_type=FileType.ZIP, warnings=[f"could not open zip ({exc})"]
            )

        attachments: list[Attachment] = []
        try:
            entries = [i for i in zf.infolist() if not i.is_dir()]
            if len(entries) > _MAX_ENTRIES:
                warnings.append(
                    f"zip has {len(entries)} entries; processing first {_MAX_ENTRIES}"
                )
                entries = entries[:_MAX_ENTRIES]

            for info in entries:
                name = info.filename
                base = name.rsplit("/", 1)[-1]
                if not base or base in _SKIP_BASENAMES:
                    continue
                if any(name.startswith(p) for p in _SKIP_PREFIXES):
                    continue
                if info.file_size > _MAX_ENTRY_BYTES:
                    warnings.append(f"{name}: too large ({info.file_size} bytes), skipped")
                    continue
                try:
                    payload = zf.read(info)
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"{name}: read failed ({exc})")
                    continue
                attachments.append(Attachment(filename=name, data=payload))
        finally:
            zf.close()

        if not attachments:
            warnings.append("zip contained no processable entries")
        return ExtractionOutput(
            file_type=FileType.ZIP, attachments=attachments, warnings=warnings
        )
