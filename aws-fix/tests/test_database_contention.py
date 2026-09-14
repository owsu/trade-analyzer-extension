from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
import sqlite3

from database import Database


def test_ad_aggregations_allow_another_writer(tmp_path):
    database = Database(tmp_path / 'test.db')
    database.upsert_tracked_asset(100, name='Item', market_value=200000, interval_seconds=3600)
    original_connect = database.connect
    probes = []

    @contextmanager
    def traced_connect():
        with original_connect() as connection:
            def trace(sql):
                if 'SELECT a.user_id, MAX' not in sql and 'SELECT i.asset_id, COUNT' not in sql:
                    return
                try:
                    with sqlite3.connect(database.path, timeout=0) as writer:
                        writer.execute('BEGIN IMMEDIATE')
                        writer.execute("UPDATE tracked_assets SET name='Concurrent update' WHERE asset_id=100")
                    probes.append(True)
                except sqlite3.OperationalError:
                    probes.append(False)
            connection.set_trace_callback(trace)
            yield connection

    database.connect = traced_connect
    ad = SimpleNamespace(ad_id=1, created_at=int(datetime.now(UTC).timestamp()),
                         user_id=7, username='user', offer_robux=0, request_robux=0,
                         request_tags=[], offer_items=[100], request_items=[])
    result = database.ingest_rolimons_trade_ads([ad], asset_min_offers=1)
    assert probes == [True, True]
    assert result['new_ads'] == 1
    assert result['admitted_users'] == 1
    assert result['priority_assets'] == 1
    assert database.ingest_rolimons_trade_ads([ad], asset_min_offers=1)['new_ads'] == 0
    assert database.watched_user_ids() == [7]


def test_cycle_retries_busy_and_continues(monkeypatch):
    from scripts import infer_trades
    attempts = []
    sleeps = []
    def cycle(database):
        attempts.append(1)
        if len(attempts) == 1:
            error = sqlite3.OperationalError('database is locked')
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return {'completed': True}
    monkeypatch.setattr('sys.argv', ['infer_trades', '--once'])
    monkeypatch.setattr(infer_trades, 'Database', lambda path: object())
    monkeypatch.setattr(infer_trades, 'run_cycle', cycle)
    monkeypatch.setattr(infer_trades.time, 'sleep', sleeps.append)
    infer_trades.main()
    assert len(attempts) == 2
    assert sleeps == [5]


def test_cycle_does_not_hide_other_database_errors(monkeypatch):
    import pytest
    from scripts import infer_trades
    def cycle(database):
        raise sqlite3.OperationalError('no such table: missing')
    monkeypatch.setattr('sys.argv', ['infer_trades', '--once'])
    monkeypatch.setattr(infer_trades, 'Database', lambda path: object())
    monkeypatch.setattr(infer_trades, 'run_cycle', cycle)
    with pytest.raises(sqlite3.OperationalError, match='no such table'):
        infer_trades.main()
