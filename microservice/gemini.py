"""Access to Gemini, shared by every task.

Request shape, per the Gemini Helium, Neon, and Carbon developer guides:
- the document is sent first, the instructions second;
- thinking_level sets the reasoning depth;
- temperature, top_p and top_k are not sent, because Gemini Helium, Neon, and Carbon ignore them.

For classification via the Decisions API (gemini-decision-2), the service calls
`client.decisions.create` with a `choice` question and multimodal content block.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

try:
    from google.genai._interactions_errors import APIError as _DecisionsAPIError
    UPSTREAM_API_ERRORS: Tuple[type[Exception], ...] = (genai_errors.APIError, _DecisionsAPIError)
except ImportError:  # pragma: no cover
    UPSTREAM_API_ERRORS = (genai_errors.APIError,)


class TaskError(Exception):
    """The model answered, but the answer cannot be used."""


_client: Optional[genai.Client] = None


def get_client() -> genai.Client:
    """One client per instance, created on first use.

    With GOOGLE_API_KEY set, the service authenticates with that key.
    Otherwise it uses Application Default Credentials: on Cloud Run, the
    identity of the service account attached to the service.
    """
    global _client
    if _client is None:
        api_key = os.environ.get("GOOGLE_API_KEY")
        if api_key:
            _client = genai.Client(enterprise=True, api_key=api_key)
        else:
            _client = genai.Client(
                enterprise=True,
                project=os.environ.get("GOOGLE_CLOUD_PROJECT"),
                location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
            )
    return _client


def api_error_info(error: Exception) -> Tuple[Optional[int], str, str]:
    """Extracts (http_code, status, message) from either GenerateContent or Decisions API errors."""
    code = getattr(error, "code", None)
    if code is None:
        code = getattr(error, "status_code", None)
    status = getattr(error, "status", None) or type(error).__name__
    message = getattr(error, "message", None) or str(error)
    return code, str(status), str(message)


def document_part(mime_type: str, data: Optional[bytes] = None,
                  gcs_uri: Optional[str] = None) -> types.Part:
    """A document sent inline, or referenced by its Cloud Storage URI."""
    if gcs_uri:
        return types.Part.from_uri(file_uri=gcs_uri, mime_type=mime_type)
    return types.Part.from_bytes(data=data or b"", mime_type=mime_type)


def decision_input(document: types.Part) -> List[Dict[str, Any]]:
    """Converts a document Part into a Decisions API multimodal input block list."""
    file_data = getattr(document, "file_data", None)
    inline_data = getattr(document, "inline_data", None)
    if file_data is not None and getattr(file_data, "file_uri", None):
        mime = file_data.mime_type or "application/pdf"
        block_type = "document" if mime == "application/pdf" else "image"
        return [{"type": block_type, "uri": file_data.file_uri, "mime_type": mime}]
    if inline_data is not None and getattr(inline_data, "data", None) is not None:
        mime = inline_data.mime_type or "application/pdf"
        block_type = "document" if mime == "application/pdf" else "image"
        raw = inline_data.data
        encoded = (
            raw if isinstance(raw, str)
            else base64.b64encode(bytes(raw)).decode("ascii")
        )
        return [{"type": block_type, "data": encoded, "mime_type": mime}]
    raise TaskError("Unsupported document payload for the Decisions API.")


def thinking_config(parameters: Dict[str, Any]) -> Optional[types.ThinkingConfig]:
    """The thinking level of parameters.json. None keeps the model's own default."""
    level = parameters.get("thinking_level")
    return types.ThinkingConfig(thinking_level=level) if level else None


def parse_json_text(text: Optional[str], finish_reason: Any = None) -> Any:
    """Parses JSON text from either an online response or an offline batch row."""
    if not text:
        raise TaskError("The model returned no content (finish reason: %s)." % reason_name(finish_reason))
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise TaskError("The model returned invalid JSON: %s" % error) from error


def parse_json(response: Any) -> Any:
    """The JSON value of a structured answer."""
    reason = response.candidates[0].finish_reason if response.candidates else None
    return parse_json_text(response.text, reason)


def reason_name(value: Any) -> str:
    return getattr(value, "name", None) or (str(value) if value is not None else "none")


def token_usage(metadata: Any) -> Optional[Dict[str, Optional[int]]]:
    """Token counts. Every token is billed, thinking included."""
    if metadata is None:
        return None
    return {
        "prompt_tokens": metadata.prompt_token_count,
        "output_tokens": metadata.candidates_token_count,
        "thinking_tokens": metadata.thoughts_token_count,
        "total_tokens": metadata.total_token_count,
    }


def decision_token_usage(usage: Any) -> Optional[Dict[str, Optional[int]]]:
    """Token counts from a Decisions API response (zero generated output tokens)."""
    if usage is None:
        return None
    input_tokens = getattr(usage, "total_input_tokens", None)
    output_tokens = getattr(usage, "total_output_tokens", None)
    thought_tokens = getattr(usage, "total_thought_tokens", None)
    total_tokens = getattr(usage, "total_tokens", None)
    return {
        "prompt_tokens": input_tokens,
        "output_tokens": 0 if output_tokens is None else output_tokens,
        "thinking_tokens": 0 if thought_tokens is None else thought_tokens,
        "total_tokens": total_tokens if total_tokens is not None else input_tokens,
    }
