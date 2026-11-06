# Development

Use Python 3.12+, install `python -m pip install -e '.[dev]'`, then run `.venv/bin/ruff check .`, `.venv/bin/mypy`, and `.venv/bin/pytest -q`. CI runs the same quality checks and configuration validation.

Tests use temporary SQLite databases, fixture HTTP transports, and mocked provider/Telegram APIs. They do not require credentials, make real external requests, or send real Telegram messages. The migration integration tests apply all Alembic revisions, including the report workflow extension, to a temporary SQLite database and verify that upgrades preserve prior report and delivery records.

The existing `.venv` is used for this project. Do not commit `.env`, database files, APKs, downloaded artifacts, or generated credentials. Add a new Alembic revision for schema changes; keep historical migrations frozen after application. See [operations](OPERATIONS.md) for persistence and CI limits.
