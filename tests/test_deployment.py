"""Deployment plan and stage runner. No test calls gcloud or the network."""

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from helpers import example_answers

from docwizard import gcloud as gcloud_mod
from docwizard import plan as plan_mod
from docwizard import runner as runner_mod
from docwizard.plan import BUILD_SERVICE_ACCOUNT, PROJECT_NUMBER, Stage, Step

SOURCE = Path("/tmp/build/document-analysis/service")


def build(**deployment):
    answers = example_answers(**deployment)
    return answers, plan_mod.build_plan(answers, SOURCE)


def stage(stages, key):
    return next(s for s in stages if s.key == key)


def flat(stages):
    return [token for s in stages for step in s.steps for token in step.argv]


class PlanTest(unittest.TestCase):
    def test_iap_with_adc(self):
        _, stages = build()
        self.assertEqual([s.key for s in stages],
                         ["preflight", "apis", "identity", "model_access", "build_access",
                          "deploy", "iap", "verify"])
        deploy = stage(stages, "deploy").steps[0].argv
        for flag in ("--iap", "--no-allow-unauthenticated", "--invoker-iam-check",
                     "--clear-secrets", "--quiet", "--max-instances=2"):
            self.assertIn(flag, deploy)
        self.assertNotIn("--no-invoker-iam-check", deploy)
        self.assertIn("--source=" + str(SOURCE), deploy)
        self.assertIn("--set-env-vars=GOOGLE_GENAI_USE_ENTERPRISE=True,"
                      "GOOGLE_CLOUD_PROJECT=demo-project,GOOGLE_CLOUD_LOCATION=global", deploy)
        self.assertIn("iap.googleapis.com", stage(stages, "apis").steps[0].argv)

    def test_iap_grants_the_agent_and_each_member(self):
        _, stages = build(iap_members=["user:a@example.com", "group:t@example.com"])
        steps = stage(stages, "iap").steps
        self.assertEqual(len(steps), 3)
        self.assertIn("--member=serviceAccount:service-%s@gcp-sa-iap.iam.gserviceaccount.com"
                      % PROJECT_NUMBER, steps[0].argv)
        self.assertIn("--role=roles/run.invoker", steps[0].argv)
        self.assertIn("--member=user:a@example.com", steps[1].argv)
        self.assertIn("--member=group:t@example.com", steps[2].argv)
        for step in steps[1:]:
            self.assertIn("--role=roles/iap.httpsResourceAccessor", step.argv)
            self.assertIn("--resource-type=cloud-run", step.argv)

    def test_public_access(self):
        _, stages = build(access="public")
        self.assertNotIn("iap", [s.key for s in stages])
        deploy = stage(stages, "deploy").steps[0].argv
        self.assertIn("--no-invoker-iam-check", deploy)
        self.assertIn("--no-iap", deploy)
        self.assertNotIn("--iap", deploy)
        self.assertNotIn("iap.googleapis.com", stage(stages, "apis").steps[0].argv)

    def test_adc_grants_the_model_role_to_the_service_identity(self):
        _, stages = build()
        argv = stage(stages, "model_access").steps[0].argv
        self.assertIn("--role=roles/aiplatform.user", argv)
        self.assertIn("--member=serviceAccount:w4-extraction-run@demo-project"
                      ".iam.gserviceaccount.com", argv)
        identity = stage(stages, "identity").steps[0].argv
        self.assertIn("--display-name=Entity extraction microservice", identity)

    def test_api_key_mode(self):
        _, stages = build(gemini_auth="api_key")
        keys = [s.key for s in stages]
        self.assertIn("api_key", keys)
        self.assertNotIn("model_access", keys)
        steps = stage(stages, "api_key").steps
        self.assertEqual([step.secret_stdin for step in steps], [False, True, False])
        self.assertIn("--data-file=-", steps[1].argv)
        self.assertIn("--role=roles/secretmanager.secretAccessor", steps[2].argv)
        deploy = stage(stages, "deploy").steps[0].argv
        self.assertIn("--set-secrets=GOOGLE_API_KEY=w4-extraction-gemini-api-key:latest", deploy)
        self.assertIn("--set-env-vars=GOOGLE_GENAI_USE_ENTERPRISE=True", deploy)
        self.assertNotIn("--clear-secrets", deploy)
        self.assertIn("secretmanager.googleapis.com", stage(stages, "apis").steps[0].argv)

    def test_the_api_key_is_never_part_of_a_command(self):
        answers, stages = build(gemini_auth="api_key")
        self.assertNotIn("api_key", answers)
        self.assertNotIn("api_key", answers["deployment"])
        for token in flat(stages):
            self.assertNotIn("secret-value", token)

    def test_every_command_is_gcloud_and_targets_the_project(self):
        _, stages = build()
        for s in stages:
            for step in s.steps:
                self.assertEqual(step.argv[0], "gcloud")
                if s.key != "preflight":
                    self.assertTrue(any(t in ("--project=demo-project", "demo-project")
                                        for t in step.argv), step.argv)

    def test_changing_commands_never_wait_for_input(self):
        _, stages = build(gemini_auth="api_key")
        for s in stages:
            if s.key in ("preflight", "verify"):
                continue
            for step in s.steps:
                self.assertIn("--quiet", step.argv, step.argv)

    def test_placeholders_are_replaced_when_the_values_are_known(self):
        answers = example_answers()
        stages = plan_mod.build_plan(answers, SOURCE, project_number="123456789",
                                     build_account="123456789@cloudbuild.gserviceaccount.com")
        self.assertIn("--member=serviceAccount:123456789@cloudbuild.gserviceaccount.com",
                      stage(stages, "build_access").steps[0].argv)
        self.assertIn("--member=serviceAccount:service-123456789@gcp-sa-iap.iam.gserviceaccount.com",
                      stage(stages, "iap").steps[0].argv)
        for token in flat(stages):
            self.assertNotIn(PROJECT_NUMBER, token)
            self.assertNotIn(BUILD_SERVICE_ACCOUNT, token)

    def test_build_access_grants_the_role_only_when_it_is_missing(self):
        _, stages = build()
        step = stage(stages, "build_access").steps[0]
        self.assertIn("--member=serviceAccount:" + BUILD_SERVICE_ACCOUNT, step.argv)
        self.assertIn("--role=roles/run.builder", step.argv)
        # The check lists the roles that already allow a build. It must print one to skip the grant.
        self.assertTrue(step.unless_output)
        self.assertEqual(step.unless[:4], ["gcloud", "projects", "get-iam-policy", "demo-project"])
        condition = next(token for token in step.unless if token.startswith("--filter="))
        self.assertIn("bindings.members=\"serviceAccount:%s\"" % BUILD_SERVICE_ACCOUNT, condition)
        for role in ("roles/run.builder", "roles/cloudbuild.builds.builder", "roles/editor",
                     "roles/owner"):
            self.assertIn(role, condition)

    def test_only_the_build_access_stage_is_optional(self):
        _, stages = build()
        self.assertEqual([s.key for s in stages if s.optional], ["build_access"])

    def test_format_command(self):
        text = plan_mod.format_command(Step(["gcloud", "run", "deploy", "svc",
                                             "--display-name=two words", "--quiet"]))
        self.assertEqual(text, "gcloud run deploy svc \\\n    --display-name='two words' \\\n    --quiet")
        secret = plan_mod.format_command(Step(["gcloud", "secrets", "versions", "add", "s",
                                               "--data-file=-"], secret_stdin=True))
        self.assertTrue(secret.startswith("printf '%s' \"$GEMINI_API_KEY\" | gcloud secrets"))

    def test_summary_and_cleanup(self):
        answers, _ = build(gemini_auth="api_key", access="public")
        summary = dict(plan_mod.summarize(answers))
        self.assertIn("POST /v1/extract", summary["Microservice"])
        self.assertIn("Gemini Neon", summary["Gemini model"])
        self.assertEqual(summary["Prompt"], "Written from your answers")
        self.assertIn("Open.", summary["Access"])
        self.assertIn("Secret Manager", summary["Gemini authentication"])
        cleanup = plan_mod.cleanup_commands(answers)
        self.assertEqual([command.split()[1:3] for command in cleanup],
                         [["run", "services"], ["secrets", "delete"], ["iam", "service-accounts"]])

    def test_summary_for_decisions_api_and_helium(self):
        helium = dict(plan_mod.summarize(example_answers("classify")))
        self.assertIn("Gemini Helium", helium["Gemini model"])
        self.assertIn("offline batch: gcs_folder", helium["Microservice"])

        dec = dict(plan_mod.summarize(example_answers(name="classification.us-tax-decisions.json")))
        self.assertIn("Gemini Decision 2 (Decisions API)", dec["Gemini model"])
        self.assertIn("single-pass (no thinking)", dec["Gemini model"])
        self.assertIn("Decisions API", dec["Microservice"])
        self.assertEqual(dec["Decision instructions"], "Written from your answers")
        self.assertNotIn("gcs_folder", dec["Microservice"])

    def test_cleanup_removes_the_role_before_the_account(self):
        answers, _ = build()
        cleanup = plan_mod.cleanup_commands(answers)
        self.assertEqual(len(cleanup), 3)
        self.assertTrue(all(command.startswith("gcloud ") for command in cleanup))
        self.assertIn("remove-iam-policy-binding demo-project", cleanup[1])
        self.assertIn("--role=roles/aiplatform.user", cleanup[1])
        self.assertIn("service-accounts delete w4-extraction-run@demo-project", cleanup[2])


