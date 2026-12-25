---
name: Compatibility issue
about: Report database, driver, Python or SQLAlchemy compatibility problems
title: "[Compatibility] "
labels: bug
assignees: ""
---

## Compatibility problem

What combination of database, driver, Python or SQLAlchemy fails or behaves unexpectedly?

## Environment

- SeedUndo version:
- Python version:
- SQLAlchemy version:
- Database engine and exact version:
- Driver and version:
- Operating system:
- SQLAlchemy Core / mapped model:
- Schema (SQLite main / PostgreSQL public / other):
- Operation (install / seed / list / preview / apply):

## Schema details

Describe relevant primary keys, foreign keys and referential actions, triggers, generated columns, or other special features. Include minimal synthetic table definitions if relevant.

## Steps to reproduce

Use a fresh disposable development/test database and include the smallest runnable example or sanitized commands.

## Expected behavior

What did you expect, including whether the operation should be refused?

## Actual behavior

Include error output, status or sanitized traceback. If possible, indicate whether a supported configuration succeeds.

## Checklist

- [ ] I checked the README compatibility and safety limits.
- [ ] I used a disposable database and synthetic records.
- [ ] I removed credentials and sensitive data.

<!-- Some configurations are deliberately refused for safety. Never bypass constraints to reproduce an issue or attach production database dumps. -->
