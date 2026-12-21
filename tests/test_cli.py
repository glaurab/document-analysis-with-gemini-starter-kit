"""The headless commands: plan and deploy. gcloud is never called."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import EXAMPLES, example_answers

from docwizard import cli
from docwizard import runner as runner_mod

W4 = str(EXAMPLES / "extraction.irs-w4.json")
GCLOUD = "/usr/bin/gcloud"


class Terminal(io.StringIO):
    """Stands in for an interactive terminal."""

    def isatty(self):
        return True


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.build = Path(self.tmp.name) / "build"

    def run_cli(self, command, *argv, env=None, stdin=None):
        """Runs a headless command. Generated microservices go to a temporary directory."""
        out, err = io.StringIO(), io.StringIO()
        code = None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, env or {}), \
                mock.patch.object(cli.sys, "stdin", stdin or io.StringIO()):
            try:
                code = cli.main([command, "--build-dir", str(self.build)] + list(argv))
            except SystemExit as exit_:
                code = exit_.code
        return code, out.getvalue(), err.getvalue()

    def answers_file(self, task="extract", **deployment):
        path = Path(self.tmp.name) / "answers.json"
        path.write_text(json.dumps(example_answers(task, **deployment)), encoding="utf-8")
        return str(path)

    # ------------------------------------------------------------------- plan

    def test_plan_prints_the_summary_prompt_and_every_stage(self):
        code, out, _ = self.run_cli("plan", "--answers", W4)
        self.assertEqual(code, 0)
        for text in ("Deployment plan",
                     "Entity extraction. Endpoint: POST /v1/extract (online: file/gcs_uri; offline batch: gcs_folder)",
                     "Prompt  [", "IRS Form W-4",
                     "1. Check your environment  [preflight]",
                     "6. Build and deploy the microservice  [deploy]",
                     "$ gcloud run deploy", "Nothing was deployed."):
            self.assertIn(text, out)
        service_dir = self.build / "w4-extraction" / "service"
        for name in ("main.py", "gemini.py", "batch.py", "task.py", "prompt.txt", "parameters.json"):
            self.assertTrue((service_dir / name).is_file(), name)

    def test_plan_as_json(self):
        code, out, _ = self.run_cli("plan", "--answers", W4, "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(plan["microservice"]["task"], "extract")
        self.assertEqual(plan["microservice"]["endpoint"], "POST /v1/extract")
        self.assertEqual(plan["microservice"]["prompt_source"], "generated")
        self.assertIn("IRS Form W-4", plan["microservice"]["prompt"])
        self.assertIn("properties", plan["microservice"]["response_schema"])
        self.assertEqual([stage["key"] for stage in plan["stages"]],
                         ["preflight", "apis", "identity", "model_access", "build_access",
                          "deploy", "iap", "verify"])
        self.assertEqual(plan["source_dir"],
                         str(self.build.resolve() / "w4-extraction" / "service"))
        self.assertTrue(all(stage["commands"] for stage in plan["stages"]))

    def test_plan_as_json_for_decisions_api(self):
        decisions_example = str(EXAMPLES / "classification.us-tax-decisions.json")
        code, out, _ = self.run_cli("plan", "--answers", decisions_example, "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(plan["microservice"]["task"], "classify")
        self.assertEqual(plan["microservice"]["api"], "decisions")
        self.assertEqual(plan["microservice"]["model"], "gemini-decision-2")
        self.assertIsNone(plan["microservice"]["response_schema"])
        self.assertIn("FormW4", plan["microservice"]["decision_criteria"])
        self.assertIn("Unknown", plan["microservice"]["decision_criteria"])
        params = json.loads(
            (Path(plan["source_dir"]) / "parameters.json").read_text(encoding="utf-8")
        )
        self.assertEqual(params["api"], "decisions")
        self.assertNotIn("response_schema", params)
        self.assertIn("decision_criteria", params)

    def test_plan_synthesizes_natural_language_answers_file(self):
        nl_file = Path(self.tmp.name) / "nl.json"
        nl_file.write_text(json.dumps({
            "version": 2,
            "task": "extract",
            "languages": ["English"],
            "documents": {"description": "Extract invoice number and total amount."},
            "deployment": {"project_id": "demo-project", "iap_members": ["user:me@example.com"]},
        }), encoding="utf-8")

        def fake_consolidate(answers, project_id=None, caller=None):
            answers["extraction"] = {
                "document_name": "Invoice",
                "issuer": "",
                "fields": [
                    {"name": "invoice_number", "type": "text", "description": "Invoice ID.",
                     "choices": [], "only_if": ""},
                    {"name": "total_amount", "type": "number", "description": "Total amount.",
                     "choices": [], "only_if": ""},
                ],
            }
            answers["prompt"] = "Consolidated invoice prompt."
            answers["prompt_source"] = "gemini"
            return cli.synthesizer.SynthesisResult(
                used_gemini=True, model="gemini-4-neon", prompt=answers["prompt"])

        with mock.patch.object(cli.synthesizer, "consolidate", side_effect=fake_consolidate):
            code, out, _ = self.run_cli("plan", "--answers", str(nl_file), "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(plan["microservice"]["prompt_source"], "gemini")
        self.assertEqual(plan["microservice"]["prompt"], "Consolidated invoice prompt.")
        self.assertIn("invoice_number", plan["microservice"]["response_schema"]["properties"])

    def test_invalid_answers_exit_with_code_2(self):
        code, _, err = self.run_cli("plan", "--answers", self.answers_file(project_id="Not Valid"))
        self.assertEqual(code, 2)
        self.assertIn("valid Google Cloud project ID", err)

        missing = str(Path(self.tmp.name) / "missing.json")
        self.assertEqual(self.run_cli("plan", "--answers", missing)[0], 2)

        broken = Path(self.tmp.name) / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        code, _, err = self.run_cli("plan", "--answers", str(broken))
        self.assertEqual(code, 2)
        self.assertIn("not valid JSON", err)
        self.assertFalse(self.build.exists())

    # ---------------------------------------------------------------- dry run

    def test_dry_run_prints_each_command_once_and_runs_nothing(self):
        with mock.patch.object(runner_mod.subprocess, "run", side_effect=AssertionError), \
                mock.patch.object(runner_mod.subprocess, "Popen", side_effect=AssertionError), \
                mock.patch.object(runner_mod.gcloud, "project_number", side_effect=AssertionError), \
                mock.patch.object(runner_mod.gcloud, "build_service_account",
                                  side_effect=AssertionError):
            code, out, _ = self.run_cli("deploy", "--answers", W4, "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("$ gcloud run deploy"), 1)
        self.assertEqual(out.count("(dry run: not executed)"), 10)
        self.assertIn("Dry run complete. Nothing was changed.", out)

    def test_dry_run_needs_neither_gcloud_nor_an_api_key(self):
        path = self.answers_file(gemini_auth="api_key")
        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=None):
            code, out, _ = self.run_cli("deploy", "--answers", path, "--dry-run",
                                        env={"GEMINI_API_KEY": ""})
        self.assertEqual(code, 0)
        self.assertIn("printf '%s' \"$GEMINI_API_KEY\" | gcloud secrets versions add", out)

    # ----------------------------------------------------------------- deploy

    def test_deploy_refuses_to_start_when_something_is_missing(self):
        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=GCLOUD):
            code, _, err = self.run_cli("deploy", "--answers",
                                        self.answers_file(gemini_auth="api_key"), "--yes",
                                        env={"GEMINI_API_KEY": ""})
            self.assertEqual(code, 2)
            self.assertIn("export GEMINI_API_KEY", err)

            code, _, err = self.run_cli("deploy", "--answers", W4)  # No terminal, no --yes.
            self.assertEqual(code, 2)
            self.assertIn("--yes", err)

            code, _, err = self.run_cli("deploy", "--answers", W4, "--yes", "--skip", "deploy")
            self.assertEqual(code, 2)
            self.assertIn("cannot be skipped", err)

            code, _, err = self.run_cli("deploy", "--answers", W4, "--yes", "--skip", "nope")
            self.assertEqual(code, 2)
            self.assertIn("Unknown stage", err)

        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=None):
            code, _, err = self.run_cli("deploy", "--answers", W4, "--yes")
        self.assertEqual(code, 2)
        self.assertIn("gcloud was not found", err)

    def test_deploy_stops_at_the_first_failed_stage(self):
        calls = []

        def run_stage(self, stage, emit):
            calls.append(stage.key)
            emit("output of " + stage.key)
            return stage.key != "identity"

        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=GCLOUD), \
                mock.patch.object(cli.Runner, "run_stage", run_stage):
            code, out, err = self.run_cli("deploy", "--answers", W4, "--yes", "--skip", "apis")
        self.assertEqual(code, 1)
        self.assertEqual(calls, ["preflight", "identity"])
        self.assertIn("Skipped (--skip).", out)
        self.assertIn("| output of identity", out)
        self.assertIn("Stage 3 failed", err)

    def test_successful_deploy_prints_the_url_docs_and_cleanup(self):
        def run_stage(self, stage, emit):
            self.context["service_url"] = "https://svc-abc.a.run.app"
            return True

        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=GCLOUD), \
                mock.patch.object(cli.Runner, "run_stage", run_stage):
            code, out, _ = self.run_cli("deploy", "--answers", W4, "--yes")
        self.assertEqual(code, 0)
        self.assertIn("Service URL: https://svc-abc.a.run.app", out)
        self.assertIn("API reference: https://svc-abc.a.run.app/docs", out)
        self.assertIn("gcloud run services delete w4-extraction", out)

    def test_interactive_deploy_asks_before_each_stage(self):
        calls = []

        def run_stage(self, stage, emit):
            calls.append(stage.key)
            return True

        replies = iter(["y", "s", "maybe", "yes", "q"])
        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=GCLOUD), \
                mock.patch.object(cli.Runner, "run_stage", run_stage), \
                mock.patch("builtins.input", side_effect=lambda prompt: next(replies)):
            code, out, _ = self.run_cli("deploy", "--answers", W4, stdin=Terminal())
        self.assertEqual(code, 1)
        self.assertEqual(calls, ["preflight", "identity"])
        self.assertIn("Answer y to run, s to skip, or q to stop.", out)
        self.assertIn("Stopped before stage 4. Nothing else was changed.", out)
        self.assertIn("$ gcloud services enable", out)

    def test_interactive_deploy_does_not_let_the_deploy_stage_be_skipped(self):
        def run_stage(self, stage, emit):
            return True

        replies = iter(["y"] * 5 + ["s", "q"])
        with mock.patch.object(cli.gcloud, "find_gcloud", return_value=GCLOUD), \
                mock.patch.object(cli.Runner, "run_stage", run_stage), \
                mock.patch("builtins.input", side_effect=lambda prompt: next(replies)):
            code, out, _ = self.run_cli("deploy", "--answers", W4, stdin=Terminal())
        self.assertEqual(code, 1)
        self.assertIn("The deploy stage cannot be skipped.", out)
        self.assertIn("Stopped before stage 6.", out)


if __name__ == "__main__":
    unittest.main()
