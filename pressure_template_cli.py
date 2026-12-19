"""Local authoring CLI for user-owned LLMs; no GUI or device startup."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / "app"))
from automation_module.sequences.pressure_llm import draft_specification, inspect_draft, write_template


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("spec", "validate", "preview", "build"))
    parser.add_argument("input", nargs="?", help="Draft JSON path, or - for stdin")
    parser.add_argument("--output", type=Path, help="New template path; existing files are never overwritten")
    args = parser.parse_args(argv)
    try:
        if args.command == "spec":
            result, code = draft_specification(), 0
        else:
            if not args.input:
                parser.error("input is required")
            text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
            document, result = inspect_draft(text)
            code = 0 if result["valid"] else 2
            if args.command == "build" and document is not None:
                if args.output is None:
                    parser.error("build requires --output")
                result["output"] = str(write_template(document, args.output))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return code
    except (OSError, UnicodeError) as exc:
        print(json.dumps(dict(valid=False, issues=[dict(code="file_error", severity="error", path=str(args.output or args.input), message=str(exc))])))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
