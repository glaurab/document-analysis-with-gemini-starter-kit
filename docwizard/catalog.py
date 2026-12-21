"""Static catalog: tasks, Gemini models, APIs, locations and field types.

Everything the wizard offers as a choice is declared here, so adding a model
or a region is a one-line change.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

# Keeps the model's own thinking level: the service then sends no thinking level.
THINKING_DEFAULT = "default"
THINKING_LEVELS: Tuple[str, ...] = ("MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH")

API_GENERATE_CONTENT = "generate_content"
API_DECISIONS = "decisions"
DECISIONS_MODEL_ID = "gemini-decision-2"
# Decisions API choice questions allow 2 to 255 options, and Unknown is reserved.
DECISIONS_MAX_LABELS = 254


@dataclass(frozen=True)
class GeminiModel:
    model_id: str
    name: str
    summary: str
    thinking_levels: Tuple[str, ...]
    api: str = API_GENERATE_CONTENT
    tasks: Optional[Tuple[str, ...]] = None
    locations: Tuple[str, ...] = ("global", "us", "eu")
    supports_api_key: bool = True
    supports_batch: bool = True


# Models offered by the wizard. To add a model, append one entry.
MODELS: Tuple[GeminiModel, ...] = (
    GeminiModel(
        "gemini-4-carbon",
        "Gemini Carbon",
        "Frontier model for deep work on complex documents. "
        "Access is limited to verified enterprise customers.",
        ("LOW", "MEDIUM", "HIGH"),
        locations=("global", "us", "eu"),
    ),
    GeminiModel(
        "gemini-4-neon",
        "Gemini Neon",
        "A general-purpose model of the Gemini family.",
        ("LOW", "MEDIUM", "HIGH"),
        locations=("global", "us", "eu"),
    ),
    GeminiModel(
        "gemini-helium",
        "Gemini Helium",
        "Built for speed and efficiency with fewer output tokens and MINIMAL-to-XHIGH "
        "thinking. Suited to high-volume classification and splitting (available in global and us).",
        ("MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"),
        locations=("global", "us"),
    ),
    GeminiModel(
        DECISIONS_MODEL_ID,
        "Gemini Decision 2 (Decisions API)",
        "Preview model via the Decisions API for single-pass classification with zero "
        "output tokens, calibrated probabilities and confidence scores (classification only, "
        "online mode with ADC).",
        (),
        api=API_DECISIONS,
        tasks=("classify",),
        locations=("global", "us", "eu"),
        supports_api_key=False,
        supports_batch=False,
    ),
)

MODEL_IDS: Tuple[str, ...] = tuple(m.model_id for m in MODELS)


def get_model(model_id: str) -> Optional[GeminiModel]:
    for model in MODELS:
        if model.model_id == model_id:
            return model
    return None


def models_for_task(task_key: str) -> Tuple[GeminiModel, ...]:
    return tuple(m for m in MODELS if m.tasks is None or task_key in m.tasks)


def model_api(model_id: str) -> str:
    model = get_model(model_id)
    return model.api if model else API_GENERATE_CONTENT


def is_decisions_model(model_id: str) -> bool:
    return model_api(model_id) == API_DECISIONS


@dataclass(frozen=True)
class Task:
    key: str
    title: str
    summary: str
    # The only task endpoint of the microservice.
    route: str
    # File of microservice/tasks/ that becomes task.py in the generated service.
    template: str
    # Suggested name of the Cloud Run service.
    service_name: str
    default_model: str
    default_thinking_level: str
    # "text" for a transcription, "json" for an answer that follows a response schema.
    output: str


# The four tasks. A microservice performs exactly one of them.
TASKS: Tuple[Task, ...] = (
    Task(
        "ocr",
        "OCR",
        "Transcribes the full text of a document, printed or handwritten, with no selection.",
        "/v1/ocr", "ocr.py", "document-ocr",
        "gemini-4-neon", "HIGH", "text",
    ),
    Task(
        "extract",
        "Entity extraction",
        "Extracts the fields you select from a document or a form, as JSON.",
        "/v1/extract", "extraction.py", "document-extraction",
        "gemini-4-neon", THINKING_DEFAULT, "json",
    ),
    Task(
        "classify",
        "Classification",
        "Assigns one label from your list to a document. Supports Gemini Helium, Neon, and Carbon "
        "or the Decisions API (Gemini Decision 2).",
        "/v1/classify", "classification.py", "document-classification",
        "gemini-helium", "LOW", "json",
    ),
    Task(
        "split",
        "Splitting",
        "Labels every page, so a bundle can be split into its separate documents.",
        "/v1/split", "splitting.py", "document-splitting",
        "gemini-helium", "LOW", "json",
    ),
)

TASK_KEYS: Tuple[str, ...] = tuple(t.key for t in TASKS)
SUGGESTED_SERVICE_NAMES: Tuple[str, ...] = tuple(t.service_name for t in TASKS)
LABEL_TASKS = ("classify", "split")


def get_task(key: str) -> Optional[Task]:
    for task in TASKS:
        if task.key == key:
            return task
    return None


# Where Gemini processes requests. "global" routes to any region with capacity.
GEMINI_LOCATIONS: Tuple[Tuple[str, str], ...] = (
    ("global", "Global. Best availability. Requests may be processed in any region."),
    ("us", "United States. Requests are processed in the US multi-region."),
    ("eu", "European Union. Requests are processed in the EU multi-region."),
)
GEMINI_LOCATION_KEYS: Tuple[str, ...] = tuple(key for key, _ in GEMINI_LOCATIONS)

# Suggestions only. Any Cloud Run region can be typed in the wizard.
CLOUD_RUN_REGIONS: Tuple[str, ...] = (
    "us-central1",
    "us-east1",
    "us-east4",
    "us-west1",
    "europe-west1",
    "europe-west2",
    "europe-west3",
    "europe-west4",
    "europe-west9",
    "europe-north1",
    "europe-southwest1",
    "asia-northeast1",
    "asia-southeast1",
    "australia-southeast1",
    "southamerica-east1",
)

COMMON_LANGUAGES: Tuple[str, ...] = (
    "English",
    "French",
    "German",
    "Spanish",
    "Italian",
    "Portuguese",
    "Dutch",
)

# Languages written right to left get one extra transcription rule.
RTL_LANGUAGES = frozenset({"arabic", "hebrew", "persian", "farsi", "urdu", "pashto", "yiddish"})

# Field types supported for entity extraction.
FIELD_TYPE_KEYS: Tuple[str, ...] = ("text", "number", "date", "checkbox", "choice", "multi_choice")
CHOICE_FIELD_TYPES = ("choice", "multi_choice")

# Label returned when no user-defined label fits. Reserved.
UNKNOWN_LABEL = "Unknown"

ACCESS_MODES = ("iap", "public")
GEMINI_AUTH_MODES = ("adc", "api_key")

# Model used locally by the wizard (via ADC) after Step 2 to consolidate natural-language
# answers into a tailored prompt and response schema.
SYNTHESIZER_MODEL = "gemini-4-neon"
SYNTHESIZER_THINKING_LEVEL = "LOW"

# Guiding checkboxes offered in Step 2 (Documents), per task.
# Users can tick any combination and add free-form instructions in natural language.
DOCUMENT_OPTIONS: dict[str, Tuple[Tuple[str, str], ...]] = {
    "ocr": (
        ("handwriting", "Contains cursive or handwritten text"),
        ("layout", "Preserve tables, columns and form layout"),
        ("strict_accuracy", "Strict accuracy: never guess, use [illegible] and [word?] markers"),
        ("keep_language", "Keep original language and script (do not translate)"),
        ("ignore_artifacts", "Ignore physical artifacts such as smudges, folds or punch holes"),
    ),
    "extract": (
        ("handwriting", "May contain handwritten entries"),
        ("verbatim", "Verbatim extraction: keep typos, spelling and leading zeros as written"),
        ("checkboxes", "Includes checkboxes or conditional fields (extract only when ticked)"),
        ("nullable", "Return null when a value is missing or uncertain (never guess)"),
    ),
    "classify": (
        ("scanned", "May include scanned, photographed or handwritten documents"),
        ("multipage", "Documents can span multiple pages (one label for the whole file)"),
        ("strict_unknown", "Use \"Unknown\" whenever the document is unclear or illegible"),
    ),
    "split": (
        ("scanned", "May include scanned, photographed or handwritten pages"),
        ("multipage_docs", "Single documents inside a bundle can span multiple consecutive pages"),
        ("blank_unknown", "Label blank, cover or unrecognizable pages as \"Unknown\""),
    ),
}


def document_option_keys(task_key: str) -> Tuple[str, ...]:
    return tuple(key for key, _ in DOCUMENT_OPTIONS.get(task_key, ()))


def default_document_options(task_key: str) -> list[str]:
    return list(document_option_keys(task_key))


# OCR output is long. This is the single-request output ceiling when streaming.
OCR_MAX_OUTPUT_TOKENS = 65535

# Cloud Run settings the wizard does not ask about. Edit them here if needed.
SERVICE_MEMORY = "1Gi"
SERVICE_CPU = "1"
SERVICE_TIMEOUT_SECONDS = 300
SERVICE_CONCURRENCY = 8
