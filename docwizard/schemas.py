"""Response schema builders.

Schemas use only the fields Gemini structured output documents as supported:
type, properties, required, enum, format, items, nullable, description and
propertyOrdering. Conditional keywords such as if / then are not in that list,
so conditions are stated in the prompt and enforced in the service code.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import catalog


UNKNOWN_CRITERIA_DESCRIPTION = (
    "The document does not clearly match any of the other categories, is blank, or is illegible."
)


def build_schema(answers: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The response schema of the task. OCR and Decisions API classification have none."""
    task = answers["task"]
    if task == "extract":
        return build_extraction_schema(answers["extraction"])
    if task == "classify":
        if catalog.is_decisions_model(answers.get("model", "")):
            return None
        return build_classification_schema(answers["labels"])
    if task == "split":
        return build_splitting_schema(answers["labels"])
    return None


def field_schema(field: Dict[str, Any]) -> Dict[str, Any]:
    kind = field["type"]
    if kind == "number":
        schema: Dict[str, Any] = {"type": "number"}
    elif kind == "date":
        schema = {"type": "string", "format": "date"}
    elif kind == "checkbox":
        schema = {"type": "boolean"}
    elif kind == "choice":
        schema = {"type": "string", "enum": list(field["choices"])}
    elif kind == "multi_choice":
        schema = {"type": "array", "items": {"type": "string", "enum": list(field["choices"])}}
    else:
        schema = {"type": "string"}
    # Every field is nullable: the model returns null rather than a guess.
    schema["nullable"] = True
    schema["description"] = field["description"]
    return schema


def build_extraction_schema(extraction: Dict[str, Any]) -> Dict[str, Any]:
    names = [field["name"] for field in extraction["fields"]]
    return {
        "type": "object",
        "description": "Extraction schema for %s." % extraction["document_name"],
        "properties": {field["name"]: field_schema(field) for field in extraction["fields"]},
        # All keys are always present, in the order the prompt lists them.
        "required": names,
        "propertyOrdering": names,
    }


def label_enum(labels: Dict[str, Any]) -> List[str]:
    return [item["name"] for item in labels["items"]] + [catalog.UNKNOWN_LABEL]


def build_decision_criteria(labels: Dict[str, Any]) -> Dict[str, str]:
    """Option ID -> description map for a Decisions API choice question."""
    criteria = {item["name"]: item["description"] for item in labels["items"]}
    criteria[catalog.UNKNOWN_LABEL] = UNKNOWN_CRITERIA_DESCRIPTION
    return criteria


def build_classification_schema(labels: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "object",
        "description": "Classification of a single document.",
        "properties": {
            "document_type": {
                "type": "string",
                "enum": label_enum(labels),
                "description": "The identified category of the provided document.",
            }
        },
        "required": ["document_type"],
    }


def build_splitting_schema(labels: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": "array",
        "description": "A list of classifications for each page in the provided document bundle.",
        "items": {
            "type": "object",
            "properties": {
                "page_number": {
                    "type": "integer",
                    "description": "The sequential index of the page in the document bundle, "
                                   "starting from 1.",
                },
                "document_type": {
                    "type": "string",
                    "enum": label_enum(labels),
                    "description": "The specific category of the document found on this page.",
                },
            },
            "required": ["page_number", "document_type"],
            "propertyOrdering": ["page_number", "document_type"],
        },
    }
