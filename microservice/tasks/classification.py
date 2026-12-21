"""Classification: assigns one label from a predefined list to a document.

Supports two processing paths:
- GenerateContent (Gemini Helium, Neon, Carbon): constrains JSON output via
  `response_schema` to the labels of the list, plus `Unknown`.
- Decisions API (Gemini Decision 2): scores all labels in a single prefill pass
  with zero output tokens and returns calibrated probabilities and confidence.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from google.genai import types

import gemini


def run(document: types.Part, prompt: str, parameters: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
    """Runs classification with either the Decisions API or GenerateContent."""
    if parameters.get("api") == "decisions":
        return run_decisions(document, prompt, parameters)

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


def run_decisions(
    document: types.Part,
    prompt: str,
    parameters: Dict[str, Any],
) -> Tuple[Dict[str, Any], Any]:
    """Classifies a document in a single pass via the Decisions API (zero output tokens)."""
    response = gemini.get_client().decisions.create(
        model=parameters["model"],
        input=gemini.decision_input(document),
        questions={
            "document_type": {
                "type": "choice",
                "instructions": prompt,
                "criteria": parameters["decision_criteria"],
            }
        },
    )
    feedback = getattr(response, "prompt_feedback", None)
    block_reason = getattr(feedback, "block_reason", None) if feedback is not None else None
    if block_reason:
        raise gemini.TaskError(
            "The Decisions API blocked the input (reason: %s)." % gemini.reason_name(block_reason)
        )

    answers = getattr(response, "answers", None)
    answer = answers.get("document_type") if isinstance(answers, dict) else None
    choice = getattr(answer, "choice", None) if answer is not None else None
    if not isinstance(choice, str):
        raise gemini.TaskError("The Decisions API returned no document type.")

    result: Dict[str, Any] = {"document_type": known_label(choice, parameters)}
    confidence = getattr(answer, "confidence", None)
    if confidence is not None:
        result["confidence"] = float(confidence)
    probabilities = getattr(answer, "probabilities", None)
    if isinstance(probabilities, dict):
        result["probabilities"] = {str(k): float(v) for k, v in probabilities.items()}
    return result, gemini.decision_token_usage(getattr(response, "usage", None))


def parse_result(text: str, finish_reason: Any, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Validates classification JSON and maps unknown labels to unknown_label."""
    answer = gemini.parse_json_text(text, finish_reason)
    label = answer.get("document_type") if isinstance(answer, dict) else None
    if not isinstance(label, str):
        raise gemini.TaskError("The model returned no document type.")
    return {"document_type": known_label(label, parameters)}


def known_label(label: str, parameters: Dict[str, Any]) -> str:
    """A label outside the list is reported as the unknown label."""
    if "decision_criteria" in parameters:
        allowed = parameters["decision_criteria"]
    else:
        allowed = parameters["response_schema"]["properties"]["document_type"]["enum"]
    return label if label in allowed else parameters["unknown_label"]
