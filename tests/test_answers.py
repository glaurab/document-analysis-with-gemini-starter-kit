"""Answers: defaults, the choice of one task, normalization, validation, derived names."""

import json
import re
import unittest

from helpers import EXAMPLE_FILES, EXAMPLE_OF, EXAMPLES, REPO_ROOT, example_answers

from docwizard import answers as answers_mod
from docwizard import catalog, presets


class DefaultsTest(unittest.TestCase):
    def test_defaults_become_valid_once_a_task_is_chosen(self):
        answers = answers_mod.default_answers(account="me@example.com", project="demo-project")
        problems = answers_mod.validate(answers)
        self.assertTrue(any("Choose the type of document analysis" in p for p in problems))
        for task in catalog.TASK_KEYS:
            answers_mod.set_task(answers, task)
            self.assertEqual(answers_mod.validate(answers), [], task)

    def test_defaults_use_a_safe_setup(self):
        dep = answers_mod.default_answers()["deployment"]
        self.assertEqual(dep["access"], "iap")
        self.assertEqual(dep["gemini_auth"], "adc")

    def test_the_catalog_offers_gemini_helium_neon_carbon_and_decision_2_models(self):
        self.assertEqual(set(catalog.MODEL_IDS), {
            "gemini-4-carbon", "gemini-4-neon", "gemini-helium", "gemini-decision-2"})
        self.assertEqual([m.model_id for m in catalog.models_for_task("classify")],
                         ["gemini-4-carbon", "gemini-4-neon", "gemini-helium", "gemini-decision-2"])
        self.assertEqual([m.model_id for m in catalog.models_for_task("extract")],
                         ["gemini-4-carbon", "gemini-4-neon", "gemini-helium"])

    def test_the_catalog_offers_the_four_tasks(self):
        self.assertEqual(catalog.TASK_KEYS, ("ocr", "extract", "classify", "split"))
        self.assertEqual(len({task.route for task in catalog.TASKS}), 4)
        self.assertEqual(len(set(catalog.SUGGESTED_SERVICE_NAMES)), 4)

    def test_examples_are_valid_and_cover_every_task(self):
        tasks = set()
        for name in EXAMPLE_FILES:
            answers = example_answers(name=name)
            self.assertEqual(answers_mod.validate(answers), [], name)
            tasks.add(answers["task"])
        self.assertEqual(tasks, set(catalog.TASK_KEYS))
        self.assertEqual(set(EXAMPLE_OF.values()) - set(EXAMPLE_FILES), set())

    def test_examples_ask_for_a_real_project(self):
        for name in EXAMPLE_FILES:
            data = json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
            self.assertEqual(data["deployment"]["project_id"], "your-project-id", name)
            self.assertEqual(data["version"], answers_mod.ANSWERS_VERSION, name)

    def test_the_answers_file_shown_in_the_readme_is_valid(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        blocks = [block for block in re.findall(r"```json\n(.*?)```", readme, re.S)
                  if "\"deployment\"" in block]
        self.assertEqual(len(blocks), 1)
        answers = answers_mod.merge_with_defaults(json.loads(blocks[0]))
        self.assertEqual(answers_mod.validate(answers), [])
        self.assertIn(answers["task"], catalog.TASK_KEYS)


class OneTaskTest(unittest.TestCase):
    """A microservice performs exactly one task, with the definition that suits it."""

    def test_each_task_brings_its_recommended_model_and_thinking_level(self):
        answers = answers_mod.default_answers()
        expected = {"ocr": ("gemini-4-neon", "HIGH"), "extract": ("gemini-4-neon", "default"),
                    "classify": ("gemini-helium", "LOW"), "split": ("gemini-helium", "LOW")}
        for task, definition in expected.items():
            answers_mod.set_task(answers, task)
            self.assertEqual((answers["model"], answers["thinking_level"]), definition, task)
            self.assertEqual(answers["task"], task)

    def test_a_new_task_drops_the_definition_of_the_previous_one(self):
        answers = answers_mod.default_answers()
        answers_mod.set_task(answers, "ocr")
        answers.update(model="gemini-4-carbon", thinking_level="LOW", prompt="My OCR prompt.")
        answers_mod.set_task(answers, "classify")
        self.assertEqual(answers["model"], "gemini-helium")
        self.assertEqual(answers["thinking_level"], "LOW")
        self.assertEqual(answers["prompt"], "")

    def test_choosing_the_same_task_again_keeps_the_definition(self):
        answers = answers_mod.default_answers()
        answers_mod.set_task(answers, "ocr")
        answers.update(model="gemini-4-carbon", prompt="My OCR prompt.")
        answers_mod.set_task(answers, "ocr")
        self.assertEqual((answers["model"], answers["prompt"]), ("gemini-4-carbon", "My OCR prompt."))

    def test_the_service_name_follows_the_task_until_the_user_types_one(self):
        answers = answers_mod.default_answers()
        answers_mod.set_task(answers, "ocr")
        self.assertEqual(answers["deployment"]["service_name"], "document-ocr")
        answers_mod.set_task(answers, "split")
        self.assertEqual(answers["deployment"]["service_name"], "document-splitting")
        answers["deployment"]["service_name"] = "payroll-splitter"
        answers_mod.set_task(answers, "classify")
        self.assertEqual(answers["deployment"]["service_name"], "payroll-splitter")

    def test_the_browser_wizard_starts_from_an_example_never_from_a_blank_page(self):
        answers = answers_mod.merge_with_defaults({"task": "ocr"})
        self.assertEqual(answers["extraction"]["fields"], [])
        answers_mod.set_task(answers, "extract")
        self.assertEqual(answers["extraction"], presets.extraction_preset("w4"))
        answers_mod.set_task(answers, "split")
        self.assertEqual(answers["labels"], presets.label_preset("us_tax"))


class NormalizeTest(unittest.TestCase):
    def test_field_names_become_snake_case(self):
        self.assertEqual(answers_mod.normalize_field_name(" Last Name "), "last_name")
        self.assertEqual(answers_mod.normalize_field_name("2nd line"), "f_2nd_line")

    def test_bare_emails_become_iam_members(self):
        answers = example_answers(iap_members="ana@example.com, group:team@example.com")
        self.assertEqual(answers["deployment"]["iap_members"],
                         ["user:ana@example.com", "group:team@example.com"])

    def test_choices_are_dropped_for_types_that_do_not_use_them(self):
        answers = example_answers()
        answers["extraction"]["fields"][0]["choices"] = ["a", "b"]
        answers_mod.normalize(answers)
        self.assertEqual(answers["extraction"]["fields"][0]["choices"], [])

    def test_empty_rows_are_removed(self):
        answers = example_answers("extract")
        count = len(answers["extraction"]["fields"])
        answers["extraction"]["fields"].append({"name": "", "type": "text", "description": ""})
        answers_mod.normalize(answers)
        self.assertEqual(len(answers["extraction"]["fields"]), count)
        answers = example_answers("classify")
        answers["labels"]["items"].append({"name": " ", "description": ""})
        answers_mod.normalize(answers)
        self.assertEqual(len(answers["labels"]["items"]), 4)

    def test_api_key_mode_uses_the_global_endpoint(self):
        answers = example_answers(gemini_auth="api_key", gemini_location="eu")
        self.assertEqual(answers["deployment"]["gemini_location"], "global")

    def test_the_task_and_the_thinking_level_are_read_in_any_case(self):
        answers = example_answers("ocr")
        answers.update(task=" OCR ", thinking_level="high")
        answers_mod.normalize(answers)
        self.assertEqual((answers["task"], answers["thinking_level"]), ("ocr", "HIGH"))
        answers["thinking_level"] = "Default"
        answers_mod.normalize(answers)
        self.assertEqual(answers["thinking_level"], "default")

    def test_a_prompt_typed_in_a_browser_is_cleaned(self):
        text = "\r\n  Role: reader.  \r\nTask: read.\t\r\n\r\n"
        self.assertEqual(answers_mod.normalize_prompt(text), "Role: reader.\nTask: read.")
        self.assertEqual(answers_mod.normalize_prompt(None), "")

    def test_languages_can_be_one_string(self):
        answers = example_answers("ocr")
        answers["languages"] = "English, French"
        answers_mod.normalize(answers)
        self.assertEqual(answers["languages"], ["English", "French"])

    def test_malformed_sections_never_raise(self):
        garbage = {"task": 7, "languages": 3, "extraction": "x", "labels": ["y"],
                   "model": None, "thinking_level": 5, "prompt": 9,
                   "deployment": {"max_instances": "many", "iap_members": 4}}
        answers = answers_mod.merge_with_defaults(garbage)
        self.assertTrue(answers_mod.validate(answers))
        answers = answers_mod.merge_with_defaults(
            {"task": "extract", "extraction": {"fields": ["not a field", 3]}, "deployment": "x"})
        self.assertTrue(answers_mod.validate(answers))


class ValidateTest(unittest.TestCase):
    def assert_error(self, answers, fragment):
        answers_mod.normalize(answers)
        errors = answers_mod.validate(answers)
        self.assertTrue(any(fragment in error for error in errors),
                        "expected an error containing %r, got %r" % (fragment, errors))

    def test_exactly_one_known_task(self):
        answers = example_answers()
        answers["task"] = "translate"
        self.assert_error(answers, "Choose the type of document analysis")
        answers = example_answers()
        answers["task"] = ["ocr", "extract"]
        self.assert_error(answers, "Choose the type of document analysis")

    def test_project_region_and_service_name(self):
        self.assert_error(example_answers(project_id="My Project"), "valid Google Cloud project ID")
        self.assert_error(example_answers(region="europe"), "Cloud Run region")
        self.assert_error(example_answers(service_name="Bad_Name"), "service name")

    def test_iap_needs_valid_members(self):
        self.assert_error(example_answers(iap_members=[]), "at least one user or group")
        self.assert_error(example_answers(iap_members=["user:not-an-email"]), "is not valid")

    def test_public_access_needs_no_members(self):
        answers = example_answers(access="public", iap_members=[])
        self.assertEqual(answers_mod.validate(answers), [])

    def test_max_instances_range(self):
        self.assert_error(example_answers(max_instances=0), "between 1 and 100")
        self.assert_error(example_answers(max_instances=500), "between 1 and 100")

    def test_languages_are_needed_by_every_task(self):
        for task in catalog.TASK_KEYS:
            answers = example_answers(task)
            answers["languages"] = []
            self.assert_error(answers, "at least one document language")

    def test_field_rules(self):
        answers = example_answers("extract")
        answers["extraction"]["fields"].append(dict(answers["extraction"]["fields"][0]))
        self.assert_error(answers, "used more than once")

        answers = example_answers("extract")
        answers["extraction"]["fields"][0]["description"] = ""
        self.assert_error(answers, "describe what to extract")

        answers = example_answers("extract")
        answers["extraction"]["fields"][0].update(type="choice", choices=["only_one"])
        self.assert_error(answers, "at least two allowed values")

        answers = example_answers("extract")
        answers["extraction"]["document_name"] = ""
        self.assert_error(answers, "name of the document")

    def test_condition_must_name_a_checkbox(self):
        answers = example_answers("extract")
        answers["extraction"]["fields"][0]["only_if"] = "employee_last_name"
        self.assert_error(answers, "must name a checkbox field")

        answers = example_answers("extract")
        answers["extraction"]["fields"][0]["only_if"] = "signature_present"
        answers_mod.normalize(answers)
        self.assertEqual(answers_mod.validate(answers), [])

    def test_label_rules(self):
        for task in catalog.LABEL_TASKS:
            answers = example_answers(task)
            answers["labels"]["items"][0]["name"] = "Unknown"
            self.assert_error(answers, "reserved")

            answers = example_answers(task)
            answers["labels"]["items"][0]["name"] = "has spaces"
            self.assert_error(answers, "must start with a letter")

            answers = example_answers(task)
            answers["labels"]["items"][0]["description"] = ""
            self.assert_error(answers, "how to recognize")

    def test_only_the_documents_of_the_task_are_validated(self):
        answers = example_answers("ocr")
        answers["extraction"]["fields"] = [{"name": "Bad Name!", "type": "nope"}]
        answers["labels"]["items"] = [{"name": "Unknown", "description": ""}]
        answers_mod.normalize(answers)
        self.assertEqual(answers_mod.validate(answers), [])

    def test_an_answers_file_must_describe_the_documents_of_its_task(self):
        """Nothing is filled in from an example when a file leaves a section out."""
        deployment = {"project_id": "demo-project", "iap_members": ["user:me@example.com"]}
        answers = answers_mod.merge_with_defaults({"task": "extract", "deployment": deployment})
        self.assert_error(answers, "Add at least one field to extract")
        answers = answers_mod.merge_with_defaults({"task": "classify", "deployment": deployment})
        self.assert_error(answers, "Add at least one document label")
        answers = answers_mod.merge_with_defaults({"task": "ocr", "deployment": deployment})
        self.assertEqual(answers_mod.validate(answers), [])

    def test_model_must_come_from_the_catalog(self):
        answers = example_answers()
        answers["model"] = "some-other-model"
        self.assert_error(answers, "Choose a Gemini model")

    def test_the_thinking_level_must_suit_the_model(self):
        answers = example_answers("classify")
        for level in ("MINIMAL", "XHIGH"):
            answers.update(model="gemini-helium", thinking_level=level)
            answers_mod.normalize(answers)
            self.assertEqual(answers_mod.validate(answers), [], level)
        answers.update(model="gemini-4-neon", thinking_level="XHIGH")
        self.assert_error(answers, "does not support the thinking level XHIGH")
        answers.update(thinking_level="MINIMAL")
        self.assert_error(answers, "does not support the thinking level MINIMAL")
        answers.update(thinking_level="BOGUS")
        self.assert_error(answers, "Choose a thinking level")

    def test_gemini_helium_location_restrictions(self):
        answers = example_answers("classify", gemini_location="eu")
        self.assert_error(answers, "not available in the eu location")
        answers = example_answers("classify", gemini_location="us")
        self.assertEqual(answers_mod.validate(answers), [])
        answers = example_answers("classify", gemini_auth="api_key", gemini_location="eu")
        answers_mod.normalize(answers)  # API key mode forces global endpoint.
        self.assertEqual(answers_mod.validate(answers), [])

    def test_decisions_api_validation_rules(self):
        answers = example_answers(name="classification.us-tax-decisions.json")
        self.assertEqual(answers_mod.validate(answers), [])
        # Defaults to thinking_level="default" when omitted.
        stripped = example_answers("classify")
        stripped["model"] = "gemini-decision-2"
        stripped["thinking_level"] = ""
        answers_mod.normalize(stripped)
        self.assertEqual(stripped["thinking_level"], "default")
        self.assertEqual(answers_mod.validate(stripped), [])

        # Classification only.
        extract_dec = example_answers("extract")
        extract_dec["model"] = "gemini-decision-2"
        extract_dec["thinking_level"] = "default"
        self.assert_error(extract_dec, "only available for classification")

        # No thinking levels.
        answers["thinking_level"] = "LOW"
        self.assert_error(answers, "does not support thinking levels")

        # ADC only (no API key).
        answers = example_answers(name="classification.us-tax-decisions.json", gemini_auth="api_key")
        self.assert_error(answers, "requires Application Default Credentials")

        # Max 254 custom labels (+ Unknown = 255).
        answers = example_answers(name="classification.us-tax-decisions.json")
        answers["labels"]["items"] = [
            {"name": f"Label{i}", "description": f"Category {i}."}
            for i in range(catalog.DECISIONS_MAX_LABELS + 1)
        ]
        self.assert_error(answers, "at most 254 custom labels")

    def test_first_incomplete_step(self):
        answers = answers_mod.default_answers()
        self.assertEqual(answers_mod.first_incomplete_step(answers, "microservice"), "task")
        self.assertIsNone(answers_mod.first_incomplete_step(answers, "task"))
        answers_mod.set_task(answers, "extract")
        self.assertIsNone(answers_mod.first_incomplete_step(answers, "microservice"))
        answers["documents"]["description"] = ""
        answers["extraction"]["fields"] = []
        self.assertEqual(answers_mod.first_incomplete_step(answers, "microservice"), "documents")
        self.assertIsNone(answers_mod.first_incomplete_step(answers, "documents"))


class DerivedNamesTest(unittest.TestCase):
    def test_service_account_id_fits_the_30_character_limit(self):
        answers = example_answers(service_name="a" + "b" * 47 + "c")
        self.assertEqual(answers_mod.validate(answers), [])
        account_id = answers_mod.service_account_id(answers)
        self.assertLessEqual(len(account_id), 30)
        self.assertGreaterEqual(len(account_id), 6)
        self.assertTrue(account_id.endswith("-run"))

    def test_short_service_names_still_give_a_valid_account_id(self):
        answers = example_answers(service_name="ab")
        self.assertEqual(answers_mod.service_account_id(answers), "ab-run")

    def test_suggested_service_names_give_valid_account_ids(self):
        for task in catalog.TASKS:
            answers = example_answers(task.key, service_name=task.service_name)
            account_id = answers_mod.service_account_id(answers)
            self.assertRegex(account_id, r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")

    def test_service_account_email(self):
        answers = example_answers(project_id="demo-project", service_name="docs")
        self.assertEqual(answers_mod.service_account_email(answers),
                         "docs-run@demo-project.iam.gserviceaccount.com")
        self.assertEqual(answers_mod.secret_name(answers), "docs-gemini-api-key")


if __name__ == "__main__":
    unittest.main()
