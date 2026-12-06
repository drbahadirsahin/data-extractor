"""Document import for the web interface, with synthetic documents and a fake AI service."""

import json
import unittest
from unittest import mock

from llm_provider import ProviderHTTPError
from run_extraction import ExtractionFieldResult, ExtractionResponse
from services.document_import import DocumentImportService, document_error_text
from services.errors import ServiceError
from services.project_rules import ProjectRulesService
from services.review import TC_FIELD, ReviewService
from tests.test_services_data_entry import TC_NEW, FakeRedcapClient, ServiceFixture

MODULE_AI = {
    "configured": True,
    "source": "system",
    "protocol": "openai_compatible",
    "base_url": "http://10.0.0.5:8000/v1",
    "model": "qwen3-32b",
    "structured_output": True,
    "has_key": False,
}

# What each synthetic document "says", as the fake AI service answers it.
DOCUMENTS = {
    "/belgeler/epikriz.txt": {"kilo": "72", "sigara": "1", TC_FIELD: TC_NEW},
    "/belgeler/lab.txt": {"kilo": "70"},
    "/belgeler/kayit1.txt": {"sigara": "0"},
    "/belgeler/kayit2.txt": {"kilo": "90"},
}
UNREADABLE = "/belgeler/bos.pdf"


def answer(values: dict) -> ExtractionResponse:
    return ExtractionResponse(
        project_name="Demo",
        results=[
            ExtractionFieldResult(
                field_name=name,
                status="found",
                final_value=value,
                confidence=0.9,
                candidates=[{"value_normalized": value, "evidence": f"{name}: {value}", "confidence": 0.9}],
            )
            for name, value in values.items()
        ],
    )


class FakeAi:
    """Stands in for ``get_response``: reads the document text as the path and answers from DOCUMENTS."""

    def __init__(self) -> None:
        self.configs: list = []
        self.texts: list[str] = []
        self.fail_on: str | None = None
        self.after_call = None

    def load_file(self, path):
        if path == UNREADABLE:
            raise ValueError("PDF contains no extractable text")
        return path

    def get_response(self, config, dictionary, text):
        self.configs.append(config)
        self.texts.append(text)
        if self.after_call is not None:
            self.after_call()
        if text == self.fail_on:
            raise ProviderHTTPError("unauthorized", status_code=401)
        return answer(DOCUMENTS[text])


