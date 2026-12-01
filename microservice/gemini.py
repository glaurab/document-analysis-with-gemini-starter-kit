"""Access to Gemini, shared by every task.

Request shape, per the Gemini 4 developer guides:
- the document is sent first, the instructions second;
- thinking_level sets the reasoning depth;
- temperature, top_p and top_k are not sent, because Gemini 4 ignores them.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

from google import genai
from google.genai import types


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


def document_part(mime_type: str, data: Optional[bytes] = None,
                  gcs_uri: Optional[str] = None) -> types.Part:
    """A document sent inline, or referenced by its Cloud Storage URI."""
    if gcs_uri:
        return types.Part.from_uri(file_uri=gcs_uri, mime_type=mime_type)
    return types.Part.from_bytes(data=data or b"", mime_type=mime_type)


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
