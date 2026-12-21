"""HTML pages of the wizard, rendered in Python.

The browser receives plain HTML and one stylesheet. Every value that comes from
the user or from a command is escaped before it is inserted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from html import escape
from typing import Any, Dict, List, Optional

from . import catalog, generator, plan as plan_mod, presets, schemas
from .plan import Stage

STEPS = (
    ("task", "Task"),
    ("documents", "Documents"),
    ("microservice", "Microservice"),
    ("deployment", "Deployment"),
    ("review", "Review"),
    ("deploy", "Deploy"),
)
STEP_KEYS = tuple(key for key, _ in STEPS)
# The two parts of the wizard, with the number of steps in each.
PARTS = (("Part 1: Document analysis", 3), ("Part 2: Cloud Run deployment", 3))

STATUS_LABELS = {
    "pending": "Waiting",
    "running": "Running",
    "done": "Done",
    "failed": "Failed",
    "skipped": "Skipped",
}


@dataclass
class View:
    """What a page needs to know, besides the answers."""
    token: str
    answers: Dict[str, Any]
    errors: List[str] = field(default_factory=list)
    # Shown on the page without blocking the user.
    warnings: List[str] = field(default_factory=list)
    account: Optional[str] = None
    gcloud_found: bool = True
    has_api_key: bool = False


def esc(value: Any) -> str:
    return escape(str(value), quote=True)


def _attr(flag: bool, name: str) -> str:
    return " " + name if flag else ""


def _in_sentence(title: str) -> str:
    """"OCR" keeps its capitals. Other titles read as part of a sentence."""
    return title if title.isupper() else title.lower()


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #

def layout_open(title: str, current: str) -> str:
    position = STEP_KEYS.index(current)
    items = []
    for index, (key, label) in enumerate(STEPS):
        number = index + 1
        text = "%d. %s" % (number, esc(label))
        if index == position:
            items.append(
                "<li aria-current=\"step\"><span class=\"step-dot\" aria-hidden=\"true\">%d</span>"
                "<span>%s</span></li>" % (number, text)
            )
        elif index < position:
            items.append(
                "<li class=\"done\"><a href=\"/step/%s\">"
                "<span class=\"step-dot\" aria-hidden=\"true\">&#10003;</span>"
                "<span>%s</span></a></li>" % (key, text)
            )
        else:
            items.append(
                "<li><span class=\"step-dot\" aria-hidden=\"true\">%d</span>"
                "<span>%s</span></li>" % (number, text)
            )
    parts, first, current_part = [], 0, ""
    for name, count in PARTS:
        if first <= position < first + count:
            current_part = name
        parts.append("<div class=\"part\"><span class=\"part-title\">%s</span>"
                     "<ol class=\"steps\" start=\"%d\">%s</ol></div>"
                     % (esc(name), first + 1, "".join(items[first:first + count])))
        first += count
    kicker = "Step %d of %d &middot; %s" % (position + 1, len(STEPS), esc(current_part))
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        "<title>%s - Document microservice wizard</title>\n"
        "<link rel=\"stylesheet\" href=\"/static/style.css\">\n</head>\n<body>\n"
        "<div class=\"shell\">\n"
        "<aside class=\"rail\">\n"
        "<div class=\"rail-top\">\n"
        "<header class=\"brand-block\">"
        "<span class=\"brand-badge\">Gemini</span>"
        "<div class=\"brand\">Document processing with Gemini (Helium, Neon, Carbon &amp; Decision 2)</div>"
        "<div class=\"tagline\">Deployment wizard for one document microservice</div>"
        "</header>\n"
        "<nav aria-label=\"Progress\"><div class=\"parts\">%s</div></nav>\n"
        "</div>\n"
        "<footer class=\"bottom\">This wizard runs on your machine. "
        "It changes your project only when you approve a stage.</footer>\n"
        "</aside>\n"
        "<main class=\"workspace\">\n"
        "<div class=\"step-kicker\">%s</div>\n"
        % (esc(title), "".join(parts), kicker)
    )


def layout_close() -> str:
    return "\n</main>\n</div>\n</body>\n</html>\n"


def page(title: str, current: str, body: str) -> str:
    return layout_open(title, current) + body + layout_close()


def errors_block(errors: List[str]) -> str:
    if not errors:
        return ""
    items = "".join("<li>%s</li>" % esc(error) for error in errors)
    return ("<div class=\"notice error\" role=\"alert\" id=\"errors\">"
            "<strong>Please correct the following.</strong><ul>%s</ul></div>" % items)


def warnings_block(warnings: List[str]) -> str:
    return "".join("<div class=\"notice warn\">%s</div>" % esc(warning) for warning in warnings)


def _form_open(action: str, token: str) -> str:
    # The hidden first button makes the Enter key continue, whatever buttons follow.
    return ("<form method=\"post\" action=\"%s\">"
            "<input type=\"hidden\" name=\"csrf\" value=\"%s\">"
            "<button type=\"submit\" name=\"action\" value=\"next\" class=\"visually-hidden\" "
            "tabindex=\"-1\" aria-hidden=\"true\">Continue</button>" % (esc(action), esc(token)))


def _actions(next_label: str = "Continue", back: bool = True) -> str:
    back_button = ("<button type=\"submit\" class=\"secondary\" name=\"action\" value=\"back\" "
                   "formnovalidate>Back</button>" if back else "<span></span>")
    return ("<div class=\"actions\">%s<button type=\"submit\" name=\"action\" value=\"next\">%s"
            "</button></div></form>" % (back_button, esc(next_label)))


def _text_field(name: str, label: str, value: Any, hint: str = "", required: bool = False,
                input_type: str = "text", extra: str = "") -> str:
    ident = name.replace("_", "-")
    hint_html, described = "", ""
    if hint:
        hint_html = "<span class=\"hint\" id=\"%s-hint\">%s</span>" % (ident, hint)
        described = " aria-describedby=\"%s-hint\"" % ident
    return (
        "<div class=\"field\"><label for=\"%s\">%s</label>%s"
        "<input type=\"%s\" id=\"%s\" name=\"%s\" value=\"%s\"%s%s%s></div>"
        % (ident, esc(label), hint_html, input_type, ident, name, esc(value), described,
           _attr(required, "required"), (" " + extra) if extra else "")
    )


def _option(kind: str, ident: str, name: str, value: str, is_checked: bool, title: str,
            text: str, required: bool = False) -> str:
    return (
        "<label class=\"option\" for=\"%s\"><input type=\"%s\" id=\"%s\" name=\"%s\" value=\"%s\"%s%s>"
        "<span><span class=\"title\">%s</span><span class=\"text\">%s</span></span></label>"
        % (ident, kind, ident, name, esc(value), _attr(is_checked, "checked"),
           _attr(required, "required"), esc(title), text)
    )


def _select(ident: str, name: str, options: List[tuple], current: str, described_by: str = "") -> str:
    """A select from (value, label) pairs."""
    described = " aria-describedby=\"%s\"" % described_by if described_by else ""
    return "<select id=\"%s\" name=\"%s\"%s>%s</select>" % (ident, name, described, "".join(
        "<option value=\"%s\"%s>%s</option>" % (esc(value), _attr(value == current, "selected"), esc(label))
        for value, label in options))


def _rows(pairs: List[tuple]) -> str:
    """Table rows from (label, already escaped value) pairs."""
    return "".join("<tr><th scope=\"row\">%s</th><td>%s</td></tr>" % (esc(label), value)
                   for label, value in pairs)


# --------------------------------------------------------------------------- #
# Step 1: task
# --------------------------------------------------------------------------- #

def render_task(view: View) -> str:
    decisions_selected = (
        view.answers["task"] == "classify"
        and catalog.is_decisions_model(view.answers.get("model", ""))
    )
    options_parts = []
    for task in catalog.TASKS:
        options_parts.append(
            _option("radio", "task-" + task.key, "task", task.key, task.key == view.answers["task"],
                    task.title, esc(task.summary), required=True)
        )
        if task.key == "classify":
            options_parts.append(
                "<div class=\"nested only-classify\"><fieldset>"
                "<legend class=\"visually-hidden\">Classification processing API</legend>"
                "<p class=\"hint\">Choose which processing engine handles classification. "
                "Gemini Neon uses this choice in the next step to generate either a "
                "structured prompt or a Decisions API call.</p>"
                + _option(
                    "radio", "classify-api-generate", "classify_api", catalog.API_GENERATE_CONTENT,
                    not decisions_selected,
                    "Gemini Helium, Neon, or Carbon (GenerateContent API — recommended)",
                    "Generates a tailored classification prompt and JSON "
                    "<code>response_schema</code>. Supports thinking levels, ADC or API key, and "
                    "online + offline batch (<code>gcs_folder</code>).",
                )
                + _option(
                    "radio", "classify-api-decisions", "classify_api", catalog.API_DECISIONS,
                    decisions_selected,
                    "Decisions API with Gemini Decision 2 (Preview)",
                    "Evaluates categories as a single-pass <code>choice</code> question with zero "
                    "output tokens, calibrated probabilities and confidence scores. Gemini Neon "
                    "generates concise decision <code>instructions</code> and per-label "
                    "<code>criteria</code> instead of a JSON prompt (online mode with ADC).",
                )
                + "</fieldset></div>"
            )
    options = "".join(options_parts)
    body = (
        "<h1>Which document analysis do you want to deploy?</h1>"
        "<p class=\"lead\">This wizard runs on your machine. It defines one microservice, "
        "dedicated to one type of document analysis and powered by Gemini, then deploys it to "
        "Cloud Run in your Google Cloud project.</p>"
        + errors_block(view.errors)
        + _form_open("/step/task", view.token)
        + "<fieldset class=\"card\"><legend>Type of document analysis</legend>"
          "<p class=\"hint\">Choose one. A microservice does one thing. Run the wizard again "
          "to deploy another type.</p>"
        + options + "</fieldset>"
        + _actions(back=False)
    )
    return page("Task", "task", body)


# --------------------------------------------------------------------------- #
# Step 2: documents
# --------------------------------------------------------------------------- #

def _preset_buttons(task_key: str) -> str:
    presets_map = presets.presets_for_task(task_key)
    buttons = "".join(
        "<button type=\"submit\" class=\"secondary small\" name=\"action\" value=\"preset:%s\" "
        "formnovalidate>%s</button>" % (key, esc(preset["title"]))
        for key, preset in presets_map.items())
    buttons += ("<button type=\"submit\" class=\"secondary small\" name=\"action\" "
                "value=\"clear_documents\" formnovalidate>Start blank</button>")
    return "<div class=\"toolbar\"><span class=\"muted\">Examples:</span>%s</div>" % buttons


def _languages_section(answers: Dict[str, Any]) -> str:
    common = {language.lower(): language for language in catalog.COMMON_LANGUAGES}
    chosen = {language.lower() for language in answers["languages"]}
    others = [language for language in answers["languages"] if language.lower() not in common]
    boxes = "".join(
        "<label><input type=\"checkbox\" name=\"languages\" value=\"%s\"%s> <span>%s</span></label>"
        % (esc(language), _attr(language.lower() in chosen, "checked"), esc(language))
        for language in catalog.COMMON_LANGUAGES)
    return (
        "<fieldset class=\"card\"><legend>Document languages</legend>"
        "<p class=\"hint\">Tick the main languages or type any others.</p>"
        "<div class=\"inline-options\">" + boxes + "</div>"
        + _text_field("other_languages", "Other languages", ", ".join(others),
                      "Separate several languages with commas.", extra="autocomplete=\"off\"")
        + "</fieldset>"
    )


_BRIEF_COPY = {
    "ocr": {
        "legend": "Documents and OCR guidance",
        "context_label": "Document type or context (optional)",
        "context_hint": "For example: \"Mixed printed and handwritten insurance forms\".",
        "desc_label": "Describe your documents and transcription needs (optional)",
        "desc_hint": (
            "Write in plain language (any language): layout quirks, handwriting style, "
            "tables, stamps, or special markers. Gemini Neon will consolidate this into "
            "a tailored OCR prompt."
        ),
        "desc_required": False,
        "notes_hint": "Optional extra rules or edge cases (for example, headers to keep or ignore).",
    },
    "extract": {
        "legend": "Document and fields to extract",
        "context_label": "Document type and issuer (optional)",
        "context_hint": "For example: \"IRS Form W-4 (Internal Revenue Service)\" or \"European supplier invoice\".",
        "desc_label": "Describe what you want to extract in plain language",
        "desc_hint": (
            "List the fields, formats, allowed choices, or conditional rules in your own words "
            "(for example: \"employee name, SSN keeping leading zeros, filing status choice, "
            "signature checkbox, and signature date only if signed\"). Gemini Neon will turn "
            "this into a tailored prompt and JSON response schema."
        ),
        "desc_required": True,
        "notes_hint": "Optional extra rules (date formats, currency handling, tricky handwriting, edge cases).",
    },
    "classify": {
        "legend": "Document categories",
        "context_label": "Document family or domain (optional)",
        "context_hint": "For example: \"US tax and payroll documents\" or \"Customer support attachments\".",
        "desc_label": "Describe the categories to recognize in plain language",
        "desc_hint": (
            "Describe each document type and how to recognize it. The fallback label "
            "<code>Unknown</code> is added automatically. Gemini Neon will turn this into "
            "a tailored prompt and category definitions (used as a JSON enum schema with "
            "Gemini Helium, Neon, or Carbon, or as <code>choice</code> criteria with the "
            "Decisions API)."
        ),
        "desc_required": True,
        "notes_hint": "Optional edge cases (tie-breaking rules, multi-page forms, blurry scans).",
    },
    "split": {
        "legend": "Document categories for splitting",
        "context_label": "Document family or domain (optional)",
        "context_hint": "For example: \"UK payroll and tax bundles\" or \"Onboarding packets\".",
        "desc_label": "Describe the document types expected in each bundle",
        "desc_hint": (
            "Describe each document type and how to recognize its pages. Consecutive pages "
            "with the same label are grouped automatically, and <code>Unknown</code> is added "
            "for blank or unrecognizable pages. Gemini Neon will generate the prompt and schema."
        ),
        "desc_required": True,
        "notes_hint": "Optional edge cases (cover pages, annexes, multi-page forms).",
    },
}


def _brief_section(answers: Dict[str, Any]) -> str:
    task_key = answers["task"]
    copy_map = _BRIEF_COPY[task_key]
    decisions = task_key == "classify" and catalog.is_decisions_model(answers.get("model", ""))
    desc_hint = copy_map["desc_hint"]
    if decisions:
        desc_hint = (
            "Describe each document type and how to recognize it. The fallback label "
            "<code>Unknown</code> is added automatically. Because you selected the "
            "<strong>Decisions API</strong> (<code>gemini-decision-2</code>), Gemini Neon will "
            "turn this into mutually exclusive <code>choice</code> <code>criteria</code> and "
            "concise decision <code>instructions</code> (no JSON prompt)."
        )
    docs = answers["documents"]
    selected = set(docs.get("options") or [])
    options_html = ""
    task_options = catalog.DOCUMENT_OPTIONS.get(task_key, ())
    if task_options:
        items = "".join(
            "<label><input type=\"checkbox\" name=\"doc_options\" value=\"%s\"%s> <span>%s</span></label>"
            % (esc(key), _attr(key in selected, "checked"), esc(label))
            for key, label in task_options)
        options_html = (
            "<div class=\"field\"><span class=\"field-label\" id=\"options-hint\">Guiding options "
            "(tick what applies)</span><div class=\"check-list\">%s</div></div>" % items
        )
    return (
        "<section class=\"card\" id=\"brief\"><div class=\"sec-head\"><h2>%s</h2>%s</div>"
        % (esc(copy_map["legend"]), _preset_buttons(task_key))
        + _text_field("doc_context", copy_map["context_label"], docs.get("context", ""),
                      copy_map["context_hint"], extra="autocomplete=\"off\"")
        + options_html
        + "<div class=\"field\"><label for=\"doc-description\">%s</label>"
          "<span class=\"hint\" id=\"doc-description-hint\">%s</span>"
          "<textarea id=\"doc-description\" name=\"doc_description\" class=\"brief-desc\" rows=\"10\" "
          "aria-describedby=\"doc-description-hint\" autocomplete=\"off\"%s>%s</textarea></div>"
          % (esc(copy_map["desc_label"]), desc_hint,
             _attr(copy_map["desc_required"], "required"), esc(docs.get("description", "")))
        + "<div class=\"field\"><label for=\"doc-notes\">Additional instructions or edge cases (optional)</label>"
          "<span class=\"hint\" id=\"doc-notes-hint\">%s</span>"
          "<textarea id=\"doc-notes\" name=\"doc_notes\" rows=\"3\" "
          "aria-describedby=\"doc-notes-hint\" autocomplete=\"off\">%s</textarea></div>"
          % (esc(copy_map["notes_hint"]), esc(docs.get("notes", "")))
        + "</section>"
    )


def render_documents(view: View) -> str:
    answers = view.answers
    task = catalog.get_task(answers["task"])
    decisions = task.key == "classify" and catalog.is_decisions_model(answers.get("model", ""))
    if decisions:
        lead_text = (
            "Describe your classification categories in plain language. When you continue, the "
            "wizard calls <strong>Gemini Neon</strong> (via your local ADC) to consolidate your "
            "answers into concise <strong>Decisions API</strong> <code>instructions</code> and "
            "per-category <code>choice</code> <code>criteria</code> for "
            "<code>gemini-decision-2</code>."
        )
        next_label = "Generate decision call & continue"
    else:
        written = "the prompt" if task.output == "text" else "the prompt and response schema"
        lead_text = (
            "Describe your %s needs in plain language. When you continue, the wizard calls "
            "<strong>Gemini Neon</strong> (via your local ADC) to consolidate your answers into "
            "%s." % (esc(_in_sentence(task.title)), written)
        )
        next_label = "Generate prompt & continue"
    body = (
        "<h1>Describe your documents</h1>"
        "<p class=\"lead\">%s</p>" % lead_text
        + errors_block(view.errors)
        + _form_open("/step/documents", view.token)
        + _languages_section(answers)
        + _brief_section(answers)
        + _actions(next_label)
    )
    return page("Documents", "documents", body)


# --------------------------------------------------------------------------- #
# Step 3: microservice
# --------------------------------------------------------------------------- #

def _schema_block(schema: Dict[str, Any]) -> str:
    return "<pre>%s</pre>" % esc(json.dumps(schema, indent=2, ensure_ascii=False))


def _schema_summary(answers: Dict[str, Any]) -> str:
    task_key = answers["task"]
    if task_key == "extract":
        fields = answers["extraction"]["fields"]
        if not fields:
            return ""
        items = []
        for f in fields:
            meta = f["type"]
            if f["choices"]:
                meta += ": " + ", ".join(f["choices"])
            if f["only_if"]:
                meta += "; only if " + f["only_if"]
            items.append("<li><code>%s</code> (%s) — %s</li>"
                         % (esc(f["name"]), esc(meta), esc(f["description"])))
        return "<ul class=\"schema-list\">%s</ul>" % "".join(items)
    if task_key in catalog.LABEL_TASKS:
        labels = answers["labels"]["items"]
        if not labels:
            return ""
        items = ["<li><code>%s</code> — %s</li>" % (esc(item["name"]), esc(item["description"]))
                 for item in labels]
        items.append("<li><code>%s</code> — Added automatically when no label fits.</li>"
                     % esc(catalog.UNKNOWN_LABEL))
        return "<ul class=\"schema-list\">%s</ul>" % "".join(items)
    return ""


def _decisions_call_preview(answers: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "model": answers["model"],
        "input": [{
            "type": "document",
            "data": "<base64 uploaded file (or 'uri' for gcs_uri)>",
            "mime_type": "application/pdf",
        }],
        "questions": {
            "document_type": {
                "type": "choice",
                "instructions": generator.effective_prompt(answers),
                "criteria": schemas.build_decision_criteria(answers["labels"]),
            },
        },
    }


def render_microservice(view: View) -> str:
    answers = view.answers
    task = catalog.get_task(answers["task"])
    schema = schemas.build_schema(answers)
    source = generator.prompt_source(answers)
    decisions = task.key == "classify" and catalog.is_decisions_model(answers["model"])

    current_project = (answers.get("deployment") or {}).get("project_id", "")
    regen_controls = (
        "<div class=\"regen-controls\">"
        "<label class=\"regen-label\" for=\"synthesis-project\">Project ID</label>"
        "<input type=\"text\" id=\"synthesis-project\" name=\"synthesis_project\" "
        "value=\"%s\" placeholder=\"your-project-id\" autocomplete=\"off\" "
        "autocapitalize=\"none\" spellcheck=\"false\">"
        "<button type=\"submit\" class=\"secondary small\" name=\"action\" "
        "value=\"regenerate_prompt\" formnovalidate>Regenerate with Gemini Neon</button>"
        "</div>" % esc(current_project)
    )
    edited_copy = (
        "You edited these decision instructions. They no longer match the version generated from step 2."
        if decisions else
        "You edited this prompt. It no longer matches the version generated from step 2."
    )
    if source == "gemini":
        banner = (
            "<div class=\"notice ok\"><div class=\"notice-row\">"
            "<span>Consolidated by <strong>Gemini Neon</strong> (via local ADC) from your "
            "Step 2 description.</span>%s</div></div>" % regen_controls
        )
    elif source == "edited":
        banner = (
            "<div class=\"notice warn\"><div class=\"notice-row\">"
            "<span>%s</span>%s</div></div>" % (edited_copy, regen_controls)
        )
    else:
        banner = (
            "<div class=\"toolbar\">%s</div>" % regen_controls
        )

    if decisions:
        prompt_heading = "Decision instructions"
        prompt_hint = (
            "Short guidelines passed as <code>questions[\"document_type\"][\"instructions\"]</code> "
            "alongside the category criteria in <code>client.decisions.create()</code>. "
            "The Decisions API does not use a full generative JSON prompt."
        )
        prompt_class = "prompt prompt-compact"
        prompt_rows = "6"
    else:
        prompt_heading = "Prompt"
        prompt_hint = (
            "The instructions sent to Gemini with every document. Review and edit them freely "
            "before deploying."
        )
        prompt_class = "prompt"
        prompt_rows = "18"

    prompt = (
        "<section class=\"card\" id=\"prompt-section\"><h2><label for=\"prompt\">%s</label></h2>"
        "<p class=\"hint\" id=\"prompt-hint\">%s</p>"
        % (prompt_heading, prompt_hint)
        + banner
        + "<textarea id=\"prompt\" name=\"prompt\" class=\"%s\" rows=\"%s\" "
          "aria-describedby=\"prompt-hint\" autocomplete=\"off\" autocapitalize=\"none\" "
          "spellcheck=\"false\">%s</textarea></section>"
          % (prompt_class, prompt_rows, esc(generator.effective_prompt(answers)))
    )

    task_models = catalog.models_for_task(task.key)
    models = [(m.model_id, m.name + (" (recommended)" if m.model_id == task.default_model else ""))
              for m in task_models]
    guide = "".join("<li><strong>%s</strong>: %s</li>" % (esc(m.name), esc(m.summary))
                    for m in task_models)

    level_notes = {"MINIMAL": " (Gemini Helium only)", "XHIGH": " (Gemini Helium only)"}
    levels = [(catalog.THINKING_DEFAULT, "Model default")] + [
        (level, level + level_notes.get(level, ""))
        for level in catalog.THINKING_LEVELS]
    levels = [(value, label + (" (recommended)" if value == task.default_thinking_level else ""))
              for value, label in levels]
    if task.output == "text":
        answer = "Markdown text, %s output tokens at most" % format(catalog.OCR_MAX_OUTPUT_TOKENS, ",")
    elif decisions:
        answer = ("Calibrated choice, confidence score and per-label probabilities "
                  "(Decisions API, zero output tokens)")
    else:
        answer = "JSON that follows the response schema below"

    classify_choice_notice = ""
    if task.key == "classify":
        classify_choice_notice = (
            "<div class=\"notice\"><strong>Choice of processing for classification:</strong> "
            "You can deploy with Gemini Helium, Neon, or Carbon (GenerateContent API, supporting "
            "online and offline batch) or choose <strong>Gemini Decision 2 "
            "(<code>gemini-decision-2</code>)</strong> to use the <strong>Decisions API "
            "(Preview)</strong> for single-pass classification with zero output tokens, calibrated "
            "probabilities and confidence scores (online mode with ADC). Switching between the "
            "two APIs without manual edits automatically regenerates Step 3 with Gemini Neon.</div>"
        )

    decisions_hint = (
        "<div class=\"notice only-decisions\"><strong>Decisions API selected:</strong> "
        "Thinking levels and offline batch (<code>gcs_folder</code>) are not used by "
        "<code>gemini-decision-2</code>, and authentication requires ADC (no API key). "
        "Saving or continuing sets thinking level to Model default.</div>"
        if task.key == "classify" else ""
    )

    parameters = (
        "<fieldset class=\"card\"><legend>Model and parameters</legend>"
        + classify_choice_notice
        + "<div class=\"field\"><label for=\"model\">Gemini model</label>"
        + _select("model", "model", models, answers["model"])
        + "<details><summary>About the Gemini models</summary><ul>%s</ul></details></div>" % guide
        + decisions_hint
        + "<div class=\"field thinking-field\"><label for=\"thinking-level\">Thinking level</label>"
          "<span class=\"hint\" id=\"thinking-level-hint\">How much the model reasons before it "
          "answers. Gemini Helium, Neon, and Carbon ignore temperature, top-p and top-k, so the "
          "wizard does not ask for them. Gemini Decision 2 does not use thinking levels.</span>"
        + _select("thinking-level", "thinking_level", levels, answers["thinking_level"],
                  "thinking-level-hint")
        + "</div><table class=\"summary\">%s</table></fieldset>" % _rows([
            ("Endpoint", "<code>POST %s</code>" % esc(task.route)),
            ("Answer", esc(answer)),
        ])
    )

    response = ""
    if decisions:
        criteria = schemas.build_decision_criteria(answers["labels"])
        preview = _decisions_call_preview(answers)
        response = (
            "<section class=\"card\"><h2>Decision criteria</h2>"
            "<p class=\"hint\">Consolidated labels passed as a single <code>choice</code> question "
            "to the Decisions API. To change them, adjust your description in step 2 and "
            "regenerate.</p>"
            "%s"
            "<details><summary>Show the decision criteria JSON</summary>%s</details>"
            "<details><summary>Preview the Decisions API call (<code>client.decisions.create</code>)</summary>%s</details>"
            "</section>"
            % (_schema_summary(answers), _schema_block(criteria), _schema_block(preview))
        )
    elif schema is not None:
        kind = "fields" if task.key == "extract" else "labels"
        summary_html = _schema_summary(answers)
        response = (
            "<section class=\"card\"><h2>Response schema</h2>"
            "<p class=\"hint\">Consolidated %s that Gemini must follow. To change them, "
            "adjust your description in step 2 and regenerate.</p>"
            "%s"
            "<details><summary>Show the JSON schema</summary>%s</details></section>"
            % (kind, summary_html, _schema_block(schema))
        )

    lead_text = (
        "This is the definition of your classification microservice using the "
        "<strong>Decisions API</strong> (<code>gemini-decision-2</code>): its decision "
        "instructions, choice criteria and endpoint parameters. It is deployed as shown here."
        if decisions else
        "This is the definition of your %s microservice: its prompt and its "
        "parameters. It is deployed as shown here." % esc(_in_sentence(task.title))
    )
    sections = (prompt + response + parameters) if decisions else (prompt + parameters + response)

    body = (
        "<h1>Define the microservice</h1>"
        "<p class=\"lead\">%s</p>" % lead_text
        + errors_block(view.errors)
        + warnings_block(view.warnings)
        + _form_open("/step/microservice", view.token)
        + sections
        + _actions()
    )
    return page("Microservice", "microservice", body)


# --------------------------------------------------------------------------- #
# Step 4: deployment
# --------------------------------------------------------------------------- #

def render_deployment(view: View) -> str:
    dep = view.answers["deployment"]
    if not view.gcloud_found:
        environment = ("<div class=\"notice warn\"><strong>gcloud was not found.</strong> Install "
                       "the Google Cloud CLI, run <code>gcloud auth login</code>, then restart the "
                       "wizard. You can still fill in this page.</div>")
    elif not view.account:
        environment = ("<div class=\"notice warn\"><strong>gcloud is not signed in.</strong> Run "
                       "<code>gcloud auth login</code> in a terminal before you deploy.</div>")
    else:
        environment = ("<div class=\"notice\">The deployment runs with your gcloud account, "
                       "<strong>%s</strong>. The roles it needs are listed in "
                       "<code>docs/IAM.md</code>.</div>" % esc(view.account))

    regions = "".join("<option value=\"%s\">" % region for region in catalog.CLOUD_RUN_REGIONS)
    project = (
        "<fieldset class=\"card\"><legend>Project and service</legend>"
        + _text_field("project_id", "Project ID", dep["project_id"],
                      "The ID of the Google Cloud project to deploy to, not its display name.",
                      required=True, extra="autocomplete=\"off\" autocapitalize=\"none\" spellcheck=\"false\"")
        + _text_field("region", "Cloud Run region", dep["region"],
                      "Where the service runs. Choose a region close to your users.",
                      required=True, extra="list=\"regions\" autocomplete=\"off\" autocapitalize=\"none\"")
        + "<datalist id=\"regions\">%s</datalist>" % regions
        + _text_field("service_name", "Service name", dep["service_name"],
                      "Lowercase letters, digits and hyphens. It appears in the service URL.",
                      required=True, extra="autocomplete=\"off\" autocapitalize=\"none\" spellcheck=\"false\"")
        + "</fieldset>"
    )

    access = (
        "<fieldset class=\"card\"><legend>Who can reach the service?</legend>"
        + _option("radio", "access-iap", "access", "iap", dep["access"] == "iap",
                  "Protected by Identity-Aware Proxy (recommended)",
                  "Only the people you list can use the service, after they sign in with their "
                  "Google account. Suited to internal tools.")
        + "<div class=\"nested only-iap\"><div class=\"field\">"
          "<label for=\"iap-members\">Allowed users and groups</label>"
          "<span class=\"hint\" id=\"iap-members-hint\">One per line. Use an email address for a "
          "person, <code>group:team@example.com</code> for a Google group, or "
          "<code>domain:example.com</code> for a whole domain. Projects outside a Google Cloud "
          "organization need a one-time OAuth setup in the console first.</span>"
          "<textarea id=\"iap-members\" name=\"iap_members\" aria-describedby=\"iap-members-hint\" "
          "autocomplete=\"off\" autocapitalize=\"none\" spellcheck=\"false\">%s</textarea></div></div>"
          % esc("\n".join(dep["iap_members"]))
        + _option("radio", "access-public", "access", "public", dep["access"] == "public",
                  "Open",
                  "Anyone who has the URL can call the service, and every call is billed to your "
                  "project. Use it for short demos, with a low instance limit.")
        + "</fieldset>"
    )

    key_state = ("A key is stored for this session. Leave the field empty to keep it."
                 if view.has_api_key else
                 "Paste a Google Cloud API key that is allowed to call the Agent Platform API.")
    model_id = view.answers.get("model", "")
    model_obj = catalog.get_model(model_id)
    decisions = catalog.is_decisions_model(model_id)
    location_note = ""
    if model_obj and "eu" not in model_obj.locations:
        location_note = (
            "<p class=\"hint\"><strong>%s</strong> is available in <code>global</code> and "
            "<code>us</code> (<code>eu</code> is not supported).</p>" % esc(model_obj.name)
        )
    elif decisions:
        location_note = (
            "<p class=\"hint\"><strong>Gemini Decision 2 (Decisions API, Preview)</strong> "
            "supports <code>global</code>, <code>us</code>, and <code>eu</code> (without a "
            "Preview data residency commitment; <code>gs://</code> URIs on <code>us</code> or "
            "<code>eu</code> must reside in that multi-region).</p>"
        )
    decisions_auth_notice = ""
    if decisions:
        decisions_auth_notice = (
            "<div class=\"notice\"><strong>Gemini Decision 2 (Decisions API)</strong> requires "
            "Application Default Credentials (ADC). API key authentication and offline batch "
            "(<code>gcs_folder</code>) are not supported.</div>"
        )
    locations = "".join(
        _option("radio", "location-" + key, "gemini_location", key, dep["gemini_location"] == key,
                key, esc(text))
        for key, text in catalog.GEMINI_LOCATIONS)
    auth = (
        "<fieldset class=\"card\"><legend>How does the service authenticate to Gemini?</legend>"
        + decisions_auth_notice
        + _option("radio", "auth-adc", "gemini_auth", "adc", dep["gemini_auth"] == "adc",
                  "Application Default Credentials (recommended)",
                  "The service calls Gemini as its own service account. No secret exists, so "
                  "nothing can leak or expire. Access is granted and revoked with IAM, and audit "
                  "logs show which identity made each call.")
        + "<div class=\"nested only-adc\"><fieldset><legend class=\"visually-hidden\">Gemini "
          "processing location</legend><p class=\"hint\">Where Gemini processes your documents.</p>"
        + location_note + locations + "</fieldset></div>"
        + _option("radio", "auth-key", "gemini_auth", "api_key", dep["gemini_auth"] == "api_key",
                  "API key",
                  "A long-lived secret. Anyone who obtains it can call Gemini at your expense "
                  "until you revoke it, and audit logs cannot tell callers apart. The wizard keeps "
                  "it in Secret Manager, never in the code. Choose it only when you cannot grant "
                  "IAM roles. Requests use the global endpoint.")
        + "<div class=\"nested only-key\"><div class=\"field\">"
          "<label for=\"api-key\">API key</label>"
          "<span class=\"hint\" id=\"api-key-hint\">%s It stays in memory and is sent to Secret "
          "Manager when you approve that stage.</span>"
          "<input type=\"password\" id=\"api-key\" name=\"api_key\" value=\"\" "
          "aria-describedby=\"api-key-hint\" autocomplete=\"off\" spellcheck=\"false\"></div></div>"
          % esc(key_state)
        + "</fieldset>"
    )

    scaling = (
        "<fieldset class=\"card\"><legend>Cost guard</legend>"
        + _text_field("max_instances", "Maximum instances", dep["max_instances"],
                      "Caps how far the service scales, and therefore what it can cost. "
                      "The service scales to zero when idle.", required=True, input_type="number",
                      extra="min=\"1\" max=\"100\" inputmode=\"numeric\"")
        + "</fieldset>"
    )

    body = (
        "<h1>Configure the deployment</h1>"
        "<p class=\"lead\">These answers decide where the microservice runs, who can call it, "
        "and how it reaches Gemini.</p>"
        + errors_block(view.errors) + environment
        + _form_open("/step/deployment", view.token)
        + project + access + auth + scaling
        + _actions("Review the plan")
    )
    return page("Deployment", "deployment", body)


# --------------------------------------------------------------------------- #
# Step 5: review
# --------------------------------------------------------------------------- #

def commands_block(stage: Stage) -> str:
    text = "\n\n".join(plan_mod.format_command(step) for step in stage.steps)
    return "<details><summary>Commands</summary><pre>%s</pre></details>" % esc(text)


def render_review(view: View, stages: List[Stage], source_dir: str) -> str:
    if view.errors:
        # An incomplete plan would show commands with blank values. Show what is missing instead.
        links = "".join(
            "<a class=\"button secondary\" href=\"/step/%s\">%s</a>" % (key, esc(label))
            for key, label in STEPS[:4])
        body = (
            "<h1>Review the plan</h1>"
            "<p class=\"lead\">The plan is not ready yet. Complete the points below, then return "
            "to this page.</p>"
            + errors_block(view.errors)
            + "<div class=\"actions left\">%s</div>" % links
        )
        return page("Review", "review", body)

    answers = view.answers
    schema = schemas.build_schema(answers)
    decisions = answers["task"] == "classify" and catalog.is_decisions_model(answers.get("model", ""))
    prompt_summary = "Decision instructions" if decisions else "Prompt"
    definition = "<details><summary>%s</summary><pre>%s</pre></details>" % (
        prompt_summary, esc(generator.effective_prompt(answers)))
    if decisions:
        definition += "<details><summary>Decision criteria</summary>%s</details>" % _schema_block(
            schemas.build_decision_criteria(answers["labels"]))
    elif schema is not None:
        definition += "<details><summary>Response schema</summary>%s</details>" % _schema_block(schema)
    files = _rows([("%s" % name, esc(role)) for name, role in generator.service_files(answers)])
    stage_items = "".join(
        "<li><strong>%s</strong><br>%s%s</li>" % (esc(s.title), esc(s.why), commands_block(s))
        for s in stages)

    body = (
        "<h1>Review the plan</h1>"
        "<p class=\"lead\">Nothing has been deployed yet. Accept the plan, or modify it.</p>"
        + warnings_block(view.warnings)
        + "<section class=\"card\"><h2>What will be deployed</h2>"
          "<table class=\"summary\">%s</table>%s</section>"
          % (_rows([(label, esc(value)) for label, value in plan_mod.summarize(answers)]), definition)
        + "<section class=\"card\"><h2>Generated microservice</h2>"
          "<p class=\"hint\">Written to <code>%s</code> when you accept the plan.</p>"
          "<table class=\"summary files\">%s</table></section>" % (esc(source_dir), files)
        + "<section class=\"card\"><h2>Deployment stages</h2>"
          "<p class=\"hint\">The wizard asks for your approval before each stage.</p>"
          "<ol class=\"stages\">%s</ol></section>" % stage_items
        + "<form method=\"post\" action=\"/step/review\">"
          "<input type=\"hidden\" name=\"csrf\" value=\"%s\">"
          "<div class=\"actions\"><span class=\"group\">"
          "<a class=\"button secondary\" href=\"/step/microservice\">Modify the microservice</a>"
          "<a class=\"button secondary\" href=\"/step/deployment\">Modify the deployment</a></span>"
          "<button type=\"submit\" name=\"action\" value=\"accept\">Accept the plan</button>"
          "</div></form>" % esc(view.token)
        + "<p class=\"muted\"><a href=\"/answers.json\">Download these answers</a> to repeat the "
          "deployment from the command line.</p>"
    )
    return page("Review", "review", body)


# --------------------------------------------------------------------------- #
# Step 6: deploy
# --------------------------------------------------------------------------- #

def deploy_open(view: View) -> str:
    warning = ""
    if view.answers["deployment"]["gemini_auth"] == "api_key" and not view.has_api_key:
        warning = ("<div class=\"notice warn\">The API key is no longer in memory. Enter it again "
                   "in the <a href=\"/step/deployment\">Deployment</a> step.</div>")
    return layout_open("Deploy", "deploy") + (
        "<h1>Deploy</h1>"
        "<p class=\"lead\">Approve a stage to run it. The commands run on this machine, with your "
        "gcloud account. Changing an answer in a previous step resets this page.</p>" + warning)


def stage_open(number: int, stage: Stage, status: str, current: bool) -> str:
    """The top of a stage card: title, status, reason and commands."""
    css = status if status != "pending" else ("current" if current else "waiting")
    label = STATUS_LABELS[status] if status != "pending" or not current else "Your approval is needed"
    return (
        "<section class=\"card stage %s\" id=\"stage-%s\">"
        "<div class=\"stage-head\"><h2>%d. %s</h2><span class=\"badge %s\">%s</span></div>"
        "<p>%s</p>%s"
        % (css, esc(stage.key), number, esc(stage.title), esc(status), esc(label),
           esc(stage.why), commands_block(stage))
    )


def log_open() -> str:
    return "<div class=\"log\"><pre>"


def log_lines(lines: List[str]) -> str:
    return "".join(esc(line) + "\n" for line in lines)


def log_close() -> str:
    return "</pre></div>"


def stage_controls(stage: Stage, status: str, token: str) -> str:
    """Approval buttons of the stage that is waiting for the user."""
    run_label = "Retry this stage" if status == "failed" else "Approve and run"
    skip = ""
    if stage.key != "deploy":
        skip = ("<button type=\"submit\" class=\"secondary\" name=\"action\" value=\"skip\">"
                "Skip this stage</button>")
    hint = ("<p class=\"hint\">This stage is optional. Skip it if it is already in place.</p>"
            if stage.optional else "")
    return (
        "%s<form method=\"post\" action=\"/deploy\">"
        "<input type=\"hidden\" name=\"csrf\" value=\"%s\">"
        "<input type=\"hidden\" name=\"stage\" value=\"%s\">"
        "<div class=\"actions left\"><button type=\"submit\" name=\"action\" value=\"run\">%s</button>"
        "%s</div></form>" % (hint, esc(token), esc(stage.key), run_label, skip)
    )


def stage_finished(stage: Stage, status: str) -> str:
    """Closes a card that was streamed while running: replaces the Running badge."""
    return (
        "<style>#stage-%s .badge.running { display: none; }</style>"
        "<p><span class=\"badge %s\">%s</span></p>"
        % (esc(stage.key), esc(status), esc(STATUS_LABELS.get(status, status)))
    )


def stage_close() -> str:
    return "</section>"


def deploy_done(view: View, service_url: Optional[str]) -> str:
    answers = view.answers
    dep = answers["deployment"]
    task = catalog.get_task(answers["task"])
    if service_url:
        base = service_url.rstrip("/")
        link = ("<p class=\"url\"><a href=\"%s/docs\" target=\"_blank\" rel=\"noopener\">%s</a></p>"
                % (esc(base), esc(base)))
    else:
        base = "https://SERVICE_URL"
        link = ("<p>Read the service URL with:</p><pre>gcloud run services describe %s --region=%s "
                "--project=%s --format='value(status.url)'</pre>"
                % (esc(dep["service_name"]), esc(dep["region"]), esc(dep["project_id"])))
    decisions = task.key == "classify" and catalog.is_decisions_model(answers.get("model", ""))
    if dep["access"] == "iap":
        if decisions:
            usage = ("<p>The link opens the API reference of the microservice. Sign in with an "
                     "allowed account, then send a single document (<code>file</code> or "
                     "<code>gcs_uri</code>) for online classification via the Decisions API. To "
                     "call the service from code, follow "
                     "<a href=\"https://cloud.google.com/iap/docs/authentication-howto\" target=\"_blank\" "
                     "rel=\"noopener\">programmatic authentication for IAP</a>.</p>")
        else:
            usage = ("<p>The link opens the API reference of the microservice. Sign in with an "
                     "allowed account, then send a single document (<code>file</code> or "
                     "<code>gcs_uri</code>) for online processing or a Cloud Storage folder "
                     "(<code>gcs_folder</code>) for an offline Gemini batch job. To call the service "
                     "from code, follow "
                     "<a href=\"https://cloud.google.com/iap/docs/authentication-howto\" target=\"_blank\" "
                     "rel=\"noopener\">programmatic authentication for IAP</a>.</p>")
    elif decisions:
        usage = ("<p>The link opens the API reference of the microservice. Pass <code>file</code> "
                 "or <code>gcs_uri</code> for online classification via the Decisions API:</p>"
                 "<pre># Online (local file upload)\n"
                 "curl -X POST -F \"file=@document.pdf\" %s%s\n\n"
                 "# Online (single Cloud Storage file)\n"
                 "curl -X POST -F \"gcs_uri=gs://BUCKET/path/document.pdf\" %s%s</pre>"
                 % (esc(base), esc(task.route), esc(base), esc(task.route)))
    else:
        usage = ("<p>The link opens the API reference of the microservice. Pass <code>file</code> "
                 "or <code>gcs_uri</code> for online single-document processing, or "
                 "<code>gcs_folder</code> for an offline batch job:</p>"
                 "<pre># Online (local file upload)\n"
                 "curl -X POST -F \"file=@document.pdf\" %s%s\n\n"
                 "# Online (single Cloud Storage file)\n"
                 "curl -X POST -F \"gcs_uri=gs://BUCKET/path/document.pdf\" %s%s\n\n"
                 "# Offline batch (Cloud Storage folder, ADC mode)\n"
                 "curl -X POST -F \"gcs_folder=gs://BUCKET/folder/\" %s%s</pre>"
                 % (esc(base), esc(task.route), esc(base), esc(task.route), esc(base), esc(task.route)))
    route_items = [
        ("POST " + task.route,
         "%s (online: file or gcs_uri; Decisions API)" % task.title if decisions
         else "%s (online: file or gcs_uri; offline batch: gcs_folder)" % task.title),
    ]
    if not decisions:
        route_items.append(("GET %s/batches/{job_id}" % task.route, "Check offline batch status and fetch results"))
    route_items.extend([
        ("GET /health", "Health check"),
        ("GET /docs", "API reference"),
    ])
    endpoints = "".join("<li><code>%s</code> %s</li>" % (esc(route), esc(role)) for route, role in route_items)
    cleanup = "\n".join(plan_mod.cleanup_commands(answers))
    return (
        "<section class=\"card stage done\" id=\"done\"><h2>The deployment is complete</h2>"
        + link + usage
        + "<h3>Endpoints</h3><ul>%s</ul>" % endpoints
        + "<h3>Remove the service</h3><p class=\"hint\">The wizard never deletes anything. Run "
          "these commands when you no longer need the service.</p><pre>%s</pre></section>" % esc(cleanup)
    )


# --------------------------------------------------------------------------- #
# Other pages
# --------------------------------------------------------------------------- #

def render_message(title: str, message: str, status_hint: str = "") -> str:
    """A minimal page for errors raised before the wizard itself can be shown."""
    return (
        "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>%s</title><link rel=\"stylesheet\" href=\"/static/style.css\"></head><body>"
        "<main class=\"message-page\"><h1>%s</h1><p>%s</p>%s</main></body></html>\n"
        % (esc(title), esc(title), esc(message),
           "<p class=\"muted\">%s</p>" % esc(status_hint) if status_hint else "")
    )
