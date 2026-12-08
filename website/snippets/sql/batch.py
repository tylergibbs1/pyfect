import pyfect as fx
from pyfect.sql import SqlClient, sqlite


@fx.fn
def program():
    sql = yield from SqlClient()
    yield from sql("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")

    # In order, on one connection, under one span: each statement's rows, as a tuple.
    _, _, items = yield from sql.batch(
        (
            sql("INSERT INTO items (name) VALUES ({})", "hammer"),
            sql("INSERT INTO items (name) VALUES ({})", "nail"),
            sql("SELECT * FROM items ORDER BY id"),
        )
    )
    print(items)


database = sqlite.layer(sqlite.SqliteClientConfig(filename=":memory:"))
fx.run_main(program().pipe(fx.provide(database)))
