#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Entry point of github-orchestrator: orc.py <group> <command> [args]. Prints exactly one JSON object.

This file must stay parseable by old Python versions, so the version guard below can answer instead of a SyntaxError.
"""

import sys

if sys.version_info < (3, 8):
    sys.stdout.write('{"ok": false, "error": "python_too_old", '
                     '"message": "Can Python 3.8 tro len. Hay chay lai bang py -3 (Windows) hoac python3."}\n')
    sys.exit(3)

from orclib.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
