## Agent skills

### Issue tracker and pull requests

Issues are tracked in GitHub Issues for `MohamedAlsayed334/scanflow-server` using the `gh` CLI.
Review verdicts are posted on the PR before merge. See `docs/agents/issue-tracker.md`.

### Triage labels

The five canonical triage labels are used verbatim (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Verification

Run `QT_QPA_PLATFORM=offscreen uv run pytest` (offline, stubbed stages) and
`uv run ruff check src tests`. Real-weight checks are manual: see `docs/manual-verification.md`.
