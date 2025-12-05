#!/usr/bin/env python3
"""
CLI entrypoint that wires the Moodle MBZ → OLX converter together.
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .converter import MBZToOLXConverter

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Basic converter from Moodle MBZ exports to a lightweight OLX tarball."
    )
    parser.add_argument(
        "source",
        type=Path,
        help="Path to an extracted MBZ folder (or zipped .mbz file).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("mbz_export.olx.tar.gz"),
        help="Destination path for the OLX `.tar.gz` export.",
    )
    args = parser.parse_args()

    try:
        MBZToOLXConverter().convert(args.source, args.output)
    except Exception as exc:
        logging.error("conversion failed: %s", exc)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
