"""The command child adjusts its Linux OOM score before exec."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.tools import local_supervisor_worker as w


@pytest.fixture
def worker(monkeypatch):
    selector = Mock()
    selector.select.return_value = []
    monkeypatch.setattr(w.selectors, 'DefaultSelector', lambda: selector)
    for module, name in [(w.os, 'close'), (w.os, 'pidfd_open'),
                         (w.os, 'waitid'), (w.signal, 'pidfd_send_signal'),
                         (w.signal, 'signal'), (w.ctypes, 'CDLL'),
                         (w.subprocess, 'Popen')]:
        monkeypatch.setattr(module, name, Mock(side_effect=AssertionError(name)))
    monkeypatch.setattr(w.time, 'monotonic', lambda: 100.0)
    return w.Worker(Mock())


def test_oom_bias_is_capped_and_best_effort(monkeypatch):
    from unittest.mock import mock_open

    proc = mock_open(read_data=b'900\n')
    monkeypatch.setattr(w, 'open', proc, raising=False)
    monkeypatch.setattr(w, 'sys', SimpleNamespace(platform='darwin'))
    w.prefer_oom_victim()
    proc.assert_not_called()
    monkeypatch.setattr(w, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(w, 'stat', lambda pid: (w.os.getpid() + 1, 1))
    w.prefer_oom_victim(123)
    proc().write.assert_not_called()
    w.prefer_oom_victim()
    proc().write.assert_called_once_with(b'1000')
    proc.side_effect = PermissionError()
    w.prefer_oom_victim()


@pytest.mark.parametrize('mode', ['normal', 'setup', 'iteration'])
def test_run_state_machine(worker, monkeypatch, mode):
    monkeypatch.setattr(w, 'subreaper', Mock(side_effect=OSError() if mode == 'setup' else None))
    leader = Mock(pid=10)
    leader.poll.return_value = 7
    spawn = Mock(return_value=leader)
    monkeypatch.setattr(w.subprocess, 'Popen', spawn)
    monkeypatch.setattr(w.os, 'pidfd_open', Mock(return_value=110))
    def close_stdio(fd):
        if fd in (0, 1, 2):
            raise OSError()
    close = Mock(side_effect=close_stdio)
    monkeypatch.setattr(w.os, 'close', close)
    monkeypatch.setattr(w, 'children', lambda _: set())
    worker.signal_requested = True
    worker.discover = Mock(
        side_effect=[ValueError(), True] if mode == 'iteration' else None, return_value=True)
    emitted = []
    original = worker.emit
    def emit(*args, **kwargs):
        emitted.append((args, kwargs))
        original(*args, **kwargs)
    worker.emit = emit
    # Drive the real ACK parser. Clearing outgoing alone leaves run() waiting
    # synchronously forever, invisible to an async test timeout.
    original_io = worker.io
    io_calls = 0

    def acknowledge(*args):
        nonlocal io_calls
        io_calls += 1
        assert io_calls < 30, 'worker exceeded the fixture protocol budget'
        worker.selector.select.return_value = [
            (SimpleNamespace(fileobj=worker.control), w.selectors.EVENT_WRITE),
        ]
        worker.control.send.side_effect = lambda data: len(data)
        if worker.settlement_published:
            worker.selector.select.return_value = [
                (SimpleNamespace(fileobj=worker.control),
                 w.selectors.EVENT_WRITE | w.selectors.EVENT_READ),
            ]
            worker.control.recv.return_value = b'{"op":"settled_ack"}\n'
        original_io(*args)

    worker.io = acknowledge
    assert worker.run('harmless-placeholder') == (0 if mode == 'normal' else 1)
    assert worker.settlement_published and worker.settlement_ack
    assert not worker.outgoing
    assert close.call_count == (3 if mode == 'setup' else 4)
    assert emitted[-1] == (('settled',), {'clean': True})
    if mode != 'setup':
        worker.selector.register.assert_any_call(110, w.selectors.EVENT_READ)
        worker.selector.unregister.assert_any_call(110)
        spawn.assert_called_once_with(
            ['/bin/sh', '-c', 'harmless-placeholder'], start_new_session=True, close_fds=True,
            preexec_fn=w.prefer_oom_victim)
        assert worker.exit_reported
