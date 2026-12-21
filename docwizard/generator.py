"""Writes the task-specific microservice from the wizard answers.

The wizard assembles a Cloud Run source directory that performs one task:

    main.py          the HTTP layer, the same for every task
    gemini.py        access to Gemini, the same for every task
    batch.py         offline Gemini Batch Inference for a Cloud Storage folder
    task.py          the Gemini request and result validation of the selected task
    prompt.txt       the dedicated prompt
    parameters.json  the route, the model, the thinking level and the response schema

The code comes from microservice/. What the wizard writes from the answers is
data: the prompt and the parameters. User input never becomes Python source.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import catalog, prompts, schemas
from .answers import normalize_prompt

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = REPO_ROOT / "microservice"
TASKS_DIR = TEMPLATE_DIR / "tasks"
COMMON_FILES = ("main.py", "gemini.py", "batch.py", "requirements.txt", "Dockerfile", ".dockerignore")
DEFAULT_BUILD_ROOT = REPO_ROOT / "build"


# --------------------------------------------------------------------------- #
# The definition of the microservice: prompt and parameters
# --------------------------------------------------------------------------- #

def generated_prompt(answers: Dict[str, Any]) -> str:
    """The prompt the wizard writes from the answers."""
    return normalize_prompt(prompts.build_prompt(answers))


def effective_prompt(answers: Dict[str, Any]) -> str:
    """The prompt that is deployed: the one the user edited, or else the generated one."""
    return answers.get("prompt") or generated_prompt(answers)


def prompt_source(answers: Dict[str, Any]) -> str:
    """Origin of the deployed prompt: 'gemini', 'edited', or 'generated'."""
    prompt = answers.get("prompt") or ""
    if not prompt:
        return "generated"
    source = answers.get("prompt_source") or ""
    if source == "gemini":
        return "gemini"
    if prompt != generated_prompt(answers):
        return "edited"
    return "generated"


def service_summary(answers: Dict[str, Any]) -> str:
    """What this microservice does, in one or two sentences. The service shows it to its callers."""
    task = answers["task"]
    if task == "ocr":
        return "Transcribes the full text of a document, printed or handwritten, as Markdown."
    if task == "extract":
        extraction = answers["extraction"]
        return "Extracts %d fields from a document, as JSON. Document: %s." % (
            len(extraction["fields"]), extraction["document_name"])
    labels = ", ".join(schemas.label_enum(answers["labels"]))
    if task == "classify":
        return "Assigns one label to a document. Labels: %s." % labels
    return ("Labels every page of a bundle and groups the pages into documents. "
            "Labels: %s." % labels)


def build_parameters(answers: Dict[str, Any]) -> Dict[str, Any]:
    """The content of parameters.json."""
    task = catalog.get_task(answers["task"])
    model_id = answers["model"]
    api = catalog.model_api(model_id)
    decisions = task.key == "classify" and api == catalog.API_DECISIONS
    level = answers["thinking_level"]
    parameters: Dict[str, Any] = {
        "service": answers["deployment"]["service_name"],
        "task": task.key,
        "title": task.title,
        "summary": service_summary(answers),
        "route": task.route,
        "languages": answers["languages"],
        "api": api,
        "model": model_id,
        # null keeps the model's own thinking level (Decisions API does not use thinking).
        "thinking_level": None if (decisions or level == catalog.THINKING_DEFAULT) else level,
    }
    if task.key == "ocr":
        parameters["max_output_tokens"] = catalog.OCR_MAX_OUTPUT_TOKENS
    elif decisions:
        parameters["decision_criteria"] = schemas.build_decision_criteria(answers["labels"])
    else:
        parameters["response_schema"] = schemas.build_schema(answers)
    if task.key == "extract":
        parameters["conditions"] = [
            {"field": f["name"], "only_if": f["only_if"]}
            for f in answers["extraction"]["fields"] if f.get("only_if")
        ]
    if task.key in catalog.LABEL_TASKS:
        parameters["unknown_label"] = catalog.UNKNOWN_LABEL
    return parameters


def describe(answers: Dict[str, Any]) -> Dict[str, Any]:
    """The definition as the review step and `plan --json` show it."""
    task = catalog.get_task(answers["task"])
    model_id = answers["model"]
    api = catalog.model_api(model_id)
    info: Dict[str, Any] = {
        "task": task.key,
        "title": task.title,
        "endpoint": "POST " + task.route,
        "api": api,
        "model": model_id,
        "thinking_level": answers["thinking_level"],
        "prompt_source": prompt_source(answers),
        "prompt": effective_prompt(answers),
        "response_schema": schemas.build_schema(answers),
    }
    if task.key == "classify" and api == catalog.API_DECISIONS:
        info["decision_criteria"] = schemas.build_decision_criteria(answers["labels"])
    return info


# --------------------------------------------------------------------------- #
# The generated directory
# --------------------------------------------------------------------------- #

def service_files(answers: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The files of the generated microservice, with the role of each."""
    task = catalog.get_task(answers["task"])
    decisions = task.key == "classify" and catalog.is_decisions_model(answers.get("model", ""))
    # "OCR" keeps its capitals. Other titles read as part of the sentence.
    name = task.title if task.title.isupper() else task.title.lower()
    if decisions:
        return [
            ("task.py", "The Decisions API request and result validation for classification."),
            ("batch.py", "Cloud Storage MIME helpers (offline batch applies to Gemini Helium, Neon, and Carbon)."),
            ("prompt.txt", "The decision instructions shown in step 3."),
            ("parameters.json", "The endpoint, the model, the API mode and the decision criteria."),
            ("main.py", "The HTTP API: POST %s (online: file or gcs_uri), GET /health and GET /docs."
                        % task.route),
            ("gemini.py", "The connection to Gemini."),
            ("Dockerfile, requirements.txt", "The container recipe and its dependencies."),
        ]
    return [
        ("task.py", "The Gemini request and result validation for %s." % name),
        ("batch.py", "Offline Gemini Batch Inference for a Cloud Storage folder."),
        ("prompt.txt", "The prompt shown in step 3."),
        ("parameters.json", "The endpoint, the model, the thinking level"
                            + (" and the output limit." if task.output == "text"
                               else " and the response schema.")),
        ("main.py", "The HTTP API: POST %s (online or batch), GET %s/batches/{job_id}, "
                    "GET /health and GET /docs." % (task.route, task.route)),
        ("gemini.py", "The connection to Gemini."),
        ("Dockerfile, requirements.txt", "The container recipe and its dependencies."),
    ]


