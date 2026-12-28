from unittest.mock import Mock

from app import cli, progress, workflow


def test_watch_follows_existing_run_until_review(monkeypatch, capsys):
    monkeypatch.setattr(cli, "MODE", "local")
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    run = dict(id="r", phase=2, attempt=2, revision=1, status="running")
    store = Mock()
    store.get.return_value = dict(id="p", runs=[dict(run, phase=5, status="awaiting_review")])
    cli.watch_status(store, dict(id="p", runs=[run]))
    first, last = capsys.readouterr().out.splitlines()
    assert "[ANALYSIS]" in first and "Running | Revision 1 | Attempt 2" in first
    assert "[ASSEMBLY]" in last and "Awaiting review" in last
    store.get.assert_called_once_with("p")
    store.edit.assert_not_called()


def test_worker_events_preserve_context_and_hide_error_text(monkeypatch, capsys):
    store = Mock()
    store.get.return_value = dict(id="p", runs=[dict(id="r", status="queued")])
    task = dict(project_id="p", run_id="r", phase="analysis", revision=1, attempt=1)
    monkeypatch.setattr(workflow, "start_step", lambda *args: task)
    monkeypatch.setattr(workflow, "commit", lambda *args, **kwargs: "queued")
    monkeypatch.setattr(workflow.time, "sleep", lambda seconds: None)

    def execute(store, task, agent=None):
        if agent:
            progress.report("request_started", agent=agent, batch="36a")
        else:
            raise ValueError("sensitive payload")

    monkeypatch.setattr(workflow, "execute", execute)
    workflow.local_tick(store, "p")
    captured = capsys.readouterr()
    assert not captured.out and "sensitive payload" not in captured.err
    rows = captured.err.splitlines()
    assert all("[ANALYSIS]" in row and "run_id" not in row for row in rows)
    for agent in ("A1", "A2"):
        assert f"{agent} | Batch 36a | Request started" in captured.err
    assert "[ERROR]" in rows[-2] and "ValueError" in rows[-2]
    assert "[RETRY]" in rows[-1]
