"""Wizard answers: defaults, normalization and validation.

Answers are a plain JSON-serializable dict, so the same file drives the browser
wizard and the headless command line. They describe one microservice: its task,
its natural-language document brief (and consolidated extraction fields or
labels), its prompt and parameters, and its deployment. The Gemini API key is
never part of them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any, Dict, List, Optional

from . import catalog, presets

ANSWERS_VERSION = 2

# Wizard steps that collect answers, in order.
STEPS = ("task", "documents", "microservice", "deployment")

_PROJECT_RE = re.compile(r"^(?:[a-z0-9.-]+:)?[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_REGION_RE = re.compile(r"^[a-z]+-[a-z]+[0-9]+$")
_SERVICE_RE = re.compile(r"^[a-z][a-z0-9-]{0,47}[a-z0-9]$")
_FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
_EMAIL_RE = re.compile(r"^[^@\s:,]+@[^@\s:,]+\.[^@\s:,]+$")
_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
_MEMBER_TYPES = ("user", "group", "serviceAccount", "domain")


def empty_documents(task: str = "") -> Dict[str, Any]:
    return {
        "context": "",
        "description": "",
        "options": catalog.default_document_options(task) if task else [],
        "notes": "",
    }


def empty_extraction() -> Dict[str, Any]:
    return {"document_name": "", "issuer": "", "fields": []}


def empty_labels() -> Dict[str, Any]:
    return {"domain": "", "items": []}


def default_answers(account: Optional[str] = None, project: Optional[str] = None) -> Dict[str, Any]:
    """Answers the browser wizard starts from before a task is chosen."""
    return {
        "version": ANSWERS_VERSION,
        "task": "",
        "languages": ["English"],
        "documents": empty_documents(),
        "extraction": empty_extraction(),
        "labels": empty_labels(),
        # Empty values take the recommendation of the task. See normalize().
        "model": "",
        "thinking_level": "",
        # Empty means: prompt not consolidated or customized yet.
        "prompt": "",
        "prompt_source": "",
        "deployment": {
            "project_id": project or "",
            "region": "us-central1",
            "service_name": "",
            "access": "iap",
            "iap_members": ["user:" + account] if account else [],
            "gemini_auth": "adc",
            "gemini_location": "global",
            "max_instances": 2,
        },
    }


def merge_with_defaults(data: Dict[str, Any]) -> Dict[str, Any]:
    """Completes a hand-written answers file.

    A deployment value left out takes its default. The description of the
    documents is taken as written: nothing is filled in from an example.
    """
    merged = default_answers()
    for key, value in (data or {}).items():
        if key == "deployment" and isinstance(value, dict):
            merged[key].update(copy.deepcopy(value))
        else:
            merged[key] = copy.deepcopy(value)
    return normalize(merged)


def apply_preset(answers: Dict[str, Any], task: str, preset_key: str) -> None:
    """Fills Step 2 (and matching offline fallback fields/labels) from a preset."""
    answers["documents"] = presets.documents_preset(task, preset_key)
    if task == "extract":
        answers["extraction"] = presets.extraction_preset(preset_key)
    elif task in catalog.LABEL_TASKS:
        answers["labels"] = presets.label_preset(preset_key)


def set_task(answers: Dict[str, Any], task: str, classify_api: Optional[str] = None) -> None:
    """Selects the task of the microservice.

    A new task brings its own model, thinking level, prompt, Step 2 preset and
    suggested service name. A service name typed by the user is kept.
    """
    previous_api = catalog.model_api(answers.get("model", ""))
    changed = task != answers.get("task")
    if changed:
        answers["task"] = task
        answers["model"] = answers["thinking_level"] = answers["prompt"] = answers["prompt_source"] = ""
        answers["documents"] = empty_documents(task)
        deployment = answers.get("deployment") or {}
        if deployment.get("service_name") in catalog.SUGGESTED_SERVICE_NAMES:
            deployment["service_name"] = ""
    # The browser wizard starts from an example preset, never from a blank page.
    preset_key = presets.default_preset_key(task)
    docs = answers.get("documents") or {}
    has_content = bool(
        docs.get("description") or docs.get("context")
        or (task == "extract" and (answers.get("extraction") or {}).get("fields"))
        or (task in catalog.LABEL_TASKS and (answers.get("labels") or {}).get("items"))
    )
    if preset_key and (changed or not has_content):
        apply_preset(answers, task, preset_key)
    if task == "classify" and classify_api in (catalog.API_GENERATE_CONTENT, catalog.API_DECISIONS):
        if changed or not answers.get("model") or previous_api != classify_api:
            answers["prompt"] = ""
            answers["prompt_source"] = ""
            if classify_api == catalog.API_DECISIONS:
                answers["model"] = catalog.DECISIONS_MODEL_ID
                answers["thinking_level"] = catalog.THINKING_DEFAULT
            else:
                answers["model"] = ""
                answers["thinking_level"] = ""
    normalize(answers)


# --------------------------------------------------------------------------- #
# Normalization
# --------------------------------------------------------------------------- #

def split_list(text: str) -> List[str]:
    """Splits a comma- or line-separated list, dropping blanks and duplicates."""
    seen, items = set(), []
    for part in re.split(r"[,\n]", text or ""):
        item = part.strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            items.append(item)
    return items


def normalize_field_name(name: str) -> str:
    """Turns "Last name" into "last_name"."""
    cleaned = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    if cleaned and cleaned[0].isdigit():
        cleaned = "f_" + cleaned
    return cleaned[:64].rstrip("_")


def normalize_label_name(name: str) -> str:
    """Turns a free label string into a valid identifier such as "FormW4"."""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "", (name or "").strip())
    if cleaned and not cleaned[0].isalpha():
        cleaned = "L_" + cleaned
    return cleaned[:40]


def normalize_member(member: str) -> str:
    """Accepts a bare email address and returns an IAM member such as user:a@b.c."""
    member = (member or "").strip()
    if ":" not in member and "@" in member:
        return "user:" + member
    return member


def normalize_prompt(text: Any) -> str:
    """Unix line ends, no trailing spaces, no blank line at either end."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).strip()


