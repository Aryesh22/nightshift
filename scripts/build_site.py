"""Assemble the public site into dist/site/ (static files, no build tools).

Usage: uv run python scripts/build_site.py [--out dist/site]

Layout:
  dist/site/index.html      the landing page (site/)
  dist/site/viewer/         the report viewer in static mode, showing only the bundled
                            synthetic samples (there is no /api on a static host)
Upload dist/site/ to any static host (GitHub Pages, Netlify, an S3 bucket).
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
WEB = ROOT / "src" / "nightshift" / "web"
VIEWER_FILES = ["index.html", "app.js", "render.js", "tokens.css", "viewer.css", "favicon.svg"]


def build(out: Path) -> Path:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SITE, out, ignore=shutil.ignore_patterns(".DS_Store"))
    viewer = out / "viewer"
    viewer.mkdir()
    for name in VIEWER_FILES:
        shutil.copy2(WEB / name, viewer / name)
    shutil.copytree(WEB / "fonts", viewer / "fonts")
    shutil.copytree(WEB / "samples", viewer / "samples")
    if not (viewer / "samples" / "index.json").exists():
        sys.exit("samples/index.json is missing; run `uv run python samples/make_sample_report.py` first")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build_site.py")
    parser.add_argument("--out", default=str(ROOT / "dist" / "site"))
    out = build(Path(parser.parse_args(argv).out))
    print(f"site written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
