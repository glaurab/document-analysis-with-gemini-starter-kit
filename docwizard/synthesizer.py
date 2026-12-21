"""Consolidates natural-language Step 2 answers using Gemini Neon via local ADC.

After the user describes their documents in Step 2 (using guiding options and
free-form natural language), this module calls Gemini Neon through local
Application Default Credentials (ADC) to produce:
  - a tailored, editable prompt inspired by the proven reference templates, and
  - for structured tasks (extract, classify, split), the normalized extraction
    fields or classification/splitting labels used to compile parameters.json.

When the Google Gen AI SDK (`google-genai`) is installed locally, it uses the
official SDK (`genai.Client(enterprise=True, ...)`). Otherwise it falls back to
the Agent Platform REST endpoint using `gcloud auth application-default
print-access-token`, keeping the wizard usable with the Python standard library
alone. If ADC or network access is unavailable, it degrades cleanly to the local
deterministic template and surfaces an actionable warning.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from . import answers as answers_mod
from . import catalog, gcloud, presets, prompts

LOCATION = "global"
REST_ENDPOINT = (
    "https://aiplatform.googleapis.com/v1/projects/{project}/locations/{location}"
    "/publishers/google/models/{model}:generateContent"
)


class SynthesisError(RuntimeError):
    """Raised when the local ADC call to Gemini Neon fails or returns unusable JSON."""


@dataclass(frozen=True)
class SynthesisResult:
    used_gemini: bool
    model: str
    prompt: str
    warning: str = ""


# --------------------------------------------------------------------------- #
# Project resolution
# --------------------------------------------------------------------------- #

def resolve_project(answers: Dict[str, Any]) -> Optional[str]:
    """Finds the Google Cloud project to bill for local ADC synthesis."""
    dep_project = str((answers.get("deployment") or {}).get("project_id") or "").strip()
    if dep_project and dep_project != "your-project-id":
        return dep_project
    env_project = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
    if env_project:
        return env_project
    return gcloud.adc_quota_project() or gcloud.default_project()


# --------------------------------------------------------------------------- #
# Reference examples and meta-prompts
# --------------------------------------------------------------------------- #

def reference_example(task: str, api: str = catalog.API_GENERATE_CONTENT) -> str:
    """Returns a proven reference prompt for the task, inspired by the source examples."""
    if task == "ocr":
        return prompts.build_ocr_prompt(["English", "French"])
    if task == "extract":
        return prompts.build_extraction_prompt(
            presets.extraction_preset(presets.DEFAULT_EXTRACTION_PRESET), ["English"])
    if task == "classify":
        return prompts.build_classification_prompt(
            presets.label_preset(presets.DEFAULT_LABEL_PRESET), ["English"], api=api)
    if task == "split":
        return prompts.build_splitting_prompt(
            presets.label_preset(presets.DEFAULT_LABEL_PRESET), ["English"])
    raise KeyError(task)


def meta_schema(task: str, api: str = catalog.API_GENERATE_CONTENT) -> Dict[str, Any]:
    """Structured output schema that Gemini Neon must return for each task."""
    if task == "ocr":
        return {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "The complete, ready-to-deploy OCR prompt.",
                },
            },
            "required": ["prompt"],
            "propertyOrdering": ["prompt"],
        }
    if task == "extract":
        return {
            "type": "object",
            "properties": {
                "document_name": {
                    "type": "string",
                    "description": "Short descriptive name of the document type.",
                },
                "issuer": {
                    "type": "string",
                    "description": "Issuing organization, or empty string if not applicable.",
                },
                "fields": {
                    "type": "array",
                    "description": "Ordered list of fields to extract.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": "Lowercase snake_case field identifier starting with a letter.",
                            },
                            "type": {
                                "type": "string",
                                "enum": list(catalog.FIELD_TYPE_KEYS),
                                "description": "Field value type.",
                            },
                            "description": {
                                "type": "string",
                                "description": "Clear extraction instruction for this field.",
                            },
                            "choices": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Allowed values when type is choice or multi_choice; empty otherwise.",
                            },
                            "only_if": {
                                "type": "string",
                                "description": "Name of a checkbox field that must be true to extract this field, or empty string.",
                            },
                        },
                        "required": ["name", "type", "description", "choices", "only_if"],
                        "propertyOrdering": ["name", "type", "description", "choices", "only_if"],
                    },
                },
                "prompt": {
                    "type": "string",
                    "description": "The complete, ready-to-deploy entity extraction prompt matching every field name above.",
                },
            },
            "required": ["document_name", "issuer", "fields", "prompt"],
            "propertyOrdering": ["document_name", "issuer", "fields", "prompt"],
        }
    if task == "classify" and api == catalog.API_DECISIONS:
        return {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "description": "Short phrase describing the document family.",
                },
                "items": {
                    "type": "array",
                    "description": "Mutually exclusive choice options for the Decisions API (excluding Unknown, which the service adds automatically).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": "Identifier starting with a letter (letters, digits, hyphens or underscores, max 40 chars). Never use Unknown.",
                            },
                            "description": {
                                "type": "string",
                                "description": "Detailed, mutually exclusive Decisions API choice criterion describing the visual and textual cues that identify this document type.",
                            },
                        },
                        "required": ["name", "description"],
                        "propertyOrdering": ["name", "description"],
                    },
                },
                "prompt": {
                    "type": "string",
                    "description": "Concise decision instructions (1 to 3 short sentences) passed as the Decisions API choice question's instructions field (expected languages, multi-page or tie-breaking rules, and fallback to Unknown). Do NOT list categories here or ask for JSON output.",
                },
            },
            "required": ["domain", "items", "prompt"],
            "propertyOrdering": ["domain", "items", "prompt"],
        }
    return {
        "type": "object",
        "properties": {
            "domain": {
                "type": "string",
                "description": "Short phrase describing the document family.",
            },
            "items": {
                "type": "array",
                "description": "Document categories to recognize (excluding Unknown, which the service adds automatically).",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Identifier starting with a letter (letters, digits, hyphens or underscores, max 40 chars). Never use Unknown.",
                        },
                        "description": {
                            "type": "string",
                            "description": "Visual and content cues that identify this category.",
                        },
                    },
                    "required": ["name", "description"],
                    "propertyOrdering": ["name", "description"],
                },
            },
            "prompt": {
                "type": "string",
                "description": "The complete, ready-to-deploy classification or splitting prompt matching every label above.",
            },
        },
        "required": ["domain", "items", "prompt"],
        "propertyOrdering": ["domain", "items", "prompt"],
    }


def build_meta_prompt(answers: Dict[str, Any]) -> str:
    """Instructions sent to Gemini Neon to consolidate the user's Step 2 inputs."""
    task = answers["task"]
    docs = answers.get("documents") or {}
    option_labels = dict(catalog.DOCUMENT_OPTIONS.get(task, ()))
    chosen_options = [option_labels[k] for k in docs.get("options", []) if k in option_labels]
    has_rtl = any(lang.strip().lower() in catalog.RTL_LANGUAGES for lang in answers.get("languages", []))

    user_brief = {
        "task": task,
        "languages": answers.get("languages", []),
        "right_to_left_languages_present": has_rtl,
        "document_context": docs.get("context", ""),
        "selected_options": chosen_options,
        "natural_language_description": docs.get("description", ""),
        "additional_rules_or_edge_cases": docs.get("notes", ""),
    }

    api = catalog.model_api(answers.get("model", "")) if task == "classify" else catalog.API_GENERATE_CONTENT
    if task == "ocr":
        task_rules = (
            "- Produce a clear, self-contained OCR prompt inspired by the reference example below.\n"
            "- Keep the proven structure: System Persona, Core Objective, numbered Rules of Extraction "
            "(layout/structure, disambiguation, strict accuracy with [illegible] and [guess?], "
            "language/script handling, extraneous artifacts), and strict Markdown-only Output format.\n"
            "- Reflect every user language, selected option, document context, and special instruction.\n"
            "- If right_to_left_languages_present is true, include the logical-order right-to-left rule."
        )
    elif task == "extract":
        task_rules = (
            "- Extract a clean, ordered list of `fields` from the user's natural-language description.\n"
            "- Every field `name` MUST be lowercase snake_case matching `^[a-z][a-z0-9_]{0,63}$`, unique.\n"
            "- Choose the most accurate `type` from: text, number, date, checkbox, choice, multi_choice.\n"
            "- For `choice` or `multi_choice`, provide at least 2 concrete values in `choices`; "
            "for all other types, set `choices` to `[]`.\n"
            "- When the user states a conditional rule (e.g. extract X only if Y is signed/checked), "
            "make Y a `checkbox` field and set X's `only_if` to Y's exact `name`; otherwise set `only_if` to `\"\"`.\n"
            "- Produce a ready-to-deploy `prompt` inspired by the reference example below: Role, Task, "
            "Instructions (document analysis, handwriting/verbatim/leading zeros if relevant, checkbox & "
            "conditional rules), Fields to Extract (listing EVERY field with its EXACT `name` and rule), "
            "and strict raw JSON / null-when-missing Output instructions."
        )
    elif task == "classify" and api == catalog.API_DECISIONS:
        task_rules = (
            "- Derive a clean list of `items` (document categories) from the user's description.\n"
            "- Every label `name` MUST match `^[A-Za-z][A-Za-z0-9_-]{0,39}$` and be unique. "
            "Do NOT include \"Unknown\" in `items` (the microservice adds \"Unknown\" automatically).\n"
            "- The target microservice calls `client.decisions.create(...)` via the Decisions API "
            "(gemini-decision-2), which scores a single `choice` question with zero output tokens: "
            "each item's `description` becomes an option criterion in `criteria`, and `prompt` "
            "becomes the question's concise `instructions` field.\n"
            "- Put rich, mutually exclusive visual and textual recognition cues in each item's "
            "`description` (`criteria`).\n"
            "- Keep `prompt` (`instructions`) to 1 to 3 concise sentences inspired by the reference "
            "example below (document domain, expected languages, multi-page or tie-breaking rules, "
            "and fallback to \"Unknown\"), with NO Role/Persona preamble, NO repeated category list, "
            "and without asking for JSON output."
        )
    elif task == "classify":
        task_rules = (
            "- Derive a clean list of `items` (document categories) from the user's description.\n"
            "- Every label `name` MUST match `^[A-Za-z][A-Za-z0-9_-]{0,39}$` and be unique. "
            "Do NOT include \"Unknown\" in `items` (the microservice adds \"Unknown\" automatically).\n"
            "- Produce a ready-to-deploy `prompt` inspired by the reference example below: Role, Task, "
            "exact category names and recognition criteria, Instructions (including fallback to \"Unknown\"), "
            "and strict JSON output requirement."
        )
    else:  # split
        task_rules = (
            "- Derive a clean list of `items` (page/document categories) from the user's description.\n"
            "- Every label `name` MUST match `^[A-Za-z][A-Za-z0-9_-]{0,39}$` and be unique. "
            "Do NOT include \"Unknown\" in `items` (the microservice adds \"Unknown\" automatically).\n"
            "- Produce a ready-to-deploy `prompt` inspired by the reference example below: Role, Task "
            "(classify every single page of a multi-page bundle), exact category names and cues, "
            "Instructions (examine each page independently, multi-page documents repeat the label on "
            "every page, do not skip pages, blank/unrecognizable pages -> \"Unknown\"), and JSON output."
        )

    if task == "classify" and api == catalog.API_DECISIONS:
        intro = (
            "You are an expert configuring a Gemini Decisions API classification microservice.\n"
            "Consolidate the user's natural-language answers into concise `choice` question "
            "instructions (`prompt`) and rich, mutually exclusive category criteria (`items`). "
            "Write them in clear English (preserving domain terms or label names the user specified), "
            "even if the user wrote their brief in another language. Format `prompt` cleanly with "
            "short paragraphs (\\n\\n).\n\n"
        )
        ref_heading = "Reference `instructions` example (keep it concise, like this):"
    else:
        intro = (
            "You are an expert prompt engineer configuring a Gemini document-processing microservice.\n"
            "Consolidate the user's natural-language answers into a clean, tailored microservice prompt "
            "(and structured schema definition when required). Write the resulting prompt in clear English "
            "(preserving domain terms or field/label names the user specified), even if the user wrote "
            "their brief in another language. Format the prompt with blank lines (\\n\\n) between sections "
            "and a newline (\\n) before each numbered rule or bullet item — never flatten it into a single "
            "paragraph.\n\n"
        )
        ref_heading = (
            "Reference prompt example (preserve this level of rigor and structure, adapting it to the "
            "user's documents):"
        )

    return (
        intro
        + "Requirements for this task:\n"
        "%s\n\n"
        "%s\n"
        "---\n%s\n---\n\n"
        "User answers from Step 2:\n%s\n"
        % (task_rules, ref_heading, reference_example(task, api=api),
           json.dumps(user_brief, indent=2, ensure_ascii=False))
    )


