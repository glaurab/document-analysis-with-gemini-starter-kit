"""Entity extraction: returns the selected fields of a document, as JSON.

The response schema fixes the keys and their types. A rule such as "return this
field only if that checkbox is ticked" cannot be written in a response schema,
so it is enforced here, once the model has answered.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from google.genai import types

import gemini


def run(document: types.Part, prompt: str, parameters: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
    """Returns ({field: value or None, ...}, token usage)."""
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
    """Validates extracted JSON, orders declared keys, and enforces checkbox conditions."""
    answer = gemini.parse_json_text(text, finish_reason)
    if not isinstance(answer, dict):
        raise gemini.TaskError("The model returned %s instead of a JSON object."
                               % type(answer).__name__)
    # Every field of the schema, in its order. A field the model left out is null.
    fields = {name: answer.get(name) for name in parameters["response_schema"]["properties"]}
    return apply_conditions(fields, parameters.get("conditions") or [])


def apply_conditions(fields: Dict[str, Any], conditions: List[Dict[str, str]]) -> Dict[str, Any]:
    """Enforces "extract this field only if that checkbox is ticked".

    The prompt states each condition. This check makes the rule certain: when
    the controlling checkbox is not true, the dependent field is set to null.
    """
    for condition in conditions:
        if fields.get(condition["only_if"]) is not True:
            fields[condition["field"]] = None
    return fields