class DocumentImportFixture(ServiceFixture):
    def setUp(self) -> None:
        super().setUp()
        self.review = ReviewService(
            self.runtime,
            projects=self.service.projects,
            identity=self.service.identity,
            redcap_client_factory=FakeRedcapClient,
        )
        self.documents = DocumentImportService(self.runtime, projects=self.service.projects, data=self.service, review=self.review)
        self.config_path = self.service.bundle().config_path
        self.ai = FakeAi()
        for name in ("load_file", "get_response"):
            patcher = mock.patch(f"services.document_import.{name}", side_effect=getattr(self.ai, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def use_module_ai(self) -> None:
        self.runtime.settings.redcap.saved_project_tokens[0].ai_service = dict(MODULE_AI)

    def saved(self) -> dict:
        return json.loads(self.config_path.read_text(encoding="utf-8"))


class DocumentImportStateTests(DocumentImportFixture):
    def test_the_state_lists_forms_fields_and_whether_ai_is_ready(self) -> None:
        state = self.documents.state()
        self.assertEqual([form["name"] for form in state["forms"]], ["hasta", "lab"])
        hasta = {field["name"]: field for field in state["forms"][0]["fields"]}
        self.assertIn("kilo", hasta)
        self.assertNotIn(TC_FIELD, hasta)
        self.assertEqual(state["selection"], {"mode": "all", "fields": []})
        self.assertFalse(state["aiReady"])
        self.assertTrue(state["aiMessage"])
        self.assertIsNone(state["pendingReview"])
        self.assertIn(".pdf", state["extensions"])

        self.use_module_ai()
        self.assertTrue(self.documents.state()["aiReady"])

    def test_extra_fields_and_instructions_show_with_the_form(self) -> None:
        rules = ProjectRulesService(self.runtime, data=self.service)
        rules.save_extra_field(None, {"name": "aile_oykusu", "form": "hasta", "type": "yesno", "label": "Aile öyküsü"})
        rules.save_form_rule("lab", {"selection_rule": "latest"})
        state = self.documents.state()
        extra = [field for field in state["forms"][0]["fields"] if field["extra"]]
        self.assertEqual([(f["name"], f["label"]) for f in extra], [("aile_oykusu", "Aile öyküsü")])
        self.assertEqual(state["forms"][1]["rule"], {"selection_rule": "latest"})

    def test_unreadable_documents_are_explained_without_their_content(self) -> None:
        self.assertEqual(document_error_text(FileNotFoundError("x")), "Dosya bulunamadı.")
        self.assertIn("Tesseract", document_error_text(RuntimeError("Tesseract is not installed")))
        self.assertEqual(document_error_text(ValueError("PDF contains no extractable text")), "PDF'te okunabilir yazı bulunamadı.")
        self.assertEqual(document_error_text(ValueError("gizli hasta metni")), "Dosya okunamadı.")


class DocumentScanTests(DocumentImportFixture):
    def setUp(self) -> None:
        super().setUp()
        self.use_module_ai()

    def test_a_scan_needs_an_ai_service(self) -> None:
        self.runtime.settings.redcap.saved_project_tokens[0].ai_service = None
        with self.assertRaises(ServiceError) as caught:
            self.documents.scan([{"mode": "new", "docs": [{"path": "/belgeler/lab.txt"}]}], {"mode": "all"})
        self.assertEqual(caught.exception.code, "ai_not_configured")
        self.assertEqual(self.ai.texts, [])

    def test_bad_requests_are_refused_in_words(self) -> None:
        doc = [{"path": "/belgeler/lab.txt"}]
        for queue, scope, code in [
            ([], {"mode": "all"}, "documents_empty"),
            ([{"mode": "new", "docs": []}], {"mode": "all"}, "documents_empty"),
            ([{"mode": "existing", "idType": "tc", "identifier": "12345678901", "docs": doc}], {"mode": "all"}, "documents_identifier"),
            ([{"mode": "existing", "idType": "record", "identifier": " ", "docs": doc}], {"mode": "all"}, "documents_identifier"),
            ([{"mode": "new", "docs": doc}], {"mode": "custom", "fields": ["yok"]}, "documents_no_fields"),
            ([{"mode": "new", "docs": doc}] * 201, {"mode": "all"}, "documents_too_many"),
        ]:
            with self.assertRaises(ServiceError) as caught:
                self.documents.scan(queue, scope)
            self.assertEqual(caught.exception.code, code, queue[:1])
        self.assertEqual(self.ai.texts, [])

    def test_patients_are_scanned_merged_and_sent_to_review(self) -> None:
        progress = []
        queue = [
            {"label": "AY-01", "mode": "new", "docs": [{"path": "/belgeler/epikriz.txt"}, {"path": UNREADABLE}, {"path": "/belgeler/lab.txt"}]},
            {"mode": "existing", "idType": "record", "identifier": "1", "docs": [{"path": "/belgeler/kayit1.txt"}]},
        ]
        out = self.documents.scan(queue, {"mode": "custom", "fields": ["kilo", "sigara", "yok"]}, progress=lambda *args: progress.append(args))

        self.assertEqual((out["scanned"], out["processed"], out["total"], out["stopped"], out["error"]), (2, 2, 2, None, None))
        self.assertEqual(out["skipped"], [{"label": "AY-01", "error": "bos.pdf: PDF'te okunabilir yazı bulunamadı."}])
        self.assertEqual(progress, [(0, 0, 2), (0, 1, 2), (0, 2, 2), (1, 0, 2), (2, 0, 2)])
        self.assertEqual(self.ai.texts, ["/belgeler/epikriz.txt", "/belgeler/lab.txt", "/belgeler/kayit1.txt"])

        # Only the chosen fields are asked for, plus the T.C. number for the new patient.
        config = self.ai.configs[0]
        self.assertEqual(config.target_forms, [])
        self.assertEqual(config.target_fields, ["kilo", "sigara"])
        self.assertEqual([item["field_name"] for item in config.append_fields], [TC_FIELD])
        self.assertEqual(config.llm["managed_by"], "ai_service")
        self.assertEqual(config.llm["model"], "qwen3-32b")

        review = out["review"]
        self.assertEqual(review["source"], "documents")
        first, second = review["patients"]
        self.assertEqual((first["label"], first["mode"], first["idType"], first["docs"]), ("AY-01", "new", "tc", 2))
        self.assertNotIn(TC_NEW, json.dumps(review))  # the T.C. number found in the document is masked
        self.assertNotIn(TC_FIELD, [field["field"] for field in first["fields"]])
        self.assertEqual((second["label"], second["idType"], second["identifier"]), ("Kayıt 1", "record", "1"))
        self.assertEqual(self.review.payload()["source"], "documents")

        # The choice is remembered in the project file; the scan-only T.C. field is not.
        saved = self.saved()
        self.assertEqual((saved["target_forms"], saved["target_fields"]), ([], ["kilo", "sigara"]))
        self.assertFalse(saved.get("append_fields"))
        self.assertEqual(self.documents.state()["selection"], {"mode": "custom", "fields": ["kilo", "sigara"]})
        self.assertEqual(self.documents.state()["pendingReview"], {"source": "documents", "patients": 2})

    def test_registered_patients_alone_are_scanned_without_the_tc_field(self) -> None:
        rules = ProjectRulesService(self.runtime, data=self.service)
        rules.save_extra_field(None, {"name": "aile_oykusu", "form": "hasta", "type": "yesno", "label": "Aile öyküsü"})
        out = self.documents.scan(
            [{"mode": "existing", "idType": "tc", "identifier": TC_NEW, "docs": [{"path": "/belgeler/kayit1.txt"}]}],
            {"mode": "all"},
        )
        self.assertEqual(out["scanned"], 1)
        config = self.ai.configs[0]
        self.assertEqual((config.target_forms, config.target_fields), (["hasta", "lab"], []))
        self.assertEqual([item["field_name"] for item in config.append_fields], ["aile_oykusu"])
        patient = out["review"]["patients"][0]
        self.assertEqual((patient["mode"], patient["idType"]), ("existing", "tc"))
        self.assertNotIn(TC_NEW, json.dumps(out["review"]))
        self.assertEqual(self.saved()["target_forms"], ["hasta", "lab"])

    def test_an_ai_error_stops_the_scan_and_keeps_finished_patients(self) -> None:
        self.ai.fail_on = "/belgeler/kayit2.txt"
        queue = [
            {"mode": "new", "docs": [{"path": "/belgeler/lab.txt"}]},
            {"mode": "new", "docs": [{"path": "/belgeler/kayit2.txt"}]},
            {"mode": "new", "docs": [{"path": "/belgeler/kayit1.txt"}]},
        ]
        out = self.documents.scan(queue, {"mode": "all"})
        self.assertEqual((out["scanned"], out["processed"], out["total"], out["stopped"]), (1, 1, 3, "error"))
        self.assertIn("anahtar", out["error"].lower())
        self.assertEqual(len(out["review"]["patients"]), 1)

    def test_a_scan_can_be_stopped_between_documents(self) -> None:
        stop = {"now": False}
        self.ai.after_call = lambda: stop.update(now=True)
        queue = [
            {"mode": "new", "docs": [{"path": "/belgeler/lab.txt"}]},
            {"mode": "new", "docs": [{"path": "/belgeler/kayit1.txt"}, {"path": "/belgeler/kayit2.txt"}]},
        ]
        out = self.documents.scan(queue, {"mode": "all"}, cancelled=lambda: stop["now"])
        self.assertEqual((out["scanned"], out["processed"], out["stopped"]), (1, 1, "cancelled"))
        self.assertEqual(self.ai.texts, ["/belgeler/lab.txt"])

    def test_nothing_readable_gives_no_review(self) -> None:
        out = self.documents.scan([{"label": "AY-02", "mode": "new", "docs": [{"path": UNREADABLE}]}], {"mode": "all"})
        self.assertEqual((out["review"], out["scanned"], out["processed"]), (None, 0, 1))
        self.assertEqual(len(out["skipped"]), 1)
        self.assertIsNone(self.review.payload())


if __name__ == "__main__":
    unittest.main()
