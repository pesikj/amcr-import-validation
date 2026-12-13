import json
from pathlib import Path

import pytest

from amcr_import_validation.agents import AgentError
from amcr_import_validation.config import Config, RoleConfig
from amcr_import_validation.models import GeneratorResult, HistoryEntry, LiveVerdict, StaticVerdict
from amcr_import_validation.orchestrator import Deps, read_earlier_runs, run, run_round
from amcr_import_validation.webamcr import JobResult, PreconditionError, UploadRejected

EXPECTED = {"performed_action": "delete", "continue_on_error": True, "null_values": "NULL",
            "batch_outcome": "accepted", "records": [], "side_effects": []}


def cfg(tmp_path) -> Config:
    role = RoleConfig(cli="claude", model="m")
    return Config(admin_user="a", admin_password="b", runs_dir=tmp_path, stuck_timeout_s=5, poll_interval_s=0.1,
                  roles={"generator": role, "static_evaluator": role, "live_evaluator": role})


class Generator:
    def __init__(self, fail_rounds=()):
        self.n, self.fail_rounds = 0, set(fail_rounds)

    def run(self, call):
        self.n += 1
        if self.n in self.fail_rounds:
            raise AgentError("generator blew up")
        (call.workdir / "batch").mkdir(exist_ok=True)
        (call.workdir / "batch" / "dokumenty.csv").write_text("ident_cely\nD1\n")
        (call.workdir / "attack.md").write_text("a")
        (call.workdir / "expected.json").write_text(json.dumps(EXPECTED))
        return GeneratorResult(attack_id=f"attack-{self.n}", title=f"Attack {self.n}", hypothesis="h",
                               files=["dokumenty.csv"])


class Fixed:
    def __init__(self, result):
        self.result, self.calls = result, 0

    def run(self, call):
        self.calls += 1
        return self.result


class Client:
    def __init__(self, job=None, exc=None):
        self.job = job or JobResult(job_id="J" * 20, final_phase="finished", approved=True)
        self.exc, self.calls = exc, []

    def run_job(self, zip_path, action, null_values, continue_on_error, stuck_timeout_s, poll_interval_s):
        self.calls.append((zip_path.name, action, null_values, continue_on_error, stuck_timeout_s))
        if self.exc:
            raise self.exc
        return self.job

    def download_report(self, job_id, dest):
        return False


RUN = StaticVerdict(verdict="run", confidence=0.8, predicted_failure="p", reasoning="r", code_refs=[])
REJECT = StaticVerdict(verdict="reject", confidence=0.1, predicted_failure="handled by X", reasoning="r", code_refs=[])
BUG = LiveVerdict(outcome="code_bug", category="wrong_delete", summary="children deleted", evidence=["e"],
                  expected_vs_actual="x", code_refs=["tasks.py:1"])


def deps(tmp_path, generator=None, static=RUN, live=BUG, client=None, maintenance=True):
    return Deps(cfg=cfg(tmp_path), generator=generator or Generator(), static_evaluator=Fixed(static),
                live_evaluator=Fixed(live), client=client or Client(),
                snapshot_fn=lambda idents: {"records": {k: {i: [] for i in v} for k, v in idents.items()},
                                            "table_counts": {}},
                fedora_fn=lambda idents: {i: None for i in idents},
                maintenance_fn=lambda: maintenance, logs_fn=lambda since: "log line")


def test_static_reject_skips_live(tmp_path):
    d = deps(tmp_path, static=REJECT)
    entry = run_round(1, tmp_path, d, [])
    assert entry.stage == "static_rejected" and "handled by X" in entry.reason
    assert d.client.calls == [] and d.live_evaluator.calls == 0


def test_full_round_uses_expected_form_options(tmp_path):
    d = deps(tmp_path)
    entry = run_round(1, tmp_path, d, [])
    assert entry == HistoryEntry(round=1, attack_id="attack-1", title="Attack 1", stage="live",
                                 outcome="code_bug", category="wrong_delete", summary="children deleted")
    assert d.client.calls == [("batch.zip", "delete", "NULL", True, 5)]
    rd = tmp_path / "round-001"
    for name in ("batch.zip", "pre_snapshot.json", "post_snapshot.json", "pre_fedora.json", "post_fedora.json",
                 "db_diff.json", "fedora_diff.json", "job.json", "logs.txt", "live_verdict.json"):
        assert (rd / name).exists(), name


def test_upload_rejected_recorded(tmp_path):
    d = deps(tmp_path, client=Client(exc=UploadRejected("bad file")))
    entry = run_round(1, tmp_path, d, [])
    assert entry.stage == "upload_rejected" and entry.reason == "bad file"
    assert d.live_evaluator.calls == 0


def test_maintenance_off_raises_precondition(tmp_path):
    with pytest.raises(PreconditionError, match="maintenance"):
        run_round(1, tmp_path, deps(tmp_path, maintenance=False), [])


def test_stuck_job_still_evaluated(tmp_path):
    d = deps(tmp_path, client=Client(job=JobResult(job_id="J", final_phase="importing", stuck=True)))
    entry = run_round(1, tmp_path, d, [])
    assert entry.stage == "live" and d.live_evaluator.calls == 1
    assert json.loads((tmp_path / "round-001" / "job.json").read_text())["stuck"] is True


def test_full_round_records_code_bug_in_findings(tmp_path):
    run_dir = run(cfg(tmp_path), rounds=1, max_minutes=60, deps=deps(tmp_path), run_dir=tmp_path / "r")
    findings = (run_dir / "findings.md").read_text()
    assert "children deleted" in findings and "round-001" in findings and "wrong_delete" in findings
    lines = (run_dir / "history.jsonl").read_text().splitlines()
    assert HistoryEntry.model_validate_json(lines[0]).outcome == "code_bug"


