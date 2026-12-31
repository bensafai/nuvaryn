"""Rewrite the repository-relative links of README.md to absolute ones at a release tag.

PyPI shows the README without the repository around it, so relative links and images are dead there.
The release workflow runs this in its own checkout right before the build. Nothing is committed.

Usage: python scripts/release_readme.py v0.1.0
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = "bensafai/nuvaryn"
RELATIVE = r"(?!https?:|#|mailto:)"
LINK = re.compile(rf"(\]\(|href=\"){RELATIVE}")
IMAGE = re.compile(rf"((?:src|srcset)=\"){RELATIVE}")


def absolute(text: str, tag: str) -> str:
    text = LINK.sub(rf"\g<1>https://github.com/{REPO}/blob/{tag}/", text)
    return IMAGE.sub(rf"\g<1>https://raw.githubusercontent.com/{REPO}/{tag}/", text)


if __name__ == "__main__":
    readme = Path(__file__).resolve().parents[1] / "README.md"
    readme.write_text(absolute(readme.read_text(encoding="utf-8"), sys.argv[1]), encoding="utf-8")
