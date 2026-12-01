"""Splitting: labels every page of a bundle, then groups the pages into documents.

The model returns one label per page. Consecutive pages that share a label form
one document, which gives the page ranges needed to split the bundle.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from google.genai import types

import gemini


def run(document: types.Part, prompt: str, parameters: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
    """Returns ({"pages": [...], "documents": [...]}, token usage)."""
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
    """Validates page labels and groups consecutive pages of the same type."""
    pages = clean_pages(gemini.parse_json_text(text, finish_reason), parameters)
    if not pages:
        raise gemini.TaskError("The model returned no page.")
    return {"pages": pages, "documents": group_pages(pages)}


def clean_pages(answer: Any, parameters: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Keeps well-formed page entries, one per page, in page order.

    A label outside the list is reported as the unknown label.
    """
    if not isinstance(answer, list):
        raise gemini.TaskError("The model returned %s instead of a list of pages."
                               % type(answer).__name__)
    allowed = parameters["response_schema"]["items"]["properties"]["document_type"]["enum"]
    pages: Dict[int, Dict[str, Any]] = {}
    for entry in answer:
        if not isinstance(entry, dict):
            continue
        number, label = entry.get("page_number"), entry.get("document_type")
        if isinstance(number, int) and not isinstance(number, bool) and number >= 1 \
                and isinstance(label, str) and number not in pages:
            if label not in allowed:
                label = parameters["unknown_label"]
            pages[number] = {"page_number": number, "document_type": label}
    return [pages[number] for number in sorted(pages)]


def group_pages(pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Groups consecutive pages that share a label into one document.

    [W2, W2, PayStub] becomes [{W2, pages 1-2}, {PayStub, page 3}].
    Two documents of the same type that follow each other are grouped together.
    """
    documents: List[Dict[str, Any]] = []
    for page in pages:
        last = documents[-1] if documents else None
        if (last and last["document_type"] == page["document_type"]
                and page["page_number"] == last["pages"][-1] + 1):
            last["pages"].append(page["page_number"])
        else:
            documents.append({"document_type": page["document_type"],
                              "pages": [page["page_number"]]})
    return documents