def build_dir(answers: Dict[str, Any], build_root: Path = DEFAULT_BUILD_ROOT) -> Path:
    return Path(build_root) / answers["deployment"]["service_name"]


def source_dir(answers: Dict[str, Any], build_root: Path = DEFAULT_BUILD_ROOT) -> Path:
    """Directory passed to `gcloud run deploy --source`."""
    return build_dir(answers, build_root) / "service"


def write_service(answers: Dict[str, Any], build_root: Path = DEFAULT_BUILD_ROOT) -> Path:
    """Writes build/<service-name>/ and returns the Cloud Run source directory.

    build/<service-name>/answers.json   the answers, reusable with --answers
    build/<service-name>/service/       the microservice to deploy
    """
    task = catalog.get_task(answers["task"])
    root = build_dir(answers, build_root)
    target = source_dir(answers, build_root)
    target.mkdir(parents=True, exist_ok=True)
    for name in COMMON_FILES:
        shutil.copyfile(TEMPLATE_DIR / name, target / name)
    shutil.copyfile(TASKS_DIR / task.template, target / "task.py")
    (target / "prompt.txt").write_text(effective_prompt(answers) + "\n", encoding="utf-8")
    _write_json(target / "parameters.json", build_parameters(answers))
    _write_json(root / "answers.json", answers)
    return target


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
