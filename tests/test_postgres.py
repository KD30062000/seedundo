"""Run against a dedicated disposable PostgreSQL database via SEEDUNDO_PG_TEST_URL."""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, MetaData, Table, Column, Integer, String, Uuid, ForeignKey, text
from seedundo import SeedManager, SeedSession, SeedError, UndoBlocked

URL = os.getenv("SEEDUNDO_PG_TEST_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Dedicated PostgreSQL test URL not configured")


@pytest.fixture
def db():
    e = create_engine(URL)
    if e.url.database != "seedundo_test":
        pytest.fail("Postgres integration tests require disposable database named seedundo_test")
    md = MetaData(schema="public")
    product = Table("su_products",md,Column("id",Integer,primary_key=True),Column("name",String,unique=True))
    order = Table("su_orders",md,Column("id",Uuid,primary_key=True),Column("product",Integer,ForeignKey("public.su_products.id")))
    pair = Table("su_pairs",md,Column("a",Integer,primary_key=True),Column("b",String,primary_key=True))
    with e.begin() as c:
        for name in ("su_external","su_orders","su_products","su_pairs","_seedundo_records","_seedundo_batches"):
            c.exec_driver_sql(f"DROP TABLE IF EXISTS public.{name} CASCADE")
        c.exec_driver_sql("DROP SCHEMA IF EXISTS su_outside CASCADE")
    md.create_all(e)
    try:
        yield e,product,order,pair
    finally:
        with e.begin() as c:
            c.exec_driver_sql("DROP SCHEMA IF EXISTS su_outside CASCADE")
            for name in ("su_external","su_orders","su_products","su_pairs","_seedundo_records","_seedundo_batches"):
                c.exec_driver_sql(f"DROP TABLE IF EXISTS public.{name} CASCADE")
            c.exec_driver_sql("DROP FUNCTION IF EXISTS public.su_trigger_fn()")
        e.dispose()


def seed(db,name="demo"):
    e,p,_,_=db
    with SeedSession(e,name) as s:
        return s.insert(p,name=name)["id"]


def count(e,table):
    with e.connect() as c:
        return c.exec_driver_sql(f"SELECT count(*) FROM public.{table}").scalar()


def test_pg_persistent_named_batches(db):
    e,p,_,_=db
    with e.begin() as c:
        c.execute(p.insert().values(name="existing"))
    seed(db)
    seed(db,"other")
    separate = create_engine(URL)
    try:
        m=SeedManager(separate)
        assert len(m.list())==2
        assert m.undo("demo").status=="ready"
        assert count(e,p.name)==3
        assert m.undo("demo",dry_run=False).status=="undone"
        assert count(e,p.name)==2
        assert m.undo("demo",dry_run=False).status=="already_undone"
    finally:
        separate.dispose()


def test_pg_uuid_composite_reverse_order(db):
    e,p,o,pair=db
    uid=uuid4()
    with SeedSession(e,"mixed") as s:
        pid=s.insert(p,name="mixed")["id"]
        assert s.insert(o,id=uid,product=pid)=={"id":uid}
        s.insert(pair,a=1,b="B")
    m=SeedManager(e)
    assert m.undo("mixed").status=="ready"
    assert m.undo("mixed",dry_run=False).rows==3
    assert count(e,p.name)==count(e,o.name)==count(e,pair.name)==0


def test_pg_external_foreign_key(db):
    e,p,o,_=db
    pid=seed(db)
    with e.begin() as c:
        c.execute(o.insert().values(id=uuid4(),product=pid))
    assert SeedManager(e).undo("demo").status=="blocked"
    with pytest.raises(UndoBlocked):
        SeedManager(e).undo("demo",dry_run=False)
    assert count(e,p.name)==count(e,o.name)==1


def test_pg_modified_or_identical_replacement(db):
    e,p,_,_=db
    pid=seed(db)
    with e.begin() as c:
        c.execute(p.update().where(p.c.id==pid).values(name="different"))
        c.execute(p.update().where(p.c.id==pid).values(name="demo"))
    assert SeedManager(e).undo("demo").status=="blocked"


