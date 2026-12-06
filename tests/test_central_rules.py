"""Central AI rules from the REDCap module, and T.C. numbers kept out of AI answers."""

import csv
import json
import tempfile
import unittest
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from dictionary_parser import load_data_dictionary
from project_config import ProjectConfig
from redcap_client import build_user_context
from run_extraction import ExtractionFieldResult, ExtractionResponse, build_prompt, get_response
from services.ai_fill import AiFillService
from services.document_import import DocumentImportService
from services.project_rules import ProjectRulesService
from services.projects import apply_user_context_to_project_token
from services.review import ReviewService
from settings_store import RedcapProjectToken, coerce_ai_rules
from tc_guard import TC_REMOVED, contains_tc, mask_tc_text, strip_tc_numbers
from tests.test_services_ai_fill import AiFillFixture
from tests.test_services_ai_fill import DOCUMENTS as FILL_DOCUMENTS
from tests.test_services_ai_fill import FakeAi as FillAi
from tests.test_services_data_entry import TC_KNOWN, TC_NEW, FakeRedcapClient, ServiceFixture
from tests.test_services_document_import import DOCUMENTS as IMPORT_DOCUMENTS
from tests.test_services_document_import import MODULE_AI
from tests.test_services_document_import import FakeAi as ImportAi

# As the module sends them (AiRules::payload), with a few things it never should.
FROM_MODULE = {
    "instructions": ["Hiçbir alana T.C. kimlik numarası yazma.", "", "x" * 4001, ["liste"]],
    "forms": {
        "hasta": {"prompt_append": "Form kuralı.", "selection_rule": "earliest", "cardinality": "çok"},
        "": {"selection_rule": "latest"},
        "lab": "bozuk",
    },
    "fields": {
        "hasta_ad": {"exclude": True},
        "kilo": {"prompt_append": "Kiloyu kg olarak yaz.", "selection_rule": "highest", "max_candidates": "2", "limit_output_length": 300},
        "boy": {"max_candidates": 99, "limit_output_length": 9000},
    },
}
RULES = {
    "instructions": ["Hiçbir alana T.C. kimlik numarası yazma."],
    "forms": {"hasta": {"prompt_append": "Form kuralı.", "selection_rule": "earliest"}},
    "fields": {
        "hasta_ad": {"exclude": True},
        "kilo": {"prompt_append": "Kiloyu kg olarak yaz.", "selection_rule": "highest", "max_candidates": 2, "limit_output_length": 300},
    },
}
LEGEND = {
    "field_name": "Variable / Field Name",
    "form_name": "Form Name",
    "field_type": "Field Type",
    "field_label": "Field Label",
    "choices": "Choices, Calculations, OR Slider Labels",
    "field_note": "Field Note",
    "text_validation": "Text Validation Type OR Show Slider Number",
    "text_validation_min": "Text Validation Min",
    "text_validation_max": "Text Validation Max",
    "field_annotation": "Field Annotation",
}


def spaced(tc: str) -> str:
    return f"{tc[:3]} {tc[3:6]} {tc[6:9]} {tc[9:]}"


class CentralRulesFromTheModuleTests(unittest.TestCase):
    def test_rules_are_kept_as_the_module_meant_them(self) -> None:
        self.assertEqual(coerce_ai_rules(FROM_MODULE), RULES)
        self.assertEqual(coerce_ai_rules({"instructions": [], "forms": [], "fields": []}), {"instructions": [], "forms": {}, "fields": {}})
        self.assertIsNone(coerce_ai_rules(None))
        self.assertIsNone(coerce_ai_rules("kurallar"))

    def test_the_project_keeps_them_until_the_module_says_otherwise(self) -> None:
        project = RedcapProjectToken(api_url="https://redcap/api/", project_id="17", project_name="Demo", token_secret_name="t")
        context = build_user_context({"username": "dr", "ai_rules": FROM_MODULE})
        apply_user_context_to_project_token(project, context)
        self.assertEqual(project.ai_rules, RULES)

        # REDCap's own API (the module could not be reached) says nothing about rules.
        apply_user_context_to_project_token(project, build_user_context({"username": "dr"}))
        self.assertEqual(project.ai_rules, RULES)
        self.assertEqual(RedcapProjectToken.from_dict(asdict(project)).ai_rules, RULES)

        apply_user_context_to_project_token(project, SimpleNamespace(ai_rules={"instructions": []}))
        self.assertEqual(project.ai_rules, {"instructions": [], "forms": {}, "fields": {}})


class CentralRulesInTheScanTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "dictionary.csv"
        rows = [
            ("hasta_ad", "hasta", "Adı"),
            ("kilo", "hasta", "Kilo"),
            ("boy", "hasta", "Boy"),
            ("psa", "lab", "PSA"),
        ]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(LEGEND.values()))
            writer.writeheader()
            for name, form, label in rows:
                writer.writerow({**{key: "" for key in LEGEND.values()}, "Variable / Field Name": name, "Form Name": form, "Field Type": "text", "Field Label": label})
        self.config = ProjectConfig(
            project_name="Demo",
            dictionary_path=str(path),
            target_forms=["hasta", "lab"],
            target_fields=[],
            dictionary_legend=LEGEND,
            prompting={"instructions": ["Projenin kuralı."]},
            form_overrides={"hasta": {"prompt_append": "Yerel form kuralı."}},
            field_overrides={
                "kilo": {"prompt_append": "Yerel alan kuralı.", "selection_rule": "latest", "max_candidates": 5, "post_processing": [["limit_output_length", 100]]},
            },
        )

    def specs(self) -> dict:
        return {spec.field_name: spec for specs in load_data_dictionary(self.config).values() for spec in specs}

    def test_without_central_rules_the_projects_own_apply(self) -> None:
        specs = self.specs()
        self.assertEqual(sorted(specs), ["boy", "hasta_ad", "kilo", "psa"])
        self.assertEqual((specs["kilo"].prompt_append, specs["kilo"].selection_rule), ("Yerel alan kuralı.", "latest"))

    def test_central_rules_come_first_and_win(self) -> None:
        self.config.central_rules = deepcopy(RULES)
        specs = self.specs()
        self.assertNotIn("hasta_ad", specs)  # kept away from the AI
        kilo = specs["kilo"]
        self.assertEqual(kilo.prompt_append, "Form kuralı.\nKiloyu kg olarak yaz.\nYerel alan kuralı.")
        self.assertEqual((kilo.selection_rule, kilo.max_candidates), ("highest", 2))
        self.assertEqual(kilo.post_processing, [["limit_output_length", 300]])
        boy = specs["boy"]
        self.assertEqual((boy.prompt_append, boy.selection_rule), ("Form kuralı.\nYerel form kuralı.", "earliest"))
        self.assertEqual((specs["psa"].prompt_append, specs["psa"].selection_rule), ("", "latest"))

    def test_general_lines_lead_the_prompt_and_are_never_saved(self) -> None:
        self.config.central_rules = {"instructions": ["Birinci kural.\n\nİkinci kural."], "forms": {}, "fields": {}}
        prompt = "\n".join(message["content"] for message in build_prompt(self.config, "metin", []))
        self.assertIn("- Birinci kural.\n- İkinci kural.\n- Projenin kuralı.", prompt)
        self.assertNotIn("central_rules", self.config.to_dict())
        self.assertEqual(deepcopy(self.config).central_rules, self.config.central_rules)


class TcGuardTests(unittest.TestCase):
    def test_valid_tc_numbers_are_found_however_written(self) -> None:
        for value in (TC_NEW, f"Hasta T.C.: {spaced(TC_NEW)}", int(TC_NEW), ["72", TC_KNOWN], TC_NEW.replace("", "-")[1:-1]):
            self.assertTrue(contains_tc(value), value)
        for value in (None, True, "72", "12345678901", "05321234567", f"{TC_NEW}5", "2024-0412"):
            self.assertFalse(contains_tc(value), value)
        self.assertEqual(mask_tc_text(f"T.C. {TC_NEW} ile"), f"T.C. •••••••••{TC_NEW[-2:]} ile")

    def response(self) -> ExtractionResponse:
        return ExtractionResponse(
            project_name="Demo",
            results=[
                ExtractionFieldResult(
                    field_name="hasta_no",
                    status="found",
                    final_value=TC_NEW,
                    confidence=0.9,
                    candidates=[
                        {"value_normalized": TC_NEW, "evidence": f"T.C. {TC_NEW}"},
                        {"value_normalized": "2024-0412", "evidence": f"Protokol 2024-0412 (T.C. {TC_NEW})"},
                    ],
                ),
                ExtractionFieldResult(field_name="kilo", status="found", final_value="72", candidates=[{"value_normalized": "72", "evidence": f"{TC_NEW} kilo 72"}]),
                ExtractionFieldResult(field_name="tc_kimlik_no", status="found", final_value=TC_NEW),
            ],
        )

    def test_values_holding_a_tc_number_are_dropped_and_marked(self) -> None:
        response = self.response()
        self.assertEqual(strip_tc_numbers(response), ["hasta_no"])
        hasta_no, kilo, tc = response.results
        self.assertEqual((hasta_no.final_value, hasta_no.status, hasta_no.needs_review), (None, "not_found", True))
        self.assertEqual(hasta_no.review_reasons, [TC_REMOVED])
        self.assertEqual([c["value_normalized"] for c in hasta_no.candidates], ["2024-0412"])
        self.assertNotIn(TC_NEW, json.dumps(hasta_no.candidates))
        self.assertEqual((kilo.final_value, kilo.review_reasons), ("72", []))  # only the quote held it
        self.assertNotIn(TC_NEW, kilo.candidates[0]["evidence"])
        self.assertEqual(tc.final_value, TC_NEW)  # the identity field itself keeps it

    def test_every_answer_is_checked(self) -> None:
        dictionary = {"hasta": [SimpleNamespace(field_name="hasta_no")]}
        config = ProjectConfig(project_name="Demo", batch_size=10)
        with mock.patch("run_extraction.run_batch_with_fallback", return_value=self.response()):
            out = get_response(config, dictionary, "metin")
        self.assertEqual(out.results[0].final_value, None)
        self.assertIn(TC_REMOVED, out.results[0].review_reasons)


