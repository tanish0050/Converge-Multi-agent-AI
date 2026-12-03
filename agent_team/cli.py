"""Command-line interface."""

import argparse
import json
import sys

from .llm import ProviderError
from .orchestrator import run_task


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a task through a small autonomous agent team.")
    parser.add_argument("task", nargs="*", help="Task for the agent team")
    parser.add_argument("--demo", action="store_true", help="Run a local illustrative demo without a model API")
    parser.add_argument("--json", action="store_true", help="Print the full agent trace as JSON")
    args = parser.parse_args()
    task = " ".join(args.task).strip()
    if args.demo and not task:
        task = "Recommend a sensible first step for reducing cloud spending."
    if not task:
        parser.error("provide a task, or use --demo")
    try:
        result = run_task(task, demo=args.demo)
    except ProviderError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    for item in result["agents"]:
        print(f"\n{'=' * 12} {item['agent']} {'=' * 12}\n{item['output']}")


if __name__ == "__main__":
    main()
