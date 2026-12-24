"""Conservative insert-only journal and SQLite backend."""
from __future__ import annotations

import base64
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import MetaData, Table, inspect, insert
from sqlalchemy.exc import SQLAlchemyError

BATCH = "_seedundo_batches"
RECORD = "_seedundo_records"
RESERVED = {BATCH, RECORD}


class SeedError(RuntimeError):
    """Unsupported operation or invalid seed batch."""


class UndoBlocked(SeedError):
    """Undo cannot proceed without risking unrelated data."""


@dataclass(frozen=True)
class UndoReport:
    batch: str
    rows: int
    tables: dict[str, int]
    dry_run: bool
    status: str
    conflicts: tuple[str, ...] = ()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _q(name):
    return '"' + name.replace('"', '""') + '"'


def _encode(value):
    if value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, bytes):
        return {"blob": base64.b64encode(value).decode("ascii")}
    if isinstance(value, float):
        return {"float": value.hex()}
    raise SeedError(f"Unsupported stored SQLite value: {type(value).__name__}")


def _decode(value):
    if isinstance(value, dict):
        if "blob" in value:
            return base64.b64decode(value["blob"])
        if "float" in value:
            return float.fromhex(value["float"])
        raise SeedError("Invalid journal identity")
    return value


def _json(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _fingerprint(row):
    data = _json([_encode(v) for v in row])
    return hashlib.sha256(data.encode()).hexdigest()


def _definition(conn, name):
    row = conn.exec_driver_sql(
        "SELECT sql FROM main.sqlite_schema WHERE type='table' AND name=?", (name,)
    ).first()
    if name.lower() in RESERVED or name.lower().startswith("sqlite_") or not row or not row[0]:
        raise SeedError(f"Unsupported table: {name}")
    if row[0].lstrip().upper().startswith("CREATE VIRTUAL TABLE"):
        raise SeedError("Virtual tables are unsupported")
    # Virtual-table shadow tables look like ordinary CREATE TABLE statements.
    # table_list (SQLite 3.37+) identifies them explicitly.
    version = tuple(map(int, conn.exec_driver_sql("SELECT sqlite_version()").scalar().split(".")))
    if version >= (3, 37, 0):
        kind = conn.exec_driver_sql(
            "SELECT type FROM pragma_table_list WHERE schema='main' AND name=?", (name,)
        ).scalar()
        if kind != "table":
            raise SeedError("Only ordinary SQLite tables are supported")
    elif conn.exec_driver_sql(
        "SELECT 1 FROM main.sqlite_schema WHERE upper(ltrim(sql)) LIKE 'CREATE VIRTUAL TABLE%' LIMIT 1"
    ).first():
        raise SeedError("SQLite databases with virtual tables require SQLite 3.37+ to identify shadow tables")
    return row[0]


def _schema_guard(conn):
    databases = conn.exec_driver_sql("PRAGMA database_list").all()
    if any(row[1] not in ("main", "temp") for row in databases):
        raise SeedError("Attached databases are unsupported")
    for schema in ("main", "temp"):
        if conn.exec_driver_sql(
            f"SELECT 1 FROM {schema}.sqlite_schema WHERE type='trigger' LIMIT 1"
        ).first():
            raise SeedError("Database triggers are unsupported")
    if conn.exec_driver_sql("SELECT 1 FROM temp.sqlite_schema LIMIT 1").first():
        raise SeedError("Temporary schema objects are unsupported")


@contextmanager
def _transaction(engine):
    if engine.dialect.name != "sqlite":
        raise SeedError("Unsupported database dialect; use SQLite or PostgreSQL")
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        if conn.exec_driver_sql("PRAGMA foreign_keys").scalar() != 1:
            raise SeedError("Foreign-key enforcement could not be enabled")
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            _schema_guard(conn)
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _initialize(conn):
    conn.exec_driver_sql(f"""CREATE TABLE IF NOT EXISTS {BATCH} (
        name TEXT PRIMARY KEY, created_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','undone')), undone_at TEXT
    )""")
    conn.exec_driver_sql(f"""CREATE TABLE IF NOT EXISTS {RECORD} (
        id INTEGER PRIMARY KEY, batch_name TEXT NOT NULL REFERENCES {BATCH}(name),
        table_name TEXT NOT NULL, pk_json TEXT NOT NULL,
        fingerprint TEXT NOT NULL, definition TEXT NOT NULL,
        UNIQUE(batch_name, table_name, pk_json)
    )""")


def _journal_exists(conn):
    return all(conn.exec_driver_sql(
        "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name=?", (name,)
    ).first() for name in RESERVED)


def _predicate(identity):
    if not identity or any(v is None for v in identity.values()):
        raise SeedError("Non-null primary keys are required")
    return " AND ".join(f"{_q(k)} = ?" for k in identity), tuple(identity.values())


def _read_row(conn, table, identity):
    where, args = _predicate(identity)
    return conn.exec_driver_sql(
        f"SELECT * FROM main.{_q(table)} WHERE {where}", args
    ).one_or_none()


def _table_name(model):
    if isinstance(model, Table):
        table = model
    else:
        mapper = inspect(model, raiseerr=False)
        if mapper is None or not getattr(mapper, "is_mapper", False):
            raise SeedError("Pass a mapped SQLAlchemy class or Table")
        if mapper.inherits is not None or len(mapper.tables) != 1:
            raise SeedError("ORM inheritance is unsupported")
        table = mapper.local_table
    if table.schema not in (None, "main"):
        raise SeedError("Only the main SQLite schema is supported")
    return table.name


class SeedSession:
    """Commit explicit inserts and their journal together.

    Use insert(Model, **column_values); this is Core insertion, not ORM add().
    """

    def __init__(self, engine, name):
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise SeedError("Batch name must contain 1–200 characters")
        self.engine, self.name = engine, name
        self._conn = self._ctx = None
        self._failed = False
        self._pg = None
        if engine.dialect.name == "postgresql":
            from .postgres import PostgresSeedSession
            self._pg = PostgresSeedSession(engine, name)

    def __enter__(self):
        if self._pg is not None:
            return self._pg.__enter__()
        if self._conn is not None:
            raise SeedError("SeedSession already open")
        self._failed = False
        self._ctx = _transaction(self.engine)
        self._conn = self._ctx.__enter__()
        try:
            _initialize(self._conn)
            if self._conn.exec_driver_sql(
                f"SELECT 1 FROM {BATCH} WHERE name=?", (self.name,)
            ).first():
                raise SeedError("Batch name already exists; choose a new name")
            self._conn.exec_driver_sql(
                f"INSERT INTO {BATCH}(name,created_at,status) VALUES(?,?,'active')",
                (self.name, _now()),
            )
            return self
        except BaseException as exc:
            self._ctx.__exit__(type(exc), exc, exc.__traceback__)
            self._conn = None
            raise

    def __exit__(self, typ, exc, tb):
        if self._pg is not None:
            return self._pg.__exit__(typ, exc, tb)
        try:
            if typ is None and self._failed:
                error = SeedError("Earlier insertion failed; entire batch rolled back")
                self._ctx.__exit__(type(error), error, error.__traceback__)
                raise error
            return self._ctx.__exit__(typ, exc, tb)
        finally:
            self._conn = None

    def insert(self, model, **values):
        """Insert one row using DB column names and return its primary key dict."""
        if self._pg is not None:
            return self._pg.insert(model, **values)
        if self._conn is None or self._failed:
            raise SeedError("Open a healthy SeedSession first")
        conn = self._conn
        try:
            name = _table_name(model)
            definition = _definition(conn, name)
            table = Table(name, MetaData(), autoload_with=conn, schema="main")
            keys = list(table.primary_key.columns)
            if not keys:
                raise SeedError("Table must have a primary key")
            result = conn.execute(insert(table).prefix_with("OR ABORT").values(**values).returning(*keys)).one()
            identity = {}
            for col, val in zip(keys, result):
                if val is None or not isinstance(val, (str, int, bytes)):
                    raise SeedError("Only non-null integer, text and blob primary keys are supported")
                identity[col.name] = val
            row = _read_row(conn, name, identity)
            if row is None:
                raise SeedError("Inserted row could not be identified")
            encoded = _json({k: _encode(v) for k, v in identity.items()})
            conn.exec_driver_sql(
                f"INSERT INTO {RECORD}(batch_name,table_name,pk_json,fingerprint,definition) VALUES(?,?,?,?,?)",
                (self.name, name, encoded, _fingerprint(row), definition),
            )
            return identity
        except BaseException:
            self._failed = True
            raise


class SeedManager:
    """Inspect and undo persisted batches in a later process."""

    def __init__(self, engine):
        self.engine = engine
        self._pg = None
        if engine.dialect.name == "postgresql":
            from .postgres import PostgresSeedManager
            self._pg = PostgresSeedManager(engine)

    def list(self):
        if self._pg is not None:
            return self._pg.list()
        with _transaction(self.engine) as conn:
            if not _journal_exists(conn):
                return []
            rows = conn.exec_driver_sql(
                f"SELECT name,status,created_at,undone_at FROM {BATCH} ORDER BY created_at"
            ).mappings()
            return [dict(row) for row in rows]

    def undo(self, name, *, dry_run=True):
        """Default is preview; pass dry_run=False to execute atomically."""
        if self._pg is not None:
            return self._pg.undo(name, dry_run=dry_run)
        with _transaction(self.engine) as conn:
            if not _journal_exists(conn):
                raise SeedError("No seed journal found")
            status = conn.exec_driver_sql(
                f"SELECT status FROM {BATCH} WHERE name=?", (name,)
            ).scalar_one_or_none()
            if status is None:
                raise SeedError(f"Unknown batch: {name}")
            if status == "undone":
                return UndoReport(name, 0, {}, dry_run, "already_undone")
            records = conn.exec_driver_sql(
                f"SELECT table_name,pk_json,fingerprint,definition FROM {RECORD} WHERE batch_name=? ORDER BY id DESC",
                (name,),
            ).all()
            tables = {}
            plan = []
            conflicts = []
            for table, raw, fingerprint, definition in records:
                tables[table] = tables.get(table, 0) + 1
                try:
                    if _definition(conn, table) != definition:
                        raise UndoBlocked("Table definition changed")
                    identity = {k: _decode(v) for k, v in json.loads(raw).items()}
                    row = _read_row(conn, table, identity)
                    if row is None:
                        raise UndoBlocked("Recorded row is missing")
                    if _fingerprint(row) != fingerprint:
                        raise UndoBlocked("Recorded row changed")
                    plan.append((table, identity))
                except SeedError as exc:
                    conflicts.append(f"{table}: {exc}")

            # Reject destructive FK actions, even if they currently have no children.
            # SQLite enforces remaining RESTRICT/NO ACTION references itself.
            target_names = {t.casefold() for t in tables}
            for (child,) in conn.exec_driver_sql(
                "SELECT name FROM main.sqlite_schema WHERE type='table'"
            ):
                for fk in conn.exec_driver_sql(f"PRAGMA main.foreign_key_list({_q(child)})"):
                    parent, on_delete = fk[2], fk[6]
                    if parent.casefold() in target_names and on_delete.upper() not in ("NO ACTION", "RESTRICT"):
                        conflicts.append(f"{child} references {parent} with ON DELETE {on_delete}")
            if conflicts:
                report = UndoReport(name, len(records), tables, dry_run, "blocked", tuple(conflicts))
                if not dry_run:
                    raise UndoBlocked("; ".join(conflicts))
                return report

            # Real DELETE statements inside a savepoint verify FK constraints even for preview.
            # No triggers are allowed. Preview always rolls back this savepoint.
            nested = conn.begin_nested()
            try:
                for table, identity in plan:
                    where, args = _predicate(identity)
                    result = conn.exec_driver_sql(f"DELETE FROM main.{_q(table)} WHERE {where}", args)
                    if result.rowcount != 1:
                        raise UndoBlocked("Deletion did not affect exactly one tracked row")
                if conn.exec_driver_sql("PRAGMA main.foreign_key_check").first():
                    raise UndoBlocked("Foreign key validation failed")
                if dry_run:
                    nested.rollback()
                else:
                    nested.commit()
            except (SQLAlchemyError, UndoBlocked) as exc:
                nested.rollback()
                if not dry_run:
                    raise UndoBlocked("Deletion refused because of a foreign key or database conflict") from exc
                return UndoReport(name, len(records), tables, True, "blocked", ("Deletion failed foreign key or database validation",))
            if not dry_run:
                conn.exec_driver_sql(
                    f"UPDATE {BATCH} SET status='undone',undone_at=? WHERE name=?",
                    (_now(), name),
                )
            return UndoReport(name, len(records), tables, dry_run, "ready" if dry_run else "undone")
