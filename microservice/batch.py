"""Offline batch inference for a Cloud Storage folder, shared by every task.

When a caller passes `gcs_folder` to POST /v1/<task>, the microservice:
  1. Lists every supported document (PDF or image) under that Cloud Storage prefix.
  2. Writes a JSONL manifest where each line sends the document first and the task
     prompt second, using the exact model, thinking level, output limit and response
     schema of parameters.json.
  3. Submits an asynchronous Gemini Batch Inference job via google-genai
     (`client.batches.create`).

Callers poll GET /v1/<task>/batches/{job_id} to track progress and, once complete,
pass `?include_results=true` to read the output JSONL through the same task
validation and post-processing used for online requests.
"""

from __future__ import annotations

import json
import mimetypes
import os
import posixpath
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from google.genai import types

import gemini

MAX_BATCH_DOCUMENTS = 200_000
BATCH_SUBDIR = "_batch"

# Minimal container images may lack /etc/mime.types entries for modern image formats.
EXTENSION_TYPES: Dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}

BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

TERMINAL_STATES = frozenset({
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_FAILED",
    "JOB_STATE_CANCELLED",
    "JOB_STATE_EXPIRED",
    "JOB_STATE_PARTIALLY_SUCCEEDED",
})
SUCCESS_STATES = frozenset({
    "JOB_STATE_SUCCEEDED",
    "JOB_STATE_PARTIALLY_SUCCEEDED",
})


class BatchInputError(Exception):
    """Invalid caller input or unsupported service configuration (HTTP 400)."""


class BatchPermissionError(Exception):
    """The microservice identity lacks permission on Cloud Storage (HTTP 403)."""


class BatchNotFoundError(Exception):
    """The requested bucket, folder, or batch job does not exist (HTTP 404)."""


class BatchUpstreamError(Exception):
    """Cloud Storage or Gemini Batch Inference failed unexpectedly (HTTP 502)."""


_storage_client: Any = None


def get_storage_client() -> Any:
    """One Cloud Storage client per instance, created on first use."""
    global _storage_client
    if _storage_client is None:
        from google.cloud import storage

        _storage_client = storage.Client()
    return _storage_client


def require_adc_for_batch() -> None:
    """Offline batch jobs on Agent Platform require ADC (not an Express Mode API key)."""
    if os.environ.get("GOOGLE_API_KEY"):
        raise BatchInputError(
            "Offline batch processing with Cloud Storage folders requires Application Default "
            "Credentials (ADC). Redeploy the microservice with gemini_auth=adc."
        )


def guess_document_mime(name: str, supported_types: Dict[str, str],
                        content_type: Optional[str] = None) -> Optional[str]:
    """Resolves a Cloud Storage object's MIME type from its extension, or content_type if extensionless."""
    _, ext = posixpath.splitext(name.lower())
    if ext:
        kind = EXTENSION_TYPES.get(ext) or (mimetypes.guess_type(name)[0] or "").lower()
        return kind if kind in supported_types else None
    kind = (content_type or "").split(";", 1)[0].strip().lower()
    return kind if kind in supported_types else None


def parse_gcs_folder(uri: str, field_name: str = "gcs_folder") -> Tuple[str, str, str]:
    """Parses gs://bucket or gs://bucket/prefix[/] into (bucket, normalized_prefix, normalized_uri)."""
    raw = (uri or "").strip()
    if not raw.startswith("gs://") or any(ch.isspace() for ch in raw):
        raise BatchInputError("%s must look like gs://bucket/folder/." % field_name)
    rest = raw[5:]
    bucket, _, path = rest.partition("/")
    if not BUCKET_RE.match(bucket):
        raise BatchInputError("%s has an invalid Cloud Storage bucket name." % field_name)
    segments = [seg for seg in path.split("/") if seg]
    if any(seg in (".", "..") for seg in segments):
        raise BatchInputError("%s cannot contain '.' or '..' path segments." % field_name)
    prefix = ("/".join(segments) + "/") if segments else ""
    normalized = "gs://%s/%s" % (bucket, prefix)
    return bucket, prefix, normalized


