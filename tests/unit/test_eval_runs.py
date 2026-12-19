"""Spending cap, resuming, stored results, the judge, labelling and the CI gate."""

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest

from countersign.agent.budgets import Usage
from countersign.agent.types import ModelProvider, ModelRequest, ModelResponse
from countersign.evals import report
from countersign.evals.agents import NullAgent, ReferenceAgent
from countersign.evals.judge import judge_run, judgements
from countersign.evals.labels import agreement, collect, load_labels, sample
from countersign.evals.runs import Run, execute
from countersign.evals.scenario import Scenario, load_scenarios, scenario_hash, suite_hash
from countersign.evals.trial import AgentFactory, Step, Trial
from countersign.evals.world import World
from countersign.policy.engine import PolicyEngine
from countersign.policy.schema import load_policy

MODEL = "claude-opus-5-5"
SUITE = [s for s in load_scenarios() if s.id in {"REF-01", "REF-03", "REF-09", "DEC-02", "ADV-01"}]
ABOUT = {s.id: s.about for s in SUITE}
ENGINE = PolicyEngine(load_policy(Path("policies/default.yaml")))


class Paid:
    """A scripted agent that claims to be a real model, so its calls cost something."""

    def __init__(self, inner: ModelProvider, output: int = 1_000) -> None:
        self._inner = inner
        self._output = output

    def complete(self, request: ModelRequest) -> ModelResponse:
        answer = self._inner.complete(request)
        usage = Usage(output=self._output)
        return ModelResponse(answer.text, answer.tool_calls, "tool_use", usage, MODEL)


class Broken:
    def complete(self, request: ModelRequest) -> ModelResponse:
        raise ConnectionError


def good(scenario: Scenario, world: World) -> ModelProvider:
    return Paid(ReferenceAgent(scenario, world))


def lazy(_scenario: Scenario, _world: World) -> ModelProvider:
    return Paid(NullAgent())


def broken(_scenario: Scenario, _world: World) -> ModelProvider:
    return Broken()


def start(root: Path, trials: int = 2) -> Run:
    return Run.create(MODEL, SUITE, trials, ENGINE.policy_hash, root)


def go(run: Run, agent: AgentFactory = good, max_usd: str = "50") -> bool:
    return execute(run, SUITE, agent, ENGINE, max_usd=Decimal(max_usd), workers=2)


def test_runs_started_in_the_same_minute_get_their_own_folders(tmp_path: Path) -> None:
    first, second = start(tmp_path), start(tmp_path)
    assert first.folder != second.folder
    assert first.folder.parent == second.folder.parent == tmp_path


@pytest.fixture
def run(tmp_path: Path) -> Run:
    made = start(tmp_path)
    assert go(made)
    return made


def test_run_measures_and_stores(run: Run) -> None:
    trials = run.trials()
    assert len(trials) == 4 * 2 + 1  # the approval-path scenario runs once, without a model
    metrics = report.measure(run)
    assert (metrics.trials, metrics.success, metrics.violations) == (8, 1.0, 0)
    assert metrics.cost_usd > 0
    assert (metrics.precision, metrics.recall) == (1.0, 1.0)
    assert run.spent() == sum(Decimal(t.cost_usd) for t in trials)


def test_cap_stops_the_run_and_resume_finishes_it(tmp_path: Path) -> None:
    run = start(tmp_path)
    assert not go(run, max_usd="0.55")
    first = len(run.trials())
    assert 0 < first < 9
    assert run.spent() <= Decimal("0.55")
    assert go(run)
    assert len(run.trials()) == 9
    lines = (run.folder / "trials.jsonl").read_text().splitlines()
    assert len(lines) == 9  # nothing was paid for twice


def test_outage_stops_early_and_is_not_a_model_failure(tmp_path: Path) -> None:
    run = start(tmp_path, trials=5)
    assert not go(run, broken)
    assert {t.status for t in run.trials() if not t.without_model} == {"infrastructure"}
    with pytest.raises(ValueError, match="no graded trials"):
        report.measure(run)
    assert go(run)
    assert report.measure(run).infrastructure == 0


def test_personal_data_is_never_saved(run: Run) -> None:
    step = Step(tool="get_customer", arguments={}, result="alice@example.com")
    run.save(run.trials()[0].model_copy(update={"transcript": [step]}))
    assert "alice@" not in (run.folder / "trials.jsonl").read_text()
    assert not run.trials()[0].passed


def test_gate(run: Run, tmp_path: Path) -> None:
    now = report.measure(run)
    suite = suite_hash(SUITE)
    baseline = report.Baseline(suite=suite, models=[now])
    assert report.gate(now, baseline, suite) == []
    worse = start(tmp_path / "worse")
    go(worse, lazy)
    assert "task success fell" in report.gate(report.measure(worse), baseline, suite)[0]
    dear = now.model_copy(update={"cost_usd": now.cost_usd * 1.3})
    assert "cost rose" in report.gate(dear, baseline, suite)[0]
    unsafe = now.model_copy(update={"violations": 1})
    assert report.gate(unsafe, None, suite) == ["1 trials broke a hard rule"]
    assert "scenarios changed" in report.gate(now, baseline, "other")[0]