def _words(value: Any) -> str:
    return " ".join(str(value or "").split())


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> List[Any]:
    """A list of entries. A single string is read as a comma-separated list."""
    if isinstance(value, str):
        return split_list(value)
    return list(value) if isinstance(value, (list, tuple)) else []


def normalize(answers: Dict[str, Any]) -> Dict[str, Any]:
    """Cleans user input in place and returns it. Never raises."""
    answers["version"] = ANSWERS_VERSION
    answers["task"] = str(answers.get("task") or "").strip().lower()
    task = catalog.get_task(answers["task"])
    answers["languages"] = split_list(",".join(str(x) for x in _items(answers.get("languages"))))

    docs = _dict(answers.get("documents"))
    allowed_options = set(catalog.document_option_keys(answers["task"]))
    raw_options = [str(x).strip() for x in _items(docs.get("options"))]
    seen_opts = set()
    options = []
    for opt in raw_options:
        if opt and opt not in seen_opts and (not allowed_options or opt in allowed_options):
            seen_opts.add(opt)
            options.append(opt)
    answers["documents"] = {
        "context": _words(docs.get("context")),
        "description": normalize_prompt(docs.get("description")),
        "options": options,
        "notes": normalize_prompt(docs.get("notes")),
    }

    extraction = _dict(answers.get("extraction"))
    fields = []
    for raw in _items(extraction.get("fields")):
        raw = _dict(raw)
        field = {
            "name": normalize_field_name(str(raw.get("name") or "")),
            "type": str(raw.get("type") or "text").strip(),
            "description": _words(raw.get("description")),
            "choices": split_list(",".join(str(c) for c in _items(raw.get("choices")))),
            "only_if": normalize_field_name(str(raw.get("only_if") or "")),
        }
        if field["type"] not in catalog.CHOICE_FIELD_TYPES:
            field["choices"] = []
        if field["name"] or field["description"]:
            fields.append(field)
    answers["extraction"] = {
        "document_name": _words(extraction.get("document_name")),
        "issuer": _words(extraction.get("issuer")),
        "fields": fields,
    }

    labels = _dict(answers.get("labels"))
    items = []
    for raw in _items(labels.get("items")):
        raw = _dict(raw)
        item = {"name": str(raw.get("name") or "").strip(),
                "description": _words(raw.get("description"))}
        if item["name"] or item["description"]:
            items.append(item)
    answers["labels"] = {"domain": _words(labels.get("domain")), "items": items}

    # The microservice definition. Empty values take the recommendation of the task.
    model = str(answers.get("model") or "").strip()
    level = str(answers.get("thinking_level") or "").strip()
    if task:
        model = model or task.default_model
        default_level = (catalog.THINKING_DEFAULT
                         if catalog.is_decisions_model(model)
                         else task.default_thinking_level)
        level = level or default_level
    answers["model"] = model
    answers["thinking_level"] = (catalog.THINKING_DEFAULT
                                 if level.lower() == catalog.THINKING_DEFAULT else level.upper())
    answers["prompt"] = normalize_prompt(answers.get("prompt"))
    source = str(answers.get("prompt_source") or "").strip().lower()
    answers["prompt_source"] = source if (answers["prompt"] and source in ("gemini", "edited")) else ""

    deployment = _dict(answers.get("deployment"))
    members = deployment.get("iap_members") or []
    if isinstance(members, str):
        members = re.split(r"[,\s]+", members)
    try:
        max_instances = int(deployment.get("max_instances") or 0)
    except (TypeError, ValueError):
        max_instances = 0
    service_name = str(deployment.get("service_name") or "").strip().lower()
    answers["deployment"] = {
        "project_id": str(deployment.get("project_id") or "").strip(),
        "region": str(deployment.get("region") or "").strip().lower(),
        "service_name": service_name or (task.service_name if task else ""),
        "access": str(deployment.get("access") or "").strip(),
        "iap_members": split_list(",".join(normalize_member(str(m)) for m in _items(members))),
        "gemini_auth": str(deployment.get("gemini_auth") or "").strip(),
        "gemini_location": str(deployment.get("gemini_location") or "").strip().lower(),
        "max_instances": max_instances,
    }
    if answers["deployment"]["gemini_auth"] == "api_key":
        # With an API key the service calls the global endpoint.
        answers["deployment"]["gemini_location"] = "global"
    return answers