PYTHON = sys.executable


class RunnerTest(unittest.TestCase):
    def run_stage(self, runner, steps, key="test"):
        lines = []
        ok = runner.run_stage(Stage(key, "Test", "Why.", steps), lines.append)
        return ok, lines

    def test_dry_run_executes_nothing(self):
        answers, stages = build(gemini_auth="api_key")
        runner = runner_mod.Runner(answers, dry_run=True)
        lines = []
        with mock.patch.object(runner_mod.subprocess, "run", side_effect=AssertionError), \
                mock.patch.object(runner_mod.subprocess, "Popen", side_effect=AssertionError), \
                mock.patch.object(runner_mod.gcloud, "project_number", side_effect=AssertionError), \
                mock.patch.object(runner_mod.gcloud, "build_service_account",
                                  side_effect=AssertionError):
            for s in stages:
                self.assertTrue(runner.run_stage(s, lines.append))
        self.assertTrue(any(line.startswith("$ gcloud run deploy") for line in lines))
        self.assertIn("(dry run: not executed)", lines)
        # Nothing was read from the project, so the placeholders are shown as they are.
        self.assertTrue(any("serviceAccount:" + BUILD_SERVICE_ACCOUNT in line for line in lines))

    def test_runs_commands_and_streams_output(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", "print('one'); print('two')"])])
        self.assertTrue(ok)
        self.assertEqual(lines[-2:], ["one", "two"])
        self.assertFalse(any("Still running" in line for line in lines))

    def test_a_long_command_reports_that_it_is_still_running(self):
        runner = runner_mod.Runner(example_answers())
        slow = [PYTHON, "-c", "import time; time.sleep(0.5); print('built')"]
        before = set(threading.enumerate())
        with mock.patch.object(runner_mod, "HEARTBEAT_SECONDS", 0.05):
            ok, lines = self.run_stage(runner, [Step(slow)])
        self.assertTrue(ok)
        self.assertIn("Still running (0 s).", lines)
        self.assertIn("built", lines)
        # The reporting thread has ended with the command.
        self.assertEqual(set(threading.enumerate()) - before, set())

    def test_elapsed_time(self):
        self.assertEqual(runner_mod._elapsed(59.9), "59 s")
        self.assertEqual(runner_mod._elapsed(60), "1 min")
        self.assertEqual(runner_mod._elapsed(185), "3 min")

    def test_progress_dots_are_shortened(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "print('Building Container' + '.' * 300 + 'done'); print('v1.2.3 ok.')"])])
        self.assertTrue(ok)
        self.assertEqual(lines[-2:], ["Building Container...done", "v1.2.3 ok."])

    def test_stops_at_the_first_failure(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [
            Step([PYTHON, "-c", "import sys; print('boom'); sys.exit(3)"]),
            Step([PYTHON, "-c", "print('never')"]),
        ])
        self.assertFalse(ok)
        self.assertIn("boom", lines)
        self.assertNotIn("never", lines)
        self.assertEqual(lines[-1], runner_mod.FAILURE_HINT)

    def test_secret_goes_to_stdin_and_is_redacted(self):
        runner = runner_mod.Runner(example_answers(), api_key="secret-value")
        echo = "import sys; data = sys.stdin.read(); print('got', len(data), data)"
        ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", echo], secret_stdin=True)])
        self.assertTrue(ok)
        self.assertIn("got 12 [redacted]", lines)
        self.assertFalse(any("secret-value" in line for line in lines))

    def test_secret_step_fails_without_a_key(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", "print('x')"], secret_stdin=True)])
        self.assertFalse(ok)
        self.assertTrue(any("API key is missing" in line for line in lines))

    def test_existing_resource_is_not_created_again(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "print('created')"], unless=[PYTHON, "-c", "pass"])])
        self.assertTrue(ok)
        self.assertNotIn("created", lines)
        self.assertIn("Already in place. The command above was not run.", lines)

    def test_missing_resource_is_created(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "print('created')"], unless=[PYTHON, "-c", "import sys; sys.exit(1)"])])
        self.assertTrue(ok)
        self.assertIn("created", lines)

    def test_a_check_that_must_print_a_result(self):
        """With unless_output, a check that succeeds but prints nothing does not skip the step."""
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "print('granted')"], unless=[PYTHON, "-c", "pass"], unless_output=True)])
        self.assertTrue(ok)
        self.assertIn("granted", lines)

        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "print('granted')"], unless=[PYTHON, "-c", "print('roles/run.builder')"],
            unless_output=True)])
        self.assertTrue(ok)
        self.assertNotIn("granted", lines)
        self.assertIn("Already in place. The command above was not run.", lines)

    def test_build_account_placeholder_is_read_from_the_project(self):
        runner = runner_mod.Runner(example_answers())
        show = [PYTHON, "-c", "import sys; print(sys.argv[1])", "serviceAccount:" + BUILD_SERVICE_ACCOUNT]
        with mock.patch.object(runner_mod.gcloud, "build_service_account",
                               return_value="42@cloudbuild.gserviceaccount.com") as lookup:
            ok, lines = self.run_stage(runner, [Step(show), Step(show)])
        self.assertTrue(ok)
        self.assertEqual(lines[-1], "serviceAccount:42@cloudbuild.gserviceaccount.com")
        self.assertIn("Cloud Build runs as 42@cloudbuild.gserviceaccount.com.", lines)
        lookup.assert_called_once_with("demo-project")  # Read once, then remembered.

    def test_build_account_placeholder_is_replaced_in_the_check_too(self):
        runner = runner_mod.Runner(example_answers())
        runner.context["build_service_account"] = "42@cloudbuild.gserviceaccount.com"
        # The check prints a result only when it received the real account.
        check = [PYTHON, "-c", "import sys; print('x' if sys.argv[1].startswith('42@') else '', end='')",
                 BUILD_SERVICE_ACCOUNT]
        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "print('granted')", BUILD_SERVICE_ACCOUNT], unless=check,
            unless_output=True)])
        self.assertTrue(ok)
        self.assertNotIn("granted", lines)

    def test_build_account_falls_back_to_the_compute_default_account(self):
        runner = runner_mod.Runner(example_answers())
        with mock.patch.object(runner_mod.gcloud, "build_service_account", return_value=None), \
                mock.patch.object(runner_mod.gcloud, "project_number", return_value="42"):
            ok, lines = self.run_stage(runner, [Step(
                [PYTHON, "-c", "import sys; print(sys.argv[1])", BUILD_SERVICE_ACCOUNT])])
        self.assertTrue(ok)
        self.assertEqual(lines[-1], "42-compute@developer.gserviceaccount.com")

    def test_unreadable_build_account_stops_the_stage(self):
        runner = runner_mod.Runner(example_answers())
        with mock.patch.object(runner_mod.gcloud, "build_service_account", return_value=None), \
                mock.patch.object(runner_mod.gcloud, "project_number", return_value=None):
            ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", "print('never')",
                                                      BUILD_SERVICE_ACCOUNT])])
        self.assertFalse(ok)
        self.assertNotIn("never", lines)
        self.assertTrue(any("project number" in line for line in lines))

    def test_capture_stores_the_output(self):
        runner = runner_mod.Runner(example_answers())
        ok, _ = self.run_stage(runner, [Step([PYTHON, "-c", "print('123456')"],
                                             capture="project_number")])
        self.assertTrue(ok)
        self.assertEqual(runner.context["project_number"], "123456")

    def test_empty_capture_is_a_failure(self):
        runner = runner_mod.Runner(example_answers())
        ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", "pass"], capture="account")])
        self.assertFalse(ok)
        self.assertTrue(any("gcloud auth login" in line for line in lines))

    def test_retry_until_success(self):
        runner = runner_mod.Runner(example_answers(), sleep=lambda seconds: None)
        attempts = iter([1, 1, 0])
        with mock.patch.object(runner, "_run_streamed", side_effect=lambda *a: next(attempts)):
            ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", "pass"], retry=True)])
        self.assertTrue(ok)
        self.assertEqual(sum("Retrying" in line for line in lines), 2)

    def test_project_number_placeholder_is_replaced(self):
        runner = runner_mod.Runner(example_answers())
        runner.context["project_number"] = "42"
        ok, lines = self.run_stage(runner, [Step(
            [PYTHON, "-c", "import sys; print(sys.argv[1])", "service-%s@x" % PROJECT_NUMBER])])
        self.assertTrue(ok)
        self.assertEqual(lines[-1], "service-42@x")

    def test_unreadable_project_stops_the_stage(self):
        runner = runner_mod.Runner(example_answers())
        with mock.patch.object(runner_mod.gcloud, "project_number", return_value=None):
            ok, lines = self.run_stage(runner, [Step([PYTHON, "-c", "pass", PROJECT_NUMBER])])
        self.assertFalse(ok)
        self.assertTrue(any("project number" in line for line in lines))


