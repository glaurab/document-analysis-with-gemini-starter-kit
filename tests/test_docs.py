"""The documentation: links, anchors, models, examples, disclaimer and stage keys."""

import re
import unittest
from pathlib import Path

from helpers import EXAMPLE_FILES, REPO_ROOT

DOCUMENTS = ("README.md", "docs/IAM.md")
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^#{1,6}\s+(.*)$", re.M)
CODE_BLOCK = re.compile(r"```.*?```", re.S)

DISCLAIMER = (
    'This code is provided "as-is" as a demonstration only to illustrate a potential solution. '
    'The code does not constitute a Google product or service of any kind, and Google offers no '
    'support, warranties, or liability of any kind with its regard. Whoever chooses to use this '
    'code accepts all responsibility related to it, including for its implementation, use, and '
    'ongoing maintenance. For the avoidance of doubt, this code is not eligible for the Google '
    'Open Source Software Vulnerability Rewards Program.'
)


def slug(heading):
    """The anchor GitHub gives to a heading."""
    text = re.sub(r"[`*_]", "", heading.strip().lower())
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(path):
    text = CODE_BLOCK.sub("", path.read_text(encoding="utf-8"))
    return {slug(heading) for heading in HEADING.findall(text)}


class DocumentationTest(unittest.TestCase):
    def test_relative_links_and_anchors_exist(self):
        checked = 0
        for name in DOCUMENTS:
            document = REPO_ROOT / name
            text = CODE_BLOCK.sub("", document.read_text(encoding="utf-8"))
            for target in LINK.findall(text):
                if re.match(r"^[a-z]+://", target):
                    continue  # External links are not followed.
                file_part, _, anchor = target.partition("#")
                path = (document.parent / file_part).resolve() if file_part else document
                self.assertTrue(path.exists(), "%s links to a missing file: %s" % (name, target))
                if anchor:
                    self.assertIn(anchor, anchors(path),
                                  "%s links to a missing section: %s" % (name, target))
                checked += 1
        self.assertGreater(checked, 10)

    def test_readme_names_all_models_examples_and_disclaimer(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for model in ("gemini-4-carbon", "gemini-4-neon", "gemini-helium", "gemini-decision-2"):
            self.assertIn(model, readme)
        self.assertIn("Decisions API", readme)
        self.assertIn(DISCLAIMER, readme)
        for example in EXAMPLE_FILES:
            self.assertIn("examples/" + example, readme)

    def test_every_stage_of_the_plan_is_documented(self):
        from helpers import example_answers
        from docwizard import plan as plan_mod

        keys = set()
        for deployment in ({}, {"gemini_auth": "api_key"}, {"access": "public"}):
            answers = example_answers(**deployment)
            keys |= {stage.key for stage in plan_mod.build_plan(answers, Path("/tmp/service"))}
        for name in DOCUMENTS:
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            for key in keys:
                self.assertIn("`%s`" % key, text, "%s does not mention the stage %s" % (name, key))


if __name__ == "__main__":
    unittest.main()
