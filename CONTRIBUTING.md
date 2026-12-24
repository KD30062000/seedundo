# Contributing

Issue reports and small, focused pull requests are welcome.

- Use a fresh disposable database; never attach production data, credentials,
  customer records, or database dumps to an issue.
- Include Python, SQLAlchemy, SeedUndo and database versions, a minimal model
  and reproduction, expected behavior, and observed output.
- Changes to undo logic should come with tests proving that unrelated
  rows are preserved and conflicting batches remain active.
- Keep the API conservative; do not bypass foreign keys to make cleanup work.

Install and test:

```bash
python -m pip install -e ".[dev,postgres]"
python -m pytest -q
```

See README.md for the separate PostgreSQL integration database.
Contributions are accepted under the MIT license.