class GuardedFillAi(FillAi):
    """The fake AI service, with the real check on its answers."""

    def get_response(self, config, dictionary, text):
        response = super().get_response(config, dictionary, text)
        strip_tc_numbers(response)
        return response


class CentralRulesInTheServicesTests(AiFillFixture):
    def setUp(self) -> None:
        super().setUp()
        self.use_module_ai()
        self.runtime.settings.redcap.saved_project_tokens[0].ai_rules = deepcopy(RULES)

    def test_settings_show_them_read_only(self) -> None:
        central = ProjectRulesService(self.runtime, data=self.service).state()["central"]
        self.assertEqual(central["instructions"], RULES["instructions"])
        self.assertEqual(central["forms"], [{"name": "hasta", "label": "Hasta bilgileri", "rule": RULES["forms"]["hasta"]}])
        self.assertEqual([(f["name"], f["exclude"], f["rule"]) for f in central["fields"]], [
            ("hasta_ad", True, None),
            ("kilo", False, RULES["fields"]["kilo"]),
        ])
        self.assertTrue(central["fields"][1]["label"].startswith("Kilo"))

    def test_the_drawer_leaves_out_kept_fields_and_shows_the_rules(self) -> None:
        state = self.fill_service.state("1", self.key)
        self.assertNotIn("hasta_ad", state["fields"])
        self.assertEqual(state["central"], {
            "instructions": RULES["instructions"],
            "form": RULES["forms"]["hasta"],
            "fields": {"kilo": RULES["fields"]["kilo"]},
        })

    def test_the_fill_carries_them_and_reports_removed_tc_numbers(self) -> None:
        ai = GuardedFillAi()
        documents = {"/belgeler/kimlik.txt": {"sigara_yil": (TC_NEW, 0.9, "T.C."), "kilo": ("72", 0.9, "Kilo 72")}}
        with mock.patch.dict(FILL_DOCUMENTS, documents), mock.patch("services.ai_fill.get_response", side_effect=ai.get_response):
            out = self.fill(["/belgeler/kimlik.txt"], ["hasta_ad", "kilo", "sigara_yil"])
        config = ai.configs[0]
        self.assertEqual(config.central_rules, RULES)
        self.assertEqual(config.target_fields, ["kilo", "sigara_yil"])  # the kept field is not asked for
        self.assertEqual(out["tcRemoved"], ["sigara_yil"])
        self.assertEqual([(s["field"], s["value"]) for s in out["suggestions"]], [("kilo", "72")])
        self.assertNotIn(TC_NEW, json.dumps(out))


class CentralRulesInDocumentImportTests(ServiceFixture):
    def setUp(self) -> None:
        super().setUp()
        project = self.runtime.settings.redcap.saved_project_tokens[0]
        project.ai_service = dict(MODULE_AI)
        project.ai_rules = deepcopy(RULES)
        review = ReviewService(self.runtime, projects=self.service.projects, identity=self.service.identity, redcap_client_factory=FakeRedcapClient)
        self.documents = DocumentImportService(self.runtime, projects=self.service.projects, data=self.service, review=review)
        self.ai = ImportAi()
        guarded = self.ai.get_response

        def get_response(config, dictionary, text):
            response = guarded(config, dictionary, text)
            strip_tc_numbers(response)
            return response

        for name, effect in (("load_file", self.ai.load_file), ("get_response", get_response)):
            patcher = mock.patch(f"services.document_import.{name}", side_effect=effect)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_screen_leaves_out_kept_fields_and_marks_central_rules(self) -> None:
        state = self.documents.state()
        hasta = state["forms"][0]
        fields = {field["name"]: field for field in hasta["fields"]}
        self.assertNotIn("hasta_ad", fields)
        self.assertEqual(hasta["central"], RULES["forms"]["hasta"])
        self.assertEqual(fields["kilo"]["central"], RULES["fields"]["kilo"])
        self.assertIsNone(fields["boy"]["central"])
        self.assertEqual(state["centralInstructions"], RULES["instructions"])

    def test_scans_carry_them_and_count_removed_tc_numbers(self) -> None:
        documents = {"/belgeler/kimlik.txt": {"kilo": "72", "sigara_yil": spaced(TC_KNOWN)}}
        with mock.patch.dict(IMPORT_DOCUMENTS, documents):
            out = self.documents.scan(
                [{"mode": "existing", "idType": "record", "identifier": "1", "docs": [{"path": "/belgeler/kimlik.txt"}]}],
                {"mode": "custom", "fields": ["hasta_ad", "kilo", "sigara_yil"]},
            )
        config = self.ai.configs[0]
        self.assertEqual(config.central_rules, RULES)
        self.assertEqual(config.target_fields, ["kilo", "sigara_yil"])  # the kept field is not asked for
        self.assertEqual(out["tcRemoved"], 1)
        self.assertNotIn(TC_KNOWN, json.dumps(out))
        self.assertNotIn(spaced(TC_KNOWN), json.dumps(out))


if __name__ == "__main__":
    unittest.main()
