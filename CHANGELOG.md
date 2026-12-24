# Changelog

## 0.2.0 (prepared; initial public release pending)

- SQLite and PostgreSQL backends; named persistent insert journals.
- SQLAlchemy mapped-class/Table API, composite keys, PostgreSQL UUID keys.
- CLI list, default dry-run and explicit apply; idempotent repeat undo.
- Conservative row identity, schema, and foreign-key checks; atomic commits.
- Reject unsupported tables, SQLite virtual-table shadow targets,
  PostgreSQL non-origin replication sessions and disabled/replica-only
  internal triggers on targets.
- Added regression tests for those guards and simultaneous PostgreSQL undo.
- README quickstart, compatibility/limitations, measured local benchmarks.
- CI for Python 3.10–3.13 and PostgreSQL 16; manual publishing only.

## 0.1.0 (unpublished development build)

- Initial SQLite-only implementation.
