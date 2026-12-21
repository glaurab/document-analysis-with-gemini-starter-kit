"""Local web server of the wizard. Standard library only.

The server listens on the loopback interface. Because it can run gcloud with
the user's credentials, every request must carry the session token created at
start-up, come from the local page, and, when it changes something, repeat the
token in the form. Another website open in the browser cannot drive the wizard.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from . import answers as answers_mod
from . import catalog, forms, gcloud, generator, pages, synthesizer
from .plan import BUILD_SERVICE_ACCOUNT, PROJECT_NUMBER, Stage, build_plan
from .runner import Runner

COOKIE = "wizard_token"
STATIC_DIR = Path(__file__).resolve().parent / "static"
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}

# (project number, default Cloud Build service account). Either can be unknown.
ProjectFacts = Tuple[Optional[str], Optional[str]]


@dataclass
class StageRun:
    status: str = "pending"  # pending, running, done, failed, skipped
    lines: List[str] = field(default_factory=list)


class Session:
    """State of one wizard run. It lives in memory and ends with the process."""

    def __init__(self, answers: Optional[Dict[str, Any]], build_root: Path) -> None:
        self.token = secrets.token_urlsafe(24)
        self.build_root = build_root
        self.api_key: Optional[str] = None  # Never written to disk.
        self.errors: Dict[str, List[str]] = {}
        self.warnings: Dict[str, List[str]] = {}
        self.synthesis_fingerprint: Optional[str] = None
        self.gcloud_found = gcloud.find_gcloud() is not None
        self.account = gcloud.active_account() if self.gcloud_found else None
        self._project_user_set = bool(
            answers and str((answers.get("deployment") or {}).get("project_id") or "").strip()
        )
        if answers is None:
            default_proj = (
                (gcloud.adc_quota_project() or gcloud.default_project())
                if self.gcloud_found else None
            )
            answers = answers_mod.default_answers(account=self.account, project=default_proj)
        self.answers = answers
        self._facts: Dict[str, ProjectFacts] = {}
        self.cond = threading.Condition()
        self.accepted = False
        self.stages: List[Stage] = []
        self.runs: Dict[str, StageRun] = {}
        self.runner: Optional[Runner] = None

    # ------------------------------------------------------------------ plan

    def view(self, step: str = "") -> pages.View:
        if self.gcloud_found and not self.account:
            # The user may have signed in since the wizard started.
            self.account = gcloud.active_account()
        # Errors and notices are shown once, on the page that follows the action.
        return pages.View(
            token=self.token, answers=self.answers,
            errors=self.errors.pop(step, []),
            warnings=self.warnings.pop(step, []),
            account=self.account, gcloud_found=self.gcloud_found, has_api_key=bool(self.api_key))

    def synthesize(self, force: bool = False) -> None:
        """Calls Gemini Neon via local ADC when Step 2 changed or regeneration is requested."""
        fingerprint = answers_mod.documents_fingerprint(self.answers)
        if not force and fingerprint == self.synthesis_fingerprint and self.answers.get("prompt"):
            return
        if self.gcloud_found and not self._project_user_set:
            fresh_project = (
                os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
                or gcloud.adc_quota_project()
                or gcloud.default_project()
            )
            if fresh_project:
                self.answers.setdefault("deployment", {})["project_id"] = fresh_project
        result = synthesizer.consolidate(self.answers)
        self.synthesis_fingerprint = fingerprint if result.used_gemini else None
        if result.warning:
            self.warnings["microservice"] = [result.warning]
        else:
            self.warnings.pop("microservice", None)

    def project_facts(self) -> ProjectFacts:
        """(project number, build service account), read once per project.

        They let the plan name real identities before the user approves it.
        Either can be None: the runner then reads it when a stage needs it.
        """
        project = self.answers["deployment"]["project_id"]
        if not (self.gcloud_found and project):
            return None, None
        if project not in self._facts:
            with ThreadPoolExecutor(max_workers=2) as pool:
                number = pool.submit(gcloud.project_number, project)
                builder = pool.submit(gcloud.build_service_account, project)
                facts = (number.result(), builder.result())
            if not facts[0]:
                return facts  # Not readable yet. Try again on the next page load.
            self._facts[project] = facts
        return self._facts[project]

    def plan_problems(self) -> List[str]:
        problems = answers_mod.validate(self.answers)
        if self.answers["deployment"]["gemini_auth"] == "api_key" and not self.api_key:
            problems.append("Enter the Gemini API key in the Deployment step.")
        return problems

    def _plan(self, source: Path, facts: Optional[ProjectFacts] = None) -> List[Stage]:
        number, builder = facts if facts is not None else self.project_facts()
        return build_plan(self.answers, source, number or PROJECT_NUMBER,
                          builder or BUILD_SERVICE_ACCOUNT)

    def preview_plan(self, facts: Optional[ProjectFacts] = None) -> List[Stage]:
        return self._plan(generator.source_dir(self.answers, self.build_root), facts)

    def reset_plan(self) -> None:
        self.accepted = False
        self.stages, self.runs, self.runner = [], {}, None

    def accept(self) -> None:
        """Writes the service directory and freezes the plan to execute."""
        self.stages = self._plan(generator.write_service(self.answers, self.build_root))
        self.runs = {stage.key: StageRun() for stage in self.stages}
        self.runner = Runner(self.answers, api_key=self.api_key)
        self.accepted = True

    # ---------------------------------------------------------------- stages

    def running_stage(self) -> Optional[Stage]:
        for stage in self.stages:
            if self.runs[stage.key].status == "running":
                return stage
        return None

    def current_stage(self) -> Optional[Stage]:
        """The first stage that is neither done nor skipped."""
        for stage in self.stages:
            if self.runs[stage.key].status not in ("done", "skipped"):
                return stage
        return None

    def start_stage(self, key: str) -> None:
        with self.cond:
            stage = self.current_stage()
            if not stage or stage.key != key or self.running_stage():
                return
            run = self.runs[key]
            if run.status not in ("pending", "failed"):
                return
            run.status, run.lines = "running", []
        threading.Thread(target=self._work, args=(stage,), daemon=True).start()

    def skip_stage(self, key: str) -> None:
        with self.cond:
            stage = self.current_stage()
            if stage and stage.key == key and key != "deploy" \
                    and self.runs[key].status in ("pending", "failed"):
                self.runs[key].status = "skipped"
                self.cond.notify_all()

    def _work(self, stage: Stage) -> None:
        run = self.runs[stage.key]

        def emit(line: str) -> None:
            with self.cond:
                run.lines.append(line)
                self.cond.notify_all()

        try:
            assert self.runner is not None
            succeeded = self.runner.run_stage(stage, emit)
        except Exception as error:  # A stage must never leave the page waiting forever.
            emit("Unexpected error: %s" % error)
            succeeded = False
        with self.cond:
            run.status = "done" if succeeded else "failed"
            self.cond.notify_all()


def make_handler(session: Session, allowed_hosts: List[str]):

    class Handler(BaseHTTPRequestHandler):
        server_version = "DocumentAnalysisWizard"

        def log_message(self, *args: Any) -> None:  # Keep the terminal quiet.
            return

        # ------------------------------------------------------------ helpers

        def _send(self, status: int, body: str, content_type: str = "text/html; charset=utf-8",
                  headers: Optional[Dict[str, str]] = None) -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location: str, headers: Optional[Dict[str, str]] = None) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
                self.send_header(name, value)
            self.end_headers()

        def _refuse(self, status: int, message: str) -> None:
            self._send(status, pages.render_message("Request refused", message))

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in allowed_hosts

        def _token_ok(self, value: Optional[str]) -> bool:
            return bool(value) and hmac.compare_digest(value, session.token)

        def _cookie_ok(self) -> bool:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            return COOKIE in cookie and self._token_ok(cookie[COOKIE].value)

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            if origin == "null":
                return self.headers.get("Sec-Fetch-Site") == "same-origin"
            return urlsplit(origin).netloc in allowed_hosts

        # ---------------------------------------------------------------- GET

        def do_GET(self) -> None:  # noqa: N802 (name imposed by http.server)
            if not self._host_ok():
                return self._refuse(HTTPStatus.FORBIDDEN, "Open the wizard with the address "
                                                          "printed in your terminal.")
            url = urlsplit(self.path)
            if not self._cookie_ok():
                token = parse_qs(url.query).get("token", [""])[0]
                if self._token_ok(token):
                    return self._redirect(url.path or "/", {
                        "Set-Cookie": "%s=%s; Path=/; HttpOnly; SameSite=Strict"
                                      % (COOKIE, session.token)})
                return self._refuse(HTTPStatus.FORBIDDEN, "This link is missing its access token. "
                                                          "Use the address printed in your terminal.")
            path = url.path
            if path == "/static/style.css":
                return self._send(200, (STATIC_DIR / "style.css").read_text(encoding="utf-8"),
                                  "text/css; charset=utf-8")
            if path == "/answers.json":
                return self._send(200, json.dumps(session.answers, indent=2, ensure_ascii=False) + "\n",
                                  "application/json; charset=utf-8",
                                  {"Content-Disposition": "attachment; filename=\"answers.json\""})
            if path in ("", "/"):
                return self._redirect("/step/deploy" if session.accepted else "/step/task")
            if path == "/step/task":
                return self._send(200, pages.render_task(session.view("task")))
            if path == "/step/documents":
                return self._step_page("documents", pages.render_documents)
            if path == "/step/microservice":
                return self._step_page("microservice", pages.render_microservice)
            if path == "/step/deployment":
                return self._send(200, pages.render_deployment(session.view("deployment")))
            if path == "/step/review":
                return self._review()
            if path == "/step/deploy":
                if not session.accepted:
                    return self._redirect("/step/review")
                return self._deploy_page()
            self._send(HTTPStatus.NOT_FOUND, pages.render_message("Page not found",
                                                                 "This page does not exist."))

        def _step_page(self, step: str, render: Any) -> None:
            """Shows a step once the steps before it are complete. Otherwise returns to them."""
            incomplete = answers_mod.first_incomplete_step(session.answers, step)
            if incomplete:
                session.errors[incomplete] = answers_mod.validate_step(session.answers, incomplete)
                return self._redirect("/step/%s#errors" % incomplete)
            self._send(200, render(session.view(step)))

        def _review(self) -> None:
            view = session.view()
            view.errors = session.plan_problems()
            if view.errors:
                return self._send(200, pages.render_review(view, [], ""))
            project = session.answers["deployment"]["project_id"]
            facts = session.project_facts()
            if session.gcloud_found and not facts[0]:
                view.warnings.append(
                    "The wizard could not read project %s with your gcloud account. Check the "
                    "project ID, and that you are signed in with `gcloud auth login`." % project)
            stages = session.preview_plan(facts)
            source = generator.source_dir(session.answers, session.build_root)
            self._send(200, pages.render_review(view, stages, str(source)))

        def _deploy_page(self) -> None:
            """Streams the page while a stage runs, so its log appears as it is produced."""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()  # No Content-Length: the response ends when the page does.
            view = session.view()
            try:
                self._write(pages.deploy_open(view))
                for number, stage in enumerate(session.stages, start=1):
                    run = session.runs[stage.key]
                    with session.cond:
                        status = run.status
                        current = session.current_stage()
                    is_current = current is not None and current.key == stage.key
                    self._write(pages.stage_open(number, stage, status, is_current))
                    if status == "running":
                        self._write(pages.log_open())
                        final = self._tail(run)
                        self._write(pages.log_close() + pages.stage_finished(stage, final))
                        if final == "failed":
                            self._write(pages.stage_controls(stage, final, session.token))
                    else:
                        if run.lines:
                            self._write(pages.log_open() + pages.log_lines(run.lines) + pages.log_close())
                        if is_current:
                            self._write(pages.stage_controls(stage, status, session.token))
                    self._write(pages.stage_close())
                if session.stages and session.current_stage() is None:
                    url = session.runner.context.get("service_url") if session.runner else None
                    self._write(pages.deploy_done(view, url))
                self._write(pages.layout_close())
            except (BrokenPipeError, ConnectionResetError):
                return  # The browser left. The stage keeps running in the background.

        def _write(self, text: str) -> None:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()

        def _tail(self, run: StageRun) -> str:
            """Sends log lines as they arrive. Returns the final status of the stage."""
            sent = 0
            while True:
                with session.cond:
                    while len(run.lines) == sent and run.status == "running":
                        session.cond.wait(timeout=15)
                    # Read together: once the stage has ended, no line can follow.
                    lines, status = run.lines[sent:], run.status
                sent += len(lines)
                if lines:
                    self._write(pages.log_lines(lines))
                if status != "running":
                    return status

        # --------------------------------------------------------------- POST

        def do_POST(self) -> None:  # noqa: N802 (name imposed by http.server)
            if not (self._host_ok() and self._cookie_ok() and self._origin_ok()):
                return self._refuse(HTTPStatus.FORBIDDEN, "This request did not come from the wizard.")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if not 0 <= length <= forms.MAX_FORM_BYTES:
                return self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "The form is too large.")
            form = forms.Form(self.rfile.read(length))
            if not self._token_ok(form.get("csrf")):
                return self._refuse(HTTPStatus.FORBIDDEN, "This form has expired. Reload the page.")

            path = urlsplit(self.path).path
            action = form.get("action", "next")
            if path == "/deploy":
                return self._deploy_action(form.get("stage"), action)
            if path == "/step/review":
                return self._accept()
            step = path[len("/step/"):] if path.startswith("/step/") else ""
            if step in answers_mod.STEPS:
                return self._save_step(step, form, action)
            self._refuse(HTTPStatus.NOT_FOUND, "This page does not exist.")

        def _save_step(self, step: str, form: forms.Form, action: str) -> None:
            if session.running_stage():
                session.errors[step] = ["A deployment stage is running. Wait for it to finish "
                                        "before changing an answer."]
                return self._redirect("/step/" + step)
            # The documents and the definition depend on the answers of the steps before them.
            if step in ("documents", "microservice"):
                incomplete = answers_mod.first_incomplete_step(session.answers, step)
                if incomplete:
                    return self._redirect("/step/" + incomplete)
            session.reset_plan()  # Any change invalidates the accepted plan.
            api_switched = False
            if step == "task":
                previous_task = session.answers.get("task")
                previous_api = catalog.model_api(session.answers.get("model", ""))
                forms.apply_task(session.answers, form)
                if (session.answers.get("task") != previous_task
                        or catalog.model_api(session.answers.get("model", "")) != previous_api):
                    session.synthesis_fingerprint = None
                    session.warnings.pop("microservice", None)
            elif step == "documents":
                forms.apply_documents(session.answers, form)
                if action not in ("next", "back"):
                    anchor = forms.apply_documents_action(session.answers, action)
                    session.synthesis_fingerprint = None
                    session.errors[step] = []
                    return self._redirect("/step/documents" + ("#" + anchor if anchor else ""))
            elif step == "microservice":
                previous_api = catalog.model_api(session.answers.get("model", ""))
                forms.apply_microservice(session.answers, form)
                if form.has("synthesis_project") and form.get("synthesis_project").strip():
                    session._project_user_set = True
                if action == "regenerate_prompt":
                    session.synthesize(force=True)
                    session.errors[step] = []
                    return self._redirect("/step/microservice#prompt-section")
                api_switched = (
                    session.answers.get("task") == "classify"
                    and catalog.model_api(session.answers.get("model", "")) != previous_api
                )
            else:
                key = forms.apply_deployment(session.answers, form)
                session._project_user_set = True
                if key:
                    session.api_key = key

            order = list(answers_mod.STEPS)
            index = order.index(step)
            if action == "back":
                session.errors[step] = []
                return self._redirect("/step/" + order[max(index - 1, 0)])
            session.errors[step] = answers_mod.validate_step(session.answers, step)
            if step == "deployment" and session.answers["deployment"]["gemini_auth"] == "api_key" \
                    and not session.api_key:
                session.errors[step].append("Enter the Gemini API key.")
            if session.errors[step]:
                return self._redirect("/step/%s#errors" % step)
            if api_switched and session.answers.get("prompt_source") != "edited":
                session.synthesize(force=True)
                return self._redirect("/step/microservice#prompt-section")
            if step == "documents":
                session.synthesize()
            following = order[index + 1] if index + 1 < len(order) else "review"
            self._redirect("/step/" + following)

        def _accept(self) -> None:
            if session.running_stage():
                return self._redirect("/step/deploy")
            if session.plan_problems():
                return self._redirect("/step/review#errors")
            session.accept()
            self._redirect("/step/deploy")

        def _deploy_action(self, key: str, action: str) -> None:
            if not session.accepted:
                return self._redirect("/step/review")
            if action == "run":
                session.start_stage(key)
            elif action == "skip":
                session.skip_stage(key)
            self._redirect("/step/deploy#stage-" + key if key in session.runs else "/step/deploy")

    return Handler


def serve(answers: Optional[Dict[str, Any]] = None, port: int = 8765, open_browser: bool = True,
          build_root: Path = generator.DEFAULT_BUILD_ROOT) -> None:
    """Starts the wizard and blocks until Ctrl+C."""
    session = Session(answers, build_root)
    allowed_hosts: List[str] = []
    handler = make_handler(session, allowed_hosts)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)  # Port in use: take a free one.
    httpd.daemon_threads = True
    actual_port = httpd.server_address[1]
    allowed_hosts += ["127.0.0.1:%d" % actual_port, "localhost:%d" % actual_port]
    url = "http://127.0.0.1:%d/?token=%s" % (actual_port, session.token)

    print("Document microservice wizard")
    print("Open this address in your browser:\n\n  %s\n" % url)
    if not session.gcloud_found:
        print("Warning: gcloud was not found. Install the Google Cloud CLI before you deploy.")
    elif not session.account:
        print("Warning: gcloud is not signed in. Run `gcloud auth login` before you deploy.")
    else:
        print("gcloud account: %s" % session.account)
    print("Press Ctrl+C to stop the wizard.")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nWizard stopped.")
    finally:
        if session.runner:
            session.runner.terminate()
        httpd.server_close()