def test_agent_error_continues_loop(tmp_path):
    d = deps(tmp_path, generator=Generator(fail_rounds={1}))
    run_dir = run(cfg(tmp_path), rounds=2, max_minutes=60, deps=d, run_dir=tmp_path / "r")
    stages = [HistoryEntry.model_validate_json(x).stage for x in (run_dir / "history.jsonl").read_text().splitlines()]
    assert stages == ["agent_error", "live"]
    assert "generator blew up" in (run_dir / "round-001" / "error.txt").read_text()


def test_unexpected_exception_is_tool_error_and_loop_continues(tmp_path):
    class Boom(Client):
        def run_job(self, *a):
            raise RuntimeError("connection reset")

    run_dir = run(cfg(tmp_path), rounds=1, max_minutes=60, deps=deps(tmp_path, client=Boom()), run_dir=tmp_path / "r")
    entry = HistoryEntry.model_validate_json((run_dir / "history.jsonl").read_text().splitlines()[0])
    assert entry.stage == "tool_error" and "connection reset" in entry.reason


def test_precondition_stops_run(tmp_path):
    with pytest.raises(PreconditionError):
        run(cfg(tmp_path), rounds=3, max_minutes=60, deps=deps(tmp_path, maintenance=False), run_dir=tmp_path / "r")
    assert not (tmp_path / "r" / "history.jsonl").exists() or (tmp_path / "r" / "history.jsonl").read_text() == ""
    assert (tmp_path / "r" / "findings.md").exists()


def test_resume_continues_numbering_and_history(tmp_path):
    run_dir = tmp_path / "r"
    run(cfg(tmp_path), rounds=1, max_minutes=60, deps=deps(tmp_path), run_dir=run_dir)
    d2 = deps(tmp_path)
    run(cfg(tmp_path), rounds=1, max_minutes=60, deps=d2, run_dir=run_dir)
    assert (run_dir / "round-002").is_dir()
    assert len((run_dir / "history.jsonl").read_text().splitlines()) == 2


def test_time_budget_stops_loop(tmp_path):
    ticks = iter([0, 0, 61 * 60, 61 * 60, 61 * 60])
    run_dir = run(cfg(tmp_path), rounds=5, max_minutes=60, deps=deps(tmp_path), run_dir=tmp_path / "r",
                  clock=lambda: next(ticks))
    assert len((run_dir / "history.jsonl").read_text().splitlines()) == 1


def test_agent_error_output_saved(tmp_path):
    class Failing:
        def run(self, call):
            raise AgentError("claude exited with 1", stdout=OUT, stderr=ERR)

    OUT, ERR = "-".join(["agent", "stdout", "marker"]), "-".join(["agent", "stderr", "marker"])
    run_round(1, tmp_path, deps(tmp_path, generator=Failing()), [])
    text = (tmp_path / "round-001" / "error.txt").read_text()
    assert "agent-stdout-marker" in text and "agent-stderr-marker" in text


def test_round_logs_progress(tmp_path, caplog):
    caplog.set_level("INFO", logger="amcr_import_validation")
    run_round(1, tmp_path, deps(tmp_path), [])
    text = caplog.text
    for needle in ("Round 1 [", "generating attack", "Attack 1", "static evaluation", "verdict run",
                   "snapshot before", "running import", "snapshot after", "live evaluation", "code_bug"):
        assert needle in text, needle


def test_static_reject_logged(tmp_path, caplog):
    caplog.set_level("INFO", logger="amcr_import_validation")
    run_round(1, tmp_path, deps(tmp_path, static=REJECT), [])
    assert "verdict reject" in caplog.text and "skipping live run" in caplog.text


def test_generator_sees_attacks_from_earlier_runs(tmp_path):
    first = run(cfg(tmp_path), rounds=1, max_minutes=60, deps=deps(tmp_path), run_dir=tmp_path / "20261212-100000")
    (tmp_path / "20261212-090000").mkdir()  # a run without history.jsonl
    (tmp_path / "notes.txt").write_text("not a run")
    prompts = []

    class Recording(Generator):
        def run(self, call):
            prompts.append(call.prompt)
            return super().run(call)

    run(cfg(tmp_path), rounds=2, max_minutes=60, deps=deps(tmp_path, generator=Recording()),
        run_dir=tmp_path / "20261212-110000")
    assert first.name in prompts[0] and "attack-1" in prompts[0]
    # round 2 of the second run sees its own round 1 as well
    assert "attack-1" in prompts[1] and prompts[1].count("attack-1") == 2


def test_resumed_run_is_not_listed_as_earlier_run(tmp_path):
    run_dir = tmp_path / "r"
    run(cfg(tmp_path), rounds=1, max_minutes=60, deps=deps(tmp_path), run_dir=run_dir)
    prompts = []

    class Recording(Generator):
        def run(self, call):
            prompts.append(call.prompt)
            return super().run(call)

    run(cfg(tmp_path), rounds=1, max_minutes=60, deps=deps(tmp_path, generator=Recording()), run_dir=run_dir)
    assert prompts[0].count("attack-1") == 1


def test_read_earlier_runs_skips_unreadable_lines(tmp_path, caplog):
    good = HistoryEntry(round=1, attack_id="a", title="t", stage="live")
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "history.jsonl").write_text(good.model_dump_json() + "\n{broken\n\n")
    (tmp_path / "current").mkdir()
    (tmp_path / "current" / "history.jsonl").write_text(good.model_dump_json() + "\n")
    assert read_earlier_runs(tmp_path, tmp_path / "current") == [("old", good)]
    assert "unreadable" in caplog.text
    assert read_earlier_runs(tmp_path / "missing", tmp_path / "current") == []
