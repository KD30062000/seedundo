# SeedUndo

**Undo committed database seed batches without writing reverse seed scripts.**

[![CI](https://github.com/KD30062000/seedundo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/KD30062000/seedundo/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/seedundo)](https://pypi.org/project/seedundo/)
[![Python](https://img.shields.io/pypi/pyversions/seedundo)](https://pypi.org/project/seedundo/)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Status](https://img.shields.io/badge/status-alpha-orange.svg)](https://github.com/KD30062000/seedundo/releases)

SeedUndo is an insert-only utility for **SQLAlchemy development and test databases**.
It tracks rows inserted through named seed batches, then previews or undoes a selected
batch even after the original transaction has committed. Existing application data
and other batches are not intentionally targeted.

**SQLite and PostgreSQL · Python 3.10+ · SQLAlchemy 2.x · Python API and CLI**

> [!WARNING]
> Alpha software for disposable development/test databases only. SeedUndo performs
> real DELETE statements, including rolled-back trial deletes during previews.
> It is not a production recovery tool or a substitute for backups.

## Quickstart

Install from [PyPI](https://pypi.org/project/seedundo/):

```bash
python -m pip install seedundo
```

Try SeedUndo in an isolated, in-memory SQLite database. The existing customer
is inserted before the seed batch and remains after undo.

```python
from sqlalchemy import create_engine, MetaData, Table, Column, Integer, String, select
from seedundo import SeedSession, SeedManager

engine = create_engine("sqlite://")
metadata = MetaData()
customers = Table("customers", metadata, Column("id", Integer, primary_key=True),
                  Column("name", String, nullable=False))
metadata.create_all(engine)
with engine.begin() as conn:
    conn.execute(customers.insert().values(name="Existing customer"))

with SeedSession(engine, name="demo") as seed:
    seed.insert(customers, name="Demo customer")  # committed at block exit

manager = SeedManager(engine)
print(manager.undo("demo").status)                 # ready (preview)
print(manager.undo("demo", dry_run=False).status)  # undone
with engine.connect() as conn:
    print(conn.execute(select(customers.c.name)).scalars().all())
```

Expected output:

```text
ready
undone
['Existing customer']
```

Use a file-backed SQLite database or PostgreSQL to persist batches across
processes. Only inserts made through `SeedSession.insert()` are tracked;
ordinary ORM writes, raw SQL, updates and upserts are not captured.

## Why SeedUndo?

A typical seeding script commits test records, leaving cleanup to a manually
maintained DELETE script. That script may remove unrelated data or become
out of date as models change. SeedUndo records the actual inserted primary
keys, checks row identity and table definitions at undo time, and refuses
unsafe operations rather than forcing deletion.

- Named, persistent batches across processes
- Existing SQLAlchemy models or Table objects; no required model base class
- Generated and composite primary keys
- Preview by default; explicit opt-in to delete
- Reverse-insertion-order cleanup, atomic transactions, conflict checks
- Python API and CLI

## Installation options

The default install includes SQLAlchemy and SQLite support. For PostgreSQL
support, including the psycopg driver:

```bash
python -m pip install "seedundo[postgres]"
```

From an unpacked source checkout:

```bash
python -m pip install -e ".[postgres]"
```

## Persistent batches with foreign-key dependencies

Save this as `example.py` and run it once in a disposable directory.

```python
from sqlalchemy import create_engine, Integer, String, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from seedundo import SeedSession, SeedManager

class Base(DeclarativeBase):
    pass

class Customer(Base):
    __tablename__ = "customers"
    customer_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)

class Order(Base):
    __tablename__ = "orders"
    order_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.customer_id"))

engine = create_engine("sqlite:///seedundo_demo.db")
Base.metadata.create_all(engine)

with SeedSession(engine, name="demo-001") as seed:
    customer = seed.insert(Customer, name="Demo customer")
    seed.insert(Order, customer_id=customer["customer_id"])

manager = SeedManager(engine)
print(manager.list())
print(manager.undo("demo-001"))  # defaults to preview, no committed deletes
```

Run `python example.py`. In another process, use the CLI below or call
`SeedManager(engine).undo("demo-001", dry_run=False)` with the same database
URL. The child order is removed before the parent customer. Untracked rows are
not targeted.

You do not need to change your existing model definitions. Pass your mapped
class or SQLAlchemy Table to `seed.insert()` and supply database column
names. It returns a dictionary of the inserted primary key values.
Normal ORM session.add(), external SQL, updates and upserts are not captured.

### Using PostgreSQL

Use the same API and existing public-schema tables.

```python
import os
from sqlalchemy import create_engine
from seedundo import SeedSession

engine = create_engine(os.environ["SEEDUNDO_DATABASE_URL"])
# Customer is your existing mapped SQLAlchemy model.
with SeedSession(engine, name="pg-demo-001") as seed:
    seed.insert(Customer, name="Demo customer")
```

Set `SEEDUNDO_DATABASE_URL` to a SQLAlchemy PostgreSQL URL such as
`postgresql+psycopg://user:password@localhost:5432/devdb` with your own
disposable development database. Do not commit credentials.

## CLI

```bash
seedundo --database sqlite:///seedundo_demo.db list
seedundo --database sqlite:///seedundo_demo.db undo demo-001 --dry-run
seedundo --database sqlite:///seedundo_demo.db undo demo-001 --apply
```

The `--apply` command deletes the tracked rows if validation succeeds.
For PostgreSQL, supply the same database URL (e.g.
`--database "$SEEDUNDO_DATABASE_URL"`). Command-line credentials may be
visible to other local processes; use only disposable credentials or use the
Python API with a properly configured engine.

Example preview:

```json
{
  "batch": "demo-001",
  "rows": 2,
  "tables": {"orders": 1, "customers": 1},
  "dry_run": true,
  "status": "ready",
  "conflicts": []
}
```

| Status | Meaning |
| --- | --- |
| `ready` | Preview succeeded; no deletes were committed. Rechecked on apply. |
| `undone` | Tracked rows were deleted and the batch marked undone. |
| `already_undone` | Repeated undo did not delete additional rows. |
| `blocked` | Preview found conflicts; no deletes were committed. |

The Python API raises `UndoBlocked` for refused applies, and `SeedError`
for invalid operations; database/locking errors can also propagate from SQLAlchemy.
The CLI returns exit code 2 for blocked previews or handled errors.

## How it works

1. A SeedSession inserts rows and journal entries in the same transaction.
2. The journal records the batch name, table, primary key(s), row fingerprint
   and table definition. It lives in `_seedundo_batches` and
   `_seedundo_records` in the database, not in a local file.
3. Undo checks the recorded row and schema against the current database,
   locks against concurrent writers, and attempts deletion in reverse
   insertion order with foreign-key enforcement.
4. Preview rolls back trial deletes. Apply commits everything together or
   refuses the batch; it does not reset sequences or reuse batch names.

For example, if an untracked application order references a seeded customer,
undo is refused instead of removing that customer and leaving the order
orphaned. Modified, missing and detectably replaced rows also block undo.

## Compatibility and safety limits

| | SQLite | PostgreSQL |
| --- | --- | --- |
| Tested database | SQLite in Python 3.12 | PostgreSQL 16 |
| Seeded schema | main | public |
| Supported primary key values | integer, text, blob | integer, text, UUID |
| Composite keys | Yes | Yes |
| Transactions | Synchronous | Synchronous |

- SQLite requires 3.35+ for RETURNING; virtual-table shadow detection needs
  3.37+. Earlier SQLite versions conservatively reject databases with virtual
  tables. Virtual/shadow targets, triggers, attached databases and temporary
  schema objects are not supported.
- PostgreSQL supports ordinary nonpartitioned tables without RLS, inheritance,
  user triggers, rewrite rules, or disabled/replica-only internal triggers.
  The session replication role must be origin.
- Incoming CASCADE, SET NULL and SET DEFAULT foreign-key actions are blocked
  conservatively; PostgreSQL also rejects unvalidated incoming foreign keys.
  Incoming foreign keys in other PostgreSQL schemas are inspected.
- SeedUndo uses SQLAlchemy Core inserts with reflected columns and database
  defaults, not ORM relationship cascades, ORM events or model-side defaults.
  There is no async engine, bulk insert, update, upsert or arbitrary SQL capture.
- SQLite cannot distinguish an identical replacement with the same primary key
  from the original row. It may also not detect a drop/recreation with exactly
  the same definition. PostgreSQL checks xmin/ctid as well as row contents;
  maintenance or table rewrites can conservatively block undo. Avoid key reuse
  on both backends.
- Relationships without declared foreign keys, custom database functions,
  extensions, external side effects and unusual database configurations are not
  covered. Use trusted, conventional schemas and clients with enforced
  constraints. Do not manually edit or repurpose journal tables; reserve these
  names for SeedUndo. Journal records remain after undo.
- Preview is not read-only at the database engine: it performs trial deletes in
  a savepoint and takes write locks. Apply revalidates independently. SQLite
  reserves a write transaction; PostgreSQL serializes SeedUndo operations
  with an advisory lock and takes table locks that may time out or block
  other writers. Use a disposable database, not production, and keep backups.
- The database role needs suitable DDL, SELECT, INSERT, DELETE, UPDATE and
  locking permissions. The package is an alpha utility, not a security boundary,
  audited backup or recovery system.

## Benchmarks

Single local run of the preceding v0.2.0 development build by Koushik Das:
MacBook Air, Python 3.12.16, SQLAlchemy 2.1.10, psycopg 3.3.11,
PostgreSQL 16 in Docker on localhost. Inserts used SeedSession.insert in a
loop on one customer table with an integer primary key and name, referenced
by an orders table. Insert timing includes batch commit; dry-run and apply are
CLI wall times including process startup.

| Operation | 1,000 rows | 10,000 rows |
| --- | ---: | ---: |
| Insert | 4.670 s | 44.946 s |
| Insert rows/sec | 214.14 | 222.49 |
| Dry-run | 0.844 s | 4.808 s |
| Undo | 0.726 s | 4.440 s |

DBeaver returned zero remaining benchmark customers after both undos.
These are preliminary measurements, not production guarantees or a comparison
with raw SQL. Final release guards were added after this benchmark; repeat
locally with your schema to measure the final build.

## Development and tests

```bash
python -m pip install -e ".[dev,postgres]"
python -m pytest -q
python -m build
python -m twine check dist/*
```

PostgreSQL tests require a disposable database named **seedundo_test**:
the fixture drops its named tables and schema. Never point it at an existing
application database. Without the environment variable, PostgreSQL tests skip.
Two safety tests also require a disposable PostgreSQL superuser.

```bash
export SEEDUNDO_PG_TEST_URL="postgresql+psycopg://user:password@localhost:5432/seedundo_test"
python -m pytest -q
```

GitHub Actions is configured to test Python 3.10–3.13 with PostgreSQL 16 on
pushes and pull requests; the release workflow is manual only.
See CONTRIBUTING.md for reporting bugs and PUBLISH.md for the release checklist.

## License

MIT — Koushik Das.
