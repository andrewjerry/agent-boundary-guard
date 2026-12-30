"""CLI entrypoint and Claude Code PostToolUse hook handler."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from .checker import BoundaryViolation, check_file, check_paths
from .config import ConfigError, load_config


def _format_text(violations: Sequence[BoundaryViolation]) -> str:
    lines = ["BOUNDARY VIOLATION:"]
    for v in violations:
        stmt = f" (`{v.statement}`)" if v.statement else ""
        lines.append(f"  - [{v.rule}] {v.file}:{v.line}{stmt}: {v.reason}")
    return "\n".join(lines)


def _format_json(violations: Sequence[BoundaryViolation]) -> str:
    return json.dumps([asdict(v) for v in violations], indent=2)


def run_claude_hook(
    *,
    config_path: str | Path | None = None,
    stdin: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Handle a Claude Code ``PostToolUse`` event from stdin.

    Returns ``0`` on clean files, non-Python files, unreadable paths, syntax errors, or
    malformed payloads. Prints violations to stderr and returns ``2`` on boundary violation.
    """
    in_stream = stdin if stdin is not None else sys.stdin
    err_stream = stderr if stderr is not None else sys.stderr

    try:
        payload = json.load(in_stream)
    except Exception:
        return 0

    if not isinstance(payload, dict):
        return 0

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0

    raw_file = tool_input.get("file_path")
    if not isinstance(raw_file, str) or not raw_file.endswith(".py"):
        return 0

    file_path = Path(raw_file)
    if not file_path.is_file():
        return 0

    try:
        config = load_config(config_path, start_dir=file_path.resolve().parent)
    except ConfigError:
        return 0

    violations = check_file(file_path, config, strict_syntax=False)
    if violations:
        print(_format_text(violations), file=err_stream)
        return 2
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-boundary-guard",
        description="AST-enforced architectural import boundary guardrails for AI coding agents.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser(
        "check",
        help="Check Python files or directories against boundary rules.",
    )
    check_parser.add_argument(
        "paths",
        nargs="*",
        help="Files or directories to check (defaults to configured source_root or config dir).",
    )
    check_parser.add_argument(
        "--config",
        dest="config_path",
        default=None,
        help="Path to .boundaries.toml or pyproject.toml.",
    )
    check_parser.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json"),
        default="text",
        help="Output format for violations (default: text).",
    )
    check_parser.add_argument(
        "--strict-syntax",
        action="store_true",
        help="Report Python SyntaxErrors as violations instead of ignoring them.",
    )

    hook_parser = subparsers.add_parser(
        "hook",
        help="Run as a Claude Code PostToolUse hook reading JSON from stdin.",
    )
    hook_parser.add_argument(
        "--config",
        dest="config_path",
        default=None,
        help="Path to .boundaries.toml or pyproject.toml.",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for ``agent-boundary-guard``."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "hook":
        return run_claude_hook(config_path=args.config_path)

    try:
        config = load_config(args.config_path)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    if args.paths:
        target_paths: list[str | Path] = list(args.paths)
    elif config.source_root:
        target_paths = [config.root_dir / config.source_root]
    else:
        target_paths = [config.root_dir]

    violations = check_paths(target_paths, config, strict_syntax=args.strict_syntax)
    if args.output_format == "json":
        print(_format_json(violations))
        return 1 if violations else 0

    if violations:
        print(_format_text(violations), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
