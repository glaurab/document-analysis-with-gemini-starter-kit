"""Runs the stages of a deployment plan, one gcloud command at a time.

Commands are executed without a shell, from argument lists, so no value typed
in the wizard is ever interpreted by a shell. The Gemini API key, when there is
one, only travels on the standard input of gcloud and is removed from the log.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import gcloud
from .plan import BUILD_SERVICE_ACCOUNT, PROJECT_NUMBER, Stage, Step, format_command

Emit = Callable[[str], None]

RETRY_ATTEMPTS = 4
RETRY_DELAY_SECONDS = 5
VERIFY_ATTEMPTS = 8
# A command that runs longer than this reports that it is still alive, at this interval.
HEARTBEAT_SECONDS = 60
FAILURE_HINT = ("Fix the cause shown above, then retry this stage. "
                "The roles each stage needs are listed in docs/IAM.md.")
# gcloud draws its progress as a long run of dots. Three are enough in a log.
_PROGRESS_DOTS = re.compile(r"\.{4,}")


def _elapsed(seconds: float) -> str:
    return "%d s" % seconds if seconds < 60 else "%d min" % (seconds // 60)


def _tidy(line: str) -> str:
    return _PROGRESS_DOTS.sub("...", line)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Reports a redirect as a status code instead of following it."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def http_status(url: str, timeout: int = 20) -> Tuple[int, str]:
    """Returns (status code, start of the body). Status 0 means no HTTP answer."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(url, timeout=timeout) as response:
            return response.status, response.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, ""
    except (urllib.error.URLError, OSError) as error:
        return 0, str(error)


