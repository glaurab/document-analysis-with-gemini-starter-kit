"""The browser wizard: forms, access control, prompt editing and stage-by-stage deployment.

The server runs on a free local port. gcloud is never called: the runner is
replaced by a stand-in.
"""

import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from helpers import example_answers

from docwizard import answers as answers_mod
from docwizard import forms, generator, presets, server


class FakeRunner:
    """Stands in for the real runner: no command is executed."""

    def __init__(self, answers, api_key=None, dry_run=False):
        self.api_key = api_key
        self.context = {"service_url": "https://svc-abc.a.run.app"}

    def run_stage(self, stage, emit):
        emit("fake output of %s" % stage.key)
        emit("<b>not markup</b>")
        return stage.key != "identity"

    def terminate(self):
        pass


def documents_form(answers):
    """The flexible Step 2 form as a browser would submit it for the chosen task."""
    docs = answers["documents"]
    pairs = [("languages", lang) for lang in answers["languages"]]
    pairs += [("doc_context", docs.get("context", "")),
              ("doc_description", docs.get("description", "")),
              ("doc_notes", docs.get("notes", ""))]
    pairs += [("doc_options", opt) for opt in docs.get("options", [])]
    return pairs


def microservice_form(answers, prompt=None):
    return [
        ("model", answers["model"]),
        ("thinking_level", answers["thinking_level"]),
        ("prompt", generator.effective_prompt(answers) if prompt is None else prompt),
    ]


DEPLOYMENT_FORM = [
    ("project_id", "demo-project"), ("region", "europe-west1"), ("service_name", "docs"),
    ("access", "iap"), ("iap_members", "ana@example.com\ngroup:team@example.com"),
    ("gemini_auth", "adc"), ("gemini_location", "eu"), ("max_instances", "3"),
]


class FormsTest(unittest.TestCase):
    def test_form_reads_repeated_and_blank_values(self):
        form = forms.Form(b"a=1&a=2&b=&c=x+y")
        self.assertEqual(form.getlist("a"), ["1", "2"])
        self.assertEqual(form.get("b", "default"), "")
        self.assertEqual(form.get("c"), "x y")
        self.assertEqual(form.get("missing", "default"), "default")

    def test_documents_form_and_preset_actions(self):
        answers = answers_mod.default_answers()
        answers_mod.set_task(answers, "extract")
        raw = [
            ("languages", "English"), ("other_languages", "French"),
            ("doc_context", "Supplier invoices"),
            ("doc_description", "Extract supplier name, date and total."),
            ("doc_options", "verbatim"), ("doc_options", "nullable"),
            ("doc_notes", "Use YYYY-MM-DD dates."),
        ]
        forms.apply_documents(answers, forms.Form(urlencode(raw).encode()))
        self.assertEqual(answers["languages"], ["English", "French"])
        self.assertEqual(answers["documents"]["context"], "Supplier invoices")
        self.assertIn("supplier name", answers["documents"]["description"])
        self.assertEqual(answers["documents"]["options"], ["verbatim", "nullable"])
        self.assertEqual(answers["documents"]["notes"], "Use YYYY-MM-DD dates.")

        self.assertEqual(forms.apply_documents_action(answers, "preset:eu_invoice"), "brief")
        self.assertEqual(answers["extraction"], presets.extraction_preset("eu_invoice"))
        self.assertIn("supplier invoice", answers["documents"]["description"])

        self.assertEqual(forms.apply_documents_action(answers, "clear_documents"), "brief")
        self.assertEqual(answers["documents"]["description"], "")
        self.assertEqual(answers["extraction"]["fields"], [])

        answers_mod.set_task(answers, "classify")
        self.assertEqual(forms.apply_documents_action(answers, "preset:uk_payroll"), "brief")
        self.assertEqual([item["name"] for item in answers["labels"]["items"]],
                         ["P45", "P60", "SA100", "Payslip"])
        self.assertIn("P45", answers["documents"]["description"])

    def test_unknown_actions_change_nothing(self):
        answers = example_answers("extract")
        before = repr(answers)
        for action in ("preset:nope", "launch_missiles", ""):
            self.assertIsNone(forms.apply_documents_action(answers, action))
        self.assertEqual(repr(answers), before)

    def test_unedited_prompt_preserves_source(self):
        answers = example_answers("ocr")
        raw = generator.generated_prompt(answers).replace("\n", "\r\n") + "\r\n"
        form = forms.Form(urlencode([("model", "gemini-4-neon"),
                                     ("thinking_level", "HIGH"),
                                     ("prompt", raw)]).encode())
        forms.apply_microservice(answers, form)
        self.assertEqual(answers["prompt"], "")
        self.assertEqual(generator.prompt_source(answers), "generated")

        answers["prompt"] = "Consolidated prompt from Neon."
        answers["prompt_source"] = "gemini"
        form = forms.Form(urlencode([("model", "gemini-4-neon"),
                                     ("thinking_level", "HIGH"),
                                     ("prompt", "Consolidated prompt from Neon.\r\n")]).encode())
        forms.apply_microservice(answers, form)
        self.assertEqual(answers["prompt_source"], "gemini")
        self.assertEqual(generator.prompt_source(answers), "gemini")


class WizardServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for target in ("find_gcloud", "active_account", "default_project", "project_number",
                       "build_service_account"):
            patcher = mock.patch.object(server.gcloud, target, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(server, "Runner", FakeRunner)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.synthesis_calls = []

        def fake_consolidate(answers, project_id=None, caller=None):
            self.synthesis_calls.append(answers["task"])
            prompt = generator.generated_prompt(answers)
            answers["prompt"] = prompt
            answers["prompt_source"] = "gemini"
            return server.synthesizer.SynthesisResult(
                used_gemini=True, model="gemini-4-neon", prompt=prompt)

        synth_patcher = mock.patch.object(server.synthesizer, "consolidate",
                                          side_effect=fake_consolidate)
        synth_patcher.start()
        self.addCleanup(synth_patcher.stop)

        self.session = server.Session(None, Path(self.tmp.name))
        allowed = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0),
                                         server.make_handler(self.session, allowed))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        allowed += ["127.0.0.1:%d" % self.port, "localhost:%d" % self.port]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02},
                         daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    # ---------------------------------------------------------------- helpers

    def request(self, method, path, form=None, cookie=True, headers=None, csrf=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        send_headers = {}
        if cookie:
            send_headers["Cookie"] = "%s=%s" % (server.COOKIE, self.session.token)
        body = None
        if form is not None:
            pairs = list(form) + ([("csrf", self.session.token)] if csrf else [])
            body = urlencode(pairs)
            send_headers["Content-Type"] = "application/x-www-form-urlencoded"
        send_headers.update(headers or {})
        connection.request(method, path, body=body, headers=send_headers)
        response = connection.getresponse()
        text = response.read().decode("utf-8")
        connection.close()
        return response.status, dict(response.getheaders()), text

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, form, **kwargs):
        return self.request("POST", path, form=form, **kwargs)

    def answer_all_steps(self, task="extract", prompt=None, gemini_location=None):
        self.post("/step/task", [("task", task), ("action", "next")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.post("/step/microservice",
                  microservice_form(self.session.answers, prompt=prompt) + [("action", "next")])
        dep_form = list(DEPLOYMENT_FORM)
        if gemini_location is not None:
            dep_form = [
                ("gemini_location", gemini_location) if k == "gemini_location" else (k, v)
                for k, v in dep_form
            ]
        return self.post("/step/deployment", dep_form + [("action", "next")])

    def accept(self, task="extract", prompt=None, gemini_location=None):
        self.answer_all_steps(task=task, prompt=prompt, gemini_location=gemini_location)
        return self.post("/step/review", [("action", "accept")])

    # ----------------------------------------------------------------- access

    def test_requires_the_session_token(self):
        self.assertEqual(self.get("/step/task", cookie=False)[0], 403)
        self.assertEqual(self.get("/?token=wrong", cookie=False)[0], 403)
        status, headers, _ = self.get("/?token=" + self.session.token, cookie=False)
        self.assertEqual(status, 303)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertEqual(self.get("/step/task")[0], 200)

    def test_refuses_other_host_names(self):
        self.assertEqual(self.get("/step/task", headers={"Host": "evil.example"})[0], 403)

    def test_post_needs_the_form_token_and_a_local_origin(self):
        form = [("task", "ocr")]
        self.assertEqual(self.post("/step/task", form, csrf=False)[0], 403)
        self.assertEqual(self.post("/step/task", form, cookie=False)[0], 403)
        self.assertEqual(
            self.post("/step/task", form, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(
            self.post("/step/task", form, headers={"Origin": "null"})[0], 403)
        self.assertEqual(
            self.post("/step/task", form,
                      headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.session.answers["task"], "")
        origin = "http://127.0.0.1:%d" % self.port
        self.assertEqual(self.post("/step/task", form, headers={"Origin": origin})[0], 303)
        self.assertEqual(self.session.answers["task"], "ocr")
        self.assertEqual(
            self.post("/step/task", [("task", "extract")],
                      headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})[0], 303)
        self.assertEqual(self.session.answers["task"], "extract")

    def test_responses_carry_security_headers(self):
        _, headers, _ = self.get("/step/task")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Referrer-Policy"], "same-origin")

    # ------------------------------------------------------------------ steps

    def test_task_step_is_a_single_choice(self):
        body = self.get("/step/task")[2]
        self.assertIn("Document processing with Gemini (Helium, Neon, Carbon &amp; Decision 2)", body)
        self.assertEqual(body.count('name="task"'), 4)
        self.assertEqual(body.count('name="classify_api"'), 2)
        self.assertIn("Part 1: Document analysis", body)
        self.assertIn("Part 2: Cloud Run deployment", body)

        status, headers, _ = self.post("/step/task", [("task", "extract")])
        self.assertEqual((status, headers["Location"]), (303, "/step/documents"))
        self.assertEqual(self.session.answers["task"], "extract")
        self.assertEqual(self.session.answers["deployment"]["service_name"], "document-extraction")

    def test_errors_are_shown_once(self):
        status, headers, _ = self.post("/step/task", [])
        self.assertEqual((status, headers["Location"]), (303, "/step/task#errors"))
        self.assertIn("Choose the type of document analysis", self.get("/step/task")[2])
        self.assertNotIn("Please correct the following", self.get("/step/task")[2])

    def test_later_steps_wait_for_earlier_ones(self):
        status, headers, _ = self.get("/step/documents")
        self.assertEqual((status, headers["Location"]), (303, "/step/task#errors"))
        status, headers, _ = self.get("/step/microservice")
        self.assertEqual((status, headers["Location"]), (303, "/step/task#errors"))
        self.post("/step/task", [("task", "extract")])
        self.session.answers["documents"]["description"] = ""
        self.session.answers["extraction"]["fields"] = []
        status, headers, _ = self.get("/step/microservice")
        self.assertEqual((status, headers["Location"]), (303, "/step/documents#errors"))

    def test_documents_page_shows_only_the_selected_task(self):
        self.post("/step/task", [("task", "ocr")])
        body = self.get("/step/documents")[2]
        self.assertIn("Document languages", body)
        self.assertIn("Documents and OCR guidance", body)
        self.assertIn("Gemini Neon", body)
        self.assertNotIn("Document and fields to extract", body)
        self.assertNotIn("Document categories", body)

        self.post("/step/task", [("task", "extract")])
        body = self.get("/step/documents")[2]
        self.assertIn("Document and fields to extract", body)
        self.assertIn("name=\"doc_description\"", body)
        self.assertIn("name=\"doc_options\"", body)
        self.assertIn("IRS Form W-4", body)
        self.assertNotIn("Document categories", body)

        self.post("/step/task", [("task", "classify")])
        body = self.get("/step/documents")[2]
        self.assertIn("Document categories", body)
        self.assertIn("name=\"doc_description\"", body)
        self.assertNotIn("Document and fields to extract", body)

    def test_documents_presets_and_synthesis_on_continue(self):
        self.post("/step/task", [("task", "extract")])
        status, headers, _ = self.post(
            "/step/documents", documents_form(self.session.answers) + [("action", "preset:eu_invoice")])
        self.assertEqual((status, headers["Location"]), (303, "/step/documents#brief"))
        self.assertIn("supplier invoice", self.get("/step/documents")[2])

        status, headers, _ = self.post(
            "/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice"))
        self.assertEqual(self.synthesis_calls, ["extract"])
        body = self.get("/step/microservice")[2]
        self.assertIn("Consolidated by <strong>Gemini Neon</strong>", body)
        self.assertIn("supplier_vat_number", body)

        self.post("/step/task", [("task", "split")])
        _, headers, _ = self.post(
            "/step/documents",
            documents_form(self.session.answers) + [("action", "preset:uk_payroll")])
        self.assertEqual(headers["Location"], "/step/documents#brief")
        self.assertIn("P45", self.get("/step/documents")[2])

    def test_microservice_step_edits_and_regenerates_the_prompt(self):
        self.post("/step/task", [("task", "extract")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])

        body = self.get("/step/microservice")[2]
        self.assertIn("POST /v1/extract", body)
        self.assertIn("IRS Form W-4", body)
        self.assertIn("Response schema", body)
        self.assertIn("Consolidated by <strong>Gemini Neon</strong>", body)
        self.assertNotIn("You edited this prompt", body)

        # Edit the prompt and change model + thinking level.
        status, headers, _ = self.post("/step/microservice", [
            ("model", "gemini-helium"),
            ("thinking_level", "HIGH"),
            ("prompt", "My custom extraction prompt."),
            ("action", "next"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/deployment"))
        self.assertEqual(self.session.answers["prompt"], "My custom extraction prompt.")
        self.assertEqual(self.session.answers["prompt_source"], "edited")
        self.assertEqual((self.session.answers["model"], self.session.answers["thinking_level"]),
                         ("gemini-helium", "HIGH"))

        # Returning to step 3 flags the edited prompt and offers to regenerate it with Gemini Neon.
        body = self.get("/step/microservice")[2]
        self.assertIn("You edited this prompt", body)
        self.assertIn("My custom extraction prompt.", body)

        calls_before = len(self.synthesis_calls)
        status, headers, _ = self.post("/step/microservice", [
            ("model", "gemini-helium"),
            ("thinking_level", "HIGH"),
            ("prompt", "My custom extraction prompt."),
            ("action", "regenerate_prompt"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice#prompt-section"))
        self.assertEqual(len(self.synthesis_calls), calls_before + 1)
        self.assertEqual(self.session.answers["prompt_source"], "gemini")
        body = self.get("/step/microservice")[2]
        self.assertIn("Consolidated by <strong>Gemini Neon</strong>", body)
        self.assertNotIn("You edited this prompt", body)

    def test_microservice_step_allows_editing_synthesis_project_id(self):
        self.post("/step/task", [("task", "classify")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        body = self.get("/step/microservice")[2]
        self.assertIn('name="synthesis_project"', body)

        seen_projects = []

        def capture_consolidate(answers, project_id=None, caller=None):
            seen_projects.append(answers["deployment"]["project_id"])
            answers["prompt"] = "Consolidated with custom project."
            answers["prompt_source"] = "gemini"
            return server.synthesizer.SynthesisResult(
                used_gemini=True, model="gemini-4-neon", prompt=answers["prompt"])

        with mock.patch.object(server.synthesizer, "consolidate", side_effect=capture_consolidate):
            status, headers, _ = self.post("/step/microservice", [
                ("synthesis_project", "custom-project"),
                ("model", "gemini-decision-2"),
                ("thinking_level", "LOW"),
                ("prompt", "Old prompt."),
                ("action", "regenerate_prompt"),
            ])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice#prompt-section"))
        self.assertEqual(seen_projects, ["custom-project"])
        self.assertEqual(self.session.answers["deployment"]["project_id"], "custom-project")
        self.assertIn('value="custom-project"', self.get("/step/deployment")[2])

    def test_session_refreshes_project_id_before_synthesis_when_not_user_set(self):
        self.session.gcloud_found = True
        self.session._project_user_set = False
        self.session.answers["deployment"]["project_id"] = "old-project"
        self.post("/step/task", [("task", "ocr")])
        with mock.patch.object(server.gcloud, "adc_quota_project", return_value="new-project"), \
                mock.patch.object(server.gcloud, "default_project", return_value="old-project"):
            self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.assertEqual(self.session.answers["deployment"]["project_id"], "new-project")

    def test_classification_decisions_api_chosen_in_step_1_tailors_step_2_and_step_3(self):
        status, headers, _ = self.post("/step/task", [
            ("task", "classify"),
            ("classify_api", "decisions"),
            ("action", "next"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/documents"))
        self.assertEqual(self.session.answers["model"], "gemini-decision-2")
        self.assertEqual(self.session.answers["thinking_level"], "default")

        docs_body = self.get("/step/documents")[2]
        self.assertIn("Generate decision call &amp; continue", docs_body)
        self.assertIn("Decisions API", docs_body)

        status, headers, _ = self.post(
            "/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice"))
        self.assertEqual(self.synthesis_calls, ["classify"])
        self.assertIsNotNone(self.session.synthesis_fingerprint)

        body = self.get("/step/microservice")[2]
        self.assertIn("Decision instructions", body)
        self.assertIn("Decision criteria", body)
        self.assertIn("client.decisions.create", body)
        self.assertIn("prompt-compact", body)
        self.assertIn("Consolidated by <strong>Gemini Neon</strong>", body)

        # Continuing without switching API advances directly to deployment.
        status, headers, _ = self.post("/step/microservice", [
            ("model", "gemini-decision-2"),
            ("thinking_level", "default"),
            ("prompt", generator.effective_prompt(self.session.answers)),
            ("action", "next"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/deployment"))

        global_form = [
            ("gemini_location", "global") if k == "gemini_location" else (k, v)
            for k, v in DEPLOYMENT_FORM
        ]
        self.post("/step/deployment", global_form + [("action", "next")])
        rev_body = self.get("/step/review")[2]
        self.assertIn("Decision instructions", rev_body)
        self.assertIn("Decision criteria", rev_body)

        # Returning to Step 1 and switching back to GenerateContent resets model & synthesis state.
        self.post("/step/task", [("task", "classify"), ("classify_api", "generate_content"),
                                   ("action", "next")])
        self.assertEqual(self.session.answers["model"], "gemini-helium")
        self.assertEqual(self.session.answers["thinking_level"], "LOW")
        self.assertIsNone(self.session.synthesis_fingerprint)

    def test_classification_offers_decisions_api_and_switches_cleanly(self):
        self.post("/step/task", [("task", "classify")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.assertEqual(len(self.synthesis_calls), 1)
        body = self.get("/step/microservice")[2]
        self.assertIn("Choice of processing for classification", body)
        self.assertIn("gemini-decision-2", body)
        self.assertIn("gemini-helium", body)

        # Switching to Gemini Decision 2 in Step 3 without manual edits automatically
        # re-synthesizes and stays on Step 3 so the user can review the Decisions API call.
        status, headers, _ = self.post("/step/microservice", [
            ("model", "gemini-decision-2"),
            ("thinking_level", "LOW"),
            ("prompt", generator.effective_prompt(self.session.answers)),
            ("action", "next"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice#prompt-section"))
        self.assertEqual(len(self.synthesis_calls), 2)
        self.assertEqual(self.session.answers["model"], "gemini-decision-2")
        self.assertEqual(self.session.answers["thinking_level"], "default")
        refreshed = self.get("/step/microservice")[2]
        self.assertIn("Decision instructions", refreshed)
        self.assertIn("client.decisions.create", refreshed)

        # Submitting again with Decisions API advances to Deployment.
        status, headers, _ = self.post("/step/microservice", [
            ("model", "gemini-decision-2"),
            ("thinking_level", "default"),
            ("prompt", generator.effective_prompt(self.session.answers)),
            ("action", "next"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/deployment"))

        dep_body = self.get("/step/deployment")[2]
        self.assertIn("requires Application Default Credentials (ADC)", dep_body)
        bad_form = [pair for pair in DEPLOYMENT_FORM if pair[0] != "gemini_auth"]
        status, headers, _ = self.post(
            "/step/deployment", bad_form + [("gemini_auth", "api_key"), ("api_key", "k"), ("action", "next")])
        self.assertEqual((status, headers["Location"]), (303, "/step/deployment#errors"))
        self.assertIn("requires Application Default Credentials", self.get("/step/deployment")[2])

        status, headers, _ = self.post("/step/deployment", DEPLOYMENT_FORM + [("action", "next")])
        self.assertEqual((status, headers["Location"]), (303, "/step/review"))
        rev_body = self.get("/step/review")[2]
        self.assertIn("Decision criteria", rev_body)
        self.assertIn("Decision instructions", rev_body)
        self.assertIn("Gemini Decision 2 (Decisions API)", rev_body)

    def test_deployment_step_rejects_eu_location_for_gemini_helium(self):
        self.post("/step/task", [("task", "classify")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.post("/step/microservice",
                  microservice_form(self.session.answers) + [("action", "next")])
        dep_body = self.get("/step/deployment")[2]
        self.assertIn("<code>eu</code> is not supported", dep_body)
        status, headers, _ = self.post("/step/deployment", DEPLOYMENT_FORM + [("action", "next")])
        self.assertEqual((status, headers["Location"]), (303, "/step/deployment#errors"))
        self.assertIn("not available in the eu location", self.get("/step/deployment")[2])

    def test_microservice_step_rejects_unsupported_thinking_level(self):
        self.post("/step/task", [("task", "ocr")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        status, headers, _ = self.post("/step/microservice", [
            ("model", "gemini-4-neon"),
            ("thinking_level", "XHIGH"),
            ("prompt", generator.generated_prompt(self.session.answers)),
            ("action", "next"),
        ])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice#errors"))
        self.assertIn("does not support the thinking level XHIGH", self.get("/step/microservice")[2])

    def test_deployment_step(self):
        status, headers, _ = self.answer_all_steps()
        self.assertEqual((status, headers["Location"]), (303, "/step/review"))
        dep = self.session.answers["deployment"]
        self.assertEqual(dep["iap_members"], ["user:ana@example.com", "group:team@example.com"])
        self.assertEqual((dep["region"], dep["gemini_location"], dep["max_instances"]),
                         ("europe-west1", "eu", 3))

    def test_review_shows_the_plan_before_anything_runs(self):
        self.answer_all_steps(task="extract", prompt="Custom W-4 instructions.")
        _, _, body = self.get("/step/review")
        for text in ("Accept the plan", "gcloud run deploy docs", "--iap",
                     "roles/aiplatform.user", "POST /v1/extract", "Edited by you",
                     "Custom W-4 instructions.", "Response schema", "task.py", "prompt.txt",
                     "docs-run@demo-project.iam.gserviceaccount.com"):
            self.assertIn(text, body)
        self.assertFalse((Path(self.tmp.name) / "docs").exists())
        self.assertFalse(self.session.accepted)

    def test_review_blocks_an_incomplete_plan(self):
        self.post("/step/task", [("task", "ocr")])
        _, _, body = self.get("/step/review")
        self.assertIn("valid Google Cloud project ID", body)
        self.assertNotIn("value=\"accept\"", body)
        self.assertNotIn("gcloud", body)
        status, headers, _ = self.post("/step/review", [("action", "accept")])
        self.assertEqual(headers["Location"], "/step/review#errors")
        self.assertFalse(self.session.accepted)

    def test_review_names_the_real_identities_of_a_readable_project(self):
        self.session.gcloud_found = True
        self.session.account = "me@example.com"
        with mock.patch.object(server.gcloud, "project_number", return_value="123456789") as number, \
                mock.patch.object(server.gcloud, "build_service_account",
                                  return_value="123456789@cloudbuild.gserviceaccount.com") as builder:
            self.answer_all_steps()
            body = self.get("/step/review")[2]
            self.get("/step/review")
            self.post("/step/review", [("action", "accept")])
        self.assertIn("serviceAccount:123456789@cloudbuild.gserviceaccount.com", body)
        self.assertIn("serviceAccount:service-123456789@gcp-sa-iap.iam.gserviceaccount.com", body)
        self.assertNotIn("PROJECT_NUMBER", body)
        self.assertNotIn("BUILD_SERVICE_ACCOUNT", body)
        self.assertNotIn("could not read project", body)
        number.assert_called_once_with("demo-project")
        builder.assert_called_once_with("demo-project")
        argv = next(s for s in self.session.stages if s.key == "build_access").steps[0].argv
        self.assertIn("--member=serviceAccount:123456789@cloudbuild.gserviceaccount.com", argv)

    def test_review_warns_when_the_project_cannot_be_read(self):
        self.session.gcloud_found = True
        self.session.account = "me@example.com"
        self.answer_all_steps()
        body = self.get("/step/review")[2]
        self.assertIn("could not read project demo-project", body)
        self.assertIn("serviceAccount:BUILD_SERVICE_ACCOUNT", body)
        self.assertIn("Accept the plan", body)
        with mock.patch.object(server.gcloud, "project_number", return_value="123456789"):
            body = self.get("/step/review")[2]
        self.assertNotIn("could not read project", body)
        self.assertIn("service-123456789@gcp-sa-iap.iam.gserviceaccount.com", body)

    def test_a_gcloud_sign_in_after_start_up_is_noticed(self):
        self.session.gcloud_found = True
        self.assertIn("gcloud is not signed in", self.get("/step/deployment")[2])
        with mock.patch.object(server.gcloud, "active_account", return_value="me@example.com"):
            body = self.get("/step/deployment")[2]
        self.assertIn("me@example.com", body)
        self.assertNotIn("gcloud is not signed in", body)

    # ----------------------------------------------------------------- deploy

    def test_accept_writes_the_microservice_and_opens_the_deploy_page(self):
        status, headers, _ = self.accept(
            task="classify", prompt="Custom classifier prompt.", gemini_location="global"
        )
        self.assertEqual((status, headers["Location"]), (303, "/step/deploy"))
        service_dir = Path(self.tmp.name) / "docs" / "service"
        self.assertTrue((service_dir / "task.py").is_file())
        self.assertEqual((service_dir / "prompt.txt").read_text(encoding="utf-8"),
                         "Custom classifier prompt.\n")
        params = json.loads((service_dir / "parameters.json").read_text(encoding="utf-8"))
        self.assertEqual((params["task"], params["route"]), ("classify", "/v1/classify"))
        _, _, body = self.get("/step/deploy")
        self.assertIn("1. Check your environment", body)
        self.assertEqual(body.count("Approve and run"), 1)
        self.assertNotIn("The deployment is complete", body)

    def test_deploy_page_needs_an_accepted_plan(self):
        self.assertEqual(self.get("/step/deploy")[1]["Location"], "/step/review")
        self.post("/deploy", [("stage", "preflight"), ("action", "run")])
        self.assertEqual(self.session.runs, {})

    def test_stages_run_one_at_a_time_after_approval(self):
        self.accept()
        runs = self.session.runs
        self.assertTrue(all(run.status == "pending" for run in runs.values()))

        self.post("/deploy", [("stage", "deploy"), ("action", "run")])
        self.assertEqual(runs["deploy"].status, "pending")

        self.post("/deploy", [("stage", "preflight"), ("action", "run")])
        _, _, body = self.get("/step/deploy")
        self.assertEqual(runs["preflight"].status, "done")
        self.assertIn("fake output of preflight", body)
        self.assertIn("&lt;b&gt;not markup&lt;/b&gt;", body)
        self.assertNotIn("<b>not markup</b>", body)
        self.assertEqual(runs["apis"].status, "pending")

        self.post("/deploy", [("stage", "apis"), ("action", "skip")])
        self.assertEqual(runs["apis"].status, "skipped")

        self.post("/deploy", [("stage", "identity"), ("action", "run")])
        _, _, body = self.get("/step/deploy")
        self.assertEqual(runs["identity"].status, "failed")
        self.assertIn("Retry this stage", body)
        self.assertEqual(runs["model_access"].status, "pending")

    def test_the_deploy_stage_cannot_be_skipped(self):
        self.accept()
        for key in ("preflight", "apis", "identity", "model_access", "build_access"):
            self.post("/deploy", [("stage", key), ("action", "skip")])
        self.post("/deploy", [("stage", "deploy"), ("action", "skip")])
        self.assertEqual(self.session.runs["deploy"].status, "pending")
        self.assertNotIn("Skip this stage", self.get("/step/deploy")[2].split("id=\"stage-deploy\"")[1]
                         .split("</section>")[0])

    def test_completion_shows_the_docs_link_and_single_endpoint(self):
        global_form = [
            ("gemini_location", "global") if k == "gemini_location" else (k, v)
            for k, v in DEPLOYMENT_FORM
        ]
        self.post("/step/task", [("task", "classify")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.post("/step/microservice",
                  microservice_form(self.session.answers) + [("action", "next")])
        self.post("/step/deployment", global_form + [("action", "next")])
        self.post("/step/review", [("action", "accept")])
        for key in list(self.session.runs):
            if key == "identity":
                self.post("/deploy", [("stage", key), ("action", "skip")])
            else:
                self.post("/deploy", [("stage", key), ("action", "run")])
                self.get("/step/deploy")
        _, _, body = self.get("/step/deploy")
        self.assertIn("The deployment is complete", body)
        self.assertIn("https://svc-abc.a.run.app/docs", body)
        self.assertIn("POST /v1/classify", body)
        self.assertNotIn("POST /v1/ocr", body)
        self.assertIn("gcloud run services delete docs", body)
        self.assertNotIn("Approve and run", body)

    def test_changing_an_answer_resets_the_plan(self):
        self.accept()
        self.assertTrue(self.session.accepted)
        self.post("/step/task", [("task", "ocr")])
        self.assertFalse(self.session.accepted)
        self.assertEqual(self.get("/step/deploy")[1]["Location"], "/step/review")

    # --------------------------------------------------------------- secrets

    def test_the_api_key_stays_in_memory(self):
        self.post("/step/task", [("task", "ocr")])
        self.post("/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.post("/step/microservice",
                  microservice_form(self.session.answers) + [("action", "next")])
        form = [pair for pair in DEPLOYMENT_FORM if pair[0] != "gemini_auth"]
        status, headers, _ = self.post(
            "/step/deployment", form + [("gemini_auth", "api_key"), ("action", "next")])
        self.assertEqual(headers["Location"], "/step/deployment#errors")
        self.assertIn("Enter the Gemini API key.", self.get("/step/deployment")[2])

        self.post("/step/deployment", form + [("gemini_auth", "api_key"),
                                              ("api_key", "secret-value"), ("action", "next")])
        self.assertEqual(self.session.api_key, "secret-value")
        for path in ("/step/deployment", "/step/review", "/answers.json"):
            self.assertNotIn("secret-value", self.get(path)[2], path)
        self.post("/step/review", [("action", "accept")])
        self.assertEqual(self.session.runner.api_key, "secret-value")
        self.assertNotIn("secret-value", self.get("/step/deploy")[2])
        for path in Path(self.tmp.name).rglob("*"):
            if path.is_file():
                self.assertNotIn(b"secret-value", path.read_bytes(), str(path))

    # ----------------------------------------------------------------- output

    def test_user_text_is_escaped(self):
        self.post("/step/task", [("task", "classify")])
        self.session.answers["documents"]["description"] = "<script>alert(1)</script>"
        self.session.answers["documents"]["context"] = "\"><img src=x>"
        self.session.answers["labels"]["items"][0]["description"] = "<script>alert(1)</script>"
        for path in ("/step/documents", "/step/microservice", "/step/review"):
            body = self.get(path)[2]
            self.assertNotIn("<script>alert(1)</script>", body, path)
            self.assertNotIn("<img src=x>", body, path)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", self.get("/step/documents")[2])
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", self.get("/step/microservice")[2])

    def test_synthesis_fallback_warning_is_displayed_on_microservice_step(self):
        self.post("/step/task", [("task", "ocr")])
        fallback = server.synthesizer.SynthesisResult(
            used_gemini=False, model="gemini-4-neon",
            prompt=generator.generated_prompt(self.session.answers),
            warning="Could not consolidate with Gemini Neon via ADC.")
        with mock.patch.object(server.synthesizer, "consolidate", return_value=fallback):
            status, headers, _ = self.post(
                "/step/documents", documents_form(self.session.answers) + [("action", "next")])
        self.assertEqual((status, headers["Location"]), (303, "/step/microservice"))
        body = self.get("/step/microservice")[2]
        self.assertIn("Could not consolidate with Gemini Neon via ADC.", body)

    def test_pages_contain_no_script(self):
        self.accept()
        for path in ("/step/task", "/step/documents", "/step/microservice", "/step/deployment",
                     "/step/review", "/step/deploy"):
            status, _, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertNotIn("<script", body.lower(), path)
            self.assertNotIn("javascript:", body.lower(), path)
            self.assertNotIn(" onclick=", body.lower(), path)

    def test_static_and_unknown_paths(self):
        status, headers, body = self.get("/static/style.css")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/css"))
        self.assertIn("--accent", body)
        self.assertEqual(self.get("/nope")[0], 404)
        self.assertEqual(self.get("/static/../server.py")[0], 404)


if __name__ == "__main__":
    unittest.main()