# --------------------------------------------------------------------------- #
# ADC transport: Google Gen AI SDK primary, stdlib REST fallback
# --------------------------------------------------------------------------- #

def _call_with_sdk(meta_prompt: str, response_schema: Dict[str, Any], project_id: str) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(enterprise=True, project=project_id, location=LOCATION)
    response = client.models.generate_content(
        model=catalog.SYNTHESIZER_MODEL,
        contents=meta_prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=response_schema,
            thinking_config=types.ThinkingConfig(thinking_level=catalog.SYNTHESIZER_THINKING_LEVEL),
        ),
    )
    if not response.text:
        raise SynthesisError("Gemini Neon returned an empty response.")
    return response.text


def _rest_schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Converts lowercase JSON Schema types to Agent Platform REST Schema uppercase types."""
    out: Dict[str, Any] = {}
    for key, value in schema.items():
        if key == "type" and isinstance(value, str):
            out[key] = value.upper()
        elif key == "properties" and isinstance(value, dict):
            out[key] = {k: _rest_schema(v) for k, v in value.items()}
        elif key == "items" and isinstance(value, dict):
            out[key] = _rest_schema(value)
        else:
            out[key] = value
    return out


def _call_with_rest(meta_prompt: str, response_schema: Dict[str, Any], project_id: str) -> str:
    token, err = gcloud.adc_access_token()
    if not token:
        raise SynthesisError(
            "Local Application Default Credentials are not ready (%s). "
            "Run `gcloud auth application-default login`." % err
        )
    url = REST_ENDPOINT.format(project=project_id, location=LOCATION, model=catalog.SYNTHESIZER_MODEL)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": meta_prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": _rest_schema(response_schema),
            "thinkingConfig": {"thinkingLevel": catalog.SYNTHESIZER_THINKING_LEVEL},
        },
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "x-goog-user-project": project_id,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raw_detail = error.read().decode("utf-8", "replace")
        detail = raw_detail[:400]
        try:
            err_json = json.loads(raw_detail)
            msg = (err_json.get("error") or {}).get("message")
            if isinstance(msg, str) and msg.strip():
                detail = msg.strip()[:400]
        except ValueError:
            pass
        raise SynthesisError("Gemini Neon returned HTTP %d: %s" % (error.code, detail)) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise SynthesisError("Could not reach Gemini Neon: %s" % error) from error

    candidates = body.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    text = "".join(str(part.get("text") or "") for part in parts if not part.get("thought"))
    if not text.strip():
        raise SynthesisError("Gemini Neon returned an empty response.")
    return text


def call_gemini_neon(meta_prompt: str, response_schema: Dict[str, Any], project_id: str) -> str:
    """Calls Gemini Neon via local ADC using google-genai when installed, else stdlib REST."""
    try:
        import google.genai  # noqa: F401
    except ImportError:
        return _call_with_rest(meta_prompt, response_schema, project_id)
    try:
        return _call_with_sdk(meta_prompt, response_schema, project_id)
    except SynthesisError:
        raise
    except Exception as error:
        raise SynthesisError(str(error)) from error


# --------------------------------------------------------------------------- #
# Post-processing / sanitization of Gemini's consolidated output
# --------------------------------------------------------------------------- #

def _sanitize_extraction(data: Dict[str, Any], fallback_name: str) -> Dict[str, Any]:
    raw_fields = data.get("fields") if isinstance(data.get("fields"), list) else []
    seen: set[str] = set()
    fields: List[Dict[str, Any]] = []
    for raw in raw_fields:
        if not isinstance(raw, dict):
            continue
        base = answers_mod.normalize_field_name(str(raw.get("name") or ""))
        if not base or not base[0].isalpha():
            continue
        name = base
        suffix = 2
        while name in seen:
            name = "%s_%d" % (base[:58], suffix)
            suffix += 1
        seen.add(name)

        kind = str(raw.get("type") or "text").strip()
        if kind not in catalog.FIELD_TYPE_KEYS:
            kind = "text"
        choices = answers_mod.split_list(
            ",".join(str(c) for c in (raw.get("choices") or []))) if kind in catalog.CHOICE_FIELD_TYPES else []
        if kind in catalog.CHOICE_FIELD_TYPES and len(choices) < 2:
            kind, choices = "text", []
        description = " ".join(str(raw.get("description") or "").split()) or name.replace("_", " ")
        only_if = answers_mod.normalize_field_name(str(raw.get("only_if") or ""))
        fields.append({
            "name": name,
            "type": kind,
            "description": description,
            "choices": choices,
            "only_if": only_if,
        })

    checkboxes = {f["name"] for f in fields if f["type"] == "checkbox"}
    for field in fields:
        if field["only_if"] and (field["only_if"] == field["name"] or field["only_if"] not in checkboxes):
            field["only_if"] = ""

    doc_name = " ".join(str(data.get("document_name") or "").split()) or fallback_name or "Document"
    issuer = " ".join(str(data.get("issuer") or "").split())
    return {"document_name": doc_name, "issuer": issuer, "fields": fields}


def _sanitize_labels(data: Dict[str, Any], fallback_domain: str) -> Dict[str, Any]:
    raw_items = data.get("items") if isinstance(data.get("items"), list) else []
    seen: set[str] = set()
    items: List[Dict[str, str]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        name = answers_mod.normalize_label_name(str(raw.get("name") or ""))
        if not name or name.lower() == catalog.UNKNOWN_LABEL.lower() or name.lower() in seen:
            continue
        seen.add(name.lower())
        description = " ".join(str(raw.get("description") or "").split()) or name
        items.append({"name": name, "description": description})
    domain = " ".join(str(data.get("domain") or "").split()) or fallback_domain
    return {"domain": domain, "items": items}


# --------------------------------------------------------------------------- #
# Public entrypoint
# --------------------------------------------------------------------------- #

def _fallback_result(answers: Dict[str, Any], prefix: str, suffix: str) -> SynthesisResult:
    if answers.get("prompt_source") == "edited" and answers.get("prompt"):
        return SynthesisResult(
            used_gemini=False,
            model=catalog.SYNTHESIZER_MODEL,
            prompt=answers["prompt"],
            warning="%s Keeping your edited prompt. %s" % (prefix, suffix),
        )
    answers["prompt"] = ""
    answers["prompt_source"] = ""
    fallback = answers_mod.normalize_prompt(prompts.build_prompt(answers))
    return SynthesisResult(
        used_gemini=False,
        model=catalog.SYNTHESIZER_MODEL,
        prompt=fallback,
        warning="%s Showing the built-in template instead. %s" % (prefix, suffix),
    )


def consolidate(
    answers: Dict[str, Any],
    project_id: Optional[str] = None,
    caller: Optional[Callable[[str, Dict[str, Any], str], str]] = None,
) -> SynthesisResult:
    """Consolidates Step 2 answers into a tailored prompt (and schema fields/labels).

    Updates `answers` in place. When ADC or Gemini Neon is unavailable, falls
    back cleanly to the deterministic template builder and returns a warning.
    """
    task = answers["task"]
    api = catalog.model_api(answers.get("model", "")) if task == "classify" else catalog.API_GENERATE_CONTENT
    project = project_id or resolve_project(answers)
    call_fn = caller or call_gemini_neon

    if not project:
        return _fallback_result(
            answers,
            "No Google Cloud project was found for local ADC synthesis (gcloud may not be "
            "authenticated or configured yet).",
            "Run `gcloud auth login`, `gcloud auth application-default login`, and "
            "`gcloud config set project PROJECT_ID` (or enter a Project ID below), then click "
            "Regenerate with Gemini Neon.",
        )

    try:
        raw_text = call_fn(build_meta_prompt(answers), meta_schema(task, api=api), project)
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            raise SynthesisError("Expected a JSON object from Gemini Neon.")
        prompt = answers_mod.normalize_prompt(data.get("prompt"))
        if not prompt:
            raise SynthesisError("Gemini Neon returned an empty prompt.")

        docs = answers.get("documents") or {}
        if task == "extract":
            extraction = _sanitize_extraction(data, docs.get("context", ""))
            if not extraction["fields"]:
                raise SynthesisError("Gemini Neon returned no valid extraction fields.")
            answers["extraction"] = extraction
        elif task in catalog.LABEL_TASKS:
            labels = _sanitize_labels(data, docs.get("context", ""))
            if not labels["items"]:
                raise SynthesisError("Gemini Neon returned no valid document labels.")
            answers["labels"] = labels

        answers["prompt"] = prompt
        answers["prompt_source"] = "gemini"
        answers_mod.normalize(answers)
        return SynthesisResult(used_gemini=True, model=catalog.SYNTHESIZER_MODEL, prompt=answers["prompt"])
    except Exception as error:
        return _fallback_result(
            answers,
            "Could not consolidate with Gemini Neon via ADC (%s)." % error,
            "Tried project \"%s\". Enter a Google Cloud project ID with the Vertex AI / Agent "
            "Platform API enabled below (or run `gcloud config set project PROJECT_ID` and "
            "`gcloud auth application-default login`), then click Regenerate with Gemini Neon."
            % project,
        )
