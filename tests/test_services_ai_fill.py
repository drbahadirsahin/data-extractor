"""Filling the open form from documents (the record screen's AI drawer), with a fake AI service."""

import json
import unittest
from unittest import mock

from llm_provider import ProviderHTTPError
from run_extraction import ExtractionFieldResult, ExtractionResponse
from services.ai_fill import AiFillService, form_value
from services.errors import ServiceError
from services.project_rules import ProjectRulesService
from tests.test_services_data_entry import TC_NEW, ServiceFixture
from tests.test_services_document_import import MODULE_AI

# What each synthetic document "says": field -> (value, confidence, evidence).
DOCUMENTS = {
    "/belgeler/epikriz.txt": {
        "kilo": ("72", 0.9, "Kilo: 72 kg"),
        "sigara": ("Evet", 0.85, "Günde 1 paket sigara içiyor"),
        "eslik": (["DM", "HT"], 0.8, "DM ve HT öyküsü var"),
        "tani_tarihi": ("20.03.2024", 0.95, f"Tanı 20.03.2024 (T.C. {TC_NEW})"),
        "psa": ("6.1", 0.9, "PSA 6,1"),
    },
    "/belgeler/kontrol.txt": {
        "kilo": ("70", 0.8, "Kilo 70"),
        "boy": ("174,5", 0.9, "Boy 174,5 cm"),
        "hasta_ad": (None, 0.0, ""),
    },
}
UNREADABLE = "/belgeler/tarama.png"


def answer(values: dict) -> ExtractionResponse:
    return ExtractionResponse(
        project_name="Demo",
        results=[
            ExtractionFieldResult(
                field_name=name,
                status="found" if value is not None else "not_found",
                final_value=value,
                confidence=confidence,
                candidates=[{"value_normalized": value, "evidence": evidence, "confidence": confidence}] if value is not None else [],
            )
            for name, (value, confidence, evidence) in values.items()
        ],
    )


class FakeAi:
    def __init__(self) -> None:
        self.configs: list = []
        self.texts: list[str] = []
        self.fail_on: str | None = None
        self.after_call = None

    def load_file(self, path):
        if path == UNREADABLE:
            raise RuntimeError("Tesseract is not installed")
        return path

    def get_response(self, config, dictionary, text):
        self.configs.append(config)
        self.texts.append(text)
        if self.after_call is not None:
            self.after_call()
        if text == self.fail_on:
            raise ProviderHTTPError("busy", status_code=503)
        return answer(DOCUMENTS[text])


