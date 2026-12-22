# Document Processing with Gemini: Starter Kit

A starter kit and a local deployment wizard for document processing on Google Cloud.

The wizard runs only on your machine, in the terminal where you usually run `gcloud`.
Each run defines and deploys one Cloud Run microservice, dedicated to a single document-processing task, with its own task module, editable prompt, schema or decision criteria, and Gemini model.
Run the wizard again whenever you want to deploy a microservice for another task.

> **Walkthrough article:** Read the companion deep dive on Medium: [Document Processing with Gemini Starter Kit: Core Concepts and Single-Task Microservices](https://medium.com/google-cloud/document-processing-with-gemini-starter-kit-core-concepts-and-single-task-microservices-9f33e4614d9b).
>
> **AI coding agents:** go to [Headless mode](#headless-mode-for-automation-and-ai-coding-agents). It needs no browser.

## The four tasks

Each run deploys one microservice for one of these four tasks.

| Task | What the microservice does | Endpoint | Recommended model | Thinking level |
|---|---|---|---|---|
| OCR | Transcribes the full text of a document, printed or handwritten, with no selection. | `POST /v1/ocr` | Gemini Neon | `HIGH` |
| Entity extraction | Extracts the fields you selected beforehand from a document or a form, as JSON. | `POST /v1/extract` | Gemini Neon | Model default |
| Classification | Assigns one label from your list to a document. | `POST /v1/classify` | Gemini Helium | `LOW` |
| Splitting | Labels every page, so a bundle can be split into its separate documents. | `POST /v1/split` | Gemini Helium | `LOW` |

For any task you can choose any of these models via the GenerateContent API:
Gemini Carbon (`gemini-4-carbon`), Gemini Neon (`gemini-4-neon`), or Gemini Helium (`gemini-helium`, available in `global` and `us`, supporting `MINIMAL` to `XHIGH` thinking).

**Classification: choice of processing (Gemini Helium, Neon, Carbon vs. Decisions API)**
For the **classification** use-case (`POST /v1/classify`), the **Decisions API** with **Gemini Decision 2** (`gemini-decision-2`, Preview) is also available as a choice of processing in addition to Gemini Helium, Neon, and Carbon:

- **Gemini Helium, Neon, or Carbon (`generate_content`):** Uses structured JSON output (`response_schema`), supports thinking levels, works with ADC or an API key, and supports both online (`file`, `gcs_uri`) and offline batch (`gcs_folder`) processing.
- **Decisions API (`gemini-decision-2`, Preview):** Evaluates your label list as a single-pass `choice` question with **zero generated output tokens** (billed on input tokens only), returning the winning `document_type`, a `confidence` score in `[0, 1]`, and calibrated per-label `probabilities` without JSON generation or parsing overhead. Supports up to 254 custom labels (plus `Unknown`), online mode (`file` or `gcs_uri`), and ADC authentication on `global`, `us`, or `eu` (no offline batch, thinking levels, or API keys).

## How it works

![Architecture: on your machine, the local deployment wizard asks six questions in two parts. After Step 2, Gemini Neon (via local ADC) consolidates your plain-language document description into a tailored prompt and response schema; Part 1 then assembles one task-specific microservice (task.py, batch.py, prompt.txt and parameters.json). Part 2 runs the gcloud deployment plan stage by stage with approval. In your Google Cloud project, Cloud Build deploys the Cloud Run API microservice, which exposes one task endpoint for online (file or gcs_uri) and offline batch (gcs_folder) processing plus /batches/{job_id}, /health and /docs and calls Gemini models (Carbon, Neon, Helium, or Decision 2 via the Decisions API for classification) through ADC or Secret Manager.](docs/architecture.png)

- **The questionnaire** runs locally in your browser (or reads a JSON answers file in headless mode).
- **Part 1, document analysis.** You pick one task and describe your documents in natural language, guided by task-specific checkboxes and ready-made examples. The wizard calls **Gemini Neon** over your local Application Default Credentials (ADC), inspired by proven task reference templates, to consolidate your answers into a tailored prompt (`prompt.txt`) and structured response schema (or decision criteria for the Decisions API), selects the matching task code (`task.py`), and proposes a Gemini model and thinking level. If ADC is unavailable, it falls back to built-in templates. You can edit or regenerate the prompt before deploying.
- **Part 2, Cloud Run deployment.** You set your Google Cloud deployment preferences. The wizard builds a plan of `gcloud` commands, shows it for review, and runs each stage only after you approve it.
- **The deployed microservice** is an API only: it exposes the single endpoint of its task (`POST /v1/ocr`, `/v1/extract`, `/v1/classify` or `/v1/split`), accepting `file` or `gcs_uri` for online single-document processing or `gcs_folder` for offline Gemini Batch Inference (when using Gemini Helium, Neon, or Carbon), alongside batch status (`GET /v1/<task>/batches/{job_id}`), a health check (`GET /health`), a JSON summary (`GET /`) and the interactive API reference (`GET /docs`).

## Before you start

1. A Google Cloud project with billing enabled, and access to the Gemini model you want to use.
2. A recent [Google Cloud CLI](https://cloud.google.com/sdk/docs/install), signed in for CLI commands and local ADC:
   `gcloud auth login` and `gcloud auth application-default login`.
3. Python 3.9 or later. Nothing is required to install: the wizard uses `google-genai` when present, or falls back to Python's standard library + `gcloud` ADC.
4. The IAM roles listed in [docs/IAM.md](docs/IAM.md). The Owner role on the project is enough.

## Deploy with the wizard

### 1. Get the package

Download or clone this repository, then open a terminal in its folder.

### 2. Start the wizard

```bash
python3 wizard.py
```

Your browser opens the wizard at a local address such as `http://127.0.0.1:8765/?token=...`.
The address is also printed in the terminal. Press `Ctrl+C` in the terminal to stop the wizard.

### 3. Complete Part 1: define the microservice

| Step | Question | Notes |
|---|---|---|
| 1. Task | Which type of document analysis do you want to deploy? | Single choice: OCR, entity extraction, classification or splitting. When you pick **Classification**, you also choose the processing engine right here (**Gemini Helium, Neon, or Carbon** via `GenerateContent`, or **Decisions API** with `gemini-decision-2`), so Gemini Neon builds the matching call in the next step. |
| 2. Documents | Languages, guiding options and plain-language description | Tick common languages or type others, select task-specific guiding options (e.g. preserve tables, conditional fields, date/amount formats, `Unknown` fallback), and describe your documents, fields, labels or edge cases in natural language, or load a ready-made example. |
| 3. Microservice | Prompt (or decision instructions), model, thinking level and schema / criteria | Gemini Neon consolidates your Step 2 answers (via local ADC, guided by proven task templates) into either a tailored prompt and JSON `response_schema`, or, when using the Decisions API for classification, concise **Decision instructions**, per-label `choice` **Decision criteria**, and a `client.decisions.create` call preview. Edit them freely, regenerate with Gemini Neon, or switch models (switching between `GenerateContent` and `Decisions API` without manual edits automatically regenerates Step 3). |

Step 2 offers ready-made starting examples for all four tasks: multilingual forms and mixed scanned documents for OCR, IRS Form W-4 and a European supplier invoice for extraction, and three label families (US tax and payroll, UK payroll and tax, general business) for classification and splitting.

### 4. Complete Part 2: configure, review and deploy

| Step | Question | Notes |
|---|---|---|
| 4. Deployment | Project ID, Cloud Run region, service name | A default service name (`document-ocr`, `document-extraction`, `document-classification` or `document-splitting`) is suggested for the chosen task. |
| | Who can reach the service: IAP or open? | See [Access](#access-iap-or-open). |
| | How does the service authenticate to Gemini: ADC or API key? | See [Gemini authentication](#gemini-authentication-adc-or-api-key). |
| | Where does Gemini process the documents? | `global`, `us` or `eu` (with ADC; `gemini-helium` supports `global` and `us`). |
| | Maximum instances | Caps the scale of the service, and so its cost. |
| 5. Review | Accept or modify the plan | Displays the microservice summary, the final prompt and schema, the generated files and every `gcloud` stage. Nothing changes in Google Cloud until you accept. |
| 6. Deploy | Approve each stage | Runs the plan one stage at a time, streaming each command's output. |

If a stage fails, fix the cause and choose **Retry this stage**. Every stage is safe to run again.

| # | Stage key | What it does |
|---|---|---|
| 1 | `preflight` | Checks that `gcloud` is signed in and can read the project. Changes nothing. |
| 2 | `apis` | Enables the required APIs. |
| 3 | `identity` | Creates a dedicated service account for the microservice. |
| 4 | `model_access` | With ADC: grants the service account `roles/aiplatform.user` on the project. |
| 4 | `api_key` | With an API key: stores the key in Secret Manager and lets the service account read it. |
| 5 | `build_access` | Lets Cloud Build build the container, if its default account cannot yet. Optional. |
| 6 | `deploy` | Builds the container from `build/<service>/service/` and deploys it to Cloud Run. Takes a few minutes. |
| 7 | `iap` | With IAP: lets IAP invoke the service and grants access to the members you listed. |
| 8 | `verify` | Reads the service URL, calls `/health` once, and confirms that your access rule is in force. |

When the last stage finishes, the wizard shows the service URL, a link to `/docs`, the active endpoint and the commands that remove the deployment.

The wizard listens on `127.0.0.1` only. On a remote machine, forward the port with SSH, or use the headless mode.

## Access: IAP or open

| | Protected by IAP (default) | Open |
|---|---|---|
| Who can call the service | Only the users, groups or domains you list, after they sign in with their Google account. | Anyone on the internet who has the URL. |
| Risk | Low. Access is granted and revoked with IAM. | Anyone can send documents, and every call is billed to your project. |
| Use it for | Internal tools and anything that handles real documents. | Short demos, with a low instance limit. |

A project that is not part of a Google Cloud organization needs a one-time OAuth setup in the console before IAP works. See [docs/IAM.md](docs/IAM.md).

## Gemini authentication: ADC or API key

| | Application Default Credentials (default) | API key |
|---|---|---|
| How it works | The microservice calls Gemini as its own service account. | The microservice sends a long-lived key with each call. |
| Secret to protect | None. Nothing can leak or expire. | The key. Anyone who obtains it can call Gemini at your expense until you revoke it. |
| Audit | Logs show which identity made each call. | Logs cannot tell callers apart. |
| Location | `global`, `us` or `eu` (`gemini-helium` supports `global` and `us`; `gemini-decision-2` has no Preview data residency commitment). | The global endpoint. |
| Offline batch (`gcs_folder`) | Supported for Gemini Helium, Neon, and Carbon (via Gemini Batch Inference). | Not supported (requires ADC). |
| Decisions API (`gemini-decision-2`) | Supported (required for classification via Decisions API). | Not supported (requires ADC). |
| Use it for | Production, offline batch, Decisions API, and by default. | Tests with Gemini Helium, Neon, or Carbon, or when you cannot grant IAM roles. |

The wizard never writes the key to disk. It keeps the key in memory, sends it to Secret Manager on the standard input of `gcloud`, and redacts it from the logs.
To create a key, see [Get a Google Cloud API key](https://cloud.google.com/gemini-enterprise-agent-platform/models/start/api-keys).

## Headless mode for automation and AI coding agents

The same workflow runs from the command line, driven by a JSON answers file. No browser is involved.

```bash
python3 wizard.py plan   --answers my-answers.json               # Validate, write the microservice, print the plan
python3 wizard.py plan   --answers my-answers.json --json        # The same plan and microservice definition, as JSON
python3 wizard.py plan   --answers my-brief.json --synthesize    # Consolidate a natural-language brief with Gemini Neon
python3 wizard.py deploy --answers my-answers.json --dry-run     # Print every command, run nothing
python3 wizard.py deploy --answers my-answers.json               # Ask before each stage (needs a terminal)
python3 wizard.py deploy --answers my-answers.json --yes         # Approve every stage
```

Files with explicit `extraction` or `labels` run completely offline unless you pass `--synthesize`. Files that provide a natural-language `documents` description without structured fields or labels are automatically consolidated with Gemini Neon via local ADC.

| Exit code | Meaning |
|---|---|
| `0` | Success. |
| `1` | A stage failed, or you stopped. The output shows the cause. Earlier stages stay applied. |
| `2` | The answers or the environment are not usable. Nothing was changed. |

### The answers file

Start from one of the six examples, covering all four tasks (and both classification processing options):

- [examples/ocr.european-forms.json](examples/ocr.european-forms.json) (OCR in the EU)
- [examples/extraction.irs-w4.json](examples/extraction.irs-w4.json) (IRS Form W-4 entity extraction)
- [examples/extraction.eu-invoice.json](examples/extraction.eu-invoice.json) (European supplier invoice extraction)
- [examples/classification.us-tax.json](examples/classification.us-tax.json) (US tax document classification with Gemini Helium)
- [examples/classification.us-tax-decisions.json](examples/classification.us-tax-decisions.json) (US tax document classification with the Decisions API and Gemini Decision 2)
- [examples/splitting.uk-payroll.json](examples/splitting.uk-payroll.json) (UK payroll bundle splitting with Gemini Helium)

The browser wizard also offers **Download these answers** on its review page, and saves them to `build/<service>/answers.json`.

```json
{
  "version": 2,
  "task": "extract",
  "languages": ["English"],
  "extraction": {
    "document_name": "IRS Form W-4 (Employee's Withholding Certificate)",
    "issuer": "Internal Revenue Service (IRS)",
    "fields": [
      {"name": "employee_last_name", "type": "text", "description": "The employee's last name, in Step 1(a)."},
      {"name": "filing_status", "type": "choice", "description": "The filing status box checked in Step 1(c).",
       "choices": ["single_or_married_filing_separately", "married_filing_jointly_or_qualifying_surviving_spouse", "head_of_household"]},
      {"name": "signature_present", "type": "checkbox", "description": "True if the form is signed in Step 5."},
      {"name": "signature_date", "type": "date", "description": "The date next to the signature in Step 5.",
       "only_if": "signature_present"}
    ]
  },
  "model": "gemini-4-neon",
  "thinking_level": "default",
  "deployment": {
    "project_id": "your-project-id",
    "region": "us-central1",
    "service_name": "w4-extraction",
    "access": "iap",
    "iap_members": ["user:you@example.com", "group:team@example.com"],
    "gemini_auth": "adc",
    "gemini_location": "global",
    "max_instances": 2
  }
}
```

| Key | Values |
|---|---|
| `task` | One of `ocr`, `extract`, `classify`, `split`. |
| `languages` | Non-empty list of document languages. |
| `documents` | Optional natural-language Step 2 brief: `context`, `description`, `options` (guiding flags), and `notes`. When supplied without explicit `extraction`/`labels` (or with `--synthesize`), Gemini Neon consolidates it into `prompt` and the structured schema. |
| `extraction` | Used when `task` is `extract`: `document_name`, optional `issuer`, and `fields` (written directly or synthesized from `documents`). |
| `fields[].type` | `text`, `number`, `date`, `checkbox`, `choice`, `multi_choice`. The last two need `choices`. |
| `fields[].only_if` | Name of a checkbox field. The field is returned only when that checkbox is ticked. |
| `labels` | Used when `task` is `classify` or `split`: optional `domain` and `items` (`name`, `description`) (written directly or synthesized from `documents`). |
| `model` | Optional. `gemini-4-carbon`, `gemini-4-neon`, `gemini-helium`, or (for `classify` only) `gemini-decision-2`. Defaults to the task's recommended model. |
| `thinking_level` | Optional. `MINIMAL` / `XHIGH` (`gemini-helium` only), `LOW`, `MEDIUM`, `HIGH`, or `default` (`gemini-decision-2` only accepts `default` or omitted). |
| `prompt` | Optional. Custom or consolidated prompt text. When omitted or empty, the wizard writes the prompt from the answers (or consolidates it with Gemini Neon). |
| `deployment.access` | `iap` or `public`. With `iap`, list `iap_members`. |
| `deployment.gemini_auth` | `adc` or `api_key` (`gemini-decision-2` requires `adc`). |
| `deployment.gemini_location` | `global`, `us` or `eu` (`gemini-helium` supports `global` and `us`). |

With `"gemini_auth": "api_key"`, pass the key in the environment. Never put it in a file.

```bash
export GEMINI_API_KEY=...
```

### Procedure for an AI coding agent

1. Check the environment: `python3 --version`, `gcloud auth list`, `gcloud config get-value project`.
2. Ask the user for what you cannot know: the single task, the document languages, what the documents contain (in natural language or explicit fields/labels), any custom prompt edits, the project ID, the access mode and its members, and the Gemini authentication mode. Do not guess the project.
3. Write an answers file, starting from the matching file in `examples/` (or using `documents` for a natural-language brief).
4. Run `python3 wizard.py plan --answers FILE --json` (add `--synthesize` if you want Gemini Neon to refine the prompt from `documents`). On exit code `2`, fix the answers file according to the message.
5. Show the generated prompt, the microservice parameters and the deployment stages to the user, and obtain approval before changing anything in Google Cloud. A `--dry-run` prints every command without running it.
6. Run `python3 wizard.py deploy --answers FILE --yes`. Add `--skip STAGE` only for a stage the user says is already handled. The `deploy` stage cannot be skipped.
7. On exit code `1`, read the output of the failed stage, fix the cause with [docs/IAM.md](docs/IAM.md), and run the same command again.
8. Report the service URL, the `/docs` link, the active endpoint and the removal commands printed at the end.

Use the `plan` and `deploy` commands only. `python3 wizard.py` without a command starts the browser wizard and waits for a person.
The wizard never deletes anything. Do not delete resources unless the user asks.

## Use the microservice

Each deployed microservice is an API only:

- `POST /v1/<task>` runs the single task (`ocr`, `extract`, `classify` or `split`) in either **online mode** (one document at a time) or **offline batch mode** (a Cloud Storage folder).
- `GET /v1/<task>/batches/{job_id}` checks the status of an offline batch job, and reads post-processed per-document results when `?include_results=true` is passed after completion.
- `GET /health` returns the status, task, endpoint and model.
- `GET /docs` opens the interactive OpenAPI reference, where you can try the endpoint in a browser (after signing in with IAP when IAP is enabled).
- `GET /` returns a short JSON description of the microservice and its accepted inputs.

### Input modes: `file`, `gcs_uri`, or `gcs_folder`

Pass **exactly one** of these three form fields to `POST /v1/<task>`:

| Form field | Mode | What you pass | HTTP response | Best for |
|---|---|---|---|---|
| `file` | **Online (single document)** | A local PDF or image upload (up to 30 MB). | `200 OK` with `result` & `usage` | Real-time apps, interactive testing, documents under 30 MB. |
| `gcs_uri` | **Online (single document)** | Cloud Storage URI of **one file** (`gs://bucket/path/document.pdf`, optional `mime_type` if extensionless). | `200 OK` with `result` & `usage` | Real-time processing of files larger than 30 MB or already stored in Cloud Storage. |
| `gcs_folder` | **Offline batch (folder)** | Cloud Storage folder prefix (`gs://bucket/folder/`, optional `output_gcs_uri` destination prefix). | `202 Accepted` with `job_id` & `status_endpoint` | Large non-urgent folders (up to 200,000 docs) via Gemini Batch Inference at a 50% token discount (Gemini Helium, Neon, or Carbon; not supported on `gemini-decision-2`). |

To test an **IAP-protected** service, open `$SERVICE_URL/docs` in your browser, sign in with an allowed Google account, expand `POST /v1/<task>`, click **Try it out**, provide `file`, `gcs_uri`, or `gcs_folder`, and click **Execute**.

### Online mode (`file` or `gcs_uri`)

To call an **open** service from a terminal or Python with either a local `file` upload or a single `gcs_uri` (using a public IRS Form W-4):

```bash
SERVICE_URL="https://your-service-url"

# Option 1: upload a local file (up to 30 MB)
curl -O https://www.irs.gov/pub/irs-pdf/fw4.pdf
curl -X POST -F "file=@fw4.pdf" "$SERVICE_URL/v1/extract"

# Option 2: point to one file already in Cloud Storage
curl -X POST -F "gcs_uri=gs://your-bucket/forms/fw4.pdf" "$SERVICE_URL/v1/extract"
```

```python
import requests

SERVICE_URL = "https://your-service-url"

# Option 1: local file upload
with open("fw4.pdf", "rb") as f:
    print(requests.post(f"{SERVICE_URL}/v1/extract", files={"file": f}).json())

# Option 2: single Cloud Storage object
print(requests.post(
    f"{SERVICE_URL}/v1/extract",
    data={"gcs_uri": "gs://your-bucket/forms/fw4.pdf"},
).json())
```

```json
{
  "task": "extract",
  "model": "gemini-4-neon",
  "result": {
    "employee_first_name": null,
    "employee_last_name": null,
    "signature_present": false,
    "signature_date": null
  },
  "usage": {"prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "total_tokens": 0}
}
```

`usage` holds the token counts of the request (shown as `0` above). The shape of `result` depends on the task:

| Task | `result` |
|---|---|
| `ocr` | `{"text": "...Markdown...", "truncated": false}` |
| `extract` | One key per field, in your order. A value that is not found is `null`. |
| `classify` (Gemini Helium, Neon, Carbon) | `{"document_type": "FormW4"}` |
| `classify` (Decisions API / `gemini-decision-2`) | `{"document_type": "FormW4", "confidence": 0.98, "probabilities": {"FormW4": 0.98, ...}}` (`usage.output_tokens` and `usage.thinking_tokens` are `0`) |
| `split` | `{"pages": [{"page_number": 1, "document_type": "FormW2"}], "documents": [{"document_type": "FormW2", "pages": [1, 2]}]}` |

### Offline batch mode (`gcs_folder`)

Pass a Cloud Storage folder prefix in `gcs_folder` to process every supported document (`PDF`, `PNG`, `JPEG`, `WebP`, `HEIC`, `HEIF`) in that folder asynchronously with **Gemini Batch Inference**:

1. The microservice lists all supported documents under `gcs_folder` (ignoring folder placeholders, non-document files, and prior `_batch/` artifacts).
2. It writes a JSONL manifest (`input.jsonl`) using the exact same `prompt.txt`, Gemini model, thinking level, output limit, and JSON `responseSchema` (with each document sent first and the prompt second).
3. It submits an asynchronous Gemini Batch Inference job (`client.batches.create`) and immediately returns HTTP `202 Accepted` with the `job_id`, `manifest_uri`, `output_uri`, and `status_endpoint`.
4. Poll `GET /v1/<task>/batches/{job_id}` to track state (`JOB_STATE_PENDING` → `JOB_STATE_RUNNING` → `JOB_STATE_SUCCEEDED`). Once completed, pass `?include_results=true` to read the output `predictions*.jsonl` from Cloud Storage through the exact same task validation and post-processing used in online mode (key ordering, conditional checkbox enforcement, `Unknown` label fallback, page grouping, or OCR truncation flagging).

```bash
# Submit an offline batch job on a Cloud Storage folder
curl -X POST \
  -F "gcs_folder=gs://your-bucket/invoices/" \
  -F "output_gcs_uri=gs://your-bucket/invoices-results/" \
  "$SERVICE_URL/v1/extract"

# Check batch job status (lightweight poll)
curl "$SERVICE_URL/v1/extract/batches/JOB_ID"

# Fetch post-processed per-document results once state is JOB_STATE_SUCCEEDED
curl "$SERVICE_URL/v1/extract/batches/JOB_ID?include_results=true"
```

```json
{
  "mode": "batch",
  "task": "extract",
  "model": "gemini-4-neon",
  "job_id": "9876543210",
  "job_name": "projects/your-project-id/locations/global/batchPredictionJobs/9876543210",
  "state": "JOB_STATE_PENDING",
  "document_count": 42,
  "skipped_count": 1,
  "input_folder": "gs://your-bucket/invoices/",
  "manifest_uri": "gs://your-bucket/invoices-results/_batch/20261130-153000-ab12cd34/input.jsonl",
  "output_uri": "gs://your-bucket/invoices-results/20261130-153000-ab12cd34/",
  "status_endpoint": "/v1/extract/batches/9876543210"
}
```

- **File types:** PDF, PNG, JPEG, WebP, HEIC, HEIF. Online uploads (`file`) are capped at 30 MB; larger single files use `gcs_uri`; folders of up to 200,000 files use `gcs_folder`.
- **Cloud Storage & ADC requirements:** Offline batch (`gcs_folder`) requires **ADC authentication** (not API key). Grant the microservice service account bucket-scoped `roles/storage.objectViewer` for `gcs_uri`, or `roles/storage.objectUser` for `gcs_folder` batch reads/writes. See [docs/IAM.md](docs/IAM.md#6-cloud-storage-permissions).
- **Calls from code through IAP:** see [programmatic authentication for IAP](https://cloud.google.com/iap/docs/authentication-howto).
- **Errors:** `400`, `403`, `404`, `413` and `415` describe an invalid input or missing Cloud Storage permission. `429` means the Gemini quota is exhausted. `502` means Gemini refused or returned an unusable answer. Check Cloud Run logs for details.

## Adapt it

| To change | Edit |
|---|---|
| The prompt of a microservice | Step 3 of the wizard (edit directly or click **Regenerate with Gemini Neon**), `prompt` in the answers file, or `build/<service>/service/prompt.txt` directly before redeploying with the `gcloud run deploy` command. |
| The model, thinking level or schema | Step 3 of the wizard, `answers.json`, or `build/<service>/service/parameters.json`. |
| The wizard's starting examples and presets | [docwizard/presets.py](docwizard/presets.py) |
| Models, guiding checkboxes, regions, and Cloud Run resources | [docwizard/catalog.py](docwizard/catalog.py) |
| Gemini Neon consolidation logic | [docwizard/synthesizer.py](docwizard/synthesizer.py) |
| Reference prompt templates and schema / criteria builders | [docwizard/prompts.py](docwizard/prompts.py), [docwizard/schemas.py](docwizard/schemas.py) |
| The HTTP layer, batch inference, or task modules | [microservice/main.py](microservice/main.py), [microservice/gemini.py](microservice/gemini.py), [microservice/batch.py](microservice/batch.py), [microservice/tasks/](microservice/tasks/) |

## Repository layout

```text
wizard.py                   Launcher: python3 wizard.py
docwizard/                  Local deployment wizard (stdlib; optional google-genai for ADC synthesis)
  catalog.py                Tasks, guiding Step 2 options, Gemini models, locations, service resources
  presets.py                Ready-made US/EU examples for OCR, extraction, classification and splitting
  answers.py                Defaults, normalization and validation of answers
  prompts.py                Proven reference prompt templates (one per task) and offline fallbacks
  synthesizer.py            Consolidates Step 2 natural-language answers with Gemini Neon via local ADC
  schemas.py                Response schema and Decisions API criteria builders
  generator.py              Assembles build/<service>/service/ for one task
  plan.py                   Deployment stages and gcloud commands
  runner.py                 Runs each stage and streams its output
  gcloud.py                 Read-only gcloud and local ADC helpers
  server.py                 Local web server of the browser wizard
  pages.py, forms.py        HTML pages and form handling
  cli.py                    Commands: serve, plan, deploy
  static/style.css          Light-theme stylesheet (no JavaScript)
microservice/               Task-specific microservice templates (FastAPI + google-genai)
  main.py                   Shared HTTP API: task route (online + batch), /batches/{job_id}, /health, /docs, /
  gemini.py                 Shared Gemini client (GenerateContent + Decisions API) and helpers
  batch.py                  Shared offline Gemini Batch Inference for Cloud Storage folders
  tasks/                    One module per task; only the chosen one is copied as task.py
    ocr.py                  Streaming OCR transcription and truncation check
    extraction.py           Structured extraction with conditional field enforcement
    classification.py       Single-label classification (GenerateContent or Decisions API)
    splitting.py            Per-page classification and document grouping
  Dockerfile                Container recipe
  requirements.txt          Service dependencies
examples/                   Six answers files covering all four tasks and Decisions API classification
tests/                      Unit and integration tests. Need no cloud access.
docs/IAM.md                 IAM roles and permissions
docs/architecture.*         Architecture diagram: SVG source and PNG
```

## Tests

```bash
python3 -m unittest discover -s tests
```

The microservice tests are skipped unless its dependencies are installed: `pip install -r microservice/requirements.txt httpx`.

## Costs and cleanup

The microservice scales to zero when idle. You pay for Gemini tokens on each request (offline `gcs_folder` batch jobs use Gemini Batch Inference at a 50% token discount compared to online inference), for Cloud Storage objects, for Cloud Build minutes of each deployment, and for the stored container image.

The wizard prints the commands that remove the service, its service account and, with an API key, its secret. They are also listed in [docs/IAM.md](docs/IAM.md#5-remove-what-was-created).

## Security notes

- The wizard runs locally on `127.0.0.1`, requires a per-run session token and CSRF token, and sends no JavaScript to the browser.
- `gcloud` commands run from argument lists without a shell. Answers and edited prompts stay in data files (`prompt.txt`, `parameters.json`), never in Python source.
- Each microservice runs as a dedicated service account with one default permission: call Gemini, or read its API key from Secret Manager. Bucket access for `gcs_uri` / `gcs_folder` is granted per bucket only when needed.
- The microservice never logs documents or results.

## Troubleshooting

| Symptom | What to do |
|---|---|
| The wizard says that `gcloud` is not signed in. | Run `gcloud auth login`, then reload the page. |
| Step 3 warns that Gemini Neon could not be reached and fell back to the built-in template. | Run `gcloud auth application-default login` and `gcloud config set project PROJECT_ID` (ensure you have `roles/aiplatform.user`), then click **Regenerate with Gemini Neon** in Step 3. |
| A stage fails with `PERMISSION_DENIED`. | Grant the missing role from [docs/IAM.md](docs/IAM.md), then retry the stage. |
| With open access, stage 6 fails or stage 8 says the service refuses public requests. | An organization policy forbids open services. Choose IAP. |
| IAP answers "You don't have access". | Add the account to the allowed members and run stage 7 again. IAM changes can take a minute. |
| `gcs_folder` answers `403` (access denied on Cloud Storage) or `400` (requires ADC). | Grant `roles/storage.objectUser` on the bucket to the microservice service account ([docs/IAM.md](docs/IAM.md#6-cloud-storage-permissions)) and deploy with ADC authentication (`gemini_auth: "adc"`). |
| The service answers `502`. | Read the Cloud Run logs. A `403` or `404` from Gemini means the project cannot use that model (or location, e.g. `eu` is not supported for `gemini-helium`); select another model or location and redeploy. |

## Feedback

Any feedback on this package (questions, bug reports, or suggestions for improvement) is warmly welcomed. Feel free to open an issue or submit a pull request in this repository.

## Disclaimer

This code is provided "as-is" as a demonstration only to illustrate a potential solution. The code does not constitute a Google product or service of any kind, and Google offers no support, warranties, or liability of any kind with its regard. Whoever chooses to use this code accepts all responsibility related to it, including for its implementation, use, and ongoing maintenance. For the avoidance of doubt, this code is not eligible for the Google Open Source Software Vulnerability Rewards Program.

## License

Apache License 2.0. See [LICENSE](LICENSE).