class VerifyTest(unittest.TestCase):
    def verify(self, access, statuses):
        runner = runner_mod.Runner(example_answers(access=access), sleep=lambda seconds: None)
        runner.context["service_url"] = "https://svc-abc.a.run.app"
        answers = iter(statuses)
        lines = []
        with mock.patch.object(runner_mod, "http_status", side_effect=lambda url: (next(answers), "")):
            ok = runner._verify(lines.append)
        return ok, lines

    def test_iap_refusing_anonymous_requests_passes(self):
        for status in (302, 401, 403):
            ok, lines = self.verify("iap", [status])
            self.assertTrue(ok, status)
            self.assertIn("GET https://svc-abc.a.run.app/health -> %d" % status, lines)

    def test_iap_answering_without_sign_in_fails(self):
        ok, lines = self.verify("iap", [200] * runner_mod.VERIFY_ATTEMPTS)
        self.assertFalse(ok)
        self.assertTrue(any("IAP is not enforced" in line for line in lines))

    def test_public_service_must_answer(self):
        ok, _ = self.verify("public", [0, 503, 200])
        self.assertTrue(ok)
        ok, lines = self.verify("public", [403] * runner_mod.VERIFY_ATTEMPTS)
        self.assertFalse(ok)
        self.assertTrue(any("organization policy" in line for line in lines))

    def test_no_url_fails(self):
        runner = runner_mod.Runner(example_answers())
        lines = []
        self.assertFalse(runner._verify(lines.append))


