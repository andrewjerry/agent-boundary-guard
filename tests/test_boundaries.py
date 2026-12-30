"""Contract, adversarial, and regression tests for agent-boundary-guard."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_boundary_guard import (
    BoundaryConfig,
    BoundaryRule,
    ConfigError,
    check_file,
    check_paths,
    check_source,
    load_config,
    run_claude_hook,
)


def _make_config(root: Path) -> BoundaryConfig:
    return BoundaryConfig(
        source_root="src",
        root_dir=root,
        rules=(
            BoundaryRule(
                name="no-research-to-billing",
                kind="forbid",
                from_globs=("app/research/**",),
                targets=("app.billing", "billing"),
                reason="Research must not import billing.",
                check_dynamic_imports=True,
            ),
            BoundaryRule(
                name="payment-sdk-allowlist",
                kind="allow_only",
                allowed_globs=("app/billing/**",),
                targets=("stripe", "adyen"),
                reason="Only app/billing/ may import payment SDKs.",
            ),
        ),
    )


# ---------------------------------------------------------------------------
# Import forms & bypass regressions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        "import app.billing\n",
        "import app.billing.stripe as s\n",
        "from app.billing import stripe\n",
        "from app.billing.stripe import charge as c\n",
        "from app.billing import *\n",
        "from app import billing\n",
        "from app import billing as b\n",
        "from .. import billing\n",
        "from ..billing import stripe\n",
        "from ..billing.stripe import charge\n",
        "from ...billing.stripe import charge\n",
    ],
)
def test_blocks_every_static_import_form(tmp_path: Path, source: str) -> None:
    cfg = _make_config(tmp_path)
    target = tmp_path / "src" / "app" / "research" / "leak.py"
    violations = check_source(source, target, cfg)
    assert len(violations) == 1
    assert violations[0].rule == "no-research-to-billing"
    assert violations[0].line == 1


@pytest.mark.parametrize(
    "source",
    [
        'import importlib\nimportlib.import_module("app.billing.stripe")\n',
        'import importlib as il\nil.import_module("app.billing")\n',
        'from importlib import import_module as im\nim("app.billing.stripe")\n',
        '__import__("app.billing")\n',
        '__import__(name="app.billing.stripe")\n',
        'import importlib\nimportlib.import_module("..billing.stripe", package="app.research")\n',
        'import importlib\nimportlib.import_module("..billing")\n',
    ],
)
def test_blocks_literal_dynamic_imports(tmp_path: Path, source: str) -> None:
    cfg = _make_config(tmp_path)
    target = tmp_path / "src" / "app" / "research" / "dyn.py"
    violations = check_source(source, target, cfg)
    assert any(v.rule == "no-research-to-billing" for v in violations)


def test_dynamic_imports_ignored_when_disabled(tmp_path: Path) -> None:
    cfg = BoundaryConfig(
        source_root="src",
        root_dir=tmp_path,
        rules=(
            BoundaryRule(
                name="static-only",
                kind="forbid",
                from_globs=("app/research/**",),
                targets=("app.billing",),
                reason="Static only.",
                check_dynamic_imports=False,
            ),
        ),
    )
    src = (
        "import importlib\n"
        'importlib.import_module("app.billing.stripe")\n'
        '__import__("app.billing")\n'
    )
    assert check_source(src, tmp_path / "src/app/research/ok.py", cfg) == []


def test_non_literal_dynamic_import_does_not_crash(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    src = "import importlib\nname = get_mod()\nimportlib.import_module(name)\n"
    assert check_source(src, tmp_path / "src/app/research/ok.py", cfg) == []


# ---------------------------------------------------------------------------
# Non-false-positive checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        '"""Mentioning import stripe and from app import billing is safe."""\n',
        "# import app.billing\n# from .. import billing\nimport json\n",
        'MSG = "from app.billing import charge"\n',
        "import app.billing_utils\n",
        "import stripe_mock\n",
        "from app import billing_helpers\n",
        "from . import helpers\n",
        "from ..data.feed import load\n",
    ],
)
def test_no_false_positives_on_prose_or_prefix_collisions(tmp_path: Path, source: str) -> None:
    cfg = _make_config(tmp_path)
    target = tmp_path / "src" / "app" / "research" / "clean.py"
    assert check_source(source, target, cfg) == []


def test_allow_only_permits_allowlisted_package(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    allowed = tmp_path / "src" / "app" / "billing" / "stripe_client.py"
    denied = tmp_path / "src" / "app" / "api" / "views.py"
    assert check_source("import stripe\n", allowed, cfg) == []
    violations = check_source("import stripe\n", denied, cfg)
    assert len(violations) == 1
    assert violations[0].rule == "payment-sdk-allowlist"


def test_source_modules_and_allowed_modules_matching(tmp_path: Path) -> None:
    cfg = BoundaryConfig(
        source_root="src",
        package_roots=("src",),
        root_dir=tmp_path,
        rules=(
            BoundaryRule(
                name="forbid-by-module",
                kind="forbid",
                source_modules=("app.research",),
                targets=("app.billing",),
                reason="Module-level forbid.",
            ),
            BoundaryRule(
                name="allow-by-module",
                kind="allow_only",
                allowed_modules=("app.billing",),
                targets=("stripe",),
                reason="Module-level allow_only.",
            ),
        ),
    )
    assert len(check_source("import app.billing\n", tmp_path / "src/app/research/x.py", cfg)) == 1
    assert len(check_source("import stripe\n", tmp_path / "src/app/research/x.py", cfg)) == 1
    assert check_source("import stripe\n", tmp_path / "src/app/billing/__init__.py", cfg) == []


def test_exclude_globs_skip_matching_files(tmp_path: Path) -> None:
    cfg = BoundaryConfig(
        source_root="src",
        root_dir=tmp_path,
        exclude=("**/generated/**",),
        rules=(
            BoundaryRule(
                name="no-stripe",
                kind="forbid",
                targets=("stripe",),
                reason="No stripe anywhere.",
            ),
        ),
    )
    assert check_source("import stripe\n", tmp_path / "src/app/generated/client.py", cfg) == []
    assert len(check_source("import stripe\n", tmp_path / "src/app/main.py", cfg)) == 1


# ---------------------------------------------------------------------------
# Syntax error handling
# ---------------------------------------------------------------------------


def test_syntax_error_fails_open_by_default_and_closed_when_strict(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    broken = "def incomplete(:\n"
    path = tmp_path / "src/app/research/wip.py"
    assert check_source(broken, path, cfg, strict_syntax=False) == []
    violations = check_source(broken, path, cfg, strict_syntax=True)
    assert len(violations) == 1
    assert violations[0].rule == "syntax-error"


# ---------------------------------------------------------------------------
# Configuration loading & validation
# ---------------------------------------------------------------------------


def test_load_config_from_boundaries_toml(tmp_path: Path) -> None:
    cfg_file = tmp_path / ".boundaries.toml"
    cfg_file.write_text(
        """
