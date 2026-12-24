"""Unit tests for the document-library helpers (no network, no Atlas)."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("MONGO_URI", "mongodb://localhost/test")
os.environ.setdefault("VOYAGE_API_KEY", "test")
os.environ.setdefault("ANTHROPIC_API_KEY", "test")
os.environ.setdefault("CLIENT_ID", "test-tenant")
os.environ["RAG_NATIVE"] = "0"  # estes testes cobrem o caminho clássico; não herdam a flag do .env

from backend.documents import (
    MAX_SOURCE_LENGTH,
    ProtectedDocumentError,
    UploadError,
    safe_source_name,
    validate_extension,
    validate_size,
)


class TestSafeSourceName(unittest.TestCase):
    def test_strips_accents_and_spaces(self):
        self.assertEqual(safe_source_name("Plano de Ação 2026.pdf"), "Plano-de-Acao-2026")

    def test_rejects_path_traversal(self):
        # Path().stem drops directories; the slug keeps no separators either.
        self.assertNotIn("/", safe_source_name("../../etc/passwd.txt"))

    def test_collapses_repeated_separators(self):
        self.assertEqual(safe_source_name("a   b---c.pdf"), "a-b-c")

    def test_truncates_long_names(self):
        name = safe_source_name("x" * 300 + ".pdf")
        self.assertLessEqual(len(name), MAX_SOURCE_LENGTH)

    def test_rejects_empty_result(self):
        with self.assertRaises(UploadError):
            safe_source_name("")


class TestValidateExtension(unittest.TestCase):
    def test_accepts_supported_format(self):
        self.assertEqual(validate_extension("relatorio.PDF"), ".pdf")

    def test_rejects_unsupported_format(self):
        with self.assertRaises(UploadError):
            validate_extension("payload.exe")

    def test_rejects_missing_extension(self):
        with self.assertRaises(UploadError):
            validate_extension("relatorio")


class TestValidateSize(unittest.TestCase):
    def test_rejects_empty_file(self):
        with self.assertRaises(UploadError):
            validate_size(0)

    def test_rejects_oversized_file(self):
        with self.assertRaises(UploadError):
            validate_size(10**9)

    def test_accepts_small_file(self):
        validate_size(1024)


class TestUploadTtl(unittest.TestCase):
    """The TTL is what keeps repeated demos from piling vectors up forever."""

    def test_default_ttl_is_24h(self):
        from backend.documents import UPLOAD_TTL_HOURS

        self.assertEqual(UPLOAD_TTL_HOURS, 24.0)

    def test_ingest_stamps_expires_at_only_when_ttl_given(self):
        import inspect

        from backend import ingest as ingest_module

        signature = inspect.signature(ingest_module.ingest)
        self.assertIn("ttl_hours", signature.parameters)
        self.assertIsNone(signature.parameters["ttl_hours"].default)

class TestProtectedCorpus(unittest.TestCase):
    """The reference corpus (no TTL stamp) must never be deletable from the app."""

    def test_delete_refuses_protected_source(self):
        import backend.documents as docs

        original = docs.is_protected
        docs.is_protected = lambda source: True
        try:
            with self.assertRaises(ProtectedDocumentError):
                docs.delete_document("PDTIC_2025_2027")
        finally:
            docs.is_protected = original

    def test_delete_only_targets_ttl_stamped_chunks(self):
        import inspect

        import backend.documents as docs

        source = inspect.getsource(docs.delete_document)
        self.assertIn("metadata.expires_at", source)




class IsoUtcTests(unittest.TestCase):
    def test_naive_datetime_is_marked_utc(self):
        from datetime import datetime
        from backend.documents import iso_utc
        self.assertTrue(iso_utc(datetime(2026, 10, 3, 13, 41, 14)).endswith("+00:00"))

    def test_aware_datetime_is_converted_to_utc(self):
        from datetime import datetime, timedelta, timezone
        from backend.documents import iso_utc
        local = datetime(2026, 10, 3, 10, 41, 14, tzinfo=timezone(timedelta(hours=-3)))
        self.assertEqual(iso_utc(local), "2026-10-03T13:41:14+00:00")


class PdfLoaderTests(unittest.TestCase):
    """O leitor de PDF de verdade: uma versão nova do pypdf não pode parar de extrair nem de recusar."""

    @staticmethod
    def _pdf(text: bytes) -> bytes:
        stream = b"BT /F1 12 Tf 72 700 Td (" + text + b") Tj ET"
        objects = [
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            b"<</Length %d>>stream\n" % len(stream) + stream + b"\nendstream",
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        ]
        out, offsets = b"%PDF-1.4\n", []
        for number, body in enumerate(objects, 1):
            offsets.append(len(out))
            out += b"%d 0 obj" % number + body + b"endobj\n"
        xref = b"".join(b"%010d 00000 n \n" % o for o in offsets)
        return (out + b"xref\n0 6\n0000000000 65535 f \n" + xref
                + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out))

    def _load(self, data: bytes):
        import tempfile
        from backend.ingest import get_loader
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.pdf")
            with open(path, "wb") as handle:
                handle.write(data)
            return get_loader(path).load()

    def test_extracts_text_and_page(self):
        docs = self._load(self._pdf(b"Plano de TI"))
        self.assertEqual([(d.page_content.strip(), d.metadata["page"]) for d in docs], [("Plano de TI", 0)])

    def test_truncated_or_empty_file_is_an_error(self):
        from pypdf.errors import PyPdfError
        for data in (b"", self._pdf(b"x")[:200]):
            with self.assertRaises(PyPdfError):
                self._load(data)


if __name__ == "__main__":
    unittest.main()
