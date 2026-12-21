"""Deployment plan: the ordered stages and the exact gcloud commands of each.

The plan is plain data. The browser wizard and the command line both display it
for approval, then hand it to the runner one stage at a time.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import answers as answers_mod
from . import catalog, generator

# Stand for values the runner reads from the project just before it needs them.
PROJECT_NUMBER = "PROJECT_NUMBER"
BUILD_SERVICE_ACCOUNT = "BUILD_SERVICE_ACCOUNT"

# Roles that already let an account build a container for Cloud Run.
BUILD_ROLES = ("roles/run.builder", "roles/cloudbuild.builds.builder", "roles/editor", "roles/owner")

# Environment variable that carries the API key in headless mode.
API_KEY_ENV = "GEMINI_API_KEY"


@dataclass
class Step:
    argv: List[str]
    # Read-only check. When it succeeds, the step is already in place and is skipped.
    unless: Optional[List[str]] = None
    # The check succeeds only if it also prints a result.
    unless_output: bool = False
    # The Gemini API key is written to the command's standard input.
    secret_stdin: bool = False
    # IAM changes can take a few seconds to see a new identity. Retry on failure.
    retry: bool = False
    # Stores the command output under this name for later steps.
    capture: Optional[str] = None


@dataclass
class Stage:
    key: str
    title: str
    why: str
    steps: List[Step] = field(default_factory=list)
    # Optional stages are safe to skip in projects that are already set up.
    optional: bool = False


def required_apis(answers: Dict[str, Any]) -> List[str]:
    dep = answers["deployment"]
    apis = [
        "run.googleapis.com",
        "cloudbuild.googleapis.com",
        "artifactregistry.googleapis.com",
        "aiplatform.googleapis.com",
        "iam.googleapis.com",
    ]
    if dep["access"] == "iap":
        apis.append("iap.googleapis.com")
    if dep["gemini_auth"] == "api_key":
        apis.append("secretmanager.googleapis.com")
    return apis


def build_plan(answers: Dict[str, Any], source_dir: Path,
               project_number: str = PROJECT_NUMBER,
               build_account: str = BUILD_SERVICE_ACCOUNT) -> List[Stage]:
    dep = answers["deployment"]
    project, region, service = dep["project_id"], dep["region"], dep["service_name"]
    task = catalog.get_task(answers["task"])
    sa_id = answers_mod.service_account_id(answers)
    sa_email = answers_mod.service_account_email(answers)
    sa_member = "serviceAccount:" + sa_email
    secret = answers_mod.secret_name(answers)
    project_flag = "--project=" + project
    stages: List[Stage] = []

    stages.append(Stage(
        "preflight", "Check your environment",
        "Confirms that gcloud is signed in and can read the project. Nothing is changed.",
        [
            Step(["gcloud", "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"],
                 capture="account"),
            Step(["gcloud", "projects", "describe", project, "--format=value(projectNumber)"],
                 capture="project_number"),
        ],
    ))

    stages.append(Stage(
        "apis", "Enable the required APIs",
        "Turns on the Google Cloud services the deployment uses. APIs that are already enabled "
        "are left as they are.",
        [Step(["gcloud", "services", "enable"] + required_apis(answers) + [project_flag, "--quiet"])],
    ))

    stages.append(Stage(
        "identity", "Create the service identity",
        "Creates a dedicated service account. The microservice runs as this account, with only "
        "the permissions granted in the next stage.",
        [Step(
            ["gcloud", "iam", "service-accounts", "create", sa_id,
             "--display-name=%s microservice" % task.title, project_flag, "--quiet"],
            unless=["gcloud", "iam", "service-accounts", "describe", sa_email, project_flag],
        )],
    ))

    if dep["gemini_auth"] == "adc":
        stages.append(Stage(
            "model_access", "Allow the service to call Gemini",
            "Grants the service account the Agent Platform User role (roles/aiplatform.user) on "
            "the project. The service then authenticates with Application Default Credentials. "
            "No key is stored anywhere.",
            [Step(["gcloud", "projects", "add-iam-policy-binding", project,
                   "--member=" + sa_member, "--role=roles/aiplatform.user",
                   "--condition=None", "--format=none", "--quiet"], retry=True)],
        ))
    else:
        stages.append(Stage(
            "api_key", "Store the Gemini API key",
            "Saves the API key in Secret Manager and lets the service account read it. The key "
            "is passed to gcloud on standard input. It is never written to disk or to this log.",
            [
                Step(["gcloud", "secrets", "create", secret, "--replication-policy=automatic",
                      project_flag, "--quiet"],
                     unless=["gcloud", "secrets", "describe", secret, project_flag]),
                Step(["gcloud", "secrets", "versions", "add", secret, "--data-file=-",
                      project_flag, "--quiet"], secret_stdin=True),
                Step(["gcloud", "secrets", "add-iam-policy-binding", secret,
                      "--member=" + sa_member, "--role=roles/secretmanager.secretAccessor",
                      project_flag, "--format=none", "--quiet"], retry=True),
            ],
        ))

    build_member = "serviceAccount:" + build_account
    stages.append(Stage(
        "build_access", "Allow Cloud Build to build the service",
        "Cloud Build turns the source code into a container. It runs as the default build "
        "service account of the project. This stage reads which account that is and grants it "
        "the Cloud Run Builder role (roles/run.builder), unless it can already build.",
        [Step(["gcloud", "projects", "add-iam-policy-binding", project,
               "--member=" + build_member, "--role=roles/run.builder",
               "--condition=None", "--format=none", "--quiet"],
              unless=["gcloud", "projects", "get-iam-policy", project,
                      "--flatten=bindings[].members",
                      "--filter=bindings.members=\"%s\" AND bindings.role=(%s)"
                      % (build_member, " ".join(BUILD_ROLES)),
                      "--format=value(bindings.role)"],
              unless_output=True, retry=True)],
        optional=True,
    ))

    env_vars = ["GOOGLE_GENAI_USE_ENTERPRISE=True"]
    if dep["gemini_auth"] == "adc":
        env_vars += ["GOOGLE_CLOUD_PROJECT=" + project,
                     "GOOGLE_CLOUD_LOCATION=" + dep["gemini_location"]]
        secret_flag = "--clear-secrets"
    else:
        secret_flag = "--set-secrets=GOOGLE_API_KEY=%s:latest" % secret
    if dep["access"] == "iap":
        access_flags = ["--invoker-iam-check", "--no-allow-unauthenticated", "--iap"]
    else:
        access_flags = ["--no-invoker-iam-check", "--no-iap"]
    stages.append(Stage(
        "deploy", "Build and deploy the microservice",
        "Uploads the generated microservice, builds its container with Cloud Build, and deploys "
        "it to Cloud Run. This stage usually takes a few minutes.",
        [Step(["gcloud", "run", "deploy", service,
               "--source=" + str(source_dir),
               project_flag, "--region=" + region,
               "--service-account=" + sa_email,
               "--set-env-vars=" + ",".join(env_vars),
               secret_flag,
               "--max-instances=%d" % dep["max_instances"],
               "--memory=" + catalog.SERVICE_MEMORY,
               "--cpu=" + catalog.SERVICE_CPU,
               "--timeout=%d" % catalog.SERVICE_TIMEOUT_SECONDS,
               "--concurrency=%d" % catalog.SERVICE_CONCURRENCY]
              + access_flags + ["--quiet"])],
    ))

    if dep["access"] == "iap":
        iap_agent = "serviceAccount:service-%s@gcp-sa-iap.iam.gserviceaccount.com" % project_number
        steps = [Step(["gcloud", "run", "services", "add-iam-policy-binding", service,
                       "--region=" + region, project_flag, "--member=" + iap_agent,
                       "--role=roles/run.invoker", "--format=none", "--quiet"], retry=True)]
        for member in dep["iap_members"]:
            steps.append(Step(["gcloud", "iap", "web", "add-iam-policy-binding",
                               "--member=" + member, "--role=roles/iap.httpsResourceAccessor",
                               "--region=" + region, "--resource-type=cloud-run",
                               "--service=" + service, project_flag,
                               "--format=none", "--quiet"], retry=True))
        stages.append(Stage(
            "iap", "Grant access through IAP",
            "Lets Identity-Aware Proxy call the service, then allows the people you listed to "
            "sign in. Everyone else is refused.",
            steps,
        ))

    stages.append(Stage(
        "verify", "Check the service",
        "Reads the service URL and calls it once, to confirm that the service answers and that "
        "the access rule you chose is in force.",
        [Step(["gcloud", "run", "services", "describe", service, "--region=" + region,
               project_flag, "--format=value(status.url)"], capture="service_url")],
    ))
    return stages


# --------------------------------------------------------------------------- #
# Display
# --------------------------------------------------------------------------- #

def _quote(token: str) -> str:
    if token.startswith("--") and "=" in token:
        name, _, value = token.partition("=")
        return "%s=%s" % (name, shlex.quote(value))
    return shlex.quote(token)


def format_command(step: Step) -> str:
    """A copy-pasteable shell command, one flag per line."""
    head, flags = [], []
    for token in step.argv:
        (flags if flags or token.startswith("--") else head).append(token)
    text = " ".join(_quote(token) for token in head)
    for flag in flags:
        text += " \\\n    " + _quote(flag)
    if step.secret_stdin:
        text = "printf '%%s' \"$%s\" | %s" % (API_KEY_ENV, text)
    return text


def thinking_label(answers: Dict[str, Any]) -> str:
    level = answers["thinking_level"]
    return "default thinking level" if level == catalog.THINKING_DEFAULT else "thinking level " + level


def summarize(answers: Dict[str, Any]) -> List[Tuple[str, str]]:
    """What the plan deploys, as (label, value) rows for the review screen."""
    dep = answers["deployment"]
    task = catalog.get_task(answers["task"])
    model = catalog.get_model(answers["model"])
    decisions = task.key == "classify" and catalog.is_decisions_model(answers["model"])
    source = generator.prompt_source(answers)
    if source == "gemini":
        prompt_label = "Consolidated by Gemini Neon"
    elif source == "edited":
        prompt_label = "Edited by you"
    else:
        prompt_label = "Written from your answers"
    if decisions:
        microservice_row = ("%s. Endpoint: POST %s (online: file/gcs_uri; Decisions API)"
                            % (task.title, task.route))
        model_row = "%s, single-pass (no thinking)" % (model.name if model else answers["model"])
    else:
        microservice_row = ("%s. Endpoint: POST %s (online: file/gcs_uri; offline batch: gcs_folder)"
                            % (task.title, task.route))
        model_row = "%s, %s" % (model.name if model else answers["model"],
                                thinking_label(answers))
    rows: List[Tuple[str, str]] = [
        ("Microservice", microservice_row),
        ("Gemini model", model_row),
        ("Decision instructions" if decisions else "Prompt", prompt_label),
        ("Project", dep["project_id"]),
        ("Cloud Run service", "%s in %s" % (dep["service_name"], dep["region"])),
    ]
    if dep["access"] == "iap":
        rows.append(("Access", "Protected by IAP. Allowed: " + ", ".join(dep["iap_members"])))
    else:
        rows.append(("Access", "Open. Anyone on the internet can call the service."))
    if dep["gemini_auth"] == "adc":
        rows.append(("Gemini authentication",
                     "Application Default Credentials, as " + answers_mod.service_account_email(answers)))
        rows.append(("Gemini location", dep["gemini_location"]))
    else:
        rows.append(("Gemini authentication",
                     "API key, stored in Secret Manager as " + answers_mod.secret_name(answers)))
        rows.append(("Gemini location", "global (API key requests use the global endpoint)"))
    rows.append(("Scaling", "0 to %d instances, %s memory, %s CPU" % (
        dep["max_instances"], catalog.SERVICE_MEMORY, catalog.SERVICE_CPU)))
    return rows


def cleanup_commands(answers: Dict[str, Any]) -> List[str]:
    """Commands that remove what the plan created. The wizard never runs them."""
    dep = answers["deployment"]
    project = dep["project_id"]
    project_flag = "--project=" + project
    account = answers_mod.service_account_email(answers)
    commands = [
        "gcloud run services delete %s --region=%s %s" % (dep["service_name"], dep["region"], project_flag),
    ]
    if dep["gemini_auth"] == "adc":
        # Removing the role first keeps the project policy free of a deleted account.
        commands.append("gcloud projects remove-iam-policy-binding %s --member=serviceAccount:%s "
                        "--role=roles/aiplatform.user --condition=None" % (project, account))
    else:
        commands.append("gcloud secrets delete %s %s" % (answers_mod.secret_name(answers), project_flag))
    commands.append("gcloud iam service-accounts delete %s %s" % (account, project_flag))
    return commands
