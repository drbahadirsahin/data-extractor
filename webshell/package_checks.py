"""Checks, run by ``--self-test``, that the package carries what each feature needs.

A frozen package can start and draw its window yet lack something a feature reaches only
later: a compiled helper of PyNaCl, pandas or Pillow, the CA certificates for REDCap's
HTTPS, the readers for Excel, PDF and Word files. Each check does its feature's real work
on made-up data in a scratch folder (no patient data, no network), so a package missing
one of them fails the build instead of failing in front of users.
"""

from __future__ import annotations

import base64
import io
import logging
import time
import zipfile
from pathlib import Path
from typing import Callable

PASSED = "ok"

# Argon2id must give the bytes the REDCap module gives, or the app's T.C. lookups match
# nothing on the server. Worked out with the libsodium that passes the scheme's shared test
# vectors (tests/data/identity_vectors.json), for a made-up number and a fast profile.
IDENTITY_PROFILE = {
    "version": 1,
    "alg": "argon2id13",
    "opslimit": 2,
    "memlimit": 8 * 1024 * 1024,
    "salt": "bGxtLWV4dHJhY3Rvci1vaw==",
    "length": 32,
}
IDENTITY_NINE_DIGITS = "100000000"
IDENTITY_X = "20c31cde4aad9fbc46f697728cec8f669033b43d6e2a6a74495864169b3e4992"

DOCUMENT_TEXT = "Prostat biyopsisi ğüşıöç İĞÜŞÖÇ"
PDF_TEXT = "Prostate biopsy report"  # the PDF's built-in font has no Turkish letters


def synthetic_tc(nine: str) -> str:
    """A made-up T.C. number: nine digits and their two check digits."""
    d = [int(ch) for ch in nine]
    d10 = ((d[0] + d[2] + d[4] + d[6] + d[8]) * 7 - (d[1] + d[3] + d[5] + d[7])) % 10
    return f"{nine}{d10}{(sum(d) + d10) % 10}"


def check_identity(_work: Path) -> None:
    """PyNaCl: Argon2id for the identity key, sealed boxes for what goes to the server."""
    from nacl import bindings as sodium

    from identity_crypto import HashProfile, device_index_value, identity_key, seal

    x = identity_key(synthetic_tc(IDENTITY_NINE_DIGITS), HashProfile.from_payload(IDENTITY_PROFILE))
    if x.hex() != IDENTITY_X:
        raise AssertionError("Argon2id gave a different identity key than the REDCap module would")
    if len(device_index_value(bytes(32), x)) != 64:
        raise AssertionError("the device index value is not a SHA-256 hex digest")
    public, secret = sodium.crypto_box_keypair()
    if sodium.crypto_box_seal_open(base64.b64decode(seal(x, public)), public, secret) != x:
        raise AssertionError("a sealed identity key did not open to itself")


def check_https(_work: Path) -> None:
    """certifi: the CA certificates REDCap's HTTPS is checked against."""
    import ssl

    import certifi

    bundle = Path(certifi.where())
    if not bundle.is_file():
        raise FileNotFoundError(f"CA certificates are missing: {bundle}")
    loaded = ssl.create_default_context(cafile=str(bundle)).cert_store_stats().get("x509_ca", 0)
    if loaded < 50:
        raise AssertionError(f"only {loaded} CA certificates loaded")


def check_dictionary(_work: Path) -> None:
    """pandas: reading a REDCap data dictionary (the bundled sample)."""
    import pandas as pd

    from helpers import resolve_resource_path

    path = resolve_resource_path("prostate_dictionary.csv")
    frame = pd.read_csv(path)
    if "Variable / Field Name" not in frame.columns or frame.empty:
        raise AssertionError(f"the sample data dictionary did not read as one: {path}")


def check_excel(work: Path) -> None:
    """openpyxl: the patient-list import, with Turkish headers and values."""
    from openpyxl import Workbook

    from excel_import import read_excel_table

    path = work / "hasta listesi ğüş.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "Hastalar"
    sheet.append(["Adı Soyadı", "Doğum tarihi", "PSA"])
    sheet.append(["Gülşen Işık", "1950-01-02", 4.2])
    book.save(path)
    table = read_excel_table(path)
    if table.headers[:3] != ["Adı Soyadı", "Doğum tarihi", "PSA"] or len(table.rows) != 1:
        raise AssertionError(f"the workbook read back as {table.headers!r} with {len(table.rows)} rows")
    if table.rows[0].get("Adı Soyadı") != "Gülşen Işık":
        raise AssertionError("a Turkish value did not read back as written")


