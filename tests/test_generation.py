"""Prompts, response schemas and the generated microservice directory."""

import json
import tempfile
import unittest
from pathlib import Path

from helpers import example_answers

from docwizard import catalog, generator, presets, prompts, schemas

# The schema fields that Gemini structured output documents as supported.
SUPPORTED_SCHEMA_KEYS = {
    "type", "properties", "required", "enum", "format", "items", "nullable",
    "description", "propertyOrdering", "anyOf", "minimum", "maximum", "minItems", "maxItems",
}


def schema_keys(schema):
    """Every keyword used anywhere in a schema."""
    keys = set(schema)
    for child in schema.get("properties", {}).values():
        keys |= schema_keys(child)
    if "items" in schema:
        keys |= schema_keys(schema["items"])
    return keys


class OcrPromptTest(unittest.TestCase):
    def test_names_the_languages(self):
        prompt = prompts.build_ocr_prompt(["English", "French", "German"])
        self.assertIn("English, French and German", prompt)
        self.assertIn("[illegible]", prompt)
        self.assertIn("Provide ONLY the transcribed text", prompt)

    def test_right_to_left_rule_only_when_needed(self):
        self.assertNotIn("right-to-left", prompts.build_ocr_prompt(["English"]))
        self.assertIn("right-to-left", prompts.build_ocr_prompt(["English", "Arabic"]))

    def test_rules_are_numbered(self):
        prompt = prompts.build_ocr_prompt(["English"])
        for number in range(1, 6):
            self.assertIn("\n%d. " % number, prompt)


class ExtractionTest(unittest.TestCase):
    def setUp(self):
        self.extraction = presets.extraction_preset("w4")

    def test_prompt_lists_every_field_in_order(self):
        prompt = prompts.build_extraction_prompt(self.extraction, ["English"])
        positions = [prompt.index("\n- %s:" % f["name"]) for f in self.extraction["fields"]]
        self.assertEqual(positions, sorted(positions))

    def test_prompt_states_each_type_rule(self):
        prompt = prompts.build_extraction_prompt(self.extraction, ["English"])
        self.assertIn("- multiple_jobs_or_spouse_works: Boolean.", prompt)
        self.assertIn("Choose exactly one from this list: single_or_married_filing_separately", prompt)
        self.assertIn("Return the date in YYYY-MM-DD format.", prompt)
        self.assertIn("Return a number without currency symbols", prompt)

    def test_prompt_states_conditions(self):
        prompt = prompts.build_extraction_prompt(self.extraction, ["English"])
        self.assertIn("Only provide signature_date if signature_present is true.", prompt)

    def test_no_condition_block_without_conditions(self):
        for item in self.extraction["fields"]:
            item["only_if"] = ""
        prompt = prompts.build_extraction_prompt(self.extraction, ["English"])
        self.assertNotIn("Conditional Extraction", prompt)

    def test_schema_matches_the_prompt_order(self):
        schema = schemas.build_extraction_schema(self.extraction)
        names = [f["name"] for f in self.extraction["fields"]]
        self.assertEqual(schema["required"], names)
        self.assertEqual(schema["propertyOrdering"], names)
        self.assertEqual(list(schema["properties"]), names)

    def test_schema_types(self):
        properties = schemas.build_extraction_schema(self.extraction)["properties"]
        self.assertEqual(properties["employee_last_name"]["type"], "string")
        self.assertEqual(properties["multiple_jobs_or_spouse_works"]["type"], "boolean")
        self.assertEqual(properties["dependents_total_amount"]["type"], "number")
        self.assertEqual(properties["signature_date"]["format"], "date")
        self.assertEqual(len(properties["filing_status"]["enum"]), 3)
        self.assertTrue(all(p["nullable"] is True for p in properties.values()))

    def test_multi_choice_is_an_array_of_enum(self):
        schema = schemas.field_schema({"name": "boxes", "type": "multi_choice",
                                       "description": "Boxes.", "choices": ["a", "b"]})
        self.assertEqual(schema["type"], "array")
        self.assertEqual(schema["items"], {"type": "string", "enum": ["a", "b"]})


class LabelsTest(unittest.TestCase):
    def setUp(self):
        self.labels = presets.label_preset("us_tax")

    def test_classification(self):
        prompt = prompts.build_classification_prompt(self.labels, ["English", "Spanish"])
        self.assertIn("specializing in US tax and payroll documents", prompt)
        self.assertIn("written in English or Spanish", prompt)
        self.assertIn("FormW2: Wage and Tax Statement", prompt)
        self.assertIn("use the label \"Unknown\"", prompt)
        schema = schemas.build_classification_schema(self.labels)
        self.assertEqual(schema["properties"]["document_type"]["enum"],
                         ["FormW4", "FormW2", "Form1040", "PayStub", "Unknown"])

    def test_splitting(self):
        prompt = prompts.build_splitting_prompt(self.labels, ["English"])
        self.assertIn("classifying every single page", prompt)
        self.assertIn("written in English", prompt)
        self.assertIn("- PayStub: Pay stub", prompt)
        schema = schemas.build_splitting_schema(self.labels)
        self.assertEqual(schema["type"], "array")
        self.assertEqual(schema["items"]["required"], ["page_number", "document_type"])
        self.assertEqual(schema["items"]["properties"]["document_type"]["enum"][-1], "Unknown")

    def test_domain_is_optional(self):
        self.labels["domain"] = ""
        self.assertIn("specializing in document classification",
                      prompts.build_classification_prompt(self.labels, ["English"]))


