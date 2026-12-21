"""Command line of the wizard.

    python3 wizard.py                        browser wizard (default)
    python3 wizard.py plan   --answers FILE  validate, write the microservice, print the plan
    python3 wizard.py deploy --answers FILE  run the plan, stage by stage

The plan and deploy commands need no browser. They exist for automation and
for AI coding agents. When an answers file supplies natural-language `documents`
without a pre-built prompt/schema (or when `--synthesize` is passed), the CLI
calls Gemini Neon via local ADC to consolidate them first.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from . import answers as answers_mod
from . import catalog, gcloud, generator, plan as plan_mod, synthesizer
from .runner import Runner

EXIT_OK, EXIT_FAILED, EXIT_INVALID = 0, 1, 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wizard.py",
        description="Define a Gemini-powered document microservice and deploy it to Cloud Run.")
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    commands = parser.add_subparsers(dest="command")

    def add_build_dir(command: argparse.ArgumentParser) -> None:
        command.add_argument("--build-dir", type=Path, default=generator.DEFAULT_BUILD_ROOT,
                             help="Where generated microservices are written. Default: build/.")

    serve = commands.add_parser("serve", help="Start the browser wizard (default).")
    serve.add_argument("--port", type=int, default=8765, help="Local port. Default: 8765.")
    serve.add_argument("--no-browser", action="store_true",
                       help="Print the address instead of opening the browser.")
    serve.add_argument("--answers", type=Path, help="Start from a saved answers file.")
    add_build_dir(serve)

    plan = commands.add_parser(
        "plan", help="Validate answers, write the microservice, print the plan.")
    plan.add_argument("--answers", type=Path, required=True, help="Answers file (JSON).")
    plan.add_argument("--json", action="store_true", help="Print the plan as JSON.")
    plan.add_argument("--synthesize", action="store_true",
                      help="Consolidate prompt and schema with Gemini Neon via local ADC.")
    add_build_dir(plan)

    deploy = commands.add_parser("deploy", help="Run the plan from an answers file.")
    deploy.add_argument("--answers", type=Path, required=True, help="Answers file (JSON).")
    deploy.add_argument("--yes", action="store_true",
                        help="Approve every stage without asking.")
    deploy.add_argument("--dry-run", action="store_true",
                        help="Print every command without running anything.")
    deploy.add_argument("--synthesize", action="store_true",
                        help="Consolidate prompt and schema with Gemini Neon via local ADC.")
    deploy.add_argument("--skip", action="append", default=[], metavar="STAGE",
                        help="Skip a stage by its key. Repeat to skip several.")
    add_build_dir(deploy)
    return parser


def load_answers(path: Path, force_synthesize: bool = False) -> Dict[str, Any]:
    """Reads, optionally consolidates via Gemini Neon, and validates an answers file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        _fail("Cannot read %s: %s" % (path, error))
    except json.JSONDecodeError as error:
        _fail("%s is not valid JSON: %s" % (path, error))
    if not isinstance(data, dict):
        _fail("%s must contain a JSON object." % path)
    answers = answers_mod.merge_with_defaults(data)

    if answers["task"] in catalog.TASK_KEYS and (
            force_synthesize or answers_mod.needs_synthesis(answers)):
        result = synthesizer.consolidate(answers)
        if result.warning:
            print("Warning: %s" % result.warning, file=sys.stderr)

    problems = answers_mod.validate(answers)
    if problems:
        _fail("The answers in %s are not complete:\n%s"
              % (path, "\n".join("  - " + problem for problem in problems)))
    return answers


def _fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(EXIT_INVALID)


def _indent(text: str, prefix: str = "     ") -> str:
    return "\n".join(prefix + line for line in text.splitlines())


def _print_stage(number: int, stage: plan_mod.Stage, with_commands: bool = True) -> None:
    optional = " (optional)" if stage.optional else ""
    print("\n%d. %s%s  [%s]" % (number, stage.title, optional, stage.key))
    print(_indent(stage.why))
    if with_commands:
        for step in stage.steps:
            print(_indent("$ " + plan_mod.format_command(step)))


def _prepare(answers: Dict[str, Any], build_root: Path) -> List[plan_mod.Stage]:
    source = generator.write_service(answers, build_root)
    return plan_mod.build_plan(answers, source)


