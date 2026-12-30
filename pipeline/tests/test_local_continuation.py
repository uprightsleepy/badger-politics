"""A normal local launch resumes only compatible real collection plans."""
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_nightly import REV, runner
from test_nightly import seeded as seeded  # noqa: F401

from nightly import local
from nightly.coordinator import choose_run
from nightly.local_store import LocalStore, import_seed
from nightly.storage import Conflict


@pytest.mark.parametrize('marker', ['offline_build', 'collection_only'])
def test_automatic_selection_ignores_noncollection_plans(tmp_path, seeded, marker):
    r = runner(tmp_path, seeded)
    r.acquire()
    r.restore('legislature')
    name = r.run_prefix + 'plan.json'
    doc, generation = seeded.read_json(name)
    doc[marker] = True
    seeded.put_json(name, doc, tmp_path, generation)
    r.release()
    now = datetime(2025, 4, 1, tzinfo=UTC)
    assert choose_run(seeded, REV, '456', now=now) == '456'
    with pytest.raises(Conflict):
        choose_run(seeded, REV, '456', requested='123', now=now)
    assert seeded.read_json(name)[0] == doc


@pytest.mark.parametrize('mode,change,expected_run,resume', [
    (['--run'], None, '123', True),
    (['--run'], 'revision', '900', False),
    (['--run'], 'expired', '900', False),
    (['--run'], 'offline', '900', False),
    (['--finance'], None, '900', False),
    (['--resume-run', '123'], None, '123', True),
])
def test_local_launch_uses_real_selection_without_restarting_completed_work(
    tmp_path, seeded, monkeypatch, mode, change, expected_run, resume,
):
    store = LocalStore(tmp_path / '.local/state/badger-politics')
    import_seed(store, tmp_path / 'scratch/upload.json')
    r = runner(tmp_path, store)
    r.acquire()
    r.restore('legislature')
    r.release()
    name = r.run_prefix + 'plan.json'
    doc, _ = store.read_json(name)
    if change:
        if change == 'revision':
            doc['revision'] = 'b' * 40
        elif change == 'expired':
            doc['planned_at'] = '2025-03-01T00:00:00+00:00'
        else:
            doc['offline_build'] = True
        # Fixture corruption/alternate history is installed before selection, not by the runner.
        import json
        store.path(name).write_text(json.dumps(doc))
    original = store.path(name).read_bytes()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2025, 4, 1, tzinfo=UTC)

    monkeypatch.setattr(local, 'datetime', Clock)
    monkeypatch.setattr('nightly.coordinator.datetime', Clock)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(local, 'source_revision', lambda pin: REV)
    monkeypatch.setattr(local.time, 'time_ns', lambda: 900)
    monkeypatch.setattr('sys.argv', ['nightly.local', *mode, '--pin', 'a' * 40])
    calls = []

    def execute(store, manifest, run_id, revision, **options):
        calls.append((run_id, revision, options['resume']))
        return None

    monkeypatch.setattr(local, 'execute', execute)
    local.main()
    assert calls == [(expected_run, REV, resume)]
    assert store.path(name).read_bytes() == original
