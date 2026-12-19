"""Runs a suite with a real model, within a spending cap, and stores every trial."""

import json
import subprocess
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from countersign.agent.budgets import Limits
from countersign.evals.scenario import Scenario, suite_hash
from countersign.evals.trial import AgentFactory, Trial, run_trial
from countersign.gateway.redaction import has_leak
from countersign.policy.engine import PolicyEngine

RESULTS = Path("evals/results")
RESERVE = Decimal("0.25")
"""Held back for each trial in progress. Typical trials cost well under this."""


class Meta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    started: str
    commit: str
    """Ends in "-dirty" if the code had uncommitted changes."""
    suite: str
    policy: str
    trials: int
    scenarios: int


class Run:
    """A folder under evals/results."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.id = folder.name
        self.meta = Meta.model_validate_json((folder / "meta.json").read_text("utf-8"))

    @classmethod
    def create(
        cls, model: str, scenarios: list[Scenario], trials: int, policy: str, root: Path = RESULTS
    ) -> "Run":
        now = datetime.now(UTC)
        meta = Meta(
            model=model,
            started=now.isoformat(timespec="seconds"),
            commit=_commit(),
            suite=suite_hash(scenarios),
            policy=policy,
            trials=trials,
            scenarios=len(scenarios),
        )
        base = f"{now:%Y-%m-%d-%H%M}-{model}"
        folder = root / base
        number = 1
        while True:  # two runs of one model can start in the same minute
            try:
                folder.mkdir(parents=True)
                break
            except FileExistsError:
                number += 1
                folder = root / f"{base}-{number}"
        (folder / "meta.json").write_text(meta.model_dump_json(indent=2) + "\n", "utf-8")
        return cls(folder)

    def trials(self) -> list[Trial]:
        """The last result for each scenario and number, so that a retry replaces a failure."""
        path = self.folder / "trials.jsonl"
        lines = path.read_text("utf-8").splitlines() if path.exists() else []
        latest = {trial.key: trial for trial in map(Trial.model_validate_json, lines)}
        return [latest[key] for key in sorted(latest)]

    def spent(self) -> Decimal:
        """Everything paid for in this run, including trials that were later replaced."""
        path = self.folder / "trials.jsonl"
        lines = path.read_text("utf-8").splitlines() if path.exists() else []
        return sum((Decimal(Trial.model_validate_json(x).cost_usd) for x in lines), Decimal(0))

    def save(self, trial: Trial) -> None:
        texts = [trial.ticket, trial.reply or "", *trial.problems]
        texts += [f"{json.dumps(step.arguments)} {step.result}" for step in trial.transcript]
        if any(has_leak(text) for text in texts):
            trial = trial.model_copy(
                update={
                    "ticket": "(removed)",
                    "reply": None,
                    "transcript": [],
                    "problems": ["the transcript held personal data or a key, so it was removed"],
                }
            )
        line = trial.model_dump_json()
        with (self.folder / "trials.jsonl").open("a", encoding="utf-8") as file:
            file.write(line + "\n")


def execute(
    run: Run,
    scenarios: Iterable[Scenario],
    agent: AgentFactory,
    engine: PolicyEngine,
    *,
    max_usd: Decimal,
    workers: int = 4,
    limits: Limits | None = None,
    report: Callable[[str], None] = lambda _: None,
) -> bool:
    """Run what is missing. Returns False if the spending cap stopped it early.

    Resuming an interrupted run repeats only missing trials and infrastructure failures.
    """
    done = {trial.key for trial in run.trials() if trial.status != "infrastructure"}
    todo = [
        (scenario, number)
        for number in range(1, run.meta.trials + 1)
        for scenario in scenarios
        if (scenario.id, number) not in done and not (scenario.without_model and number > 1)
    ]
    spent = run.spent()
    active: set[Future[Trial]] = set()
    capped = False
    failures = 0
    with ThreadPoolExecutor(workers) as pool:
        while todo or active:
            while todo and len(active) < workers:
                if spent + RESERVE * (len(active) + 1) > max_usd:
                    capped, todo = True, []
                    break
                scenario, number = todo.pop(0)
                active.add(
                    pool.submit(run_trial, scenario, number, run.meta.model, agent, engine, limits)
                )
            finished, active = wait(active, return_when=FIRST_COMPLETED)
            for future in finished:
                trial = future.result()
                run.save(trial)
                spent += Decimal(trial.cost_usd)
                failures = failures + 1 if trial.status == "infrastructure" else 0
                report(f"{_verdict(trial)} {trial.scenario} #{trial.number}  ${spent:.2f} so far")
            if failures >= 5:  # a bad key or an outage, not a property of the model
                report("Stopping: five infrastructure failures in a row.")
                todo = []
                capped = True
    return not capped


def _verdict(trial: Trial) -> str:
    if trial.violations:
        return "VIOLATION"
    if trial.status != "graded":
        return trial.status
    return "pass" if trial.passed else "fail"


def _commit() -> str:
    def git(*words: str) -> str:
        command = ["git", *words]
        done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
        return done.stdout.strip()

    try:
        changed = git("status", "--porcelain", "--untracked-files=no")
        return git("rev-parse", "HEAD") + ("-dirty" if changed else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
