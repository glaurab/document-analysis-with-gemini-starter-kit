#!/usr/bin/env python3
"""Document processing with Gemini: deployment wizard for one document microservice.

Run `python3 wizard.py` to start the wizard in your browser.
Run `python3 wizard.py --help` for the headless commands.
"""

import sys

if sys.version_info < (3, 9):
    sys.exit("The wizard needs Python 3.9 or later. You are running %s." % sys.version.split()[0])

from docwizard.cli import main  # noqa: E402 (the version check must come first)

if __name__ == "__main__":
    sys.exit(main())