def check_documents(work: Path) -> None:
    """pypdf, the Word/OpenDocument/RTF readers and olefile: the document screen's sources."""
    import olefile

    from document_parser import load_file

    samples = {
        "rapor ğüş.pdf": (minimal_pdf(PDF_TEXT), PDF_TEXT),
        "rapor ğüş.docx": (office_zip("word/document.xml", "w", "http://schemas.openxmlformats.org/wordprocessingml/2006/main"), DOCUMENT_TEXT),
        "rapor ğüş.odt": (office_zip("content.xml", "text", "urn:oasis:names:tc:opendocument:xmlns:text:1.0"), DOCUMENT_TEXT),
        "rapor ğüş.rtf": (b"{\\rtf1\\ansi Prostat biyopsisi\\par}", "Prostat biyopsisi"),
        "rapor ğüş.txt": (DOCUMENT_TEXT.encode("utf-8"), DOCUMENT_TEXT),
    }
    for name, (content, expected) in samples.items():
        path = work / name
        path.write_bytes(content)
        text = load_file(path)
        if expected not in text:
            raise AssertionError(f"{Path(name).suffix} read as {text[:80]!r}")
    if olefile.isOleFile(io.BytesIO(b"not a Word 97 file")):
        raise AssertionError("olefile took plain bytes for a Word 97 file")


def check_images(_work: Path) -> None:
    """Pillow: what pypdf hands scanned PDF pages to for OCR."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(buffer, format="PNG")
    buffer.seek(0)
    with Image.open(buffer) as image:
        if image.size != (16, 16):
            raise AssertionError(f"a PNG read back as {image.size}")


def check_database(work: Path) -> None:
    """sqlite3: the record store, created from scratch in a Turkish-named folder."""
    from data_entry_store import DataEntryStore

    store = DataEntryStore(work / "veri ğüş" / "data_entry.sqlite3")
    store.db_path.parent.mkdir(parents=True, exist_ok=True)
    with store.connect() as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = {"pending_changes", "provisional_records", "identity_index"} - tables
    if missing:
        raise AssertionError(f"the record store lacks {sorted(missing)}")


def check_classic_window(_work: Path) -> None:
    """The classic window, which the app falls back to when the web engine cannot start."""
    import gui.clinical_main_window  # noqa: F401
    import gui.clinical_styles  # noqa: F401


CHECKS: dict[str, Callable[[Path], None]] = {
    "identity": check_identity,
    "https": check_https,
    "dictionary": check_dictionary,
    "excel": check_excel,
    "documents": check_documents,
    "images": check_images,
    "database": check_database,
    "classic_window": check_classic_window,
}


def run_all(work: Path, checks: dict[str, Callable[[Path], None]] | None = None) -> dict[str, str]:
    """Run every check in its own folder under ``work``; ``"ok"`` or what went wrong, by name."""
    results: dict[str, str] = {}
    for name, check in (CHECKS if checks is None else checks).items():
        folder = work / name
        started = time.monotonic()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            check(folder)
        except Exception as exc:  # noqa: BLE001 - every failure is part of the verdict
            results[name] = f"{type(exc).__name__}: {exc}"[:500]
            logging.exception("Self-test check %s failed", name)
        else:
            results[name] = PASSED
            logging.info("Self-test check %s passed in %.2f s", name, time.monotonic() - started)
    return results


def office_zip(member: str, prefix: str, namespace: str) -> bytes:
    """A minimal .docx or .odt: one XML part with one paragraph of ``DOCUMENT_TEXT``."""
    paragraph = (
        f'<{prefix}:body><{prefix}:p><{prefix}:r><{prefix}:t>{DOCUMENT_TEXT}</{prefix}:t></{prefix}:r></{prefix}:p></{prefix}:body>'
        if prefix == "w"
        else f"<{prefix}:p>{DOCUMENT_TEXT}</{prefix}:p>"
    )
    root = "w:document" if prefix == "w" else "office:document-content"
    extra = "" if prefix == "w" else ' xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
    xml = f'<?xml version="1.0" encoding="UTF-8"?><{root} xmlns:{prefix}="{namespace}"{extra}>{paragraph}</{root}>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(member, xml.encode("utf-8"))
    return buffer.getvalue()


def minimal_pdf(text: str) -> bytes:
    """A one-page PDF with ``text`` (ASCII) in a built-in font, as text a PDF reader can select."""
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        pdf += b"%010d 00000 n \n" % offset
    pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(pdf)
