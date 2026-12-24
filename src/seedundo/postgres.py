"""PostgreSQL backend: public-schema ordinary tables and conservative compensation."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy import MetaData, Table, and_, delete, insert, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from .core import BATCH, RECORD, RESERVED, SeedError, UndoBlocked, UndoReport, _now

SCHEMA = "public"


def _fq(conn, name):
    p = conn.dialect.identifier_preparer
    return p.quote_identifier(SCHEMA) + "." + p.quote_identifier(name)


def _exec(conn, sql, **params):
    return conn.execute(text(sql), params)


@contextmanager
def transaction(engine):
    with engine.connect().execution_options(isolation_level="READ COMMITTED") as conn:
        with conn.begin():
            # Fixed advisory lock serializes SeedUndo operations within this database.
            if conn.exec_driver_sql("SHOW session_replication_role").scalar() != "origin":
                raise SeedError("PostgreSQL session_replication_role must be origin")
            conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            conn.exec_driver_sql("SELECT pg_catalog.pg_advisory_xact_lock(1936024932, 1970171764)")
            conn.exec_driver_sql("SET LOCAL search_path = pg_catalog, public, pg_temp")
            conn.exec_driver_sql("SET LOCAL TIME ZONE 'UTC'")
            conn.exec_driver_sql("SET LOCAL DateStyle = 'ISO, YMD'")
            conn.exec_driver_sql("SET LOCAL bytea_output = 'hex'")
            conn.exec_driver_sql("SET LOCAL IntervalStyle = 'iso_8601'")
            conn.exec_driver_sql("SET LOCAL extra_float_digits = 3")
            yield conn


def journal_exists(conn):
    names = inspect(conn).get_table_names(schema=SCHEMA)
    present = RESERVED.intersection(names)
    if present and present != RESERVED:
        raise SeedError("Incomplete SeedUndo journal")
    return present == RESERVED


def initialize(conn):
    conn.exec_driver_sql(f"""CREATE TABLE IF NOT EXISTS public.{BATCH} (
        name TEXT PRIMARY KEY, created_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active','undone')), undone_at TEXT
    )""")
    conn.exec_driver_sql(f"""CREATE TABLE IF NOT EXISTS public.{RECORD} (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        batch_name TEXT NOT NULL REFERENCES public.{BATCH}(name),
        table_name TEXT NOT NULL, pk_json TEXT NOT NULL,
        fingerprint TEXT NOT NULL, definition TEXT NOT NULL,
        UNIQUE(batch_name,table_name,pk_json)
    )""")


def _catalog(conn, name):
    row = _exec(conn, """
        SELECT c.oid, c.relkind, c.relispartition, c.relrowsecurity,
               c.relforcerowsecurity,
               EXISTS(SELECT 1 FROM pg_inherits WHERE inhrelid=c.oid OR inhparent=c.oid),
               EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=c.oid AND (NOT tgisinternal OR tgenabled NOT IN ('O','A'))),
               EXISTS(SELECT 1 FROM pg_rewrite WHERE ev_class=c.oid)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname=:name
    """, name=name).one_or_none()
    if row is None or row[1] != "r" or any(row[2:]):
        raise SeedError(f"Unsupported PostgreSQL relation: {name} (ordinary table without inheritance, RLS, user triggers, disabled/replica-only internal triggers or rules required)")
    return row[0]


def lock_table(conn, name, *, journal=False):
    if (name.casefold() in RESERVED) != journal:
        raise SeedError("Reserved journal table or invalid application table")
    # Inspect before locking so unknown relations are rejected (then recheck after lock).
    _catalog(conn, name)
    conn.exec_driver_sql(f"LOCK TABLE ONLY {_fq(conn, name)} IN SHARE ROW EXCLUSIVE MODE")
    return _catalog(conn, name)


def lock_journal(conn):
    # Both tables are protected against concurrent changes from outside SeedUndo.
    for name in sorted(RESERVED):
        lock_table(conn, name, journal=True)


def definition(conn, oid):
    columns = _exec(conn, """
        SELECT attnum,attname,atttypid,atttypmod,attnotnull,attidentity,attgenerated,attcollation
        FROM pg_attribute WHERE attrelid=:oid AND attnum>0 AND NOT attisdropped
        ORDER BY attnum
    """, oid=oid).all()
    constraints = _exec(conn, """
        SELECT conname,pg_get_constraintdef(oid, true) FROM pg_constraint
        WHERE conrelid=:oid ORDER BY conname
    """, oid=oid).all()
    return json.dumps([oid, [list(c) for c in columns], [list(c) for c in constraints]], separators=(",", ":"))


def _model_name(model):
    if isinstance(model, Table):
        table = model
    else:
        mapper = inspect(model, raiseerr=False)
        if mapper is None or not getattr(mapper, "is_mapper", False) or mapper.inherits is not None or len(mapper.tables) != 1:
            raise SeedError("Pass a single-table mapped class or Table")
        table = mapper.local_table
    if table.schema not in (None, SCHEMA):
        raise SeedError("Only PostgreSQL public schema is supported")
    return table.name


def _identity(keys, result):
    encoded = {}
    for column, value in zip(keys, result):
        if isinstance(value, UUID):
            encoded[column.name] = {"uuid": str(value)}
        elif type(value) in (int, str):
            encoded[column.name] = value
        else:
            raise SeedError("PostgreSQL primary keys must be non-null integer, text or UUID")
    return encoded


def _decode(raw):
    return {k: UUID(v["uuid"]) if isinstance(v, dict) else v for k, v in json.loads(raw).items()}


def _table(conn, name):
    return Table(name, MetaData(), schema=SCHEMA, autoload_with=conn)


def _where(table, identity):
    expected = {col.name for col in table.primary_key.columns}
    if not expected or set(identity) != expected or any(v is None for v in identity.values()):
        raise SeedError("Primary key no longer matches journal")
    return and_(*(table.c[k] == v for k, v in identity.items()))


def _fingerprint(conn, table, identity):
    # Include physical tuple version to conservatively detect a replacement or update
    # even if all ordinary column values later return to their original values.
    p = conn.dialect.identifier_preparer
    where = " AND ".join(f"r.{p.quote_identifier(k)} = :k{i}" for i,k in enumerate(identity))
    bound = {f"k{i}": v for i,v in enumerate(identity.values())}
    # Validate exact key set before interpolating quoted identifiers.
    _where(table, identity)
    row = _exec(conn, f"SELECT row_to_json(r)::text, r.xmin::text, r.ctid::text FROM {_fq(conn, table.name)} AS r WHERE {where}", **bound).one_or_none()
    if row is None:
        return None
    return hashlib.sha256(json.dumps(list(row), separators=(",", ":")).encode()).hexdigest()


class PostgresSeedSession:
    def __init__(self, engine, name):
        self.engine, self.name = engine, name
        self.conn = self.ctx = None
        self.failed = False

    def __enter__(self):
        if self.conn is not None:
            raise SeedError("SeedSession already open")
        self.failed = False
        self.ctx = transaction(self.engine)
        self.conn = self.ctx.__enter__()
        try:
            if not journal_exists(self.conn):
                initialize(self.conn)
            lock_journal(self.conn)
            if _exec(self.conn, f"SELECT 1 FROM public.{BATCH} WHERE name=:name", name=self.name).first():
                raise SeedError("Batch name already exists")
            _exec(self.conn, f"INSERT INTO public.{BATCH}(name,created_at,status) VALUES(:name,:created,'active')",
                  name=self.name, created=_now())
            return self
        except BaseException as exc:
            self.ctx.__exit__(type(exc), exc, exc.__traceback__)
            self.conn = None
            raise

    def __exit__(self, typ, exc, tb):
        try:
            if typ is None and self.failed:
                error = SeedError("Earlier insertion failed; entire batch rolled back")
                self.ctx.__exit__(type(error), error, error.__traceback__)
                raise error
            return self.ctx.__exit__(typ, exc, tb)
        finally:
            self.conn = None

    def insert(self, model, **values):
        if self.conn is None or self.failed:
            raise SeedError("Open a healthy SeedSession first")
        conn = self.conn
        try:
            name = _model_name(model)
            oid = lock_table(conn, name)
            table = _table(conn, name)
            keys = list(table.primary_key.columns)
            if not keys:
                raise SeedError("Table must have a primary key")
            result = conn.execute(insert(table).values(**values).returning(*keys)).one()
            encoded = _identity(keys, result)
            raw = json.dumps(encoded, sort_keys=True, separators=(",", ":"))
            identity = _decode(raw)
            fingerprint = _fingerprint(conn, table, identity)
            if fingerprint is None:
                raise SeedError("Inserted row could not be identified")
            _exec(conn, f"""INSERT INTO public.{RECORD}
                  (batch_name,table_name,pk_json,fingerprint,definition)
                  VALUES(:batch,:name,:pk,:fingerprint,:definition)""",
                  batch=self.name,name=name,pk=raw,fingerprint=fingerprint,definition=definition(conn, oid))
            return identity
        except BaseException:
            self.failed = True
            raise


class PostgresSeedManager:
    def __init__(self, engine):
        self.engine = engine

    def list(self):
        with transaction(self.engine) as conn:
            if not journal_exists(conn):
                return []
            lock_journal(conn)
            return [dict(row) for row in conn.exec_driver_sql(
                f"SELECT name,status,created_at,undone_at FROM public.{BATCH} ORDER BY created_at"
            ).mappings()]

    def undo(self, name, *, dry_run=True):
        with transaction(self.engine) as conn:
            if not journal_exists(conn):
                raise SeedError("No seed journal found")
            lock_journal(conn)
            status = _exec(conn, f"SELECT status FROM public.{BATCH} WHERE name=:name", name=name).scalar_one_or_none()
            if status is None:
                raise SeedError(f"Unknown batch: {name}")
            if status == "undone":
                return UndoReport(name,0,{},dry_run,"already_undone")
            rows = _exec(conn, f"""SELECT table_name,pk_json,fingerprint,definition FROM public.{RECORD}
                         WHERE batch_name=:name ORDER BY id DESC""", name=name).all()
            counts = {}
            for table, *_ in rows:
                counts[table] = counts.get(table, 0) + 1
            snapshots, conflicts, plan = {}, [], []
            for name_ in sorted(counts):
                try:
                    oid = lock_table(conn, name_)
                    # Foreign keys in ANY schema are queried from the catalog.
                    incoming = _exec(conn, """
                         SELECT conrelid::regclass::text,conname,confdeltype FROM pg_constraint
                         WHERE contype='f' AND confrelid=:oid
                           AND (confdeltype NOT IN ('a','r') OR NOT convalidated)
                    """, oid=oid).all()
                    if incoming:
                        raise UndoBlocked("Incoming destructive or unvalidated foreign key")
                    snapshots[name_] = (_table(conn,name_),definition(conn,oid))
                except (SeedError,SQLAlchemyError) as exc:
                    conflicts.append(f"{name_}: {type(exc).__name__}: {exc if isinstance(exc, SeedError) else 'catalog/lock failed'}")
                    # A failed SQL statement aborts the PostgreSQL transaction: exit.
                    if isinstance(exc, SQLAlchemyError):
                        raise UndoBlocked("Could not safely lock or inspect target table") from exc
            for table, raw, fingerprint, original_definition in rows:
                if table not in snapshots:
                    continue
                try:
                    reflected, current_definition = snapshots[table]
                    if current_definition != original_definition:
                        raise UndoBlocked("Table definition changed")
                    identity = _decode(raw)
                    if _fingerprint(conn,reflected,identity) != fingerprint:
                        raise UndoBlocked("Recorded row missing, changed, or replaced")
                    plan.append((reflected,identity))
                except SeedError as exc:
                    conflicts.append(f"{table}: {exc}")
            if conflicts:
                if not dry_run:
                    raise UndoBlocked("; ".join(conflicts))
                return UndoReport(name,len(rows),counts,True,"blocked",tuple(conflicts))
            nested = conn.begin_nested()
            try:
                # Deferred FK checks must run before returning a successful preview.
                for table, identity in plan:
                    res = conn.execute(delete(table).where(_where(table,identity)))
                    if res.rowcount != 1:
                        raise UndoBlocked("Deletion did not affect exactly one tracked row")
                conn.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")
                if dry_run:
                    nested.rollback()
                else:
                    nested.commit()
            except (SQLAlchemyError, UndoBlocked) as exc:
                nested.rollback()
                if not dry_run:
                    raise UndoBlocked("Deletion refused because of a foreign key or database conflict") from exc
                return UndoReport(name,len(rows),counts,True,"blocked",("Deletion failed foreign key or database validation",))
            if not dry_run:
                _exec(conn,f"UPDATE public.{BATCH} SET status='undone',undone_at=:now WHERE name=:name",now=_now(),name=name)
            return UndoReport(name,len(rows),counts,dry_run,"ready" if dry_run else "undone")