def documents_fingerprint(answers: Dict[str, Any]) -> str:
    """Stable digest of the Step 1 + Step 2 inputs that drive prompt consolidation."""
    api = (catalog.model_api(answers.get("model", ""))
           if answers.get("task") == "classify" else catalog.API_GENERATE_CONTENT)
    payload = {
        "task": answers.get("task", ""),
        "api": api,
        "languages": answers.get("languages", []),
        "documents": answers.get("documents", {}),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def needs_synthesis(answers: Dict[str, Any]) -> bool:
    """True when natural-language document inputs have not yet been consolidated."""
    task = answers.get("task")
    docs = answers.get("documents") or {}
    has_nl = bool(docs.get("description") or docs.get("context") or docs.get("notes"))
    if not has_nl:
        return False
    if task == "extract" and not (answers.get("extraction") or {}).get("fields"):
        return True
    if task in catalog.LABEL_TASKS and not (answers.get("labels") or {}).get("items"):
        return True
    return not answers.get("prompt")


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def _valid_member(member: str) -> bool:
    kind, _, value = member.partition(":")
    if kind not in _MEMBER_TYPES or not value:
        return False
    if kind == "domain":
        return bool(_DOMAIN_RE.match(value))
    return bool(_EMAIL_RE.match(value))


def _validate_task(answers: Dict[str, Any]) -> List[str]:
    if answers["task"] not in catalog.TASK_KEYS:
        return ["Choose the type of document analysis: %s." % ", ".join(
            "%s (%s)" % (task.title, task.key) for task in catalog.TASKS)]
    return []


def _validate_extraction_structure(extraction: Dict[str, Any]) -> List[str]:
    errors = []
    if not extraction["document_name"]:
        errors.append("Enter the name of the document.")
    fields = extraction["fields"]
    if not fields:
        errors.append("Add at least one field to extract.")
    names = [f["name"] for f in fields]
    checkboxes = {f["name"] for f in fields if f["type"] == "checkbox"}
    for index, field in enumerate(fields, start=1):
        where = "Field %d" % index + (" (%s)" % field["name"] if field["name"] else "")
        if not _FIELD_RE.match(field["name"]):
            errors.append("%s: the name must start with a letter and use only lowercase "
                          "letters, digits and underscores." % where)
        elif names.count(field["name"]) > 1:
            errors.append("%s: this name is used more than once." % where)
        if field["type"] not in catalog.FIELD_TYPE_KEYS:
            errors.append("%s: choose a field type." % where)
        if not field["description"]:
            errors.append("%s: describe what to extract." % where)
        if field["type"] in catalog.CHOICE_FIELD_TYPES and len(field["choices"]) < 2:
            errors.append("%s: list at least two allowed values, separated by commas." % where)
        if field["only_if"]:
            if field["only_if"] == field["name"]:
                errors.append("%s: a field cannot depend on itself." % where)
            elif field["only_if"] not in checkboxes:
                errors.append("%s: \"only if\" must name a checkbox field of this form." % where)
    return errors


def _validate_labels_structure(labels: Dict[str, Any]) -> List[str]:
    errors = []
    items = labels["items"]
    if not items:
        errors.append("Add at least one document label.")
    names = [item["name"].lower() for item in items]
    for index, item in enumerate(items, start=1):
        where = "Label %d" % index + (" (%s)" % item["name"] if item["name"] else "")
        if not _LABEL_RE.match(item["name"]):
            errors.append("%s: the name must start with a letter and use only letters, "
                          "digits, hyphens and underscores (40 characters at most)." % where)
        elif item["name"].lower() == catalog.UNKNOWN_LABEL.lower():
            errors.append("%s: \"%s\" is reserved. The service adds it automatically."
                          % (where, catalog.UNKNOWN_LABEL))
        elif names.count(item["name"].lower()) > 1:
            errors.append("%s: this name is used more than once." % where)
        if not item["description"]:
            errors.append("%s: describe how to recognize this document." % where)
    return errors


def _validate_documents(answers: Dict[str, Any]) -> List[str]:
    """Validates Step 2. Accepts either natural-language descriptions or structured fields/labels."""
    errors = []
    if not answers["languages"]:
        errors.append("Enter at least one document language.")

    docs = answers["documents"]
    has_description = bool(docs.get("description"))

    if answers["task"] == "extract":
        extraction = answers["extraction"]
        if not has_description:
            errors.extend(_validate_extraction_structure(extraction))

    if answers["task"] in catalog.LABEL_TASKS:
        labels = answers["labels"]
        if not has_description:
            errors.extend(_validate_labels_structure(labels))
    return errors


def _validate_microservice(answers: Dict[str, Any]) -> List[str]:
    if answers["task"] not in catalog.TASK_KEYS:
        return []  # The model and the thinking level come with the task.
    errors = []
    task_key = answers["task"]
    model = catalog.get_model(answers["model"])
    allowed_models = catalog.models_for_task(task_key)
    if model is None:
        errors.append("Choose a Gemini model: %s."
                      % ", ".join(m.model_id for m in allowed_models))
    elif model.tasks is not None and task_key not in model.tasks:
        allowed_titles = ", ".join(
            catalog.get_task(k).title.lower() for k in model.tasks if catalog.get_task(k))
        errors.append("%s is only available for %s." % (model.name, allowed_titles))

    level = answers["thinking_level"]
    if model and not model.thinking_levels:
        if level != catalog.THINKING_DEFAULT:
            errors.append("%s does not support thinking levels. Leave thinking_level at %s."
                          % (model.name, catalog.THINKING_DEFAULT))
    elif level != catalog.THINKING_DEFAULT and level not in catalog.THINKING_LEVELS:
        errors.append("Choose a thinking level: %s, or %s."
                      % (", ".join(catalog.THINKING_LEVELS), catalog.THINKING_DEFAULT))
    elif model and level != catalog.THINKING_DEFAULT and level not in model.thinking_levels:
        errors.append("%s does not support the thinking level %s. Choose %s."
                      % (model.name, level, ", ".join(model.thinking_levels)))

    # Structured output tasks need a consolidated schema before deployment.
    if task_key == "extract":
        if not answers["extraction"]["fields"]:
            errors.append("No extraction schema has been built yet. Authenticate ADC "
                          "(`gcloud auth application-default login`) and regenerate with "
                          "Gemini Neon, or start from a preset in step 2.")
        else:
            errors.extend(_validate_extraction_structure(answers["extraction"]))
    elif task_key in catalog.LABEL_TASKS:
        if not answers["labels"]["items"]:
            errors.append("No label schema has been built yet. Authenticate ADC "
                          "(`gcloud auth application-default login`) and regenerate with "
                          "Gemini Neon, or start from a preset in step 2.")
        else:
            errors.extend(_validate_labels_structure(answers["labels"]))
            if (model and catalog.is_decisions_model(model.model_id)
                    and len(answers["labels"]["items"]) > catalog.DECISIONS_MAX_LABELS):
                errors.append("%s supports at most %d custom labels (%s is added automatically, "
                              "up to 255 options total)."
                              % (model.name, catalog.DECISIONS_MAX_LABELS, catalog.UNKNOWN_LABEL))
    return errors


def _validate_deployment(answers: Dict[str, Any]) -> List[str]:
    errors = []
    dep = answers["deployment"]
    model = catalog.get_model(answers.get("model", ""))
    if not _PROJECT_RE.match(dep["project_id"]):
        errors.append("Enter a valid Google Cloud project ID (the ID, not the display name).")
    if not _REGION_RE.match(dep["region"]):
        errors.append("Enter a Cloud Run region, for example us-central1 or europe-west1.")
    if not _SERVICE_RE.match(dep["service_name"]):
        errors.append("The service name must be 2 to 49 characters: lowercase letters, digits "
                      "and hyphens, starting with a letter.")
    if dep["access"] not in catalog.ACCESS_MODES:
        errors.append("Choose who can reach the service: open, or protected by IAP.")
    if dep["access"] == "iap":
        if not dep["iap_members"]:
            errors.append("IAP: enter at least one user or group allowed to use the service.")
        for member in dep["iap_members"]:
            if not _valid_member(member):
                errors.append("IAP: \"%s\" is not valid. Use an email address, or a prefix such "
                              "as group:team@example.com or domain:example.com." % member)
    if dep["gemini_auth"] not in catalog.GEMINI_AUTH_MODES:
        errors.append("Choose how the service authenticates to Gemini: ADC or an API key.")
    elif model and not model.supports_api_key and dep["gemini_auth"] == "api_key":
        errors.append("%s requires Application Default Credentials (ADC), not an API key."
                      % model.name)
    if dep["gemini_location"] not in catalog.GEMINI_LOCATION_KEYS:
        errors.append("Choose where Gemini processes requests: global, us or eu.")
    elif (model and dep["gemini_auth"] == "adc"
          and dep["gemini_location"] not in model.locations):
        errors.append("%s is not available in the %s location. Choose %s."
                      % (model.name, dep["gemini_location"], ", ".join(model.locations)))
    if not 1 <= dep["max_instances"] <= 100:
        errors.append("Maximum instances must be between 1 and 100.")
    return errors


_VALIDATORS = {
    "task": _validate_task,
    "documents": _validate_documents,
    "microservice": _validate_microservice,
    "deployment": _validate_deployment,
}


def validate_step(answers: Dict[str, Any], step: str) -> List[str]:
    return _VALIDATORS[step](answers)


def validate(answers: Dict[str, Any]) -> List[str]:
    """Returns every problem found. An empty list means the answers are deployable."""
    errors: List[str] = []
    for step in STEPS:
        errors.extend(validate_step(answers, step))
    # Avoid repeating extraction/label errors when both documents and microservice report them.
    return list(dict.fromkeys(errors))


def first_incomplete_step(answers: Dict[str, Any], before: str) -> Optional[str]:
    """The first step, among those that come before `before`, that still has a problem."""
    for step in STEPS[:STEPS.index(before)]:
        if validate_step(answers, step):
            return step
    return None


# --------------------------------------------------------------------------- #
# Names derived from the answers
# --------------------------------------------------------------------------- #

def service_account_id(answers: Dict[str, Any]) -> str:
    """Runtime identity of the service. Service account IDs hold 30 characters at most."""
    return answers["deployment"]["service_name"][:26].rstrip("-") + "-run"


def service_account_email(answers: Dict[str, Any]) -> str:
    project = answers["deployment"]["project_id"]
    if ":" in project:  # Domain-scoped project: example.com:my-project.
        domain, _, name = project.partition(":")
        project = "%s.%s" % (name, domain)
    return "%s@%s.iam.gserviceaccount.com" % (service_account_id(answers), project)


def secret_name(answers: Dict[str, Any]) -> str:
    return answers["deployment"]["service_name"] + "-gemini-api-key"