class DefinitionTest(unittest.TestCase):
    def test_each_task_has_its_own_parameters(self):
        ocr = generator.build_parameters(example_answers("ocr"))
        self.assertEqual((ocr["task"], ocr["route"], ocr["model"], ocr["thinking_level"]),
                         ("ocr", "/v1/ocr", "gemini-4-neon", "HIGH"))
        self.assertEqual(ocr["max_output_tokens"], catalog.OCR_MAX_OUTPUT_TOKENS)
        self.assertNotIn("response_schema", ocr)

        extract = generator.build_parameters(example_answers("extract"))
        self.assertEqual((extract["task"], extract["route"], extract["model"], extract["thinking_level"]),
                         ("extract", "/v1/extract", "gemini-4-neon", None))
        self.assertEqual(extract["conditions"],
                         [{"field": "signature_date", "only_if": "signature_present"}])
        self.assertIn("response_schema", extract)

        classify = generator.build_parameters(example_answers("classify"))
        self.assertEqual((classify["task"], classify["route"], classify["model"], classify["thinking_level"]),
                         ("classify", "/v1/classify", "gemini-4-hydrogen", "LOW"))
        self.assertEqual(classify["unknown_label"], "Unknown")

        split = generator.build_parameters(example_answers("split"))
        self.assertEqual((split["task"], split["route"], split["model"], split["thinking_level"]),
                         ("split", "/v1/split", "gemini-4-hydrogen", "LOW"))
        self.assertEqual(split["unknown_label"], "Unknown")

    def test_schemas_use_only_supported_fields(self):
        for task in catalog.TASK_KEYS:
            schema = schemas.build_schema(example_answers(task))
            if task == "ocr":
                self.assertIsNone(schema)
            else:
                unsupported = schema_keys(schema) - SUPPORTED_SCHEMA_KEYS
                self.assertEqual(unsupported, set(), task)

    def test_prompt_override(self):
        answers = example_answers("ocr")
        self.assertEqual(generator.prompt_source(answers), "generated")
        self.assertEqual(generator.effective_prompt(answers), generator.generated_prompt(answers))
        answers["prompt"] = "Custom OCR instructions."
        self.assertEqual(generator.prompt_source(answers), "edited")
        self.assertEqual(generator.effective_prompt(answers), "Custom OCR instructions.")
        self.assertEqual(generator.describe(answers)["prompt_source"], "edited")

    def test_default_content_is_us_or_european_and_plain_ascii(self):
        """Presets and generated definitions must not carry text from any other locale."""
        for preset in list(presets.EXTRACTION_PRESETS.values()) + list(presets.LABEL_PRESETS.values()):
            json.dumps(preset).encode("ascii")
        for task in catalog.TASK_KEYS:
            answers = example_answers(task)
            generator.effective_prompt(answers).encode("ascii")
            json.dumps(generator.build_parameters(answers), ensure_ascii=False).encode("ascii")


class WriteServiceTest(unittest.TestCase):
    def test_writes_one_task_specific_microservice_per_task(self):
        for task in catalog.TASKS:
            answers = example_answers(task.key)
            with tempfile.TemporaryDirectory() as tmp:
                source = generator.write_service(answers, Path(tmp))
                expected = {"main.py", "gemini.py", "batch.py", "task.py", "prompt.txt", "parameters.json",
                            "requirements.txt", "Dockerfile", ".dockerignore"}
                self.assertEqual({p.name for p in source.iterdir()}, expected, task.key)
                # Only the code of the chosen task is copied, as task.py.
                self.assertEqual((source / "task.py").read_bytes(),
                                 (generator.TASKS_DIR / task.template).read_bytes(), task.key)
                self.assertEqual((source / "prompt.txt").read_text(encoding="utf-8").strip(),
                                 generator.effective_prompt(answers))
                self.assertEqual(json.loads((source / "parameters.json").read_text(encoding="utf-8")),
                                 generator.build_parameters(answers))
                self.assertEqual(json.loads((source.parent / "answers.json").read_text(encoding="utf-8")),
                                 answers)

    def test_edited_prompt_is_written_to_prompt_txt(self):
        answers = example_answers("classify")
        answers["prompt"] = "Classify this document carefully."
        with tempfile.TemporaryDirectory() as tmp:
            source = generator.write_service(answers, Path(tmp))
            self.assertEqual((source / "prompt.txt").read_text(encoding="utf-8"),
                             "Classify this document carefully.\n")

    def test_user_text_stays_data(self):
        """Hostile text in an answer or prompt ends up in data files only, never in Python source."""
        answers = example_answers("extract")
        hostile = "\"\"\"; import os; os.system('true') #"
        answers["extraction"]["document_name"] = hostile
        answers["prompt"] = hostile
        with tempfile.TemporaryDirectory() as tmp:
            source = generator.write_service(answers, Path(tmp))
            for name in ("main.py", "gemini.py", "batch.py"):
                self.assertEqual((source / name).read_bytes(),
                                 (generator.TEMPLATE_DIR / name).read_bytes())
            self.assertEqual((source / "task.py").read_bytes(),
                             (generator.TASKS_DIR / "extraction.py").read_bytes())
            self.assertIn(hostile, (source / "prompt.txt").read_text(encoding="utf-8"))
            parameters = json.loads((source / "parameters.json").read_text(encoding="utf-8"))
            self.assertIn(hostile, parameters["summary"])


if __name__ == "__main__":
    unittest.main()
