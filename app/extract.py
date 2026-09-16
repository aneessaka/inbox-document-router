"""
Turn attachment bytes into the three things the rest of the pipeline needs:
a text rendering, parsed CSV rows when applicable, and a corruption verdict.

Nothing here knows any business rule.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import zipfile
from dataclasses import dataclass, field

import pdfplumber


@dataclass
class ExtractedFile:
    filename: str
    container_path: str          # "" for a direct attachment, else "outer.zip/inner.zip"
    data: bytes
    mime_type: str = ""

    text: str = ""
    csv_rows: list[dict] = field(default_factory=list)
    csv_headers: list[str] = field(default_factory=list)
    corrupt: bool = False
    corrupt_reason: str = ""
    # Set when .text was supplied directly (the rules tester pastes what the
    # reader would have produced); read_content() then leaves it alone.
    text_ready: bool = False

    @property
    def extension(self) -> str:
        return os.path.splitext(self.filename)[1].lower()

    @property
    def basename(self) -> str:
        return os.path.basename(self.filename)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def display_path(self) -> str:
        return f"{self.container_path}/{self.filename}" if self.container_path else self.filename


class ArchiveError(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


# ------------------------------------------------------------------ archives --
def expand(files: list[ExtractedFile], archive_cfg: dict) -> list[ExtractedFile]:
    """Recursively flatten ZIPs into plain files, depth- and size-limited."""
    exts = set(archive_cfg.get("extensions", [".zip"]))
    max_depth = int(archive_cfg.get("max_depth", 3))
    max_members = int(archive_cfg.get("max_members", 200))
    max_bytes = int(archive_cfg.get("max_uncompressed_bytes", 200 * 1024 * 1024))

    out: list[ExtractedFile] = []
    budget = {"bytes": 0, "members": 0}

    def walk(f: ExtractedFile, depth: int) -> None:
        if f.extension not in exts:
            out.append(f)
            return
        if depth > max_depth:
            f.corrupt = True
            f.corrupt_reason = f"archive nesting deeper than max_depth={max_depth}"
            out.append(f)
            return
        try:
            zf = zipfile.ZipFile(io.BytesIO(f.data))
        except zipfile.BadZipFile as exc:
            f.corrupt = True
            f.corrupt_reason = f"unreadable zip archive: {exc}"
            out.append(f)
            return

        inner_container = f.display_path
        try:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                budget["members"] += 1
                if budget["members"] > max_members:
                    raise ArchiveError(f"archive exceeds max_members={max_members}")
                budget["bytes"] += info.file_size
                if budget["bytes"] > max_bytes:
                    raise ArchiveError(f"archive exceeds max_uncompressed_bytes={max_bytes}")
                try:
                    data = zf.read(info)
                except RuntimeError as exc:           # encrypted member
                    out.append(ExtractedFile(
                        filename=info.filename, container_path=inner_container, data=b"",
                        corrupt=True, corrupt_reason=f"password protected: {exc}"))
                    continue
                except Exception as exc:              # truncated / bad CRC
                    out.append(ExtractedFile(
                        filename=info.filename, container_path=inner_container, data=b"",
                        corrupt=True, corrupt_reason=f"member could not be read: {exc}"))
                    continue
                walk(ExtractedFile(filename=info.filename, container_path=inner_container, data=data),
                     depth + 1)
        except ArchiveError as exc:
            out.append(ExtractedFile(
                filename=f.filename, container_path=f.container_path, data=b"",
                corrupt=True, corrupt_reason=exc.reason))

    for f in files:
        walk(f, 1)
    return out


# ------------------------------------------------------------------ content --
def read_content(f: ExtractedFile) -> ExtractedFile:
    """Populate .text / .csv_rows, marking the file corrupt if it will not parse."""
    if f.corrupt or f.text_ready:
        return f
    ext = f.extension
    try:
        if ext == ".pdf":
            f.text = _pdf_text(f.data)
            if not f.text.strip():
                f.corrupt = True
                f.corrupt_reason = "PDF produced no extractable text (scanned or damaged)"
        elif ext in (".csv", ".tsv"):
            f.text = f.data.decode("utf-8", errors="replace")
            f.csv_headers, f.csv_rows = _csv_rows(f.text, ext)
        elif ext in (".txt", ".dat", ".rpt"):
            f.text = f.data.decode("utf-8", errors="replace")
        else:
            f.text = ""
    except Exception as exc:
        f.corrupt = True
        f.corrupt_reason = f"{ext or 'file'} could not be parsed: {type(exc).__name__}: {exc}"
    return f


def _pdf_text(data: bytes) -> str:
    chunks: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            chunks.append(page.extract_text() or "")
    return "\n".join(chunks)


def _csv_rows(text: str, ext: str) -> tuple[list[str], list[dict]]:
    delim = "\t" if ext == ".tsv" else ","
    try:
        delim = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|").delimiter
    except csv.Error:
        pass
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    rows = [r for r in reader]
    return (reader.fieldnames or []), rows