def command_plan(args: argparse.Namespace) -> int:
    answers = load_answers(args.answers, force_synthesize=args.synthesize)
    stages = _prepare(answers, args.build_dir)
    source = generator.source_dir(answers, args.build_dir)
    if args.json:
        print(json.dumps({
            "summary": [{"label": label, "value": value}
                        for label, value in plan_mod.summarize(answers)],
            "microservice": generator.describe(answers),
            "source_dir": str(source),
            "stages": [{
                "key": stage.key, "title": stage.title, "why": stage.why,
                "optional": stage.optional,
                "commands": [plan_mod.format_command(step) for step in stage.steps],
            } for stage in stages],
        }, indent=2, ensure_ascii=False))
        return EXIT_OK
    print("Deployment plan")
    for label, value in plan_mod.summarize(answers):
        print("  %-24s %s" % (label, value))
    print("  %-24s %s" % ("Microservice directory", source))
    decisions = (answers.get("task") == "classify"
                 and catalog.is_decisions_model(answers.get("model", "")))
    heading = "Decision instructions" if decisions else "Prompt"
    print("\n%s  [%s]" % (heading, source / "prompt.txt"))
    print(_indent(generator.effective_prompt(answers), "     | "))
    print("\nStages")
    for number, stage in enumerate(stages, start=1):
        _print_stage(number, stage)
    print("\nNothing was deployed. Run `python3 wizard.py deploy --answers %s` to deploy."
          % args.answers)
    return EXIT_OK


def _ask(stage: plan_mod.Stage) -> str:
    """Asks the user to approve a stage. Returns run, skip or quit."""
    while True:
        answer = input("     Run this stage? [y]es, [s]kip, [q]uit: ").strip().lower()
        if answer in ("y", "yes"):
            return "run"
        if answer in ("s", "skip"):
            if stage.key != "deploy":
                return "skip"
            print("     The deploy stage cannot be skipped.")
            continue
        if answer in ("q", "quit", "n", "no"):
            return "quit"
        print("     Answer y to run, s to skip, or q to stop.")


def command_deploy(args: argparse.Namespace) -> int:
    answers = load_answers(args.answers, force_synthesize=args.synthesize)
    api_key: Optional[str] = os.environ.get(plan_mod.API_KEY_ENV) or None
    needs_key = answers["deployment"]["gemini_auth"] == "api_key"
    if needs_key and not api_key and not args.dry_run:
        _fail("The answers select an API key. Export it first: export %s=..." % plan_mod.API_KEY_ENV)
    interactive = not args.yes and not args.dry_run
    if not args.dry_run:
        if not gcloud.find_gcloud():
            _fail("gcloud was not found. Install the Google Cloud CLI first.")
        if interactive and not sys.stdin.isatty():
            _fail("There is no terminal to ask for approval. Add --yes to approve every stage, "
                  "or --dry-run to print the commands.")

    stages = _prepare(answers, args.build_dir)
    unknown = set(args.skip) - {stage.key for stage in stages}
    if unknown:
        _fail("Unknown stage: %s. Stages: %s."
              % (", ".join(sorted(unknown)), ", ".join(stage.key for stage in stages)))
    if "deploy" in args.skip:
        _fail("The deploy stage cannot be skipped.")

    runner = Runner(answers, api_key=api_key, dry_run=args.dry_run)
    print("Deploying %s to project %s%s"
          % (answers["deployment"]["service_name"], answers["deployment"]["project_id"],
             " (dry run)" if args.dry_run else ""))
    for number, stage in enumerate(stages, start=1):
        # When the user approves each stage, the commands are shown before the question.
        # Otherwise the runner prints each command as it runs it.
        _print_stage(number, stage, with_commands=interactive)
        if stage.key in args.skip:
            print(_indent("Skipped (--skip)."))
            continue
        if interactive:
            decision = _ask(stage)
            if decision == "quit":
                print("Stopped before stage %d. Nothing else was changed." % number)
                return EXIT_FAILED
            if decision == "skip":
                print(_indent("Skipped."))
                continue
        if not runner.run_stage(stage, lambda line: print(_indent(line, "     | "))):
            print("\nStage %d failed: %s." % (number, stage.title), file=sys.stderr)
            return EXIT_FAILED

    if args.dry_run:
        print("\nDry run complete. Nothing was changed.")
        return EXIT_OK
    url = runner.context.get("service_url")
    print("\nThe deployment is complete.")
    if url:
        print("Service URL: %s" % url)
        print("API reference: %s/docs" % url.rstrip("/"))
    print("To remove the service later:")
    for command in plan_mod.cleanup_commands(answers):
        print("  " + command)
    return EXIT_OK


def command_serve(args: argparse.Namespace) -> int:
    from . import server  # Imported here so plan and deploy never start a server.

    answers = None
    if getattr(args, "answers", None):
        try:
            answers = answers_mod.merge_with_defaults(
                json.loads(args.answers.read_text(encoding="utf-8")))
        except (OSError, ValueError, AttributeError) as error:
            _fail("Cannot use %s: %s" % (args.answers, error))
    server.serve(answers, port=getattr(args, "port", 8765),
                 open_browser=not getattr(args, "no_browser", False),
                 build_root=args.build_dir)
    return EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    # Line buffering keeps the output live when it is piped to a file or to another program.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(line_buffering=True)
    args = build_parser().parse_args(argv)
    # gcloud receives the source directory as an absolute path.
    args.build_dir = Path(getattr(args, "build_dir", generator.DEFAULT_BUILD_ROOT)).resolve()
    if args.command == "plan":
        return command_plan(args)
    if args.command == "deploy":
        return command_deploy(args)
    return command_serve(args)