source_root = "src"
exclude = ["tests/**"]

[[rules]]
name = "no-billing"
kind = "forbid"
from_globs = ["app/research/**"]
targets = ["app.billing"]
message = "Research may not import billing."
check_dynamic_imports = true
""",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.source_root == "src"
    assert cfg.exclude == ("tests/**",)
    assert len(cfg.rules) == 1
    assert cfg.rules[0].name == "no-billing"
    assert cfg.rules[0].reason == "Research may not import billing."
    assert cfg.rules[0].check_dynamic_imports is True


def test_load_config_from_pyproject_toml_and_discover(tmp_path: Path) -> None:
    nested = tmp_path / "src" / "app" / "research"
    nested.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "demo"

[tool.boundary-guard]
source_root = "src"

[[tool.boundary-guard.rules]]
name = "sdk-only-in-billing"
kind = "allow_only"
allowed_globs = ["app/billing/**"]
targets = ["stripe"]
reason = "Keep payment SDK isolated."
""",
        encoding="utf-8",
    )
    cfg = load_config(start_dir=nested)
    assert cfg.root_dir == tmp_path.resolve()
    assert cfg.rules[0].name == "sdk-only-in-billing"


@pytest.mark.parametrize(
    "toml_body",
    [
        "",
        "rules = []\n",
        '[[rules]]\nname = "r"\nkind = "invalid"\ntargets = ["x"]\nreason = "y"\n',
        '[[rules]]\nname = "r"\nkind = "forbid"\ntargets = []\nreason = "y"\n',
        '[[rules]]\nname = "r"\nkind = "forbid"\ntargets = ["x"]\n',
        (
            '[[rules]]\nname = "r"\nkind = "forbid"\n'
            'targets = ["x"]\nreason = "y"\ncheck_dynamic_imports = "yes"\n'
        ),
        "not valid = [toml\n",
    ],
)
def test_load_config_rejects_invalid_toml(tmp_path: Path, toml_body: str) -> None:
    cfg_file = tmp_path / ".boundaries.toml"
    cfg_file.write_text(toml_body, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(cfg_file)


def test_load_config_missing_explicit_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "does-not-exist.toml")


