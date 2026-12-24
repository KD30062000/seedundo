import pytest
from sqlalchemy import create_engine, text, Integer, String, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from seedundo import SeedSession, SeedManager, SeedError, UndoBlocked

class Base(DeclarativeBase):
    pass

class Product(Base):
    __tablename__ = "products"
    product_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String, unique=True)

class Order(Base):
    __tablename__ = "orders"
    order_id: Mapped[str] = mapped_column(String, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.product_id"))

class Link(Base):
    __tablename__ = "links"
    left_id: Mapped[int] = mapped_column(primary_key=True)
    right_id: Mapped[int] = mapped_column(primary_key=True)

@pytest.fixture
def engine(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(e)
    yield e
    e.dispose()

def rows(engine, table):
    with engine.connect() as c:
        return c.exec_driver_sql(f'SELECT * FROM "{table}" ORDER BY 1').all()

def seed_product(engine, name="demo"):
    with SeedSession(engine, name) as s:
        return s.insert(Product, title=name)["product_id"]

def test_selective_cross_process(engine):
    with engine.begin() as c:
        c.execute(text("INSERT INTO products(title) VALUES ('existing')"))
    pid = seed_product(engine)
    seed_product(engine, "second")
    separate = create_engine(engine.url)
    try:
        m = SeedManager(separate)
        assert len(m.list()) == 2
        assert m.undo("demo").status == "ready"
        assert len(rows(engine, "products")) == 3
        assert m.undo("demo", dry_run=False).status == "undone"
        assert [x[1] for x in rows(engine, "products")] == ["existing", "second"]
        assert m.undo("demo", dry_run=False).status == "already_undone"
    finally:
        separate.dispose()

def test_child_before_parent_and_composite(engine):
    with SeedSession(engine, "mixed") as s:
        p = s.insert(Product, title="one")
        s.insert(Order, order_id="A", product_id=p["product_id"])
        s.insert(Link, left_id=1, right_id=2)
    report = SeedManager(engine).undo("mixed", dry_run=False)
    assert report.rows == 3
    assert not rows(engine, "products") and not rows(engine, "links") and not rows(engine, "orders")

def test_external_child_blocks_and_preserves(engine):
    pid = seed_product(engine)
    with engine.begin() as c:
        c.execute(text("INSERT INTO orders VALUES ('external', :p)"), {"p": pid})
    m = SeedManager(engine)
    assert m.undo("demo").status == "blocked"
    with pytest.raises(UndoBlocked):
        m.undo("demo", dry_run=False)
    assert len(rows(engine, "products")) == len(rows(engine, "orders")) == 1
    assert m.list()[0]["status"] == "active"

def test_changed_row(engine):
    pid = seed_product(engine)
    with engine.begin() as c:
        c.execute(text("UPDATE products SET title='changed' WHERE product_id=:p"), {"p": pid})
    assert SeedManager(engine).undo("demo").status == "blocked"
    with pytest.raises(UndoBlocked):
        SeedManager(engine).undo("demo", dry_run=False)

def test_missing_row(engine):
    seed_product(engine)
    with engine.begin() as c:
        c.execute(text("DELETE FROM products"))
    assert SeedManager(engine).undo("demo").status == "blocked"

def test_cascade_refused(engine):
    pid = seed_product(engine)
    with engine.begin() as c:
        c.exec_driver_sql("CREATE TABLE dependent (id INTEGER PRIMARY KEY, p INTEGER REFERENCES products(product_id) ON DELETE CASCADE)")
        c.exec_driver_sql("INSERT INTO dependent VALUES (1,?)", (pid,))
    assert SeedManager(engine).undo("demo").status == "blocked"
    assert rows(engine, "dependent") == [(1,pid)]

def test_failed_insert_atomic_even_if_caught(engine):
    with pytest.raises(SeedError):
        with SeedSession(engine, "failed") as s:
            s.insert(Product, title="same")
            try:
                s.insert(Product, title="same")
            except Exception:
                pass
    assert not rows(engine, "products")
    assert SeedManager(engine).list() == []

def test_exception_rolls_back(engine):
    with pytest.raises(ValueError):
        with SeedSession(engine, "fail") as s:
            s.insert(Product, title="x")
            raise ValueError("fail")
    assert not rows(engine, "products")

def test_duplicate_batch_names(engine):
    seed_product(engine)
    with pytest.raises(SeedError):
        with SeedSession(engine, "demo"):
            pass

def test_trigger_refusal(engine):
    with engine.begin() as c:
        c.exec_driver_sql("CREATE TRIGGER product_trigger AFTER INSERT ON products BEGIN SELECT 1; END")
    with pytest.raises(SeedError):
        seed_product(engine)

def test_schema_change(engine):
    seed_product(engine)
    with engine.begin() as c:
        c.exec_driver_sql("ALTER TABLE products ADD COLUMN extra TEXT")
    assert SeedManager(engine).undo("demo").status == "blocked"

def test_replace_constraint_does_not_replace(engine):
    with engine.begin() as c:
        c.exec_driver_sql("CREATE TABLE replace_test (id INTEGER PRIMARY KEY, name TEXT UNIQUE ON CONFLICT REPLACE)")
        c.exec_driver_sql("INSERT INTO replace_test VALUES (1,'original')")
    from sqlalchemy import Table, MetaData
    table = Table("replace_test", MetaData(), autoload_with=engine)
    with pytest.raises(Exception):
        with SeedSession(engine, "replacing") as s:
            s.insert(table, id=2, name="original")
    assert rows(engine, "replace_test") == [(1,"original")]


def test_virtual_shadow_table_refusal(engine):
    from sqlalchemy import Table, MetaData
    with engine.begin() as c:
        try:
            c.exec_driver_sql("CREATE VIRTUAL TABLE search_docs USING fts5(body)")
        except Exception as exc:
            if "no such module" in str(exc):
                pytest.skip("SQLite FTS5 unavailable")
            raise
    shadow = Table("search_docs_content", MetaData(), autoload_with=engine)
    with pytest.raises(SeedError):
        with SeedSession(engine, "shadow") as s:
            s.insert(shadow, id=1, c0="not safe")
    assert not rows(engine, "search_docs_content")
