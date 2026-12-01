"""Shared helpers for the tests."""

import copy
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from docwizard import answers as answers_mod  # noqa: E402

EXAMPLES = REPO_ROOT / "examples"
EXAMPLE_FILES = sorted(path.name for path in EXAMPLES.glob("*.json"))
# The example used for each task.
EXAMPLE_OF = {
    "ocr": "ocr.european-forms.json",
    "extract": "extraction.irs-w4.json",
    "classify": "classification.us-tax.json",
    "split": "splitting.uk-payroll.json",
}


def example_answers(task="extract", name=None, **deployment):
    """A complete, valid set of answers for a task. Keyword arguments override deployment values."""
    data = json.loads((EXAMPLES / (name or EXAMPLE_OF[task])).read_text(encoding="utf-8"))
    answers = answers_mod.merge_with_defaults(copy.deepcopy(data))
    answers["deployment"]["project_id"] = "demo-project"
    answers["deployment"].update(deployment)
    return answers_mod.normalize(answers)
