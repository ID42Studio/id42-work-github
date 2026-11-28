## What and why

<!-- What does this change do, and which problem does it solve? -->

## Checklist

- [ ] Tests added or updated (`uv run pytest` passes, coverage of `src/` stays at 100%)
- [ ] `uv run ruff check .`, `uv run ruff format --check .` and `uv run pyright` pass
- [ ] Public API changes are documented (`README.md`, `docs/reconciliation.md`)
- [ ] `CHANGELOG.md` updated under `[Unreleased]` for user-visible changes

## Security

- [ ] Tokens stay out of logs, reprs, and error text
- [ ] Writes stay on the repository allow-list and do not merge, delete, or push
