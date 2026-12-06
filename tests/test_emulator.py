import json
import threading
import time

import pytest
from conftest import SEQ, FakeClient

from qfit.quantum.emulator import CountsCache, Emulator, load_login


def test_run_caches_and_replays(tmp_path):
    emu = Emulator(FakeClient(counts={"10": 500}), cache=CountsCache(tmp_path / "c.jsonl"), jobs_log=tmp_path / "j.jsonl", poll_s=0)
    first = emu.run(SEQ)
    again = Emulator(None, cache=CountsCache(tmp_path / "c.jsonl"), jobs_log=tmp_path / "j.jsonl", poll_s=0).run(SEQ)
    assert first.counts == again.counts and again.replayed and not first.replayed
    assert len((tmp_path / "j.jsonl").read_text().splitlines()) == 1


def test_replay_miss_raises(tmp_path):
    with pytest.raises(KeyError, match="no cached result for this sequence"):
        Emulator(None, cache=CountsCache(tmp_path / "c.jsonl"), poll_s=0).run(SEQ)


def test_deadline_cancels(tmp_path):
    client = FakeClient(counts={"1": 500}, never_finishes=True)
    with pytest.raises(TimeoutError):
        Emulator(client, cache=None, jobs_log=tmp_path / "j.jsonl", poll_s=0, deadline_s=0).run(SEQ)
    assert client.cancelled


def test_stop_cancels_and_ends_the_poll(tmp_path):
    client, stop = FakeClient(counts={"1": 500}, never_finishes=True), threading.Event()
    emu = Emulator(client, jobs_log=tmp_path / "j.jsonl", poll_s=0.05, deadline_s=7200)
    errors = []
    t = threading.Thread(target=lambda: errors.append(pytest.raises(RuntimeError, emu.run, SEQ, stop=stop)))
    t.start()
    time.sleep(0.2)
    stop.set()
    t.join(1)
    assert not t.is_alive() and client.cancelled and "stopped" in str(errors[0].value)
    with pytest.raises(RuntimeError, match="stopped before submitting"):
        emu.run(SEQ, stop=stop)
    assert len(client.created) == 1


def test_canceled_batch_raises(tmp_path):
    with pytest.raises(RuntimeError):
        Emulator(FakeClient(counts={"1": 500}, canceled=True), jobs_log=tmp_path / "j.jsonl", poll_s=0).run(SEQ)


def test_failed_job_in_done_batch_raises_with_details(tmp_path):
    client = FakeClient(job_error="algorithm did not converge")
    with pytest.raises(RuntimeError, match="job is ERROR: algorithm did not converge"):
        Emulator(client, jobs_log=tmp_path / "j.jsonl", poll_s=0).run(SEQ)


def test_wrong_shot_total_rejected(tmp_path):
    with pytest.raises(RuntimeError):
        Emulator(FakeClient(counts={"1": 7}), jobs_log=tmp_path / "j.jsonl", poll_s=0).run(SEQ)


def test_failed_batch_raises(tmp_path):
    with pytest.raises(RuntimeError):
        Emulator(FakeClient(counts={"1": 500}, fails=True), jobs_log=tmp_path / "j.jsonl", poll_s=0).run(SEQ)


def test_submit_status_result_and_timing(tmp_path):
    client = FakeClient(counts={"10": 300, "01": 200})
    emu = Emulator(client, jobs_log=tmp_path / "logs" / "j.jsonl", poll_s=0)
    bid = emu.submit(SEQ)
    line = json.loads((tmp_path / "logs" / "j.jsonl").read_text())
    assert line["batch_id"] == bid and line["atoms"] == 2 and line["emulator"] == "EMU_MPS" and line["runs"] == 500
    assert line["key"] == emu.key(SEQ) and line["at"]
    assert client.created[0]["jobs"] == [{"runs": 500}] and client.created[0]["tags"] == ["qfit"]
    assert emu.status(bid) == "PENDING"
    with pytest.raises(RuntimeError):
        emu.result(bid)

    seen = []
    res = emu.run(SEQ, on_status=lambda s, t: seen.append(s))
    assert seen == ["PENDING", "RUNNING", "DONE"]
    assert res.counts == {"10": 300, "01": 200} and res.queued_s == 5.0 and res.ran_s == 2.0
    assert emu.status(res.batch_id) == "DONE" and emu.result(res.batch_id) == res.counts


def test_key_depends_on_runs_and_emulator():
    keys = {Emulator(None, runs=r, emulator=e).key(SEQ) for r in (100, 500) for e in ("EMU_MPS", "EMU_SV")}
    assert len(keys) == 4


def test_cache_tolerates_torn_last_line(tmp_path):
    path = tmp_path / "c.jsonl"
    path.write_text(json.dumps({"key": "a", "counts": {"1": 1}}) + "\n" + '{"key": "b", "cou')
    cache = CountsCache(path)
    assert cache.get("a") == {"counts": {"1": 1}} and cache.get("b") is None
    cache.put("c", {"counts": {"0": 2}})
    assert CountsCache(path).get("c") == {"counts": {"0": 2}}


def test_load_login_needs_two_lines(tmp_path):
    p = tmp_path / "login"
    p.write_text("user\nsecret\n")
    p.chmod(0o600)
    assert load_login(p) == ("user", "secret")
    p.write_text("user\n")
    with pytest.raises(RuntimeError, match="two non-empty lines") as e:
        load_login(p)
    assert "secret" not in str(e.value)


def test_failing_status_callback_keeps_polling(tmp_path):
    def broken(status, elapsed):
        raise RuntimeError("listener gone")

    client = FakeClient(counts={"10": 500})
    res = Emulator(client, cache=None, jobs_log=tmp_path / "j.jsonl", poll_s=0).run(SEQ, on_status=broken)
    assert res.counts == {"10": 500} and not client.cancelled
