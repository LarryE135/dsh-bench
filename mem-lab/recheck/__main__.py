"""Export or verify the standalone R3 cross-session fixtures."""
import argparse
from pathlib import Path

from paired_recheck import validate_bank
from revised_bank.build import encode, load_legacy, packs
from revised_bank.verify import verify_files
from .sessions import multiday


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--output", type=Path)
    group.add_argument("--check", type=Path)
    args = parser.parse_args()
    verify_files()
    main, _ = packs(load_legacy())
    bank = {"suites": [multiday(s) for s in main["suites"]]}
    validate_bank(bank)
    expected = encode(bank)
    if args.output:
        with args.output.open("xb") as stream:
            stream.write(expected)
    if args.check and args.check.read_bytes() != expected:
        parser.error("Cross-session export differs from verified source")
    print(len(bank["suites"]), "suites,", sum(len(s["questions"]) for s in bank["suites"]), "questions")


if __name__ == "__main__":
    main()