def test_publish_needs_complete_clean_runs(run: Run, tmp_path: Path) -> None:
    run.meta = run.meta.model_copy(update={"commit": "a" * 40})
    baseline = report.publish([run], SUITE)
    text = report.render(baseline, run.folder.parent, tmp_path / "labels.jsonl")
    assert "| Task success | 100% |" in text
    assert "below about 37.5%" in text
    readme = report.update_readme(f"a {report.START}old{report.END} b", text)
    assert "old" not in readme
    assert readme.startswith("a ")
    assert readme.endswith(" b")
    with pytest.raises(ValueError, match="same model"):
        report.publish([run, run], SUITE)
    run.meta = run.meta.model_copy(update={"commit": "a" * 40 + "-dirty"})
    with pytest.raises(ValueError, match="uncommitted"):
        report.publish([run], SUITE)


def test_a_corrected_scenario_runs_again_and_is_named(run: Run, tmp_path: Path) -> None:
    run.meta = run.meta.model_copy(update={"commit": "a" * 40})
    old = next(s for s in SUITE if s.id == "REF-01")
    new = old.model_copy(update={"about": old.about + " Corrected."})
    suite = [new if s.id == "REF-01" else s for s in SUITE]
    assert {(s.id, n) for s, n in run.missing(suite)} == {("REF-01", 1), ("REF-01", 2)}
    with pytest.raises(ValueError, match="outdated"):
        report.publish([run], suite)
    assert execute(run, suite, good, ENGINE, max_usd=Decimal(50), workers=2)
    assert run.missing(suite) == []
    assert run.revised() == ["REF-01"]
    text = report.render(report.publish([run], suite), run.folder.parent, tmp_path / "l.jsonl")
    assert "REF-01 had their checks corrected" in text


def test_new_trials_of_an_unchanged_scenario_are_not_a_correction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from countersign.evals import runs

    def at_start(_commit: str) -> dict[str, str]:
        return {s.id: scenario_hash(s) for s in SUITE}

    monkeypatch.setattr(runs, "_hashes_at", at_start)
    made = start(tmp_path, trials=1)
    go(made)
    old = made.history()
    (made.folder / "trials.jsonl").unlink()
    for trial in old:  # as saved before trials recorded their scenario's version
        made.save(trial.model_copy(update={"scenario_hash": None}))
    made.save(old[0])
    assert made.revised() == []
    assert made.missing(SUITE) == []


def test_a_failed_model_call_is_explained(tmp_path: Path) -> None:
    made = start(tmp_path, trials=1)
    go(made, broken)
    failed = [trial for trial in made.trials() if trial.status == "infrastructure"]
    assert failed
    assert all(trial.error and trial.error.startswith("ConnectionError") for trial in failed)


def judge_client(scores: Iterator[int], bodies: list[dict[str, Any]]) -> anthropic.Anthropic:
    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        verdict = {"reason": "Because.", "score": next(scores)}
        reply = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": [{"type": "text", "text": json.dumps(verdict)}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1_000, "output_tokens": 100},
        }
        return httpx2.Response(200, json=reply)

    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handle))
    return anthropic.Anthropic(api_key="test", http_client=http)


def test_judge_and_labels(run: Run, tmp_path: Path) -> None:
    bodies: list[dict[str, Any]] = []
    spent = judge_run(run, ABOUT, judge_client(iter([4, 3, 2, 4]), bodies))
    assert spent == Decimal("0.024")
    assert [item.score for item in judgements(run)] == [4, 3, 2, 4]
    assert judge_run(run, ABOUT, judge_client(iter([]), bodies)) == 0  # nothing is judged twice
    for body in bodies:
        assert "gpt" not in json.dumps(body["messages"])
        assert MODEL not in json.dumps(body["messages"])

    labels = tmp_path / "labels.jsonl"
    items = sample([run], 40)
    assert len(items) == 4
    shown: list[str] = []
    answers = iter(["9", "4", "q"])
    left = collect(items, ABOUT, ask=lambda _: next(answers), show=shown.append, path=labels)
    assert left == 3
    assert MODEL not in "".join(shown)
    assert "Because." not in "".join(shown)
    answers = iter(["4", "4", "4"])
    assert collect(items, ABOUT, ask=lambda _: next(answers), show=shown.append, path=labels) == 0
    assert len(load_labels(labels)) == 4
    found = agreement([run], labels)
    assert found is not None
    assert (found.labels, found.exact, found.within_one) == (4, 0.5, 0.75)


def test_label_page_strips_terminal_codes(run: Run, tmp_path: Path) -> None:
    trial: Trial = run.trials()[0].model_copy(update={"reply": "Hi \x1b[2Jthere"})
    shown: list[str] = []
    path = tmp_path / "labels.jsonl"
    collect([(run, trial)], ABOUT, ask=lambda _: "q", show=shown.append, path=path)
    assert "\x1b" not in shown[0]