class AiFillFixture(ServiceFixture):
    def setUp(self) -> None:
        super().setUp()
        self.fill_service = AiFillService(self.runtime, data=self.service)
        self.key = self.form_key("1", "hasta")
        self.config_path = self.service.bundle().config_path
        self.ai = FakeAi()
        for name in ("load_file", "get_response"):
            patcher = mock.patch(f"services.ai_fill.{name}", side_effect=getattr(self.ai, name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def use_module_ai(self) -> None:
        self.runtime.settings.redcap.saved_project_tokens[0].ai_service = dict(MODULE_AI)

    def saved(self) -> dict:
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def fill(self, paths, fields, **kwargs):
        return self.fill_service.fill("1", self.key, paths, fields, **kwargs)


class AiFillStateTests(AiFillFixture):
    def test_the_state_says_whether_ai_is_ready_and_shows_saved_instructions(self) -> None:
        state = self.fill_service.state("1", self.key)
        self.assertEqual((state["aiReady"], state["formRule"], state["fieldRules"]), (False, None, {}))
        self.assertEqual(state["fields"], ["hasta_ad", "kilo", "boy", "sigara", "sigara_yil", "eslik", "tani_tarihi"])
        self.assertTrue(state["aiMessage"])
        self.assertIn(".png", state["extensions"])

        rules = ProjectRulesService(self.runtime, data=self.service)
        rules.save_form_rule("hasta", {"prompt_append": "Epikrizi kullan."})
        rules.save_field_rule("kilo", {"selection_rule": "latest"})
        rules.save_field_rule("psa", {"selection_rule": "highest"})  # another form: not listed here
        self.use_module_ai()
        state = self.fill_service.state("1", self.key)
        self.assertTrue(state["aiReady"])
        self.assertEqual(state["formRule"], {"prompt_append": "Epikrizi kullan."})
        self.assertEqual(state["fieldRules"], {"kilo": {"selection_rule": "latest"}})

    def test_values_are_given_in_the_forms_terms(self) -> None:
        specs = {spec.field_name: spec for specs in self.service.bundle().grouped_fields.values() for spec in specs}
        self.assertEqual(form_value(specs["tani_tarihi"], "20.03.2024", None), "2024-03-20")
        self.assertEqual(form_value(specs["tani_tarihi"], "geçen yıl", None), "geçen yıl")
        self.assertEqual(form_value(specs["boy"], "174,5", None), "174.5")
        self.assertEqual(form_value(specs["kilo"], "72.0", None), "72")
        self.assertEqual(form_value(specs["sigara"], "Evet", None), "1")
        self.assertEqual(form_value(specs["eslik"], ["DM", "HT"], None), ["1", "2"])
        self.assertEqual(form_value(specs["hasta_ad"], None, None), "")


class AiFillTests(AiFillFixture):
    def setUp(self) -> None:
        super().setUp()
        self.use_module_ai()

    def test_suggestions_come_from_all_documents_in_the_forms_terms(self) -> None:
        progress = []
        out = self.fill(
            ["/belgeler/epikriz.txt", UNREADABLE, "/belgeler/kontrol.txt", "/belgeler/epikriz.txt"],
            ["tani_tarihi", "kilo", "boy", "sigara", "eslik", "hasta_ad", "kilo2", "psa"],
            progress=lambda *args: progress.append(args),
        )
        self.assertEqual((out["read"], out["total"], out["stopped"], out["error"]), (2, 3, None, None))
        self.assertEqual(out["skipped"], ["tarama.png: Görüntüdeki yazıyı okumak (OCR) için bu bilgisayarda Tesseract kurulu değil."])
        self.assertEqual(progress, [(0, 3, "epikriz.txt"), (1, 3, "tarama.png"), (2, 3, "kontrol.txt"), (3, 3, "")])

        # Only editable fields of the open form are asked for; the calculated field and the other form's are not.
        config = self.ai.configs[0]
        self.assertEqual((config.target_forms, config.target_fields), ([], ["hasta_ad", "kilo", "boy", "sigara", "eslik", "tani_tarihi"]))
        self.assertEqual(config.llm["managed_by"], "ai_service")

        by_field = {s["field"]: s for s in out["suggestions"]}
        self.assertEqual([s["field"] for s in out["suggestions"]], ["kilo", "boy", "sigara", "eslik", "tani_tarihi"])
        kilo = by_field["kilo"]
        self.assertEqual((kilo["value"], kilo["source"], kilo["evidence"], kilo["review"]), ("72", "epikriz.txt", "Kilo: 72 kg", True))
        self.assertEqual(kilo["candidates"], [{"value": "72", "evidence": "Kilo: 72 kg"}, {"value": "70", "evidence": "Kilo 70"}])
        self.assertEqual((by_field["boy"]["value"], by_field["boy"]["source"], by_field["boy"]["review"]), ("174.5", "kontrol.txt", False))
        self.assertNotIn("candidates", by_field["boy"])
        self.assertEqual((by_field["sigara"]["value"], by_field["sigara"]["conf"]), ("1", 0.85))
        self.assertEqual(by_field["eslik"]["value"], ["1", "2"])
        self.assertEqual(by_field["tani_tarihi"]["value"], "2024-03-20")
        self.assertNotIn(TC_NEW, json.dumps(out))

    def test_drawer_instructions_apply_to_this_scan_only(self) -> None:
        rules = ProjectRulesService(self.runtime, data=self.service)
        rules.save_form_rule("hasta", {"prompt_append": "Epikrizi kullan."})
        rules.save_field_rule("boy", {"selection_rule": "highest"})
        self.fill(
            ["/belgeler/kontrol.txt"],
            ["kilo", "boy"],
            form_rule={},
            field_rules={"kilo": {"selection_rule": "latest", "max_candidates": 2}, "boy": {}, "psa": {"selection_rule": "all"}},
        )
        config = self.ai.configs[0]
        self.assertNotIn("hasta", config.form_overrides)
        self.assertEqual(config.field_overrides.get("kilo"), {"selection_rule": "latest", "max_candidates": 2})
        self.assertNotIn("boy", config.field_overrides)
        self.assertNotIn("psa", config.field_overrides)
        saved = self.saved()
        self.assertEqual(saved["form_overrides"], {"hasta": {"prompt_append": "Epikrizi kullan."}})
        self.assertEqual(saved["field_overrides"], {"boy": {"selection_rule": "highest"}})

        self.ai.configs.clear()
        self.fill(["/belgeler/kontrol.txt"], ["kilo"], form_rule={"prompt_append": "Son kontrolü kullan."})
        self.assertEqual(self.ai.configs[0].form_overrides["hasta"], {"prompt_append": "Son kontrolü kullan."})
        self.ai.configs.clear()
        self.fill(["/belgeler/kontrol.txt"], ["kilo"])  # nothing edited: the saved instruction is used
        self.assertEqual(self.ai.configs[0].form_overrides["hasta"], {"prompt_append": "Epikrizi kullan."})

    def test_bad_requests_are_refused_in_words(self) -> None:
        for paths, fields, code in [
            (["/belgeler/kontrol.txt"], [], "ai_fill_no_fields"),
            (["/belgeler/kontrol.txt"], ["kilo2", "psa", "record_id"], "ai_fill_no_fields"),
            ([" "], ["kilo"], "ai_fill_no_documents"),
            ([f"/belgeler/{n}.txt" for n in range(51)], ["kilo"], "ai_fill_too_many"),
        ]:
            with self.assertRaises(ServiceError) as caught:
                self.fill(paths, fields)
            self.assertEqual(caught.exception.code, code, fields)
        self.runtime.settings.redcap.saved_project_tokens[0].ai_service = None
        with self.assertRaises(ServiceError) as caught:
            self.fill(["/belgeler/kontrol.txt"], ["kilo"])
        self.assertEqual(caught.exception.code, "ai_not_configured")
        self.assertEqual(self.ai.texts, [])

    def test_an_ai_error_keeps_what_earlier_documents_gave(self) -> None:
        self.ai.fail_on = "/belgeler/kontrol.txt"
        out = self.fill(["/belgeler/epikriz.txt", "/belgeler/kontrol.txt"], ["kilo", "boy"])
        self.assertEqual((out["read"], out["stopped"]), (1, "error"))
        self.assertTrue(out["error"])
        self.assertEqual([(s["field"], s["value"], s["review"]) for s in out["suggestions"]], [("kilo", "72", False)])

    def test_a_scan_can_be_stopped_between_documents(self) -> None:
        stop = {"now": False}
        self.ai.after_call = lambda: stop.update(now=True)
        out = self.fill(["/belgeler/kontrol.txt", "/belgeler/epikriz.txt"], ["kilo"], cancelled=lambda: stop["now"])
        self.assertEqual((out["read"], out["stopped"]), (1, "cancelled"))
        self.assertEqual([(s["field"], s["value"]) for s in out["suggestions"]], [("kilo", "70")])
        self.assertEqual(self.ai.texts, ["/belgeler/kontrol.txt"])


if __name__ == "__main__":
    unittest.main()
