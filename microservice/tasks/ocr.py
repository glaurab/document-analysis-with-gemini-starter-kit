"""OCR: transcribes the full text of a document, with no selection.

The answer is Markdown text. It is streamed, so that a long transcription is
not cut short. The result says whether the output limit was reached.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from google.genai import types

import gemini


def run(document: types.Part, prompt: str, parameters: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
    """Returns ({"text": ..., "truncated": ...}, token usage)."""
    stream = gemini.get_client().models.generate_content_stream(
        model=parameters["model"],
        contents=[types.Content(role="user",
                                parts=[document, types.Part.from_text(text=prompt)])],
        config=types.GenerateContentConfig(
            max_output_tokens=parameters["max_output_tokens"],
            thinking_config=gemini.thinking_config(parameters),
        ),
    )
    pieces: List[str] = []
    usage = finish_reason = None
    for chunk in stream:
        if chunk.usage_metadata is not None:
            usage = chunk.usage_metadata
        if not chunk.candidates:
            continue
        candidate = chunk.candidates[0]
        if candidate.finish_reason is not None:
            finish_reason = candidate.finish_reason
        if not candidate.content or not candidate.content.parts:
            continue
        if chunk.text:
            pieces.append(chunk.text)
    return parse_result("".join(pieces), finish_reason, parameters), gemini.token_usage(usage)


def parse_result(text: str, finish_reason: Any, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Validates OCR text and flags output truncated at MAX_TOKENS."""
    if not text or not text.strip():
        raise gemini.TaskError("The model returned no text (finish reason: %s)."
                               % gemini.reason_name(finish_reason))
    truncated = gemini.reason_name(finish_reason) == "MAX_TOKENS"
    return {"text": text, "truncated": truncated}