def test_pg_cascade_in_other_schema(db):
    e,p,_,_=db
    pid=seed(db)
    with e.begin() as c:
        c.exec_driver_sql("CREATE SCHEMA su_outside")
        c.exec_driver_sql("CREATE TABLE su_outside.child (id int primary key, ref int REFERENCES public.su_products(id) ON DELETE CASCADE)")
        c.execute(text("INSERT INTO su_outside.child VALUES (1,:id)"),{"id":pid})
    assert SeedManager(e).undo("demo").status=="blocked"


def test_pg_atomic_error(db):
    e,p,_,_=db
    with pytest.raises(SeedError):
        with SeedSession(e,"failed") as s:
            s.insert(p,name="same")
            try:
                s.insert(p,name="same")
            except Exception:
                pass
    assert count(e,p.name)==0
    assert SeedManager(e).list()==[]


def test_pg_schema_change(db):
    e,p,_,_=db
    seed(db)
    with e.begin() as c:
        c.exec_driver_sql("ALTER TABLE public.su_products ADD COLUMN extra text")
    assert SeedManager(e).undo("demo").status=="blocked"


def test_pg_trigger_refusal(db):
    e,p,_,_=db
    with e.begin() as c:
        c.exec_driver_sql("CREATE FUNCTION public.su_trigger_fn() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$")
        c.exec_driver_sql("CREATE TRIGGER su_trigger BEFORE INSERT ON public.su_products FOR EACH ROW EXECUTE FUNCTION public.su_trigger_fn()")
    with pytest.raises(SeedError):
        seed(db)


def test_pg_rls_refusal(db):
    e,p,_,_=db
    with e.begin() as c:
        c.exec_driver_sql("ALTER TABLE public.su_products ENABLE ROW LEVEL SECURITY")
    with pytest.raises(SeedError):
        seed(db)


def test_pg_disabled_fk_trigger_refusal(db):
    e,p,o,_ = db
    pid = seed(db)
    with e.begin() as c:
        c.execute(o.insert().values(id=uuid4(), product=pid))
        if not c.exec_driver_sql("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").scalar():
            pytest.skip("Test requires a disposable PostgreSQL superuser")
        c.exec_driver_sql("ALTER TABLE public.su_products DISABLE TRIGGER ALL")
    assert SeedManager(e).undo("demo").status == "blocked"
    with pytest.raises(UndoBlocked):
        SeedManager(e).undo("demo", dry_run=False)
    assert count(e,p.name) == count(e,o.name) == 1


def test_pg_replica_role_refusal(db):
    e,_,_,_ = db
    with e.connect() as c:
        if not c.exec_driver_sql("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").scalar():
            pytest.skip("Test requires a disposable PostgreSQL superuser")
    replica = create_engine(URL, connect_args={"options": "-c session_replication_role=replica"})
    try:
        with pytest.raises(SeedError, match="session_replication_role"):
            SeedManager(replica).list()
    finally:
        replica.dispose()


def test_pg_concurrent_undo_same_batch(db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    e,p,_,_ = db
    with SeedSession(e, "concurrent") as s:
        for i in range(20):
            s.insert(p, name=f"concurrent-{i}")
    with e.begin() as c:
        c.execute(p.insert().values(name="untracked"))
    barrier = Barrier(2)

    def undo():
        separate = create_engine(URL)
        try:
            barrier.wait(timeout=5)
            return SeedManager(separate).undo("concurrent", dry_run=False)
        finally:
            separate.dispose()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = [executor.submit(undo) for _ in range(2)]
        reports = [first.result(timeout=20), second.result(timeout=20)]
    assert sorted((r.status, r.rows) for r in reports) == [("already_undone", 0), ("undone", 20)]
    with e.connect() as c:
        assert c.execute(p.select()).one().name == "untracked"
