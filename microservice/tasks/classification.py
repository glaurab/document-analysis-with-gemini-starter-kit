"""Classification: assigns one label from a predefined list to a document.

The response schema restricts the answer to the labels of the list, plus one
label for a document that matches none of them.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from google.genai import types

import gemini


def run(document: types.Part, prompt: str, parameters: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
    """Returns ({"document_type": label}, token usage)."""
    response = gemini.get_client().models.generate_content(
        model=parameters["model"],
        contents=[document, types.Part.from_text(text=prompt)],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=parameters["response_schema"],
            thinking_config=gemini.thinking_config(parameters),
        ),
    )
    reason = response.candidates[0].finish_reason if response.candidates else None
    return parse_result(response.text, reason, parameters), gemini.token_usage(response.usage_metadata)


def parse_result(text: str, finish_reason: Any, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Validates classification JSON and maps unknown labels to unknown_label."""
    answer = gemini.parse_json_text(text, finish_reason)
    label = answer.get("document_type") if isinstance(answer, dict) else None
    if not isinstance(label, str):
        raise gemini.TaskError("The model returned no document type.")
    return {"document_type": known_label(label, parameters)}


def known_label(label: str, parameters: Dict[str, Any]) -> str:
    """A label outside the list is reported as the unknown label."""
    allowed = parameters["response_schema"]["properties"]["document_type"]["enum"]
    return label if label in allowed else parameters["unknown_label"]