class Runner:
    def __init__(self, answers: Dict[str, Any], api_key: Optional[str] = None,
                 dry_run: bool = False, sleep: Callable[[float], None] = time.sleep) -> None:
        self.answers = answers
        self.api_key = api_key or None
        self.dry_run = dry_run
        self.context: Dict[str, str] = {}
        self._sleep = sleep
        self._process: Optional[subprocess.Popen] = None

    # ----------------------------------------------------------------- stages

    def run_stage(self, stage: Stage, emit: Emit) -> bool:
        """Runs every step of a stage. Stops at the first failure."""
        for step in stage.steps:
            if not self._run_step(step, emit):
                if not self.dry_run:
                    emit(FAILURE_HINT)
                return False
        if stage.key == "verify" and not self.dry_run:
            return self._verify(emit)
        return True

    def terminate(self) -> None:
        """Stops the command in progress, if any."""
        process = self._process
        if process and process.poll() is None:
            process.terminate()

    # ------------------------------------------------------------------ steps

    def _run_step(self, step: Step, emit: Emit) -> bool:
        argv = self._resolve(step.argv, emit)
        if argv is None:
            return False
        emit("$ " + format_command(Step(argv, secret_stdin=step.secret_stdin)))
        if self.dry_run:
            emit("(dry run: not executed)")
            return True
        if step.secret_stdin and not self.api_key:
            emit("The Gemini API key is missing. Enter it in the deployment step, or set the "
                 "GEMINI_API_KEY environment variable in headless mode.")
            return False
        if step.unless is not None:
            check = self._resolve(step.unless, emit)
            if check is not None and self._in_place(check, step.unless_output):
                emit("Already in place. The command above was not run.")
                return True

        attempts = RETRY_ATTEMPTS if step.retry else 1
        for attempt in range(1, attempts + 1):
            if step.capture:
                ok = self._run_captured(argv, step.capture, emit)
            else:
                ok = self._run_streamed(argv, self.api_key if step.secret_stdin else None, emit) == 0
            if ok:
                return True
            if attempt < attempts:
                emit("Not ready yet. Retrying in %d seconds (attempt %d of %d)."
                     % (RETRY_DELAY_SECONDS, attempt + 1, attempts))
                self._sleep(RETRY_DELAY_SECONDS)
        return False

    def _resolve(self, argv: List[str], emit: Emit) -> Optional[List[str]]:
        """Replaces placeholders with values read from the project.

        Returns None when a value cannot be read. A dry run reads nothing and
        keeps the placeholders.
        """
        resolved = list(argv)
        for placeholder, read in ((PROJECT_NUMBER, self._project_number),
                                  (BUILD_SERVICE_ACCOUNT, self._build_account)):
            if not any(placeholder in token for token in resolved):
                continue
            if self.dry_run:
                continue
            value = read(emit)
            if not value:
                return None
            resolved = [token.replace(placeholder, value) for token in resolved]
        return resolved

    def _project_number(self, emit: Emit) -> Optional[str]:
        number = self.context.get("project_number")
        if not number:
            number = gcloud.project_number(self.answers["deployment"]["project_id"])
            if not number:
                emit("Could not read the project number. Check the project ID and your access.")
                return None
            self.context["project_number"] = number
        return number

    def _build_account(self, emit: Emit) -> Optional[str]:
        account = self.context.get("build_service_account")
        if not account:
            account = gcloud.build_service_account(self.answers["deployment"]["project_id"])
            if not account:
                # Cloud Build falls back to the Compute Engine default service account.
                number = self._project_number(emit)
                if not number:
                    return None
                account = "%s-compute@developer.gserviceaccount.com" % number
            self.context["build_service_account"] = account
            emit("Cloud Build runs as %s." % account)
        return account

    def _executable(self, argv: List[str]) -> List[str]:
        if argv and argv[0] == "gcloud":
            return [gcloud.find_gcloud() or "gcloud"] + argv[1:]
        return argv

    def _in_place(self, argv: List[str], needs_output: bool) -> bool:
        """Runs a read-only check. True when what the step would do is already done."""
        try:
            done = subprocess.run(self._executable(argv), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, env=gcloud.gcloud_env())
        except OSError:
            return False
        return done.returncode == 0 and (not needs_output or bool(done.stdout.strip()))

    def _run_captured(self, argv: List[str], name: str, emit: Emit) -> bool:
        try:
            done = subprocess.run(self._executable(argv), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, env=gcloud.gcloud_env())
        except OSError as error:
            emit("Could not start the command: %s" % error)
            return False
        for line in (done.stderr + done.stdout).splitlines():
            if line.strip():
                emit(self._redact(line))
        lines = [line.strip() for line in done.stdout.splitlines() if line.strip()]
        value = lines[-1] if lines else ""
        if done.returncode != 0:
            return False
        if not value:
            emit("The command returned nothing. Run `gcloud auth login`, then retry.")
            return False
        self.context[name] = value
        return True

    def _run_streamed(self, argv: List[str], stdin_text: Optional[str], emit: Emit) -> int:
        try:
            process = subprocess.Popen(
                self._executable(argv),
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                env=gcloud.gcloud_env(),
            )
        except OSError as error:
            emit("Could not start the command: %s" % error)
            return 127
        self._process = process
        started = time.monotonic()
        ended = threading.Event()

        def heartbeat() -> None:
            # gcloud prints nothing while a build runs. Show that the command is still alive.
            while not ended.wait(HEARTBEAT_SECONDS):
                emit("Still running (%s)." % _elapsed(time.monotonic() - started))

        pulse = threading.Thread(target=heartbeat, daemon=True)
        pulse.start()
        try:
            with process:  # Closes the pipes and waits for the command to end.
                if stdin_text is not None and process.stdin is not None:
                    try:
                        process.stdin.write(stdin_text)
                        process.stdin.close()
                    except (BrokenPipeError, OSError):
                        pass
                assert process.stdout is not None
                for line in process.stdout:
                    emit(self._redact(_tidy(line.rstrip("\r\n"))))
        finally:
            ended.set()
            pulse.join()
            self._process = None
        return process.returncode

    def _redact(self, text: str) -> str:
        if self.api_key and self.api_key in text:
            return text.replace(self.api_key, "[redacted]")
        return text

    # ----------------------------------------------------------------- verify

    def _verify(self, emit: Emit) -> bool:
        url = self.context.get("service_url", "")
        if not url.startswith("https://"):
            emit("The service has no URL yet. Deploy it first.")
            return False
        base = url.rstrip("/")
        health = base + "/health"
        protected = self.answers["deployment"]["access"] == "iap"
        status = 0
        for attempt in range(1, VERIFY_ATTEMPTS + 1):
            status, _ = http_status(health)
            emit("GET %s -> %s" % (health, status or "no answer"))
            if protected and status in (302, 401, 403):
                emit("IAP is in front of the service: a request without sign-in is refused.")
                emit("Open %s/docs in a browser and sign in with an allowed account." % base)
                return True
            if not protected and status == 200:
                emit("The service is up and answers without sign-in.")
                emit("API reference: %s/docs" % base)
                return True
            if attempt < VERIFY_ATTEMPTS:
                self._sleep(RETRY_DELAY_SECONDS)
        if protected and status == 200:
            emit("The service answered without sign-in, so IAP is not enforced. "
                 "Run the deployment stage again.")
        elif not protected and status in (401, 403):
            emit("The service refuses public requests. An organization policy may forbid public "
                 "services in this project. Choose IAP in the wizard instead.")
        else:
            emit("The service did not answer as expected.")
        return False
