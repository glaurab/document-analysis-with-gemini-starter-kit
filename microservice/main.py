"""Document microservice for Cloud Run. It performs one task in online or offline batch mode.

POST <route>                    run the task on one document (online) or a GCS folder (offline batch)
GET  <route>/batches/{job_id}   check an offline batch job and optionally read parsed results
GET  /health                    liveness check
GET  /docs                      interactive API reference
GET  /                          what this service does

The deployment wizard fixed the task when it wrote this folder:
  task.py          the Gemini request and result validation of the task
  batch.py         offline Gemini Batch Inference for a Cloud Storage folder
  prompt.txt       the instructions sent with every document
  parameters.json  the route, the model, the thinking level and the response schema

Send exactly one input as multipart form data:
  - `file`        Online (single document): upload a PDF or image up to 30 MB.
  - `gcs_uri`     Online (single document): a gs:// path to one file in Cloud Storage.
  - `gcs_folder`  Offline batch: a gs://bucket/folder/ prefix processed via the Gemini Batch API
                  (returns HTTP 202 with a job_id; requires ADC mode).
"""

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile

import batch
import gemini
import task

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("service")

HERE = Path(__file__).resolve().parent
PROMPT = (HERE / "prompt.txt").read_text(encoding="utf-8").strip()
PARAMETERS: Dict[str, Any] = json.loads((HERE / "parameters.json").read_text(encoding="utf-8"))
TASK, ROUTE, MODEL = PARAMETERS["task"], PARAMETERS["route"], PARAMETERS["model"]
API = PARAMETERS.get("api", "generate_content")
SUPPORTS_BATCH = API != "decisions"
BATCH_STATUS_ROUTE = ROUTE + "/batches/{job_id}"
if not PROMPT:
    raise RuntimeError("prompt.txt is empty. The service needs its instructions.")

# Cloud Run accepts requests up to 32 MiB. Larger single documents go through gcs_uri.
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "30"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

SUPPORTED_TYPES = {
    "application/pdf": "PDF",
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/webp": "WebP",
    "image/heic": "HEIC",
    "image/heif": "HEIF",
}
SUPPORTED_NAMES = ", ".join(SUPPORTED_TYPES.values())
GCS_URI = re.compile(r"^gs://[a-z0-9][a-z0-9._-]{1,220}/\S+$")

app = FastAPI(
    title="%s microservice" % PARAMETERS["title"],
    description=PARAMETERS["summary"],
    version="1.0.0",
    redoc_url=None,
)


# --------------------------------------------------------------------------- #
# Input handling
# --------------------------------------------------------------------------- #

