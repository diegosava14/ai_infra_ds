from common import db


def test_connection_gives_up_on_locks_instead_of_hanging(settings, _test_database):
    with db.connect(settings) as conn:
        assert conn.execute("SHOW lock_timeout").fetchone()[0] == "30s"
