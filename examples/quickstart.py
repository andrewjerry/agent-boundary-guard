"""Executable quickstart demonstrating the agent-boundary-guard public API."""

from pathlib import Path

from agent_boundary_guard import BoundaryConfig, BoundaryRule, check_source


def main() -> None:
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

    bad_source = (
        "from .. import billing\n"
        'import importlib; importlib.import_module("app.billing.stripe")\n'
        "import stripe\n"
    )
    violations = check_source(bad_source, "src/app/research/agent.py", config)
    for v in violations:
        print(f"[{v.rule}] {v.file}:{v.line} ({v.statement}) -> {v.reason}")

    clean_source = '"""Docs mention import stripe and from app import billing."""\nimport json\n'
    clean_violations = check_source(clean_source, "src/app/research/ok.py", config)
    print(f"Clean file violations: {len(clean_violations)}")


if __name__ == "__main__":
    main()