NOISE = "Created enterprise-certificate-proxy configuration file for gcloud.\n"


class GcloudHelpersTest(unittest.TestCase):
    """What the helpers make of gcloud's answers. gcloud itself is replaced."""

    def call(self, helper, code, out, *args):
        with mock.patch.object(gcloud_mod, "read", return_value=(code, out, "")) as read:
            return helper(*args), read.call_args[0][0]

    def test_active_account(self):
        self.assertEqual(self.call(gcloud_mod.active_account, 0, "me@example.com")[0],
                         "me@example.com")
        self.assertEqual(self.call(gcloud_mod.active_account, 0, NOISE + "me@example.com")[0],
                         "me@example.com")
        self.assertIsNone(self.call(gcloud_mod.active_account, 0, "")[0])
        self.assertIsNone(self.call(gcloud_mod.active_account, 1, "me@example.com")[0])

    def test_default_project(self):
        with mock.patch.dict(gcloud_mod.os.environ, {}, clear=True):
            self.assertEqual(self.call(gcloud_mod.default_project, 0, "demo-project")[0], "demo-project")
            self.assertIsNone(self.call(gcloud_mod.default_project, 0, "(unset)")[0])
            self.assertIsNone(self.call(gcloud_mod.default_project, 0, "")[0])
        with mock.patch.dict(gcloud_mod.os.environ, {"CLOUDSDK_CORE_PROJECT": "env-project"}, clear=True):
            self.assertEqual(gcloud_mod.default_project(), "env-project")

    def test_project_number(self):
        value, args = self.call(gcloud_mod.project_number, 0, NOISE + "123456789012", "demo-project")
        self.assertEqual(value, "123456789012")
        self.assertIn("demo-project", args)
        self.assertIsNone(self.call(gcloud_mod.project_number, 0, "not a number", "p")[0])
        self.assertIsNone(self.call(gcloud_mod.project_number, 1, "", "p")[0])

    def test_build_service_account(self):
        value, args = self.call(
            gcloud_mod.build_service_account, 0,
            NOISE + "projects/42/serviceAccounts/42@cloudbuild.gserviceaccount.com", "demo-project")
        self.assertEqual(value, "42@cloudbuild.gserviceaccount.com")
        self.assertEqual(args[:2], ["builds", "get-default-service-account"])
        self.assertIn("--project=demo-project", args)
        self.assertEqual(
            self.call(gcloud_mod.build_service_account, 0,
                      "42-compute@developer.gserviceaccount.com", "p")[0],
            "42-compute@developer.gserviceaccount.com")
        # Before the Cloud Build API is enabled, the command fails.
        self.assertIsNone(self.call(gcloud_mod.build_service_account, 1, "", "p")[0])
        self.assertIsNone(self.call(gcloud_mod.build_service_account, 0, "", "p")[0])
        self.assertIsNone(self.call(gcloud_mod.build_service_account, 0, "API not enabled", "p")[0])

    def test_read_without_gcloud(self):
        with mock.patch.object(gcloud_mod, "find_gcloud", return_value=None):
            code, out, err = gcloud_mod.read(["version"])
        self.assertEqual((code, out), (127, ""))
        self.assertIn("not installed", err)

    def test_subprocesses_never_wait_for_keyboard_input(self):
        self.assertEqual(gcloud_mod.gcloud_env()["CLOUDSDK_CORE_DISABLE_PROMPTS"], "1")


if __name__ == "__main__":
    unittest.main()
