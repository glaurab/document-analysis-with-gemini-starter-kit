"""Reads the wizard's HTML forms into the answers dict."""

from __future__ import annotations

from typing import Any, Dict, Optional
from urllib.parse import parse_qs

from . import answers as answers_mod
from . import catalog, generator, presets

# A POST larger than this is refused. The forms are a few kilobytes at most.
MAX_FORM_BYTES = 1_000_000


class Form:
    """A submitted application/x-www-form-urlencoded form."""

    def __init__(self, body: bytes) -> None:
        self._data = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)

    def get(self, name: str, default: str = "") -> str:
        values = self._data.get(name)
        return values[-1] if values else default

    def getlist(self, name: str) -> list[str]:
        return list(self._data.get(name, []))

    def has(self, name: str) -> bool:
        return name in self._data


def apply_task(answers: Dict[str, Any], form: Form) -> None:
    classify_api = form.get("classify_api") if form.has("classify_api") else None
    answers_mod.set_task(answers, form.get("task"), classify_api=classify_api)


def apply_documents(answers: Dict[str, Any], form: Form) -> None:
    """Reads Step 2: languages, guiding checkboxes and natural-language document brief."""
    answers["languages"] = form.getlist("languages") + answers_mod.split_list(form.get("other_languages"))
    answers["documents"] = {
        "context": form.get("doc_context"),
        "description": form.get("doc_description"),
        "options": form.getlist("doc_options"),
        "notes": form.get("doc_notes"),
    }
    answers_mod.normalize(answers)


def apply_documents_action(answers: Dict[str, Any], action: str) -> Optional[str]:
    """Preset and clear buttons on Step 2. Returns the anchor to scroll to, or None."""
    task = answers.get("task", "")
    name, _, argument = action.partition(":")
    if name == "preset" and argument in presets.presets_for_task(task):
        answers_mod.apply_preset(answers, task, argument)
        answers["prompt"] = ""
        answers["prompt_source"] = ""
        answers_mod.normalize(answers)
        return "brief"
    if name == "clear_documents":
        answers["documents"] = answers_mod.empty_documents(task)
        if task == "extract":
            answers["extraction"] = answers_mod.empty_extraction()
        elif task in catalog.LABEL_TASKS:
            answers["labels"] = answers_mod.empty_labels()
        answers["prompt"] = ""
        answers["prompt_source"] = ""
        answers_mod.normalize(answers)
        return "brief"
    return None


def apply_microservice(answers: Dict[str, Any], form: Form) -> None:
    """Reads Step 3: model, thinking level, optional synthesis project ID, and prompt."""
    previous_prompt = answers.get("prompt") or ""
    previous_source = answers.get("prompt_source") or ""
    previous_generated = generator.generated_prompt(answers) if answers.get("task") else ""
    previous_api = catalog.model_api(answers.get("model", ""))

    if form.has("synthesis_project"):
        deployment = answers.setdefault("deployment", {})
        deployment["project_id"] = form.get("synthesis_project").strip()

    model_id = form.get("model")
    answers["model"] = model_id
    if catalog.is_decisions_model(model_id):
        answers["thinking_level"] = catalog.THINKING_DEFAULT
    else:
        answers["thinking_level"] = form.get("thinking_level")
    prompt = answers_mod.normalize_prompt(form.get("prompt"))
    api_switched = (answers.get("task") == "classify"
                    and catalog.model_api(model_id) != previous_api)

    if api_switched:
        if not prompt or prompt in (previous_prompt, previous_generated):
            answers["prompt"] = ""
            answers["prompt_source"] = ""
        else:
            answers["prompt"] = prompt
            answers["prompt_source"] = "edited"
    elif not prompt or (
        previous_source != "gemini"
        and prompt in (previous_generated, generator.generated_prompt(answers))
    ):
        answers["prompt"] = ""
        answers["prompt_source"] = ""
    elif previous_source == "gemini" and prompt == previous_prompt:
        answers["prompt"] = prompt
        answers["prompt_source"] = "gemini"
    else:
        answers["prompt"] = prompt
        answers["prompt_source"] = "edited"
    answers_mod.normalize(answers)


def apply_deployment(answers: Dict[str, Any], form: Form) -> Optional[str]:
    """Returns the API key typed in the form, if any. It is not stored in the answers."""
    answers["deployment"] = {
        "project_id": form.get("project_id"),
        "region": form.get("region"),
        "service_name": form.get("service_name"),
        "access": form.get("access"),
        "iap_members": form.get("iap_members"),
        "gemini_auth": form.get("gemini_auth"),
        "gemini_location": form.get("gemini_location") or "global",
        "max_instances": form.get("max_instances"),
    }
    answers_mod.normalize(answers)
    return form.get("api_key").strip() or None