# ---------------------------------------------------------------------------
# Claude Code PostToolUse hook
# ---------------------------------------------------------------------------


def _write_project(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / ".boundaries.toml").write_text(
        """
source_root = "src"

[[rules]]
name = "no-research-to-billing"
kind = "forbid"
from_globs = ["app/research/**"]
targets = ["app.billing"]
reason = "Research must not import billing."
""",
        encoding="utf-8",
    )
    bad = tmp_path / "src" / "app" / "research" / "leak.py"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("from app import billing\n", encoding="utf-8")
    good = tmp_path / "src" / "app" / "research" / "ok.py"
    good.write_text("import json\n", encoding="utf-8")
    return bad, good


@pytest.mark.parametrize(
    "raw_stdin",
    [
        "not json at all",
        "[]",
        "{}",
        json.dumps({"tool_input": "wrong-type"}),
        json.dumps({"tool_input": {"file_path": "/nonexistent/path/../../etc/passwd"}}),
        json.dumps({"tool_input": {"file_path": "notes.md"}}),
    ],
)
def test_hook_ignores_malformed_or_non_python_inputs(tmp_path: Path, raw_stdin: str) -> None:
    stderr = io.StringIO()
    code = run_claude_hook(
        config_path=tmp_path / ".boundaries.toml",
        stdin=io.StringIO(raw_stdin),
        stderr=stderr,
    )
    assert code == 0
    assert stderr.getvalue() == ""


def test_hook_blocks_violation_and_allows_clean_and_syntax_error(tmp_path: Path) -> None:
    bad, good = _write_project(tmp_path)
    wip = tmp_path / "src" / "app" / "research" / "wip.py"
    wip.write_text("def broken(:\n", encoding="utf-8")

    err_bad = io.StringIO()
    assert (
        run_claude_hook(
            stdin=io.StringIO(json.dumps({"tool_input": {"file_path": str(bad)}})),
            stderr=err_bad,
        )
        == 2
    )
    assert "no-research-to-billing" in err_bad.getvalue()

    err_good = io.StringIO()
    assert (
        run_claude_hook(
            stdin=io.StringIO(json.dumps({"tool_input": {"file_path": str(good)}})),
            stderr=err_good,
        )
        == 0
    )
    assert err_good.getvalue() == ""

    err_wip = io.StringIO()
    assert (
        run_claude_hook(
            stdin=io.StringIO(json.dumps({"tool_input": {"file_path": str(wip)}})),
            stderr=err_wip,
        )
        == 0
    )


# ---------------------------------------------------------------------------
# Filesystem & CLI end-to-end
# ---------------------------------------------------------------------------


def test_check_file_and_paths_handle_missing_and_non_python(tmp_path: Path) -> None:
    bad, good = _write_project(tmp_path)
    cfg = load_config(tmp_path / ".boundaries.toml")
    md = tmp_path / "README.md"
    md.write_text("import app.billing\n", encoding="utf-8")

    assert check_file(tmp_path / "missing.py", cfg) == []
    assert check_file(md, cfg) == []
    violations = check_paths([tmp_path / "missing.py", md, bad, good], cfg)
    assert len(violations) == 1
    assert violations[0].file == "app/research/leak.py"


def test_cli_check_json_and_text_and_strict_syntax(tmp_path: Path) -> None:
    bad, good = _write_project(tmp_path)
    wip = tmp_path / "src" / "app" / "research" / "wip.py"
    wip.write_text("def broken(:\n", encoding="utf-8")
    cfg_path = str(tmp_path / ".boundaries.toml")

    proc_json = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_boundary_guard",
            "check",
            "--config",
            cfg_path,
            "--format",
            "json",
            str(bad),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_json.returncode == 1
    parsed = json.loads(proc_json.stdout)
    assert len(parsed) == 1
    assert parsed[0]["rule"] == "no-research-to-billing"

    proc_clean = subprocess.run(
        [sys.executable, "-m", "agent_boundary_guard", "check", "--config", cfg_path, str(good)],
        capture_output=True,
        text=True,
    )
    assert proc_clean.returncode == 0

    proc_strict = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_boundary_guard",
            "check",
            "--config",
            cfg_path,
            "--strict-syntax",
            str(wip),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_strict.returncode == 1
    assert "syntax-error" in proc_strict.stderr

    proc_hook = subprocess.run(
        [sys.executable, "-m", "agent_boundary_guard", "hook", "--config", cfg_path],
        input=json.dumps({"tool_input": {"file_path": str(bad)}}),
        capture_output=True,
        text=True,
    )
    assert proc_hook.returncode == 2
    assert "BOUNDARY VIOLATION" in proc_hook.stderr
