---
name: Bug report
about: Report unexpected behavior in SeedUndo
title: "[Bug] "
labels: bug
assignees: ""
---

## Describe the bug

What happened, and what were you trying to do?

## Environment

- SeedUndo version:
- Python version:
- SQLAlchemy version:
- Database and version (SQLite / PostgreSQL):
- Database driver and version (if applicable):
- Operating system:
- Interface (Python API / CLI):
- Operation (seed / list / preview / apply):

## Minimal reproduction

Provide a small runnable example using synthetic records and a fresh disposable development/test database. Include the relevant table definitions, primary keys, foreign keys and seed/undo calls or CLI commands.

## Expected behavior

What should have happened?

## Actual behavior

Include the observed status, error message or sanitized traceback. For undo issues, note whether the batch is still active and whether tracked or unrelated rows were modified.

## Checklist

- [ ] I checked the README, compatibility limits and existing issues.
- [ ] I reproduced the problem using a disposable database.
- [ ] I removed credentials, real records, database URLs containing secrets and other sensitive information.

<!-- SeedUndo is alpha software for development/test databases. Even a preview performs rolled-back trial deletes. Never reproduce on production databases or attach database dumps. -->
