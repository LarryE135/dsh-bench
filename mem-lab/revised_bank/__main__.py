"""python -m revised_bank [--output <new-directory> | --check <existing-directory>]"""
import argparse
from pathlib import Path

from .build import artifacts
from .verify import verify_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="Create a fresh directory containing both banks and the crosswalk")
    mode.add_argument("--check", type=Path, help="Validate an earlier export without modifying it")
    args = parser.parse_args()
    if args.output is not None:
        verify_files()
        args.output.mkdir(parents=True, exist_ok=False)
        for name, data in artifacts().items():
            with (args.output / name).open("xb") as f:
                f.write(data)
    print(verify_files(args.output or args.check))


if __name__ == "__main__":
    main()