def _wrap_storage_error(error: Exception, target: str) -> None:
    """Maps google-cloud-storage exceptions into safe HTTP-mappable batch exceptions."""
    code = getattr(error, "code", None)
    name = type(error).__name__
    if code == 403 or name == "Forbidden":
        raise BatchPermissionError(
            "Access denied on %s. Grant the microservice service account roles/storage.objectUser "
            "on the bucket (see docs/IAM.md)." % target
        ) from error
    if code == 404 or name == "NotFound":
        raise BatchNotFoundError("Cloud Storage location not found: %s." % target) from error
    raise BatchUpstreamError("Cloud Storage request failed for %s." % target) from error


def list_documents(bucket_name: str, prefix: str,
                   supported_types: Dict[str, str]) -> Tuple[List[Tuple[str, str]], int]:
    """Lists supported document URIs under gs://bucket_name/prefix, skipping _batch artifacts."""
    client = get_storage_client()
    folder_uri = "gs://%s/%s" % (bucket_name, prefix)
    try:
        blobs = list(client.list_blobs(bucket_name, prefix=prefix))
    except Exception as error:
        _wrap_storage_error(error, folder_uri)

    documents: List[Tuple[str, str]] = []
    skipped = 0
    for blob in blobs:
        name = getattr(blob, "name", "") or ""
        if not name or name.endswith("/"):
            continue
        if ("/%s/" % BATCH_SUBDIR) in ("/" + name):
            continue
        mime = guess_document_mime(name, supported_types, getattr(blob, "content_type", None))
        if mime is None:
            skipped += 1
            continue
        documents.append(("gs://%s/%s" % (bucket_name, name), mime))
    documents.sort(key=lambda item: item[0])
    return documents, skipped


