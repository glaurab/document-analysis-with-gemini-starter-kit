"""The generated microservices. Gemini is replaced by a stand-in: no network call is made.

Each test loads a real microservice directory written by the wizard for one task,
and checks that only that task's endpoint and logic exist.

These tests need the service dependencies:
    pip install -r microservice/requirements.txt httpx
They are skipped when the dependencies are missing.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import example_answers

from docwizard import catalog, generator

try:
    from fastapi.testclient import TestClient
    from google.genai import errors as genai_errors
    from google.genai import types
    DEPENDENCIES = True
except ImportError:  # pragma: no cover
    DEPENDENCIES = False

PDF = b"%PDF-1.4\n%stand-in document"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
USAGE = SimpleNamespace(prompt_token_count=100, candidates_token_count=20,
                        thoughts_token_count=5, total_token_count=125)
SERVICE_MODULES = ("main", "gemini", "batch", "task")


def chunk(text, finish_reason=None, usage=None):
    """One piece of a streamed answer."""
    return SimpleNamespace(
        text=text, usage_metadata=usage,
        candidates=[SimpleNamespace(finish_reason=finish_reason,
                                    content=SimpleNamespace(parts=[object()]))])


class FakeModels:
    """Records each request and returns a prepared answer."""

    def __init__(self):
        self.calls = []
        self.json_text = "{}"
        self.chunks = []
        self.error = None

    def generate_content(self, *, model, contents, config):
        self.calls.append(SimpleNamespace(kind="unary", model=model, contents=contents, config=config))
        if self.error:
            raise self.error
        return SimpleNamespace(text=self.json_text, usage_metadata=USAGE,
                               candidates=[SimpleNamespace(finish_reason=None)])

    def generate_content_stream(self, *, model, contents, config):
        self.calls.append(SimpleNamespace(kind="stream", model=model, contents=contents, config=config))
        if self.error:
            raise self.error
        return iter(self.chunks)


class FakeDecisions:
    """Records Decisions API calls and returns calibrated probabilities."""

    def __init__(self):
        self.calls = []
        self.response = SimpleNamespace(
            prompt_feedback=None,
            answers={
                "document_type": SimpleNamespace(
                    choice="FormW2",
                    confidence=0.96,
                    probabilities={"FormW4": 0.02, "FormW2": 0.96, "Unknown": 0.02},
                )
            },
            usage=SimpleNamespace(
                total_input_tokens=150, total_output_tokens=0,
                total_thought_tokens=0, total_tokens=150,
            ),
        )
        self.error = None

    def create(self, *, model, input, questions):
        self.calls.append(SimpleNamespace(model=model, input=input, questions=questions))
        if self.error:
            raise self.error
        return self.response


class FakeBatches:
    """Records batch job submissions/status checks without calling Vertex AI / Agent Platform."""

    def __init__(self):
        self.created = []
        self.fetched = []
        self.jobs = {}
        self.error = None

    def create(self, *, model, src, config=None):
        self.created.append(SimpleNamespace(model=model, src=src, config=config))
        if self.error:
            raise self.error
        job_id = "9876543210"
        dest_uri = getattr(config, "dest", None) if config else None
        job = SimpleNamespace(
            name="projects/demo-project/locations/global/batchPredictionJobs/" + job_id,
            state=SimpleNamespace(name="JOB_STATE_PENDING"),
            dest=SimpleNamespace(gcs_uri=dest_uri),
            output_info=None,
            completion_stats=None,
            error=None,
            create_time="2026-11-30T12:00:00+00:00",
            start_time=None,
            end_time=None,
            update_time="2026-11-30T12:00:00+00:00",
        )
        self.jobs[job_id] = job
        return job

    def get(self, *, name):
        self.fetched.append(name)
        if self.error:
            raise self.error
        return self.jobs[name]


class FakeBlob:
    def __init__(self, bucket_store, name, content="", content_type=None):
        self._store = bucket_store
        self.name = name
        self.content = content
        self.content_type = content_type

    def upload_from_string(self, text, content_type=None):
        self.content = text
        self.content_type = content_type
        self._store[self.name] = self

    def download_as_text(self, encoding="utf-8"):
        return self.content


class FakeBucket:
    def __init__(self, store, error=None):
        self._store = store
        self._error = error

    def blob(self, name):
        if self._error:
            raise self._error
        return self._store.get(name) or FakeBlob(self._store, name)


class FakeStorage:
    """In-memory stand-in for google.cloud.storage.Client."""

    def __init__(self):
        self.buckets = {}
        self.list_error = None
        self.upload_error = None

    def add(self, bucket, name, content="", content_type=None):
        store = self.buckets.setdefault(bucket, {})
        store[name] = FakeBlob(store, name, content=content, content_type=content_type)

    def list_blobs(self, bucket_name, prefix=""):
        if self.list_error:
            raise self.list_error
        store = self.buckets.get(bucket_name, {})
        return [blob for name, blob in store.items() if name.startswith(prefix)]

    def bucket(self, bucket_name):
        store = self.buckets.setdefault(bucket_name, {})
        return FakeBucket(store, error=self.upload_error)


@unittest.skipUnless(DEPENDENCIES, "microservice dependencies are not installed")
class MicroserviceTest(unittest.TestCase):
    def load(self, task_key, example_name=None, **overrides):
        """Generates a microservice for one task and imports it cleanly."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        answers = example_answers(task_key, name=example_name)
        answers.update(overrides)
        source = generator.write_service(answers, Path(tmp.name))

        sys.path.insert(0, str(source))
        self.addCleanup(sys.path.remove, str(source))
        for name in SERVICE_MODULES:
            sys.modules.pop(name, None)

        def clean_modules():
            for name in SERVICE_MODULES:
                sys.modules.pop(name, None)

        self.addCleanup(clean_modules)

        import batch
        import gemini
        import main
        import task

        models = FakeModels()
        decisions = FakeDecisions()
        batches = FakeBatches()
        storage = FakeStorage()
        gemini._client = SimpleNamespace(models=models, decisions=decisions, batches=batches)
        batch._storage_client = storage
        return SimpleNamespace(
            source=source, main=main, gemini=gemini, batch=batch, task=task,
            models=models, decisions=decisions, batches=batches, storage=storage,
            client=TestClient(main.app),
            prompt=(source / "prompt.txt").read_text(encoding="utf-8").strip(),
            parameters=json.loads((source / "parameters.json").read_text(encoding="utf-8")),
        )

    # ------------------------------------------------- one task per service

    def test_each_microservice_exposes_only_its_own_endpoint(self):
        for chosen in catalog.TASKS:
            svc = self.load(chosen.key)
            paths = set(svc.client.get("/openapi.json").json()["paths"])
            self.assertEqual(paths, {"/health", chosen.route, chosen.route + "/batches/{job_id}"},
                             chosen.key)
            # The routes of the other tasks do not exist.
            for other in catalog.TASKS:
                if other.key != chosen.key:
                    self.assertEqual(svc.client.post(other.route).status_code, 404,
                                     (chosen.key, other.route))
            # API only: no HTML upload page at /.
            root = svc.client.get("/")
            self.assertEqual(root.status_code, 200)
            self.assertEqual(root.headers["content-type"], "application/json")
            self.assertEqual(root.json()["endpoint"], "POST " + chosen.route)
            self.assertEqual(root.json()["batch_status_endpoint"],
                             "GET " + chosen.route + "/batches/{job_id}")
            self.assertEqual(root.json()["inputs"]["online_single_document"], ["file", "gcs_uri"])
            self.assertIn("gcs_folder", root.json()["inputs"]["offline_batch_folder"])
            self.assertEqual(root.json()["api_reference"], "/docs")
            self.assertEqual(svc.client.get("/docs").status_code, 200)
            health = svc.client.get("/health").json()
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["task"], chosen.key)
            self.assertEqual(health["endpoint"], "POST " + chosen.route)

    # --------------------------------------------------------------- tasks

    def test_ocr_streams_and_joins_the_text(self):
        svc = self.load("ocr")
        svc.models.chunks = [
            chunk("Hello "),
            chunk("world", finish_reason=SimpleNamespace(name="STOP"), usage=USAGE),
        ]
        response = svc.client.post("/v1/ocr", files={"file": ("scan.png", PNG)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "task": "ocr", "model": "gemini-4-neon",
            "result": {"text": "Hello world", "truncated": False},
            "usage": {"prompt_tokens": 100, "output_tokens": 20, "thinking_tokens": 5,
                      "total_tokens": 125},
        })
        call = svc.models.calls[0]
        self.assertEqual((call.kind, call.model), ("stream", "gemini-4-neon"))
        self.assertEqual(call.config.max_output_tokens, catalog.OCR_MAX_OUTPUT_TOKENS)
        self.assertEqual(getattr(call.config.thinking_config.thinking_level, "name",
                                 call.config.thinking_config.thinking_level), "HIGH")
        self.assertIsNone(call.config.response_schema)
        self.assertEqual(call.contents[0].parts[0].inline_data.mime_type, "image/png")
        self.assertEqual(call.contents[0].parts[1].text, svc.prompt)

    def test_ocr_reports_a_truncated_transcription(self):
        svc = self.load("ocr")
        svc.models.chunks = [chunk("partial", finish_reason=SimpleNamespace(name="MAX_TOKENS"))]
        response = svc.client.post("/v1/ocr", files={"file": ("a.pdf", PDF)})
        self.assertTrue(response.json()["result"]["truncated"])

    def test_extraction_preserves_order_and_enforces_conditions(self):
        svc = self.load("extract")
        svc.models.json_text = json.dumps({
            "signature_present": True, "signature_date": "2026-01-05",
            "employee_last_name": "Doe", "extra_key": "ignored",
        })
        response = svc.client.post("/v1/extract", files={"file": ("w4.pdf", PDF)})
        self.assertEqual(response.status_code, 200)
        result = response.json()["result"]
        self.assertEqual(list(result), list(svc.parameters["response_schema"]["properties"]))
        self.assertEqual(result["employee_last_name"], "Doe")
        self.assertEqual(result["signature_date"], "2026-01-05")
        self.assertIsNone(result["employee_first_name"])
        self.assertNotIn("extra_key", result)
        self.assertEqual(svc.models.calls[0].model, "gemini-4-neon")
        self.assertIsNone(svc.models.calls[0].config.thinking_config)

        for present in (False, None):
            svc.models.json_text = json.dumps({"signature_present": present,
                                               "signature_date": "2026-01-05"})
            result = svc.client.post("/v1/extract", files={"file": ("w4.pdf", PDF)}).json()["result"]
            self.assertIsNone(result["signature_date"], present)

    def test_classification_request_and_response(self):
        svc = self.load("classify", prompt="Classify strictly.")
        svc.models.json_text = json.dumps({"document_type": "FormW2"})
        response = svc.client.post("/v1/classify", files={"file": ("w2.pdf", PDF)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "task": "classify", "model": "gemini-helium",
            "result": {"document_type": "FormW2"},
            "usage": {"prompt_tokens": 100, "output_tokens": 20, "thinking_tokens": 5,
                      "total_tokens": 125},
        })
        call = svc.models.calls[0]
        self.assertEqual((call.kind, call.model), ("unary", "gemini-helium"))
        self.assertEqual(call.config.response_mime_type, "application/json")
        self.assertEqual(call.config.response_schema, svc.parameters["response_schema"])
        self.assertEqual(getattr(call.config.thinking_config.thinking_level, "name",
                                 call.config.thinking_config.thinking_level), "LOW")
        self.assertIsNone(call.config.temperature)
        self.assertIsNone(call.config.top_p)
        self.assertIsNone(call.config.top_k)
        document, instructions = call.contents
        self.assertEqual(document.inline_data.mime_type, "application/pdf")
        self.assertEqual(document.inline_data.data, PDF)
        self.assertEqual(instructions.text, "Classify strictly.")

    def test_classification_decisions_api_endpoint(self):
        svc = self.load("classify", example_name="classification.us-tax-decisions.json")
        paths = set(svc.client.get("/openapi.json").json()["paths"])
        self.assertEqual(paths, {"/health", "/v1/classify"})
        self.assertEqual(svc.client.get("/").json()["api"], "decisions")

        # Online upload (PDF)
        res = svc.client.post("/v1/classify", files={"file": ("w2.pdf", PDF)})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["model"], "gemini-decision-2")
        self.assertEqual(body["result"]["document_type"], "FormW2")
        self.assertAlmostEqual(body["result"]["confidence"], 0.96)
        self.assertEqual(body["usage"]["output_tokens"], 0)
        call = svc.decisions.calls[0]
        self.assertEqual(call.model, "gemini-decision-2")
        self.assertEqual(call.input[0]["type"], "document")
        self.assertEqual(call.questions["document_type"]["type"], "choice")

        # Online GCS URI (PNG)
        res_gcs = svc.client.post("/v1/classify", data={"gcs_uri": "gs://my-bucket/scan.png"})
        self.assertEqual(res_gcs.status_code, 200)
        self.assertEqual(svc.decisions.calls[1].input, [{
            "type": "image", "uri": "gs://my-bucket/scan.png", "mime_type": "image/png",
        }])

        # Offline batch is refused with 400
        batch_res = svc.client.post("/v1/classify", data={"gcs_folder": "gs://my-bucket/in/"})
        self.assertEqual(batch_res.status_code, 400)
        self.assertIn("Decisions API", batch_res.json()["detail"])

        # Safety block maps to 502
        svc.decisions.response = SimpleNamespace(
            prompt_feedback=SimpleNamespace(block_reason="safety"),
            answers={}, usage=None,
        )
        self.assertEqual(svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)}).status_code, 502)

    def test_classification_maps_an_unexpected_label_to_unknown(self):
        svc = self.load("classify")
        svc.models.json_text = json.dumps({"document_type": "MadeUpLabel"})
        result = svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)}).json()["result"]
        self.assertEqual(result, {"document_type": "Unknown"})

    def test_splitting_cleans_and_groups_pages(self):
        svc = self.load("split")
        svc.models.json_text = json.dumps([
            {"page_number": 3, "document_type": "Payslip"},
            {"page_number": 1, "document_type": "P60"},
            {"page_number": 2, "document_type": "P60"},
            {"page_number": 2, "document_type": "P45"},          # duplicate page: first wins
            {"page_number": 0, "document_type": "P45"},          # pages start at 1
            {"page_number": True, "document_type": "P45"},
            {"page_number": 5, "document_type": "OutsideList"},  # unknown label, gap after 3
            "noise",
        ])
        result = svc.client.post("/v1/split", files={"file": ("bundle.pdf", PDF)}).json()["result"]
        self.assertEqual([p["page_number"] for p in result["pages"]], [1, 2, 3, 5])
        self.assertEqual(result["documents"], [
            {"document_type": "P60", "pages": [1, 2]},
            {"document_type": "Payslip", "pages": [3]},
            {"document_type": "Unknown", "pages": [5]},
        ])

    def test_cloud_storage_document(self):
        svc = self.load("classify")
        svc.models.json_text = json.dumps({"document_type": "PayStub"})
        response = svc.client.post("/v1/classify", data={"gcs_uri": "gs://my-bucket/in/stub.pdf"})
        self.assertEqual(response.status_code, 200)
        document = svc.models.calls[0].contents[0]
        self.assertEqual(document.file_data.file_uri, "gs://my-bucket/in/stub.pdf")
        self.assertEqual(document.file_data.mime_type, "application/pdf")

    # ------------------------------------------------------- offline batch

    def test_batch_submission_for_gcs_folder(self):
        svc = self.load("extract")
        svc.storage.add("my-bucket", "invoices/")  # folder placeholder
        svc.storage.add("my-bucket", "invoices/b.png")
        svc.storage.add("my-bucket", "invoices/a.pdf")
        svc.storage.add("my-bucket", "invoices/readme.txt")
        svc.storage.add("my-bucket", "invoices/_batch/old-run/input.jsonl")
        svc.storage.add("my-bucket", "invoices/_batch/old-run/ignored.pdf")
        svc.storage.add("my-bucket", "invoices-other/c.pdf")

        response = svc.client.post("/v1/extract", data={"gcs_folder": "gs://my-bucket/invoices"})
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(body["mode"], "batch")
        self.assertEqual(body["task"], "extract")
        self.assertEqual(body["model"], "gemini-4-neon")
        self.assertEqual(body["job_id"], "9876543210")
        self.assertEqual(body["state"], "JOB_STATE_PENDING")
        self.assertEqual(body["document_count"], 2)
        self.assertEqual(body["skipped_count"], 1)  # readme.txt; folder + _batch ignored
        self.assertEqual(body["input_folder"], "gs://my-bucket/invoices/")
        self.assertEqual(body["status_endpoint"], "/v1/extract/batches/9876543210")
        self.assertTrue(body["manifest_uri"].startswith("gs://my-bucket/invoices/_batch/"))
        self.assertTrue(body["manifest_uri"].endswith("/input.jsonl"))

        # Check the uploaded JSONL manifest content.
        manifest_blob_name = body["manifest_uri"].split("gs://my-bucket/", 1)[1]
        manifest_text = svc.storage.buckets["my-bucket"][manifest_blob_name].content
        rows = [json.loads(line) for line in manifest_text.strip().splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [row["request"]["contents"][0]["parts"][0]["fileData"] for row in rows],
            [
                {"fileUri": "gs://my-bucket/invoices/a.pdf", "mimeType": "application/pdf"},
                {"fileUri": "gs://my-bucket/invoices/b.png", "mimeType": "image/png"},
            ],
        )
        # Document first, prompt second; canonical schema and no temperature/topP/topK.
        for row in rows:
            parts = row["request"]["contents"][0]["parts"]
            self.assertEqual(parts[1], {"text": svc.prompt})
            gen = row["request"]["generationConfig"]
            self.assertEqual(gen["responseMimeType"], "application/json")
            self.assertEqual(gen["responseSchema"]["type"], "OBJECT")
            self.assertNotIn("temperature", gen)
            self.assertNotIn("topP", gen)
            self.assertNotIn("topK", gen)
            self.assertNotIn("thinkingConfig", gen)  # extraction defaults to model default thinking

        # Verify batches.create call.
        self.assertEqual(len(svc.batches.created), 1)
        created = svc.batches.created[0]
        self.assertEqual(created.model, "gemini-4-neon")
        self.assertEqual(created.src, body["manifest_uri"])
        self.assertEqual(created.config.dest, body["output_uri"])

    def test_batch_manifest_respects_ocr_and_label_task_configs(self):
        ocr = self.load("ocr")
        ocr.storage.add("docs-bucket", "scans/page.webp")
        res = ocr.client.post("/v1/ocr", data={
            "gcs_folder": "gs://docs-bucket/scans/",
            "output_gcs_uri": "gs://results-bucket/ocr-out",
        })
        self.assertEqual(res.status_code, 202, res.text)
        body = res.json()
        self.assertTrue(body["manifest_uri"].startswith("gs://results-bucket/ocr-out/_batch/"))
        self.assertTrue(body["output_uri"].startswith("gs://results-bucket/ocr-out/"))
        blob_name = body["manifest_uri"].split("gs://results-bucket/", 1)[1]
        row = json.loads(ocr.storage.buckets["results-bucket"][blob_name].content.strip())
        gen = row["request"]["generationConfig"]
        self.assertEqual(gen["maxOutputTokens"], catalog.OCR_MAX_OUTPUT_TOKENS)
        self.assertEqual(gen["thinkingConfig"], {"thinkingLevel": "HIGH"})
        self.assertNotIn("responseSchema", gen)
        self.assertEqual(
            row["request"]["contents"][0]["parts"][0]["fileData"],
            {"fileUri": "gs://docs-bucket/scans/page.webp", "mimeType": "image/webp"},
        )

        classify = self.load("classify")
        classify.storage.add("docs-bucket", "in/file.heic")
        res = classify.client.post("/v1/classify", data={"gcs_folder": "gs://docs-bucket/in/"})
        self.assertEqual(res.status_code, 202, res.text)
        blob_name = res.json()["manifest_uri"].split("gs://docs-bucket/", 1)[1]
        row = json.loads(classify.storage.buckets["docs-bucket"][blob_name].content.strip())
        self.assertEqual(row["request"]["generationConfig"]["thinkingConfig"], {"thinkingLevel": "LOW"})
        self.assertEqual(row["request"]["generationConfig"]["responseSchema"]["type"], "OBJECT")

    def test_batch_status_and_parsed_results_across_tasks(self):
        # Extraction: enforces key ordering, conditional nulling, skips thought parts, isolates errors.
        svc = self.load("extract")
        svc.storage.add("my-bucket", "w4/good.pdf")
        svc.storage.add("my-bucket", "w4/failed.pdf")
        submit = svc.client.post("/v1/extract", data={"gcs_folder": "gs://my-bucket/w4/"})
        self.assertEqual(submit.status_code, 202)
        job_id = submit.json()["job_id"]

        # Running state: include_results=True does not attach results yet.
        svc.batches.jobs[job_id].state = SimpleNamespace(name="JOB_STATE_RUNNING")
        running = svc.client.get("/v1/extract/batches/%s?include_results=true" % job_id)
        self.assertEqual(running.status_code, 200)
        self.assertFalse(running.json()["done"])
        self.assertNotIn("results", running.json())

        # Succeeded state with output JSONL in GCS.
        out_dir = "gs://my-bucket/w4/_batch/out/prediction-gemini-4-neon-2026/"
        svc.batches.jobs[job_id].state = SimpleNamespace(name="JOB_STATE_SUCCEEDED")
        svc.batches.jobs[job_id].output_info = SimpleNamespace(gcs_output_directory=out_dir)
        svc.batches.jobs[job_id].completion_stats = SimpleNamespace(
            successful_count=1, failed_count=1, incomplete_count=0,
        )
        predictions = "\n".join([
            json.dumps({
                "status": "",
                "request": {"contents": [{"role": "user", "parts": [
                    {"fileData": {"fileUri": "gs://my-bucket/w4/good.pdf", "mimeType": "application/pdf"}},
                    {"text": svc.prompt},
                ]}]},
                "response": {
                    "candidates": [{
                        "finishReason": "STOP",
                        "content": {"role": "model", "parts": [
                            {"thought": True, "text": "internal reasoning should be ignored"},
                            {"text": json.dumps({
                                "employee_last_name": "Smith",
                                "signature_present": False,
                                "signature_date": "2026-01-10",
                                "extra": "dropped",
                            })},
                        ]},
                    }],
                    "usageMetadata": {
                        "promptTokenCount": 500, "candidatesTokenCount": 40,
                        "thoughtsTokenCount": 12, "totalTokenCount": 552,
                    },
                },
            }),
            json.dumps({
                "status": "Bad Request: corrupted PDF",
                "request": {"contents": [{"role": "user", "parts": [
                    {"fileData": {"fileUri": "gs://my-bucket/w4/failed.pdf", "mimeType": "application/pdf"}},
                    {"text": svc.prompt},
                ]}]},
                "response": {},
            }),
        ]) + "\n"
        svc.storage.add("my-bucket", "w4/_batch/out/prediction-gemini-4-neon-2026/predictions.jsonl",
                        content=predictions)

        status_only = svc.client.get("/v1/extract/batches/" + job_id)
        self.assertEqual(status_only.status_code, 200)
        self.assertTrue(status_only.json()["done"])
        self.assertEqual(status_only.json()["completion_stats"]["successful_count"], 1)
        self.assertNotIn("results", status_only.json())

        with_results = svc.client.get("/v1/extract/batches/%s?include_results=true" % job_id)
        self.assertEqual(with_results.status_code, 200)
        rows = with_results.json()["results"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["ok"])
        self.assertEqual(rows[0]["gcs_uri"], "gs://my-bucket/w4/good.pdf")
        self.assertEqual(rows[0]["result"]["employee_last_name"], "Smith")
        # Conditional rule enforced identically to online mode!
        self.assertIsNone(rows[0]["result"]["signature_date"])
        self.assertNotIn("extra", rows[0]["result"])
        self.assertEqual(rows[0]["usage"]["total_tokens"], 552)
        self.assertFalse(rows[1]["ok"])
        self.assertEqual(rows[1]["gcs_uri"], "gs://my-bucket/w4/failed.pdf")
        self.assertIn("corrupted PDF", rows[1]["error"])

        # Splitting batch output runs page cleaning & grouping identically to online mode.
        split = self.load("split")
        split.batches.jobs["job-split"] = SimpleNamespace(
            name="projects/demo/locations/global/batchPredictionJobs/job-split",
            state=SimpleNamespace(name="JOB_STATE_SUCCEEDED"),
            output_info=SimpleNamespace(gcs_output_directory="gs://my-bucket/split-out/"),
            dest=None, completion_stats=None, error=None,
            create_time=None, start_time=None, end_time=None, update_time=None,
        )
        split.storage.add("my-bucket", "split-out/predictions.jsonl", content=json.dumps({
            "status": "",
            "request": {"contents": [{"role": "user", "parts": [
                {"fileData": {"fileUri": "gs://my-bucket/bundles/b1.pdf", "mimeType": "application/pdf"}},
            ]}]},
            "response": {"candidates": [{"finishReason": "STOP", "content": {"parts": [{
                "text": json.dumps([
                    {"page_number": 1, "document_type": "P60"},
                    {"page_number": 2, "document_type": "P60"},
                    {"page_number": 3, "document_type": "MadeUp"},
                ]),
            }]}}]},
        }))
        split_res = split.client.get("/v1/split/batches/job-split?include_results=true").json()
        self.assertEqual(split_res["results"][0]["result"]["documents"], [
            {"document_type": "P60", "pages": [1, 2]},
            {"document_type": "Unknown", "pages": [3]},
        ])

        # OCR batch output flags MAX_TOKENS truncation identically to online mode.
        ocr = self.load("ocr")
        ocr.batches.jobs["job-ocr"] = SimpleNamespace(
            name="projects/demo/locations/global/batchPredictionJobs/job-ocr",
            state=SimpleNamespace(name="JOB_STATE_SUCCEEDED"),
            output_info=SimpleNamespace(gcs_output_directory="gs://my-bucket/ocr-out/"),
            dest=None, completion_stats=None, error=None,
            create_time=None, start_time=None, end_time=None, update_time=None,
        )
        ocr.storage.add("my-bucket", "ocr-out/predictions.jsonl", content=json.dumps({
            "status": "",
            "request": {"contents": [{"role": "user", "parts": [
                {"fileData": {"fileUri": "gs://my-bucket/scans/s1.pdf", "mimeType": "application/pdf"}},
            ]}]},
            "response": {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [
                {"text": "Partial markdown..."},
            ]}}]},
        }))
        ocr_res = ocr.client.get("/v1/ocr/batches/job-ocr?include_results=true").json()
        self.assertEqual(ocr_res["results"][0]["result"],
                         {"text": "Partial markdown...", "truncated": True})

    def test_batch_refusals_and_errors(self):
        svc = self.load("classify")
        # Empty folder
        self.assert_refused(svc, svc.client.post("/v1/classify", data={
            "gcs_folder": "gs://my-bucket/empty/",
        }), 400, "No supported documents")
        # Invalid folder URIs
        self.assert_refused(svc, svc.client.post("/v1/classify", data={
            "gcs_folder": "https://example.com/folder/",
        }), 400, "gs://bucket/folder/")
        self.assert_refused(svc, svc.client.post("/v1/classify", data={
            "gcs_folder": "gs://my-bucket/a/../b/",
        }), 400, "..")
        # API-key mode refuses offline batch
        svc.storage.add("my-bucket", "in/a.pdf")
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "key-123"}):
            self.assert_refused(svc, svc.client.post("/v1/classify", data={
                "gcs_folder": "gs://my-bucket/in/",
            }), 400, "Application Default Credentials")
            self.assertEqual(svc.client.get("/v1/classify/batches/12345").status_code, 400)
        # GCS permission denied -> 403 with IAM hint
        class Forbidden(Exception):
            code = 403
        svc.storage.list_error = Forbidden("no access")
        denied = svc.client.post("/v1/classify", data={"gcs_folder": "gs://my-bucket/in/"})
        self.assertEqual(denied.status_code, 403)
        self.assertIn("roles/storage.objectUser", denied.json()["detail"])
        # Invalid job_id -> 400
        self.assertEqual(svc.client.get("/v1/classify/batches/bad!id").status_code, 400)
        # Missing batch job in Gemini -> 404
        svc.batches.error = genai_errors.ClientError(
            404, {"error": {"code": 404, "status": "NOT_FOUND", "message": "not found"}})
        self.assertEqual(svc.client.get("/v1/classify/batches/999").status_code, 404)

    # ------------------------------------------------------------ refusals

    def assert_refused(self, svc, response, status, fragment):
        self.assertEqual(response.status_code, status, response.text)
        self.assertIn(fragment, response.json()["detail"])
        self.assertEqual(svc.models.calls, [], "Gemini must not be called for a refused request")
        self.assertEqual(svc.batches.created, [], "Gemini batch must not be created for a refused request")

    def test_bad_requests_never_reach_gemini(self):
        svc = self.load("classify")
        post = lambda **kw: svc.client.post("/v1/classify", **kw)
        self.assert_refused(svc, post(), 400, "form field 'file'")
        self.assert_refused(svc, post(files={"file": ("a.pdf", b"")}), 400, "empty")
        self.assert_refused(svc, post(files={"file": ("a.pdf", b"plain text")}), 415, "Unsupported")
        self.assert_refused(svc, post(files={"file": ("invoice.pdf", b"MZ\x90\x00")}),
                            415, "Unsupported")
        self.assert_refused(svc, post(files={"file": ("a.pdf", PDF)},
                                      data={"gcs_uri": "gs://my-bucket/a.pdf"}), 400, "only one")
        self.assert_refused(svc, post(data={"gcs_uri": "gs://my-bucket/a.pdf",
                                            "gcs_folder": "gs://my-bucket/in/"}), 400, "only one")
        self.assert_refused(svc, post(data={"gcs_uri": "gs://my-bucket/folder/"}), 400, "gcs_folder")
        self.assert_refused(svc, post(data={"gcs_uri": "https://example.com/a.pdf"}),
                            400, "gs://bucket/path")
        self.assert_refused(svc, post(data={"gcs_uri": "gs://my-bucket/no-extension"}),
                            415, "mime_type")
        self.assert_refused(svc, post(data={"gcs_uri": "gs://my-bucket/a.pdf",
                                            "output_gcs_uri": "gs://my-bucket/out/"}),
                            400, "output_gcs_uri")
        self.assert_refused(svc, post(data={"gcs_folder": "gs://my-bucket/in/",
                                            "mime_type": "application/pdf"}),
                            400, "mime_type")

    def test_oversized_upload_and_cross_origin_post(self):
        svc = self.load("classify")
        with mock.patch.object(svc.main, "MAX_UPLOAD_BYTES", 10):
            self.assert_refused(svc, svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)}),
                                413, "Cloud Storage")
        self.assert_refused(svc, svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)},
                                                 headers={"Origin": "https://evil.example"}),
                            403, "Cross-origin")
        svc.models.json_text = json.dumps({"document_type": "FormW2"})
        same = svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)},
                               headers={"Origin": "http://testserver"})
        self.assertEqual(same.status_code, 200)

    # -------------------------------------------------------------- errors

    def test_upstream_errors_do_not_leak_details(self):
        svc = self.load("classify")
        details = {"error": {"code": 404, "status": "NOT_FOUND",
                             "message": "Model projects/private-project/models/x was not found."}}
        svc.models.error = genai_errors.ClientError(404, details)
        response = svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)})
        self.assertEqual(response.status_code, 502)
        self.assertIn("404 NOT_FOUND", response.json()["detail"])
        self.assertNotIn("private-project", response.text)

        svc.models.error = genai_errors.ClientError(
            429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota."}})
        self.assertEqual(svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)}).status_code, 429)

    def test_unusable_model_output(self):
        svc = self.load("classify")
        for bad in ("not json", "", json.dumps({"other": 1})):
            svc.models.json_text = bad
            self.assertEqual(svc.client.post("/v1/classify", files={"file": ("a.pdf", PDF)}).status_code, 502)

        svc = self.load("extract")
        svc.models.json_text = json.dumps(["a list"])
        self.assertEqual(svc.client.post("/v1/extract", files={"file": ("a.pdf", PDF)}).status_code, 502)

        svc = self.load("split")
        svc.models.json_text = json.dumps([])
        self.assertEqual(svc.client.post("/v1/split", files={"file": ("a.pdf", PDF)}).status_code, 502)

        svc = self.load("ocr")
        svc.models.chunks = []
        self.assertEqual(svc.client.post("/v1/ocr", files={"file": ("a.pdf", PDF)}).status_code, 502)

    # ------------------------------------------------------------- helpers

    def test_sniff_mime_type(self):
        sniff = self.load("ocr").main.sniff_mime_type
        self.assertEqual(sniff(PDF), "application/pdf")
        self.assertEqual(sniff(PNG), "image/png")
        self.assertEqual(sniff(b"\xff\xd8\xff\xe0rest"), "image/jpeg")
        self.assertEqual(sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertEqual(sniff(b"\x00\x00\x00\x18ftypheic\x00"), "image/heic")
        self.assertEqual(sniff(b"\x00\x00\x00\x18ftypmif1\x00"), "image/heif")
        self.assertIsNone(sniff(b"GIF89a"))
        self.assertIsNone(sniff(b""))

    def test_generated_schemas_are_accepted_by_the_sdk(self):
        for task in catalog.TASK_KEYS:
            parameters = generator.build_parameters(example_answers(task))
            if "response_schema" not in parameters:
                continue
            types.Schema.model_validate(parameters["response_schema"])
            types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=parameters["response_schema"],
                thinking_config=(types.ThinkingConfig(thinking_level=parameters["thinking_level"])
                                 if parameters["thinking_level"] else None))

    def test_client_uses_the_api_key_or_application_default_credentials(self):
        svc = self.load("ocr")
        created = []

        def fake_client(**kwargs):
            created.append(kwargs)
            return SimpleNamespace()

        with mock.patch.object(svc.gemini.genai, "Client", side_effect=fake_client):
            svc.gemini._client = None
            with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "key-123"}):
                svc.gemini.get_client()
            svc.gemini._client = None
            environment = {"GOOGLE_CLOUD_PROJECT": "demo-project", "GOOGLE_CLOUD_LOCATION": "eu"}
            with mock.patch.dict(os.environ, environment):
                os.environ.pop("GOOGLE_API_KEY", None)
                svc.gemini.get_client()
        self.assertEqual(created, [
            {"enterprise": True, "api_key": "key-123"},
            {"enterprise": True, "project": "demo-project", "location": "eu"},
        ])


if __name__ == "__main__":
    unittest.main()
