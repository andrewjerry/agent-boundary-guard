"""AST-enforced architectural import boundary guardrails for AI coding agents."""

from .checker import BoundaryViolation, check_file, check_paths, check_source
from .cli import run_claude_hook
from .config import BoundaryConfig, BoundaryRule, ConfigError, load_config

__all__ = [
    "BoundaryConfig",
    "BoundaryRule",
    "BoundaryViolation",
    "ConfigError",
    "check_file",
    "check_paths",
    "check_source",
    "load_config",
    "run_claude_hook",
]