def build_generation_config(parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Builds the REST camelCase generationConfig matching online task behavior."""
    config: Dict[str, Any] = {}
    if parameters.get("max_output_tokens") is not None:
        config["maxOutputTokens"] = parameters["max_output_tokens"]
    if "response_schema" in parameters:
        config["responseMimeType"] = "application/json"
        schema = types.Schema.model_validate(parameters["response_schema"])
        config["responseSchema"] = schema.model_dump(by_alias=True, exclude_none=True, mode="json")
    level = parameters.get("thinking_level")
    if level:
        config["thinkingConfig"] = {"thinkingLevel": level}
    return config


def build_manifest_lines(documents: List[Tuple[str, str]], prompt: str,
                         parameters: Dict[str, Any]) -> List[str]:
    """Builds JSONL lines for Gemini Batch Inference (document first, prompt second)."""
    generation_config = build_generation_config(parameters)
    lines: List[str] = []
    for uri, mime_type in documents:
        request: Dict[str, Any] = {
            "contents": [{
                "role": "user",
                "parts": [
                    {"fileData": {"fileUri": uri, "mimeType": mime_type}},
                    {"text": prompt},
                ],
            }],
        }
        if generation_config:
            request["generationConfig"] = generation_config
        lines.append(json.dumps({"request": request}, ensure_ascii=False))
    return lines


def _upload_text(bucket_name: str, blob_name: str, text: str, content_type: str) -> None:
    uri = "gs://%s/%s" % (bucket_name, blob_name)
    try:
        bucket = get_storage_client().bucket(bucket_name)
        bucket.blob(blob_name).upload_from_string(text, content_type=content_type)
    except Exception as error:
        _wrap_storage_error(error, uri)


def _state_name(value: Any) -> str:
    if value is None:
        return "JOB_STATE_UNSPECIFIED"
    return getattr(value, "name", None) or str(value)


def _iso_time(value: Any) -> Optional[str]:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _job_id_from_name(name: Optional[str]) -> str:
    if not name:
        return ""
    return str(name).rsplit("/", 1)[-1]


def _output_gcs_uri_from_job(job: Any) -> Optional[str]:
    output_info = getattr(job, "output_info", None)
    if output_info is not None:
        directory = getattr(output_info, "gcs_output_directory", None)
        if directory:
            return directory
    dest = getattr(job, "dest", None)
    if dest is not None:
        uri = getattr(dest, "gcs_uri", None)
        if uri:
            return uri
    return None


def _completion_stats(job: Any) -> Optional[Dict[str, Optional[int]]]:
    stats = getattr(job, "completion_stats", None)
    if stats is None:
        return None
    return {
        "successful_count": getattr(stats, "successful_count", None),
        "failed_count": getattr(stats, "failed_count", None),
        "incomplete_count": getattr(stats, "incomplete_count", None),
    }


def _job_error(job: Any) -> Optional[str]:
    error = getattr(job, "error", None)
    if error is None:
        return None
    message = getattr(error, "message", None)
    code = getattr(error, "code", None)
    if message and code is not None:
        return "%s (code %s)" % (message, code)
    return str(message or error)


def submit_batch(gcs_folder: str, output_gcs_uri: Optional[str], prompt: str,
                 parameters: Dict[str, Any], supported_types: Dict[str, str]) -> Dict[str, Any]:
    """Lists a Cloud Storage folder, uploads the JSONL manifest, and creates a Gemini batch job."""
    require_adc_for_batch()
    in_bucket, in_prefix, normalized_input = parse_gcs_folder(gcs_folder, "gcs_folder")
    if output_gcs_uri and output_gcs_uri.strip():
        out_bucket, out_prefix, _ = parse_gcs_folder(output_gcs_uri, "output_gcs_uri")
        custom_output = True
    else:
        out_bucket, out_prefix = in_bucket, in_prefix
        custom_output = False

    documents, skipped = list_documents(in_bucket, in_prefix, supported_types)
    if not documents:
        supported = ", ".join(supported_types.values())
        raise BatchInputError(
            "No supported documents (%s) were found under %s." % (supported, normalized_input)
        )
    if len(documents) > MAX_BATCH_DOCUMENTS:
        raise BatchInputError(
            "The folder contains %d supported documents, exceeding the single Gemini batch job "
            "limit of %d." % (len(documents), MAX_BATCH_DOCUMENTS)
        )

    run_id = "%s-%s" % (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:8])
    manifest_blob = "%s%s/%s/input.jsonl" % (out_prefix, BATCH_SUBDIR, run_id)
    if custom_output:
        output_uri = "gs://%s/%s%s/" % (out_bucket, out_prefix, run_id)
    else:
        output_uri = "gs://%s/%s%s/%s/output/" % (out_bucket, out_prefix, BATCH_SUBDIR, run_id)
    manifest_uri = "gs://%s/%s" % (out_bucket, manifest_blob)

    manifest_text = "\n".join(build_manifest_lines(documents, prompt, parameters)) + "\n"
    _upload_text(out_bucket, manifest_blob, manifest_text, "application/jsonl")

    display_name = ("%s-%s" % (parameters["service"], run_id))[:128]
    job = gemini.get_client().batches.create(
        model=parameters["model"],
        src=manifest_uri,
        config=types.CreateBatchJobConfig(dest=output_uri, display_name=display_name),
    )
    job_name = getattr(job, "name", "") or ""
    job_id = _job_id_from_name(job_name)
    state = _state_name(getattr(job, "state", None))
    return {
        "mode": "batch",
        "task": parameters["task"],
        "model": parameters["model"],
        "job_id": job_id,
        "job_name": job_name,
        "state": state,
        "document_count": len(documents),
        "skipped_count": skipped,
        "input_folder": normalized_input,
        "manifest_uri": manifest_uri,
        "output_uri": _output_gcs_uri_from_job(job) or output_uri,
        "status_endpoint": "%s/batches/%s" % (parameters["route"], job_id),
    }


def _extract_source_uri(row: Dict[str, Any]) -> Optional[str]:
    request = row.get("request")
    if not isinstance(request, dict):
        return None
    for content in request.get("contents") or []:
        if not isinstance(content, dict):
            continue
        for part in content.get("parts") or []:
            if not isinstance(part, dict):
                continue
            file_data = part.get("fileData") or part.get("file_data")
            if isinstance(file_data, dict):
                uri = file_data.get("fileUri") or file_data.get("file_uri")
                if isinstance(uri, str) and uri:
                    return uri
    return None


def _extract_response_text(response: Any) -> Tuple[str, Optional[str]]:
    if not isinstance(response, dict):
        return "", None
    candidates = response.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        return "", None
    candidate = candidates[0]
    finish_reason = candidate.get("finishReason") or candidate.get("finish_reason")
    content = candidate.get("content") or {}
    parts = content.get("parts") or []
    pieces = [
        part["text"]
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str) and not part.get("thought")
    ]
    return "".join(pieces), finish_reason


def _extract_usage(response: Any) -> Optional[Dict[str, Optional[int]]]:
    if not isinstance(response, dict):
        return None
    meta = response.get("usageMetadata") or response.get("usage_metadata")
    if not isinstance(meta, dict):
        return None
    return {
        "prompt_tokens": meta.get("promptTokenCount", meta.get("prompt_token_count")),
        "output_tokens": meta.get("candidatesTokenCount", meta.get("candidates_token_count")),
        "thinking_tokens": meta.get("thoughtsTokenCount", meta.get("thoughts_token_count")),
        "total_tokens": meta.get("totalTokenCount", meta.get("total_token_count")),
    }


def read_batch_results(output_gcs_uri: str, parameters: Dict[str, Any],
                       parse_result_fn: Callable[[str, Any, Dict[str, Any]], Dict[str, Any]]
                       ) -> List[Dict[str, Any]]:
    """Reads Gemini batch output JSONL files from GCS and runs task post-processing on each row."""
    bucket_name, prefix, normalized = parse_gcs_folder(output_gcs_uri, "output_gcs_uri")
    client = get_storage_client()
    try:
        blobs = sorted(
            (b for b in client.list_blobs(bucket_name, prefix=prefix)
             if (getattr(b, "name", "") or "").endswith(".jsonl")),
            key=lambda b: b.name,
        )
    except Exception as error:
        _wrap_storage_error(error, normalized)

    results: List[Dict[str, Any]] = []
    for blob in blobs:
        blob_uri = "gs://%s/%s" % (bucket_name, blob.name)
        try:
            content = blob.download_as_text(encoding="utf-8")
        except Exception as error:
            _wrap_storage_error(error, blob_uri)
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as error:
                results.append({"gcs_uri": None, "ok": False, "result": None, "usage": None,
                                "error": "Invalid JSONL line in batch output: %s" % error})
                continue
            source_uri = _extract_source_uri(row)
            status_text = (row.get("status") or "").strip() if isinstance(row.get("status"), str) else ""
            if status_text:
                results.append({"gcs_uri": source_uri, "ok": False, "result": None, "usage": None,
                                "error": status_text})
                continue
            response = row.get("response")
            text, finish_reason = _extract_response_text(response)
            usage = _extract_usage(response)
            try:
                parsed = parse_result_fn(text, finish_reason, parameters)
            except gemini.TaskError as error:
                results.append({"gcs_uri": source_uri, "ok": False, "result": None,
                                "usage": usage, "error": str(error)})
            else:
                results.append({"gcs_uri": source_uri, "ok": True, "result": parsed,
                                "usage": usage, "error": None})
    return results


def get_batch_status(job_id: str, parameters: Dict[str, Any],
                     parse_result_fn: Callable[[str, Any, Dict[str, Any]], Dict[str, Any]],
                     include_results: bool = False) -> Dict[str, Any]:
    """Fetches a Gemini batch job's status and optionally parses its completed output JSONL."""
    require_adc_for_batch()
    clean_id = (job_id or "").strip()
    if not JOB_ID_RE.match(clean_id):
        raise BatchInputError("Invalid batch job_id.")

    job = gemini.get_client().batches.get(name=clean_id)
    state = _state_name(getattr(job, "state", None))
    output_uri = _output_gcs_uri_from_job(job)
    payload: Dict[str, Any] = {
        "mode": "batch",
        "task": parameters["task"],
        "model": parameters["model"],
        "job_id": _job_id_from_name(getattr(job, "name", None)) or clean_id,
        "job_name": getattr(job, "name", None),
        "state": state,
        "done": state in TERMINAL_STATES,
        "create_time": _iso_time(getattr(job, "create_time", None)),
        "start_time": _iso_time(getattr(job, "start_time", None)),
        "end_time": _iso_time(getattr(job, "end_time", None)),
        "update_time": _iso_time(getattr(job, "update_time", None)),
        "output_gcs_uri": output_uri,
        "completion_stats": _completion_stats(job),
        "error": _job_error(job),
    }
    if include_results and state in SUCCESS_STATES and output_uri:
        payload["results"] = read_batch_results(output_uri, parameters, parse_result_fn)
    return payload
