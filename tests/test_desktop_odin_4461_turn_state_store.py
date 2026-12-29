"""Odin 4.46.1 TTL sweep checks and Desktop's existing-store upgrade regression."""

from src.turn_state import OpState, TurnStateStore, TurnStatus
from tests.test_turn_state_store import KEY, _admit
from tests.test_turn_state_store import store as store
from tests.test_turn_state_store import store_clock as store_clock


class TestTtlSweep:
    def test_upgrade_indexes_existing_checkpoints_once(self, store, store_clock):
        # Desktop 1.13.1 has the same tables, without the three partial indexes.
        indexes = {"idx_turns_suspended_time", "idx_turns_payload_time", "idx_ops_expiry"}
        for name in indexes:
            store._conn.execute(f"DROP INDEX {name}")
        store.suspend_sync(_admit(store), {"iteration": 3})
        saved = store.load_resumable_sync(KEY)
        assert saved is not None
        store.close()

        upgraded = TurnStateStore(store.db_path)
        try:
            assert upgraded.load_resumable_sync(KEY) == saved
            assert indexes <= {row[0] for row in upgraded._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )}
            version = upgraded._conn.execute("PRAGMA schema_version").fetchone()
            assert upgraded.ttl_sweep_sync()["expired_turns"] == 0
        finally:
            upgraded.close()

        reopened = TurnStateStore(store.db_path)
        try:
            assert reopened._conn.execute("PRAGMA schema_version").fetchone() == version
            assert reopened.load_resumable_sync(KEY) == saved
            store_clock.advance(25 * 3600)
            assert reopened.ttl_sweep_sync()["expired_turns"] == 1
        finally:
            reopened.close()

    def test_idle_steps_do_not_scale(self, store, store_clock):
        conn = store._conn
        now = store_clock.time()

        def steps(size):
            conn.executemany(
                "INSERT INTO turns(source,channel_id,message_id,turn_generation,status,"
                "last_progress_at,created_at,schema_version,payload) "
                "VALUES ('s','c',?,'g',?,?,0,1,?)",
                ((str(n), TurnStatus.SUSPENDED if n % 3 == 0 else TurnStatus.TERMINAL_COMPLETED,
                  0 if n % 3 == 2 else now, None if n % 3 == 2 else '{}') for n in range(size)),
            )
            conn.executemany(
                "INSERT INTO operations(source,channel_id,message_id,turn_generation,"
                "generation_seq,tool_call_id,state,tool_name,created_at,updated_at) "
                "VALUES ('s','c',?,'g',1,'op',?,'tool',0,?)",
                ((str(n), OpState.APPLIED if n % 2 else OpState.OUTCOME_UNKNOWN,
                  now if n % 2 else 0) for n in range(size)),
            )
            conn.commit()
            calls = []
            conn.set_progress_handler(lambda: calls.append(1) or 0, 1)
            try:
                assert not any(store.ttl_sweep_sync().values())
            finally:
                conn.set_progress_handler(None, 0)
            return len(calls)

        small = steps(12)
        conn.execute("DELETE FROM operations")
        conn.execute("DELETE FROM turns")
        assert 0 < steps(3000) <= small + 10

    def test_all_three_limits_are_strict(self, store, store_clock):
        conn = store._conn
        now = store_clock.time()
        conn.executemany(
            "INSERT INTO turns(source,channel_id,message_id,turn_generation,status,"
            "last_progress_at,created_at,schema_version,payload) "
            "VALUES ('s','c',?,'g',?,?,0,1,'{}')",
            [('a', TurnStatus.SUSPENDED, now - 86400),
             ('b', TurnStatus.TERMINAL_FAILED, now - 7 * 86400)],
        )
        conn.execute(
            "INSERT INTO operations(source,channel_id,message_id,turn_generation,"
            "generation_seq,tool_call_id,state,tool_name,created_at,updated_at) "
            "VALUES ('s','c','b','g',1,'op','APPLIED','tool',0,?)", [now - 90 * 86400],
        )
        conn.commit()
        assert not any(store.ttl_sweep_sync().values())
        store_clock.advance(0.01)
        assert store.ttl_sweep_sync() == {
            'expired_turns': 1, 'expired_turn_keys': [('s', 'c', 'a')],
            'compacted_payloads': 1, 'ledger_rows_deleted': 1,
        }
