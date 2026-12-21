"""Reference prompt builders, one per task.

These templates preserve the structure that proved reliable in the source
examples (role, task, explicit rules, strict output format). They serve two
purposes:
1. Reference examples passed to Gemini Neon when consolidating the user's
   natural-language answers from Step 2.
2. Offline fallback when Application Default Credentials are unavailable.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import catalog


def build_prompt(answers: Dict[str, Any]) -> str:
    """Deterministic fallback prompt built from the answers."""
    task, languages = answers["task"], answers["languages"]
    documents = answers.get("documents") or {}
    if task == "ocr":
        return build_ocr_prompt(languages, documents)
    if task == "extract":
        return build_extraction_prompt(answers["extraction"], languages, documents)
    if task == "classify":
        return build_classification_prompt(
            answers["labels"], languages, documents,
            api=catalog.model_api(answers.get("model", "")),
        )
    if task == "split":
        return build_splitting_prompt(answers["labels"], languages, documents)
    raise KeyError(task)


def join_words(items: List[str], conjunction: str = "and") -> str:
    """["a", "b", "c"] -> "a, b and c"."""
    items = [item for item in items if item]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "%s %s %s" % (", ".join(items[:-1]), conjunction, items[-1])


def _has_rtl(languages: List[str]) -> bool:
    return any(language.strip().lower() in catalog.RTL_LANGUAGES for language in languages)


def _extra_guidance(documents: Optional[Dict[str, Any]]) -> str:
    if not documents:
        return ""
    parts = []
    if documents.get("context"):
        parts.append("Document context: %s" % documents["context"])
    if documents.get("description"):
        parts.append("User requirements:\n%s" % documents["description"])
    if documents.get("notes"):
        parts.append("Additional rules:\n%s" % documents["notes"])
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- #
# OCR
# --------------------------------------------------------------------------- #

def build_ocr_prompt(languages: List[str], documents: Optional[Dict[str, Any]] = None) -> str:
    language_rule = (
        "Output the text in the original language and script of the document. "
        "Do not translate or transliterate."
    )
    if _has_rtl(languages):
        language_rule += (
            " Output right-to-left text in logical order so it renders correctly in a "
            "right-to-left text environment. Do not reverse the text artificially."
        )
    rules = [
        ("Preserve Structure",
         "Maintain the visual layout of the document as closely as possible. Represent form "
         "fields and their corresponding entries clearly. Use the format: "
         "**[Printed Field Name]:** [Entry]."),
        ("Contextual Disambiguation",
         "Pay close attention to context to differentiate between visually similar characters "
         "(for example 0/O, 1/l/I, 5/S, rn/m, u/v), especially in handwritten text."),
        ("Strict Accuracy (No Hallucinations)",
         "Do not guess or invent text to make a sentence make sense. If a word or letter is "
         "completely illegible, insert [illegible]. If you are highly uncertain about a word but "
         "have a strong contextual guess, put it in brackets with a question mark, e.g., [Smith?]."),
        ("Language and Script", language_rule),
        ("Extraneous Elements",
         "Ignore physical artifacts like smudges, folds, or punch holes unless they obscure text "
         "(in which case, use the [illegible] tag)."),
    ]
    lines = [
        "System Persona: Act as an expert archivist and data extraction specialist. You possess "
        "advanced capabilities in Optical Character Recognition (OCR), specifically tailored for "
        "documents that mix printed text and cursive handwriting in %s." % join_words(languages),
        "Core Objective: Transcribe the provided document (which may contain a mix of printed "
        "text, form fields and handwritten entries) with perfect accuracy.",
        "Rules of Extraction:",
    ]
    lines += ["%d. %s: %s" % (number, title, text) for number, (title, text) in enumerate(rules, 1)]
    extra = _extra_guidance(documents)
    if extra:
        lines.append(extra)
    lines.append(
        "Output format: Provide ONLY the transcribed text using Markdown to structure headers, "
        "tables, or lists if they appear in the original document. Do not include introductory "
        "or concluding conversational filler."
    )
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Entity extraction
# --------------------------------------------------------------------------- #

def describe_field(field: Dict[str, Any]) -> str:
    """One "Fields to Extract" line. The type decides the extraction rule."""
    description = field["description"].rstrip()
    if description and description[-1] not in ".!?":
        description += "."
    kind = field["type"]
    if kind == "checkbox":
        text = "Boolean. " + description
    elif kind == "choice":
        text = "%s Choose exactly one from this list: %s." % (description, ", ".join(field["choices"]))
    elif kind == "multi_choice":
        text = "%s Return every option that is marked, from this list: %s." % (
            description, ", ".join(field["choices"]))
    elif kind == "date":
        text = description + " Return the date in YYYY-MM-DD format."
    elif kind == "number":
        text = description + " Return a number without currency symbols or thousands separators."
    else:
        text = description
    return "- %s: %s" % (field["name"], text)


def build_extraction_prompt(extraction: Dict[str, Any], languages: List[str],
                            documents: Optional[Dict[str, Any]] = None) -> str:
    document = extraction.get("document_name") or (documents or {}).get("context") or "document"
    issuer = extraction.get("issuer") or ""
    focus = "%s documents" % document
    if issuer:
        focus += " (issuing organization: %s)" % issuer

    blocks = [
        "Role: You are a specialized Document AI expert focusing on %s. You must perform a "
        "\"verbatim\" extraction. Transcribe the text exactly as it appears on the document, "
        "character for character. Do not correct typos, spelling mistakes, or grammatical errors. "
        "If a word is misspelled, you must extract the misspelled version." % focus,

        "Task: Perform high-accuracy form parsing and data extraction from the provided %s. "
        "The document may be a digital file, a scan, or a photograph, and may contain handwritten "
        "text. It is written in %s." % (document, join_words(languages, "or")),

        "Instructions:",

        "Analyze the Document: Locate the sections that contain the requested fields before "
        "extracting any value.",

        "Handwriting Recognition: Carefully transcribe handwritten characters. Disable any "
        "internal \"auto-correct\" logic. Your goal is not to interpret the intent, but to mirror "
        "the visual characters provided. If a letter is ambiguous but clearly written as a "
        "specific character, extract that specific character even if it makes the word "
        "nonsensical.\n"
        "Extract identifiers and numbers precisely, including leading zeros if present.",

        "Checkbox Logic: For Boolean fields, identify the checked boxes (marked with V, X, or "
        "similar). For choice fields, return the option whose box is marked.",
    ]

    conditional = [f for f in extraction["fields"] if f.get("only_if")]
    if conditional:
        blocks.append("\n".join(
            "Conditional Extraction: Only provide %s if %s is true. Otherwise return null for %s."
            % (f["name"], f["only_if"], f["name"]) for f in conditional))

    if extraction["fields"]:
        blocks.append("Fields to Extract:\n" + "\n".join(describe_field(f) for f in extraction["fields"]))
    elif documents and documents.get("description"):
        blocks.append("Fields to Extract:\n" + documents["description"])

    if documents and documents.get("notes"):
        blocks.append("Additional Rules:\n" + documents["notes"])

    blocks.append(
        "Output: Return a raw JSON object matching the provided schema. No conversational filler.\n"
        "If a specific piece of information is missing or cannot be confirmed from the document, "
        "do not guess. Instead, return a null value for that field."
    )
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- #
# Classification and splitting
# --------------------------------------------------------------------------- #

def _label_lines(items: List[Dict[str, str]], bullet: str = "") -> List[str]:
    return ["%s%s: %s" % (bullet, item["name"], item["description"]) for item in items]


def _written_in(languages: List[str]) -> str:
    return "The documents are written in %s." % join_words(languages, "or")


def build_classification_prompt(labels: Dict[str, Any], languages: List[str],
                                documents: Optional[Dict[str, Any]] = None,
                                api: str = catalog.API_GENERATE_CONTENT) -> str:
    domain = labels.get("domain") or (documents or {}).get("context") or "document classification"
    if api == catalog.API_DECISIONS:
        blocks = [
            "Classify the provided %s document into exactly one category. %s"
            % (domain, _written_in(languages)),
        ]
        if documents and documents.get("notes"):
            blocks.append("Additional Rules:\n" + documents["notes"])
        blocks.append(
            "Select the single label whose criteria best match the overall document. "
            "If the document does not clearly match any category, or is blank or illegible, "
            "choose \"%s\"." % catalog.UNKNOWN_LABEL
        )
        return "\n\n".join(blocks)

    blocks = [
        "Role: You are a Document AI expert specializing in %s. %s" % (domain, _written_in(languages)),
        "Task: Analyze the provided document and classify it into exactly one of the following "
        "categories:",
    ]
    if labels["items"]:
        blocks += _label_lines(labels["items"])
    elif documents and documents.get("description"):
        blocks.append(documents["description"])
    if documents and documents.get("notes"):
        blocks.append("Additional Rules:\n" + documents["notes"])
    blocks += [
        "Instructions:",
        "Select the label that best describes the overall document.",
        "If the document does not clearly match any of the categories above, or is illegible, "
        "use the label \"%s\"." % catalog.UNKNOWN_LABEL,
        "Provide your answer strictly in the requested JSON format.",
    ]
    return "\n\n".join(blocks)


def build_splitting_prompt(labels: Dict[str, Any], languages: List[str],
                           documents: Optional[Dict[str, Any]] = None) -> str:
    domain = labels.get("domain") or (documents or {}).get("context") or "document classification"
    category_block = (
        "\n".join(_label_lines(labels["items"], "- "))
        if labels["items"]
        else (documents or {}).get("description", "")
    )
    blocks = [
        "Role: You are an expert Document AI specialist for %s. %s" % (domain, _written_in(languages)),
        "Task: Analyze the provided multi-page document bundle. Your mission is to split the "
        "bundle by classifying every single page into one of the following categories:\n"
        + category_block,
        "Instructions:",
        "Examine each page independently.\n"
        "If a document spans multiple pages, classify each page as that document type.\n"
        "Do not skip any pages.\n"
        "If a page is blank or unrecognizable, classify it as \"%s\"." % catalog.UNKNOWN_LABEL,
    ]
    if documents and documents.get("notes"):
        blocks.append("Additional Rules:\n" + documents["notes"])
    blocks.append(
        "Output Requirement: Return the classification for each page in the requested JSON "
        "format, mapping the page number to its corresponding type."
    )
    return "\n\n".join(blocks)
