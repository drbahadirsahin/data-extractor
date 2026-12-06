"""Scan instructions and extra fields, kept in the project file as the classic window keeps them."""

import json
import unittest

from services.errors import ServiceError
from services.project_rules import ProjectRulesService, rule_from_page, rule_to_page
from tests.test_services_data_entry import ServiceFixture


class RuleConversionTests(unittest.TestCase):
    def test_a_rule_round_trips_and_keeps_other_post_processing(self) -> None:
        existing = {"selection_rule": "latest", "post_processing": [["strip"], ["limit_output_length", 50]]}
        self.assertEqual(rule_to_page(existing), {"selection_rule": "latest", "limit_output_length": 50})
        saved = rule_from_page(
            {"prompt_append": "  Patoloji raporunu kullan. ", "cardinality": "", "selection_rule": "highest", "max_candidates": 3, "limit_output_length": 120},
            existing,
        )
        self.assertEqual(
            saved,
            {"prompt_append": "Patoloji raporunu kullan.", "selection_rule": "highest", "max_candidates": 3, "post_processing": [["strip"], ["limit_output_length", 120]]},
        )
        self.assertEqual(rule_from_page({"limit_output_length": None}, existing), {"post_processing": [["strip"]]})
        self.assertEqual(rule_from_page({}, None), {})
        self.assertIsNone(rule_to_page({}))

    def test_bad_values_are_refused(self) -> None:
        for page in ({"selection_rule": "random"}, {"cardinality": "many"}, {"max_candidates": 0}, {"limit_output_length": "x"}, {"prompt_append": "a" * 4001}):
            with self.assertRaises(ServiceError):
                rule_from_page(page, None)


class ProjectRulesServiceTests(ServiceFixture):
    def setUp(self) -> None:
        super().setUp()
        self.rules = ProjectRulesService(self.runtime, data=self.service)
        self.config_path = self.service.bundle().config_path

    def saved(self) -> dict:
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def test_the_state_lists_forms_fields_and_rules(self) -> None:
        state = self.rules.state()
        self.assertEqual([(f["name"], f["label"], f["rule"]) for f in state["forms"]], [("hasta", "Hasta bilgileri", None), ("lab", "Laboratuvar", None)])
        codes = [f["code"] for f in state["fields"]]
        self.assertIn("psa", codes)
        self.assertNotIn("kilo2", codes)  # calculated fields are not filled from documents
        self.assertEqual((state["fieldRules"], state["extras"]), ([], []))

    def test_form_and_field_rules_are_saved_and_removed(self) -> None:
        state = self.rules.save_form_rule("lab", {"selection_rule": "latest", "prompt_append": "En son PSA'yı al."})
        self.assertEqual(state["forms"][1]["rule"], {"prompt_append": "En son PSA'yı al.", "selection_rule": "latest"})
        self.assertEqual(self.saved()["form_overrides"], {"lab": {"prompt_append": "En son PSA'yı al.", "selection_rule": "latest"}})
        state = self.rules.save_field_rule("psa", {"max_candidates": 2, "limit_output_length": 20})
        self.assertEqual(state["fieldRules"], [{"name": "psa", "label": "PSA · Laboratuvar", "rule": {"max_candidates": 2, "limit_output_length": 20}}])
        self.assertEqual(self.saved()["field_overrides"]["psa"], {"max_candidates": 2, "post_processing": [["limit_output_length", 20]]})
        self.rules.save_form_rule("lab", None)
        self.rules.save_field_rule("psa", {"max_candidates": None})
        self.assertEqual((self.saved()["form_overrides"], self.saved()["field_overrides"]), ({}, {}))
        for call in (lambda: self.rules.save_form_rule("nope", {}), lambda: self.rules.save_field_rule("nope", {})):
            with self.assertRaises(ServiceError):
                call()

    def test_extra_fields_are_added_edited_and_removed(self) -> None:
        state = self.rules.save_extra_field(None, {"name": "aile_oykusu", "form": "hasta", "type": "yesno", "label": "Aile öyküsü", "note": "Birinci derece akraba"})
        self.assertEqual(
            state["extras"],
            [{"name": "aile_oykusu", "form": "hasta", "type": "yesno", "label": "Aile öyküsü", "note": "Birinci derece akraba", "choices": [{"code": "1", "label": "Evet"}, {"code": "0", "label": "Hayır"}]}],
        )
        item = self.saved()["append_fields"][0]
        self.assertEqual((item["field_name"], item["form_name"], item["select_choices_or_calculations"]), ("aile_oykusu", "hasta", "1, Evet | 0, Hayır"))
        self.rules.save_field_rule("aile_oykusu", {"selection_rule": "all"})

        state = self.rules.save_extra_field(
            "aile_oykusu",
            {"name": "aile_kanser", "form": "lab", "type": "radio", "label": "Ailede kanser", "choices": [{"code": "1", "label": "Var"}, {"code": "2", "label": "Yok"}, {"code": "", "label": ""}]},
        )
        self.assertEqual([x["name"] for x in state["extras"]], ["aile_kanser"])
        self.assertEqual(self.saved()["append_fields"][0]["select_choices_or_calculations"], "1, Var | 2, Yok")
        self.assertEqual(list(self.saved()["field_overrides"]), ["aile_kanser"])  # the instruction follows the rename

        state = self.rules.remove_extra_field("aile_kanser")
        self.assertEqual((state["extras"], self.saved()["field_overrides"]), ([], {}))

    def test_bad_extra_fields_are_refused_in_words(self) -> None:
        for page, code in [
            ({"name": "psa", "form": "lab", "label": "PSA"}, "extra_field_exists"),
            ({"name": "Yeni Alan", "form": "lab", "label": "x"}, "extra_field_invalid"),
            ({"name": "yeni", "form": "yok", "label": "x"}, "unknown_form"),
            ({"name": "yeni", "form": "lab", "label": ""}, "extra_field_invalid"),
            ({"name": "yeni", "form": "lab", "label": "x", "type": "radio"}, "extra_field_invalid"),
            ({"name": "yeni", "form": "lab", "label": "x", "type": "radio", "choices": [{"code": "1,2", "label": "a"}]}, "extra_field_invalid"),
            ({"name": "yeni", "form": "lab", "label": "x", "type": "slider"}, "extra_field_invalid"),
        ]:
            with self.assertRaises(ServiceError) as caught:
                self.rules.save_extra_field(None, page)
            self.assertEqual(caught.exception.code, code, page)
        with self.assertRaises(ServiceError):
            self.rules.remove_extra_field("yok")
        self.assertNotIn("append_fields", {k: v for k, v in self.saved().items() if v})


if __name__ == "__main__":
    unittest.main()
