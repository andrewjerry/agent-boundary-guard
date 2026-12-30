"""Declarative boundary policy configuration loading."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

RuleKind = Literal["forbid", "allow_only"]

DEFAULT_CONFIG_FILENAMES = (".boundaries.toml", "pyproject.toml")


class ConfigError(ValueError):
    """Raised when a boundary guard configuration file is missing or invalid."""


@dataclass(frozen=True, slots=True)
class BoundaryRule:
    """Single import boundary rule evaluated against parsed Python ASTs."""

    name: str
    kind: RuleKind
    targets: tuple[str, ...]
    reason: str
    from_globs: tuple[str, ...] = ()
    source_modules: tuple[str, ...] = ()
    allowed_globs: tuple[str, ...] = ()
    allowed_modules: tuple[str, ...] = ()
    check_dynamic_imports: bool = False


@dataclass(frozen=True, slots=True)
class BoundaryConfig:
    """Loaded boundary guard configuration and resolved root directory."""

    rules: tuple[BoundaryRule, ...]
    source_root: str | None = None
    package_roots: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    root_dir: Path = field(default_factory=Path.cwd)


def _as_str_tuple(raw: Any, field_name: str, rule_name: str | None = None) -> tuple[str, ...]:
    ctx = f"rule {rule_name!r}" if rule_name else "config"
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise ConfigError(f"{ctx}: {field_name!r} must be a list of non-empty strings")
    return tuple(item.strip() for item in raw)


def _parse_rule(raw: Any, index: int) -> BoundaryRule:
    if not isinstance(raw, dict):
        raise ConfigError(f"rules[{index}] must be a table")

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ConfigError(f"rules[{index}]: 'name' must be a non-empty string")
    name = name.strip()

    kind = raw.get("kind")
    if kind not in ("forbid", "allow_only"):
        raise ConfigError(f"rule {name!r}: 'kind' must be 'forbid' or 'allow_only'")

    targets = _as_str_tuple(raw.get("targets"), "targets", name)
    if not targets:
        raise ConfigError(f"rule {name!r}: 'targets' must contain at least one module name")

    reason = raw.get("reason") or raw.get("message")
    if not isinstance(reason, str) or not reason.strip():
        raise ConfigError(f"rule {name!r}: 'reason' (or 'message') must be a non-empty string")
    reason = reason.strip()

    from_globs = _as_str_tuple(raw.get("from_globs"), "from_globs", name)
    source_modules = _as_str_tuple(raw.get("source_modules"), "source_modules", name)
    allowed_globs = _as_str_tuple(raw.get("allowed_globs"), "allowed_globs", name)
    allowed_modules = _as_str_tuple(raw.get("allowed_modules"), "allowed_modules", name)

    check_dynamic = raw.get("check_dynamic_imports", False)
    if not isinstance(check_dynamic, bool):
        raise ConfigError(f"rule {name!r}: 'check_dynamic_imports' must be a boolean")

    return BoundaryRule(
        name=name,
        kind=kind,
        targets=targets,
        reason=reason,
        from_globs=from_globs,
        source_modules=source_modules,
        allowed_globs=allowed_globs,
        allowed_modules=allowed_modules,
        check_dynamic_imports=check_dynamic,
    )


def _discover_config(start_dir: Path) -> Path:
    for candidate_dir in (start_dir, *start_dir.parents):
        boundaries_path = candidate_dir / ".boundaries.toml"
        if boundaries_path.is_file():
            return boundaries_path
        pyproject_path = candidate_dir / "pyproject.toml"
        if pyproject_path.is_file():
            try:
                data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            tool = data.get("tool")
            if isinstance(tool, dict) and "boundary-guard" in tool:
                return pyproject_path
    raise ConfigError(
        f"No .boundaries.toml or [tool.boundary-guard] section found from {start_dir}"
    )


def load_config(
    config_path: str | Path | None = None, *, start_dir: Path | None = None
) -> BoundaryConfig:
    """Load boundary configuration from `.boundaries.toml` or `[tool.boundary-guard]`.

    When ``config_path`` is omitted, searches ``start_dir`` (default: current working directory)
    and its parent directories for ``.boundaries.toml`` first, then ``pyproject.toml`` containing
    a ``[tool.boundary-guard]`` table.
    """
    if config_path is None:
        resolved = _discover_config((start_dir or Path.cwd()).resolve())
    else:
        resolved = Path(config_path).expanduser().resolve()
        if not resolved.is_file():
            raise ConfigError(f"Configuration file not found: {resolved}")

    try:
        raw_data = tomllib.loads(resolved.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"Unable to read configuration file {resolved}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {resolved}: {exc}") from exc

    if resolved.name == "pyproject.toml":
        tool = raw_data.get("tool")
        section = tool.get("boundary-guard") if isinstance(tool, dict) else None
        if not isinstance(section, dict):
            raise ConfigError(f"Missing [tool.boundary-guard] table in {resolved}")
        data: dict[str, Any] = section
    else:
        data = raw_data

    source_root = data.get("source_root")
    if source_root is not None and (not isinstance(source_root, str) or not source_root.strip()):
        raise ConfigError("config: 'source_root' must be a non-empty string")

    package_roots = _as_str_tuple(data.get("package_roots"), "package_roots")
    exclude = _as_str_tuple(data.get("exclude"), "exclude")

    raw_rules = data.get("rules")
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ConfigError("config: 'rules' must be a non-empty list of rule tables")

    rules = tuple(_parse_rule(item, idx) for idx, item in enumerate(raw_rules))

    return BoundaryConfig(
        rules=rules,
        source_root=source_root.strip() if isinstance(source_root, str) else None,
        package_roots=package_roots,
        exclude=exclude,
        root_dir=resolved.parent,
    )
