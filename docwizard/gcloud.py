"""Thin helpers around the gcloud command line."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple


def find_gcloud() -> Optional[str]:
    """Path of the gcloud executable, or None when it is not installed."""
    return shutil.which("gcloud")


def gcloud_env() -> dict:
    """Environment for gcloud subprocesses: never wait for keyboard input."""
    env = dict(os.environ)
    env["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
    return env


def read(args: List[str], timeout: int = 60) -> Tuple[int, str, str]:
    """Runs a read-only gcloud command. Returns (exit code, stdout, stderr)."""
    executable = find_gcloud()
    if not executable:
        return 127, "", "gcloud is not installed or not on the PATH."
    try:
        done = subprocess.run(
            [executable] + args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=gcloud_env(),
        )
    except subprocess.TimeoutExpired:
        return 124, "", "gcloud did not answer within %d seconds." % timeout
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def active_account() -> Optional[str]:
    code, out, _ = read(["auth", "list", "--filter=status:ACTIVE", "--format=value(account)"])
    # Keep only a line that is an account, whatever else gcloud may print.
    accounts = [line.strip() for line in out.splitlines() if "@" in line and " " not in line.strip()]
    return accounts[-1] if code == 0 and accounts else None


def default_project() -> Optional[str]:
    env_project = os.environ.get("CLOUDSDK_CORE_PROJECT", "").strip()
    if env_project and env_project != "(unset)" and " " not in env_project:
        return env_project
    code, out, _ = read([
        "config", "configurations", "list",
        "--filter=is_active=true",
        "--format=value(properties.core.project)",
    ])
    value = out.splitlines()[-1].strip() if code == 0 and out else ""
    return value if value and value != "(unset)" and " " not in value else None


def project_number(project_id: str) -> Optional[str]:
    code, out, _ = read(["projects", "describe", project_id, "--format=value(projectNumber)"])
    number = out.splitlines()[-1].strip() if code == 0 and out else ""
    return number if number.isdigit() else None


def build_service_account(project_id: str) -> Optional[str]:
    """The account Cloud Build runs as by default in this project.

    Depending on the project, it is the Compute Engine default service account or
    the legacy Cloud Build service account. Returns None when it cannot be read,
    for example before the Cloud Build API is enabled.
    """
    code, out, _ = read(["builds", "get-default-service-account", "--project=" + project_id,
                         "--format=value(serviceAccountEmail)"])
    line = out.splitlines()[-1].strip() if code == 0 and out else ""
    email = line.rsplit("/", 1)[-1]  # projects/NUMBER/serviceAccounts/EMAIL
    return email if "@" in email and " " not in email else None


def adc_access_token() -> Tuple[Optional[str], str]:
    """Reads an Application Default Credentials bearer token via gcloud.

    Returns (token, "") on success, or (None, error_message) when ADC is unavailable.
    """
    code, out, err = read(["auth", "application-default", "print-access-token"], timeout=20)
    token = out.splitlines()[-1].strip() if code == 0 and out else ""
    if token and " " not in token:
        return token, ""
    return None, err or "Application Default Credentials are not available."


def adc_quota_project() -> Optional[str]:
    """Quota project recorded in local Application Default Credentials, if any."""
    paths = []
    env_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path:
        paths.append(Path(env_path))
    paths.append(Path.home() / ".config" / "gcloud" / "application_default_credentials.json")
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        project = str(data.get("quota_project_id") or data.get("project_id") or "").strip()
        if project and " " not in project:
            return project
    return None
