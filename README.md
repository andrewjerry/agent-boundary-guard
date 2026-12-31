# agent-boundary-guard

[![CI](https://github.com/andrewjerry/agent-boundary-guard/actions/workflows/ci.yml/badge.svg)](https://github.com/andrewjerry/agent-boundary-guard/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/agent-boundary-guard)](https://pypi.org/project/agent-boundary-guard/)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

AST-based Python import boundary checker for AI coding agents. Ships a library API, CLI, Claude Code `PostToolUse` hook, and composite GitHub Action with zero runtime dependencies.

## Quickstart

```bash
pip install agent-boundary-guard
```

```python
from pathlib import Path

from agent_boundary_guard import BoundaryConfig, BoundaryRule, check_source

config = BoundaryConfig(
    source_root="src",
    root_dir=Path.cwd(),
    rules=(
        BoundaryRule(
            name="no-research-to-billing",
            kind="forbid",
            from_globs=("app/research/**",),
            targets=("app.billing",),
            reason="Research modules must not import billing directly.",
            check_dynamic_imports=True,
        ),
        BoundaryRule(
            name="payment-sdk-allowlist",
            kind="allow_only",
            allowed_globs=("app/billing/**",),
            targets=("stripe",),
            reason="Only app/billing/ may import stripe.",
        ),
    ),
)

bad = (
    "from .. import billing\n"
    'import importlib; importlib.import_module("app.billing.stripe")\n'
    "import stripe\n"
)
for v in check_source(bad, "src/app/research/agent.py", config):
    print(f"[{v.rule}] {v.file}:{v.line} ({v.statement}) -> {v.reason}")
```

Actual output from `uv run python examples/quickstart.py`:

```text
[no-research-to-billing] app/research/agent.py:1 (from .. import billing) -> Research modules must not import billing directly.
[no-research-to-billing] app/research/agent.py:2 (importlib.import_module("app.billing.stripe")) -> Research modules must not import billing directly.
[payment-sdk-allowlist] app/research/agent.py:3 (import stripe) -> Only app/billing/ may import stripe.
Clean file violations: 0
```

CLI and Claude Code hook usage with `.boundaries.toml` (or `[tool.boundary-guard]` in `pyproject.toml`):

```bash
# CI check (exit 0 clean, exit 1 violations)
agent-boundary-guard check --config .boundaries.toml --format json

# Claude Code PostToolUse hook (reads JSON on stdin; exit 2 on violation)
agent-boundary-guard hook --config .boundaries.toml
```

GitHub Action usage (pin a 40-char commit SHA in production):

```yaml
- uses: andrewjerry/agent-boundary-guard@v0
  with:
    config: .boundaries.toml
```

## Scope

Parses Python files with stdlib `ast` to enforce declarative `forbid` and `allow_only` import rules from `.boundaries.toml` or `[tool.boundary-guard]`. Resolves absolute imports (`import a.b`, `from a import b`), relative parent imports (`from .. import b`, `from ..b.c import d`), and optional literal dynamic imports (`importlib.import_module("...")`, `__import__("...")`).

Non-literal dynamic imports, string concatenation, `eval`/`exec`, runtime monkeypatching, non-Python languages, cross-process boundaries (HTTP, RPC, subprocesses, filesystem), and OS-level sandboxing are out of scope.

## Design Notes

- **Full AST resolution:** Uses `ast.parse()` rather than regex line scanning, avoiding false positives in docstrings, comments, and strings while catching aliased and subpackage-as-name imports (`from pkg import restricted as r`).
- **Relative-escape clamping:** When a relative import climbs past `package_roots` / `source_root`, the prefix clamps to empty so adversarial imports like `from ....billing import charge` still match top-level rules.
- **Fail-open editor hook, fail-closed CI:** Hook mode exits `0` on malformed stdin, non-Python files, and incomplete syntax while agents edit. CI mode supports `--strict-syntax` to turn parse errors into violations.
- **Option-boundary safety:** `action.yml` inserts `--` before positional target paths passed to `agent-boundary-guard check`.

## Related

- [`audit-gated-holdout`](https://github.com/andrewjerry/audit-gated-holdout): uses AST import checks to keep evaluation gates separated from holdout vault modules.

## Status

Pre-1.0 (`v0.x`). APIs may change before `v1.0`.

## License

Licensed under the [Apache License 2.0](LICENSE).