def same_origin(request: Request) -> None:
    """Refuses POST requests sent by a web page hosted on another site."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="Cross-origin requests are not allowed.")


def sniff_mime_type(data: bytes) -> Optional[str]:
    """Identifies the file type from its first bytes, not from its name."""
    if b"%PDF-" in data[:1024]:
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx"):
            return "image/heic"
        if brand in (b"mif1", b"msf1", b"heif"):
            return "image/heif"
    return None


def load_document(file: Optional[UploadFile], gcs_uri: Optional[str], mime_type: Optional[str]):
    """Builds the single-document part sent to Gemini, from an upload (`file`) or `gcs_uri`."""
    has_file = file is not None and bool(file.filename)
    uri = (gcs_uri or "").strip()
    if has_file and uri:
        raise HTTPException(status_code=400, detail="Send either file or gcs_uri, not both.")
    if uri:
        if uri.endswith("/"):
            raise HTTPException(
                status_code=400,
                detail="gcs_uri must point to a single file (e.g. gs://bucket/path/document.pdf). "
                       "To run an offline batch on a folder, pass gcs_folder instead.",
            )
        if not GCS_URI.match(uri):
            raise HTTPException(status_code=400,
                                detail="gcs_uri must look like gs://bucket/path/document.pdf.")
        kind = (mime_type or "").strip().lower() or (
            batch.guess_document_mime(uri, SUPPORTED_TYPES) or ""
        )
        if kind not in SUPPORTED_TYPES:
            raise HTTPException(status_code=415,
                                detail="Unsupported or unknown file type. Supported: %s. "
                                       "Pass mime_type if the path has no extension." % SUPPORTED_NAMES)
        return gemini.document_part(kind, gcs_uri=uri)
    if not has_file:
        hint = (
            "Send one input: the form field 'file' (upload one document) or "
            "'gcs_uri' (one Cloud Storage file)."
            if not SUPPORTS_BATCH else
            "Send one input: the form field 'file' (upload one document), "
            "'gcs_uri' (one Cloud Storage file), or 'gcs_folder' "
            "(a Cloud Storage folder for offline batch processing)."
        )
        raise HTTPException(status_code=400, detail=hint)
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413,
                            detail="The file exceeds %d MB. Store it in Cloud Storage and send "
                                   "its gcs_uri instead." % MAX_UPLOAD_MB)
    kind = sniff_mime_type(data)
    if kind is None:
        raise HTTPException(status_code=415,
                            detail="Unsupported file type. Supported: %s." % SUPPORTED_NAMES)
    return gemini.document_part(kind, data=data)


def _handle_batch_error(error: Exception) -> None:
    if isinstance(error, batch.BatchInputError):
        raise HTTPException(status_code=400, detail=str(error))
    if isinstance(error, batch.BatchPermissionError):
        raise HTTPException(status_code=403, detail=str(error))
    if isinstance(error, batch.BatchNotFoundError):
        raise HTTPException(status_code=404, detail=str(error))
    if isinstance(error, batch.BatchUpstreamError):
        raise HTTPException(status_code=502, detail=str(error))
    raise error


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #

@app.get("/", include_in_schema=False)
def describe() -> Dict[str, Any]:
    """What this service does, for someone who opens its address."""
    inputs: Dict[str, Any] = {"online_single_document": ["file", "gcs_uri"]}
    payload: Dict[str, Any] = {
        "service": PARAMETERS["service"],
        "task": TASK,
        "api": API,
        "summary": PARAMETERS["summary"],
        "endpoint": "POST " + ROUTE,
        "inputs": inputs,
        "health": "/health",
        "api_reference": "/docs",
    }
    if SUPPORTS_BATCH:
        inputs["offline_batch_folder"] = ["gcs_folder", "output_gcs_uri (optional)"]
        payload["batch_status_endpoint"] = "GET " + BATCH_STATUS_ROUTE
    return payload


@app.get("/health", summary="Health check")
def health() -> Dict[str, Any]:
    return {"status": "ok", "service": PARAMETERS["service"], "task": TASK,
            "api": API, "endpoint": "POST " + ROUTE, "model": MODEL}


@app.post(ROUTE, summary=PARAMETERS["title"], description=PARAMETERS["summary"],
          dependencies=[Depends(same_origin)])
def run_task(
    response: Response,
    file: Optional[UploadFile] = File(
        None,
        description="Online mode (single document): upload a PDF or image (up to 30 MB).",
    ),
    gcs_uri: Optional[str] = Form(
        None,
        description="Online mode (single document): Cloud Storage URI of one file "
                    "(e.g. gs://bucket/path/document.pdf).",
    ),
    mime_type: Optional[str] = Form(
        None,
        description="Optional, only for a single gcs_uri without a file extension.",
    ),
    gcs_folder: Optional[str] = Form(
        None,
        description="Offline batch mode: Cloud Storage folder prefix (e.g. gs://bucket/invoices/). "
                    "Submits an asynchronous Gemini Batch Inference job and returns HTTP 202.",
    ),
    output_gcs_uri: Optional[str] = Form(
        None,
        description="Optional, only with gcs_folder: Cloud Storage folder prefix where the batch "
                    "JSONL manifest and Gemini batch predictions are written.",
    ),
) -> Dict[str, Any]:
    has_file = file is not None and bool(file.filename)
    uri = (gcs_uri or "").strip()
    folder = (gcs_folder or "").strip()
    out_uri = (output_gcs_uri or "").strip()

    supplied = sum(bool(x) for x in (has_file, uri, folder))
    if supplied > 1:
        raise HTTPException(
            status_code=400,
            detail="Send only one of file, gcs_uri, or gcs_folder (not multiple).",
        )
    if out_uri and not folder:
        raise HTTPException(
            status_code=400,
            detail="output_gcs_uri can only be used with gcs_folder.",
        )
    if mime_type and folder:
        raise HTTPException(
            status_code=400,
            detail="mime_type applies to a single gcs_uri, not gcs_folder.",
        )

    started = time.monotonic()
    if folder:
        if not SUPPORTS_BATCH:
            raise HTTPException(
                status_code=400,
                detail="Offline batch processing (gcs_folder) is not supported with the Decisions "
                       "API (gemini-decision-2). Send a single document via 'file' or 'gcs_uri', "
                       "or redeploy with Gemini Helium, Neon, or Carbon.",
            )
        try:
            job = batch.submit_batch(folder, out_uri or None, PROMPT, PARAMETERS, SUPPORTED_TYPES)
        except (batch.BatchInputError, batch.BatchPermissionError,
                batch.BatchNotFoundError, batch.BatchUpstreamError) as error:
            _handle_batch_error(error)
        except gemini.UPSTREAM_API_ERRORS as error:
            code, status, message = gemini.api_error_info(error)
            log.warning("gemini_batch_error task=%s model=%s code=%s status=%s message=%s",
                        TASK, MODEL, code, status, message)
            raise HTTPException(
                status_code=429 if code == 429 else 502,
                detail="The Gemini batch request failed (%s %s). See the service logs for details."
                       % (code, status))
        log.info("mode=batch task=%s model=%s documents=%d skipped=%d job_id=%s seconds=%.1f",
                 TASK, MODEL, job["document_count"], job["skipped_count"],
                 job["job_id"], time.monotonic() - started)
        response.status_code = 202
        return job

    document = load_document(file, uri, mime_type)
    try:
        result, usage = task.run(document, PROMPT, PARAMETERS)
    except gemini.UPSTREAM_API_ERRORS as error:
        # Details stay in the logs. Callers only learn the upstream status.
        code, status, message = gemini.api_error_info(error)
        log.warning("gemini_error task=%s model=%s code=%s status=%s message=%s",
                    TASK, MODEL, code, status, message)
        raise HTTPException(
            status_code=429 if code == 429 else 502,
            detail="The Gemini request failed (%s %s). See the service logs for details."
                   % (code, status))
    except gemini.TaskError as error:
        log.warning("task_error task=%s model=%s error=%s", TASK, MODEL, error)
        raise HTTPException(status_code=502, detail=str(error))
    # Documents and results are never logged: they may hold personal data.
    log.info("task=%s model=%s seconds=%.1f total_tokens=%s",
             TASK, MODEL, time.monotonic() - started, (usage or {}).get("total_tokens"))
    return {"task": TASK, "model": MODEL, "result": result, "usage": usage}


def batch_status(
    job_id: str,
    include_results: bool = Query(
        False,
        description="When true and the batch job has succeeded, read the output JSONL from "
                    "Cloud Storage and return post-processed results for each document.",
    ),
) -> Dict[str, Any]:
    try:
        return batch.get_batch_status(
            job_id, PARAMETERS, task.parse_result, include_results=include_results,
        )
    except (batch.BatchInputError, batch.BatchPermissionError,
            batch.BatchNotFoundError, batch.BatchUpstreamError) as error:
        _handle_batch_error(error)
    except gemini.UPSTREAM_API_ERRORS as error:
        code, status, message = gemini.api_error_info(error)
        log.warning("gemini_batch_error task=%s model=%s code=%s status=%s message=%s",
                    TASK, MODEL, code, status, message)
        status_code = 404 if code == 404 else (429 if code == 429 else 502)
        raise HTTPException(
            status_code=status_code,
            detail="The Gemini batch status request failed (%s %s). See the service logs for details."
                   % (code, status))


if SUPPORTS_BATCH:
    app.add_api_route(
        BATCH_STATUS_ROUTE,
        batch_status,
        methods=["GET"],
        summary="%s batch job status" % PARAMETERS["title"],
    )
