"""AST-based Python import boundary checking and relative import resolution."""

from __future__ import annotations

import ast
import fnmatch
from dataclasses import dataclass
from pathlib import Path

from .config import BoundaryConfig, BoundaryRule


@dataclass(frozen=True, slots=True)
class BoundaryViolation:
    """Single rule violation (or strict-mode syntax error) detected in a Python file."""

    rule: str
    file: str
    line: int
    imported: str
    statement: str
    reason: str


@dataclass(frozen=True, slots=True)
class _ExtractedImport:
    line: int
    targets: tuple[str, ...]
    statement: str
    dynamic: bool = False


def _match_glob(path_posix: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob pattern with proper ``**`` semantics."""
    normalized_path = path_posix.lstrip("./")
    normalized_pattern = pattern.replace("\\", "/").lstrip("./")

    if normalized_pattern.endswith("/**"):
        prefix = normalized_pattern[:-3]
        if prefix.startswith("**/"):
            inner = prefix[3:]
            return (
                normalized_path == inner
                or normalized_path.startswith(inner + "/")
                or f"/{inner}/" in f"/{normalized_path}"
                or normalized_path.endswith(f"/{inner}")
            )
        return normalized_path == prefix or normalized_path.startswith(prefix + "/")

    if fnmatch.fnmatchcase(normalized_path, normalized_pattern):
        return True

    # Support zero-directory matches for patterns like "a/**/b.py" matching "a/b.py".
    collapsed = normalized_pattern.replace("/**/", "/")
    if collapsed != normalized_pattern and fnmatch.fnmatchcase(normalized_path, collapsed):
        return True

    # Match patterns starting with "**/" against top-level paths too.
    return normalized_pattern.startswith("**/") and fnmatch.fnmatchcase(
        normalized_path, normalized_pattern[3:]
    )


def _module_matches(module_name: str, target: str) -> bool:
    return module_name == target or module_name.startswith(target + ".")


def _path_context(file_path: Path, config: BoundaryConfig) -> tuple[str, tuple[str, ...]]:
    """Return ``(rel_posix, package_parts)`` for ``file_path`` under ``config``."""
    resolved = file_path.expanduser().resolve()
    root_dir = config.root_dir.resolve()

    if config.source_root:
        src_root = (root_dir / config.source_root).resolve()
        if resolved.is_relative_to(src_root):
            rel_posix = resolved.relative_to(src_root).as_posix()
        elif resolved.is_relative_to(root_dir):
            rel_posix = resolved.relative_to(root_dir).as_posix()
        else:
            rel_posix = resolved.as_posix()
    elif resolved.is_relative_to(root_dir):
        rel_posix = resolved.relative_to(root_dir).as_posix()
    else:
        rel_posix = resolved.as_posix()

    pkg_base: Path | None = None
    if config.package_roots:
        for pr in config.package_roots:
            candidate = (root_dir / pr).resolve()
            if resolved.is_relative_to(candidate):
                pkg_base = candidate
                break
    elif config.source_root:
        candidate = (root_dir / config.source_root).resolve()
        if resolved.is_relative_to(candidate):
            pkg_base = candidate
    elif resolved.is_relative_to(root_dir):
        pkg_base = root_dir

    if pkg_base is not None:
        rel_parts = resolved.relative_to(pkg_base).parts
    else:
        rel_parts = resolved.parts[-2:] if len(resolved.parts) >= 2 else resolved.parts

    # Package directory parts (excluding filename, including package dir for __init__.py).
    pkg_parts = rel_parts[:-1] if rel_parts and rel_parts[-1].endswith(".py") else rel_parts

    return rel_posix, pkg_parts


def _file_module_name(file_path: Path, config: BoundaryConfig) -> str:
    """Return the dotted module name for ``file_path`` relative to package/source root."""
    resolved = file_path.expanduser().resolve()
    root_dir = config.root_dir.resolve()

    pkg_base: Path | None = None
    if config.package_roots:
        for pr in config.package_roots:
            candidate = (root_dir / pr).resolve()
            if resolved.is_relative_to(candidate):
                pkg_base = candidate
                break
    elif config.source_root:
        candidate = (root_dir / config.source_root).resolve()
        if resolved.is_relative_to(candidate):
            pkg_base = candidate
    elif resolved.is_relative_to(root_dir):
        pkg_base = root_dir

    if pkg_base is not None:
        parts = list(resolved.relative_to(pkg_base).parts)
    else:
        parts = list(resolved.parts)

    if parts and parts[-1].endswith(".py"):
        stem = parts[-1][:-3]
        if stem == "__init__":
            parts = parts[:-1]
        else:
            parts[-1] = stem
    return ".".join(p for p in parts if p and p != "/")


def _resolve_relative_base(pkg_parts: tuple[str, ...], level: int) -> tuple[str, ...]:
    """Resolve the package prefix for a relative import of depth ``level``.

    When ``level`` climbs above ``pkg_parts``, clamp to an empty prefix so relative-escape
    attempts (e.g. ``from ....billing import charge``) still match top-level target rules.
    """
    up = level - 1
    if up <= 0:
        return pkg_parts
    if up >= len(pkg_parts):
        return ()
    return pkg_parts[:-up]


def _resolve_relative_string(spec: str, pkg_parts: tuple[str, ...], package: str | None) -> str:
    stripped = spec.lstrip(".")
    level = len(spec) - len(stripped)
    if level == 0:
        return spec

    anchor = tuple(part for part in package.split(".") if part) if package else pkg_parts
    base = _resolve_relative_base(anchor, level)
    if stripped:
        return ".".join((*base, stripped))
    return ".".join(base)


def _extract_string_arg(call: ast.Call, pos: int, kw_name: str) -> str | None:
    if len(call.args) > pos:
        arg = call.args[pos]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
        return None
    for kw in call.keywords:
        if (
            kw.arg == kw_name
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value.value
    return None


def _extract_imports(tree: ast.AST, pkg_parts: tuple[str, ...]) -> list[_ExtractedImport]:
    """Extract all static and literal dynamic imports from a parsed Python AST."""
    extracted: list[_ExtractedImport] = []
    importlib_aliases: set[str] = set()
    import_module_aliases: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                extracted.append(
                    _ExtractedImport(
                        line=node.lineno,
                        targets=(alias.name,),
                        statement=f"import {alias.name}",
                    )
                )
                if alias.name == "importlib":
                    importlib_aliases.add(alias.asname or "importlib")

        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names = [alias.name for alias in node.names]
            joined_names = ", ".join(names)

            if node.level == 0:
                targets: list[str] = []
                if mod:
                    targets.append(mod)
                for name in names:
                    if name == "*":
                        continue
                    targets.append(f"{mod}.{name}" if mod else name)
                extracted.append(
                    _ExtractedImport(
                        line=node.lineno,
                        targets=tuple(targets),
                        statement=f"from {mod} import {joined_names}",
                    )
                )
                if mod == "importlib":
                    for alias in node.names:
                        if alias.name == "import_module":
                            import_module_aliases.add(alias.asname or "import_module")
            else:
                dots = "." * node.level
                base = _resolve_relative_base(pkg_parts, node.level)
                resolved_mod = ".".join((*base, mod)) if mod else ".".join(base)
                targets = []
                if resolved_mod:
                    targets.append(resolved_mod)
                for name in names:
                    if name == "*":
                        continue
                    targets.append(f"{resolved_mod}.{name}" if resolved_mod else name)
                extracted.append(
                    _ExtractedImport(
                        line=node.lineno,
                        targets=tuple(targets),
                        statement=f"from {dots}{mod} import {joined_names}",
                    )
                )

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "__import__":
            spec = _extract_string_arg(node, 0, "name")
            if spec:
                extracted.append(
                    _ExtractedImport(
                        line=node.lineno,
                        targets=(spec,),
                        statement=f'__import__("{spec}")',
                        dynamic=True,
                    )
                )
        elif (
            isinstance(func, ast.Attribute)
            and func.attr == "import_module"
            and isinstance(func.value, ast.Name)
            and func.value.id in (importlib_aliases | {"importlib"})
        ):
            spec = _extract_string_arg(node, 0, "name")
            if spec:
                package = _extract_string_arg(node, 1, "package")
                resolved = _resolve_relative_string(spec, pkg_parts, package)
                extracted.append(
                    _ExtractedImport(
                        line=node.lineno,
                        targets=(resolved,),
                        statement=f'{func.value.id}.import_module("{spec}")',
                        dynamic=True,
                    )
                )
        elif isinstance(func, ast.Name) and func.id in import_module_aliases:
            spec = _extract_string_arg(node, 0, "name")
            if spec:
                package = _extract_string_arg(node, 1, "package")
                resolved = _resolve_relative_string(spec, pkg_parts, package)
                extracted.append(
                    _ExtractedImport(
                        line=node.lineno,
                        targets=(resolved,),
                        statement=f'{func.id}("{spec}")',
                        dynamic=True,
                    )
                )

    return extracted


def _rule_applies(
    rule: BoundaryRule,
    rel_posix: str,
    file_module: str,
) -> bool:
    if rule.kind == "forbid":
        if not rule.from_globs and not rule.source_modules:
            return True
        glob_hit = any(_match_glob(rel_posix, pat) for pat in rule.from_globs)
        mod_hit = any(_module_matches(file_module, mod) for mod in rule.source_modules)
        return glob_hit or mod_hit

    # allow_only: applies to every file NOT in the allowlist.
    allowed_glob = any(_match_glob(rel_posix, pat) for pat in rule.allowed_globs)
    allowed_mod = any(_module_matches(file_module, mod) for mod in rule.allowed_modules)
    return not (allowed_glob or allowed_mod)


def _is_excluded(rel_posix: str, config: BoundaryConfig) -> bool:
    return any(_match_glob(rel_posix, pat) for pat in config.exclude)


def check_source(
    source: str,
    file_path: str | Path,
    config: BoundaryConfig,
    *,
    strict_syntax: bool = False,
) -> list[BoundaryViolation]:
    """Check Python source text against ``config`` rules."""
    path = Path(file_path)
    rel_posix, pkg_parts = _path_context(path, config)
    if _is_excluded(rel_posix, config):
        return []

    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        if strict_syntax:
            return [
                BoundaryViolation(
                    rule="syntax-error",
                    file=rel_posix,
                    line=exc.lineno or 1,
                    imported="",
                    statement=(exc.text or "").strip(),
                    reason=f"Syntax error while parsing file: {exc.msg}",
                )
            ]
        return []

    file_module = _file_module_name(path, config)
    imports = _extract_imports(tree, pkg_parts)
    violations: list[BoundaryViolation] = []

    for rule in config.rules:
        if not _rule_applies(rule, rel_posix, file_module):
            continue
        for imp in imports:
            if imp.dynamic and not rule.check_dynamic_imports:
                continue
            matched_target: str | None = None
            for candidate in imp.targets:
                for forbidden in rule.targets:
                    if _module_matches(candidate, forbidden):
                        matched_target = candidate
                        break
                if matched_target is not None:
                    break
            if matched_target is not None:
                violations.append(
                    BoundaryViolation(
                        rule=rule.name,
                        file=rel_posix,
                        line=imp.line,
                        imported=matched_target,
                        statement=imp.statement,
                        reason=rule.reason,
                    )
                )

    return violations


def check_file(
    file_path: str | Path,
    config: BoundaryConfig,
    *,
    strict_syntax: bool = False,
) -> list[BoundaryViolation]:
    """Read and check a single Python file against ``config`` rules."""
    path = Path(file_path)
    if not path.is_file() or path.suffix != ".py":
        return []
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    return check_source(source, path, config, strict_syntax=strict_syntax)


def _iter_python_files(paths: list[Path]) -> list[Path]:
    discovered: list[Path] = []
    seen: set[Path] = set()
    for target in paths:
        if not target.exists():
            continue
        if target.is_file():
            if target.suffix == ".py":
                resolved = target.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    discovered.append(target)
        elif target.is_dir():
            for py_file in sorted(target.rglob("*.py")):
                if py_file.is_file():
                    resolved = py_file.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        discovered.append(py_file)
    return discovered


def check_paths(
    paths: list[str | Path],
    config: BoundaryConfig,
    *,
    strict_syntax: bool = False,
) -> list[BoundaryViolation]:
    """Check one or more files/directories against ``config`` rules."""
    target_paths = [Path(p) for p in paths]
    violations: list[BoundaryViolation] = []
    for py_file in _iter_python_files(target_paths):
        violations.extend(check_file(py_file, config, strict_syntax=strict_syntax))
    return violations
