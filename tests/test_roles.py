import json
from pathlib import Path

import openpyxl
import pytest

from amcr_import_validation.agents import AgentCall, AgentError
from amcr_import_validation.batch import round_dir
from amcr_import_validation.config import Config, RoleConfig
from amcr_import_validation.models import GeneratorResult, HistoryEntry, LiveVerdict, StaticVerdict
from amcr_import_validation.roles import run_generator, run_live, run_static, xlsx_to_text
from amcr_import_validation.webamcr import JobResult

EXPECTED = {
    "performed_action": "update", "continue_on_error": False, "null_values": "",
    "batch_outcome": "accepted", "records": [], "side_effects": [],
}
GEN = GeneratorResult(attack_id="dup-idents", title="t", hypothesis="h", files=["dokumenty.csv"])
STATIC = StaticVerdict(verdict="run", confidence=0.7, predicted_failure="p", reasoning="r", code_refs=[])
LIVE = LiveVerdict(outcome="ok", category="other", summary="s", evidence=[], expected_vs_actual="", code_refs=[])


def cfg(tmp_path) -> Config:
    role = RoleConfig(cli="claude", model="m")
    return Config(admin_user="a", admin_password="b", webamcr_dir=Path("/w"), export_sql_dir=Path("/e"),
                  runs_dir=tmp_path, roles={"generator": role, "static_evaluator": role, "live_evaluator": role})


class FakeBackend:
    def __init__(self, result, side_effect=None):
        self.result, self.side_effect = result, side_effect
        self.calls: list[AgentCall] = []

    def run(self, call: AgentCall):
        self.calls.append(call)
        if self.side_effect:
            self.side_effect(call)
        return self.result


def write_generator_files(call: AgentCall, expected=EXPECTED):
    (call.workdir / "batch").mkdir(exist_ok=True)
    (call.workdir / "batch" / "dokumenty.csv").write_text("ident_cely\nD1\n")
    (call.workdir / "attack.md").write_text("attack")
    (call.workdir / "expected.json").write_text(json.dumps(expected))


def rd(tmp_path):
    r = round_dir(tmp_path, 1)
    r.path.mkdir(parents=True)
    return r


def test_generator_prompt_contains_history_and_paths(tmp_path):
    be = FakeBackend(GEN, write_generator_files)
    history = [HistoryEntry(round=1, attack_id="x-attack", title="X", stage="static_rejected", reason="handled")]
    r = rd(tmp_path)
    assert run_generator(be, cfg(tmp_path), r, history) == GEN
    call = be.calls[0]
    assert "x-attack" in call.prompt and "/w" in call.prompt and "/e" in call.prompt
    assert "docker exec aiscr-webamcr-db-1 psql -U amcr_import_readonly" in call.prompt
    assert call.allow_db_shell is True and call.workdir == r.path
    assert call.read_dirs == [Path("/w"), Path("/e")]
    assert json.loads(r.generator_result_json.read_text())["attack_id"] == "dup-idents"


def test_generator_history_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr("amcr_import_validation.roles.HISTORY_LIMIT", 30)
    be = FakeBackend(GEN, write_generator_files)
    history = [HistoryEntry(round=i, attack_id=f"a-{i}", title="t", stage="live") for i in range(50)]
    earlier = [("old-run", HistoryEntry(round=1, attack_id="old-attack", title="t", stage="live"))]
    run_generator(be, cfg(tmp_path), rd(tmp_path), history, earlier)
    prompt = be.calls[0].prompt
    assert "`a-49`" in prompt and "`a-20`" in prompt and "`a-19`" not in prompt and "old-attack" not in prompt
    assert "20 older attacks omitted" in prompt and "1 older attacks omitted" in prompt


def test_generator_prompt_lists_earlier_runs_and_current_run(tmp_path):
    be = FakeBackend(GEN, write_generator_files)
    current = [HistoryEntry(round=1, attack_id="cur-attack", title="Current", stage="live", outcome="ok",
                            category="other", summary="handled fine")]
    earlier = [("20261212-172830", HistoryEntry(round=3, attack_id="old-attack", title="Old", stage="live",
                                                outcome="code_bug", category="crash", summary="TypeError")),
               ("20261212-172830", HistoryEntry(round=4, attack_id=None, title=None, stage="agent_error",
                                                reason="no attack written"))]
    run_generator(be, cfg(tmp_path), rd(tmp_path), current, earlier)
    prompt = be.calls[0].prompt
    old_line = next(line for line in prompt.splitlines() if "old-attack" in line)
    assert "20261212-172830" in old_line and "code_bug" in old_line and "TypeError" in old_line
    assert "cur-attack" in prompt and "handled fine" in prompt
    assert prompt.index("old-attack") < prompt.index("cur-attack")
    assert "no attack written" not in prompt  # rounds without an attack say nothing about duplicates


def test_generator_prompt_without_any_history(tmp_path):
    be = FakeBackend(GEN, write_generator_files)
    run_generator(be, cfg(tmp_path), rd(tmp_path), [])
    assert be.calls[0].prompt.count("(none)") == 2


def test_generator_missing_files_raises_agent_error(tmp_path):
    with pytest.raises(AgentError, match="batch"):
        run_generator(FakeBackend(GEN), cfg(tmp_path), rd(tmp_path), [])


def test_generator_invalid_expected_raises_agent_error(tmp_path):
    be = FakeBackend(GEN, lambda c: write_generator_files(c, {"performed_action": "nuke"}))
    with pytest.raises(AgentError, match="expected.json"):
        run_generator(be, cfg(tmp_path), rd(tmp_path), [])


def test_static_writes_verdict_file(tmp_path):
    r = rd(tmp_path)
    be = FakeBackend(STATIC)
    assert run_static(be, cfg(tmp_path), r) == STATIC
    assert StaticVerdict.model_validate_json(r.static_verdict_json.read_text()) == STATIC
    assert be.calls[0].allow_db_shell is False and str(r.path) in be.calls[0].prompt


def test_live_writes_inputs_before_call(tmp_path):
    r = rd(tmp_path)
    seen = {}

    def check(call):
        seen["db"] = json.loads(r.db_diff_json.read_text())
        seen["fedora"] = json.loads(r.fedora_diff_json.read_text())
        seen["job"] = json.loads(r.job_json.read_text())

    job = JobResult(job_id="J", final_phase="finished")
    assert run_live(FakeBackend(LIVE, check), cfg(tmp_path), r, {"records": {}}, {"D1": {}}, job) == LIVE
    assert seen == {"db": {"records": {}}, "fedora": {"D1": {}}, "job": json.loads(job.model_dump_json())}
    assert LiveVerdict.model_validate_json(r.live_verdict_json.read_text()) == LIVE


def test_live_converts_report_to_text(tmp_path):
    r = rd(tmp_path)
    wb = openpyxl.Workbook()
    wb.active.title = "Chyby"
    wb.active.append(["radek", "chyba"])
    wb.active.append([2, "missing heslar"])
    wb.save(r.report_xlsx)
    run_live(FakeBackend(LIVE), cfg(tmp_path), r, {}, {}, JobResult(job_id="J", final_phase="finished"))
    text = (r.path / "report.txt").read_text()
    assert "Chyby" in text and "missing heslar" in text


def test_xlsx_to_text_unreadable_file(tmp_path):
    p = tmp_path / "bad.xlsx"
    p.write_bytes(b"not a zip")
    assert "unreadable" in xlsx_to_text(p)
