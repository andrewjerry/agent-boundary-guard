# agent-boundary-guard

AST-enforced architectural import boundary guardrails for AI coding agents.

**Target format:** Python / PyPI package, Claude Code `PostToolUse` hook, and GitHub Action

## Planned Capabilities

- Zero-dependency stdlib `ast` and `tomllib` policy enforcement
- Catches absolute, subpackage-alias, and relative parent imports crossing forbidden boundaries
- Restricts sensitive SDK imports to explicitly allowlisted packages
- Declarative `.boundaries.toml` / `[tool.boundary-guard]` configuration

## Status

Repository scaffolded. Code extraction, test suites, and initial `v0.1.0` release are in progress.

## License

Licensed under the [Apache License 2.0](LICENSE). Copyright 2026 Andrew Jerry.
