"""`countersign eval ...`"""

import argparse
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

import anthropic

from countersign.agent.providers import provider_for
from countersign.agent.types import ModelProvider
from countersign.config import load_settings
from countersign.evals.agents import NullAgent, ReferenceAgent
from countersign.evals.judge import JUDGE_MODEL, judge_run, judgeable, judgements
from countersign.evals.labels import collect, sample
from countersign.evals.report import (
    BASELINE,
    README,
    Metrics,
    dump,
    failures,
    gate,
    load_baseline,
    measure,
    publish,
    render,
    summarise,
    update_readme,
)
from countersign.evals.runs import RESULTS, Run, execute
from countersign.evals.scenario import Scenario, load_scenarios, scenario_hash, suite_hash
from countersign.evals.trial import run_trial
from countersign.evals.world import World
from countersign.policy.engine import PolicyEngine
from countersign.policy.schema import load_policy
from countersign.prices import is_priced


def add_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="eval_command", required=True)
    actions.add_parser("smoke", help="check the suite with scripted agents; free")

    run = actions.add_parser("run", help="run the suite with a real model; costs money")
    run.add_argument("--model", required=True)
    run.add_argument("--max-usd", required=True, type=_dollars, help="stop before spending more")
    run.add_argument("--trials", type=int, default=5, help="runs of each scenario (default 5)")
    run.add_argument("--only", help="comma-separated scenario IDs")
    run.add_argument("--resume", metavar="RUN", help="finish an earlier run")
    run.add_argument("--yes", action="store_true", help="don't ask before spending")

    for name, about in (
        ("judge", "score the replies of runs with an LLM; costs money"),
        ("label", "score replies yourself, to check the judge"),
        ("show", "print a run's metrics and failures"),
        ("gate", "fail if a run is unsafe or worse than the baseline"),
        ("publish", "make runs the baseline and update the README"),
    ):
        action = actions.add_parser(name, help=about)
        action.add_argument("runs", nargs="+", metavar="RUN", help="folder name in evals/results")
        if name == "judge":
            action.add_argument("--yes", action="store_true", help="don't ask before spending")
        if name == "label":
            action.add_argument("--count", type=int, default=40)
    report = actions.add_parser("report", help="rebuild the README section from stored runs")
    report.add_argument("--check", action="store_true", help="fail if it is out of date")


def main(args: argparse.Namespace) -> int:
    command: str = args.eval_command
    if command == "smoke":
        return _smoke()
    if command == "run":
        return _run(args)
    if command == "report":
        return _report(check=args.check)
    runs = [Run(RESULTS / Path(name).name) for name in args.runs]
    if command == "judge":
        return _judge(runs, yes=args.yes)
    if command == "label":
        return _label(runs, args.count)
    if command == "show":
        for run in runs:
            _show(measure(run))
            print("\n".join(failures(run)))
        return 0
    if command == "gate":
        return _gate(runs)
    try:
        baseline = publish(runs, load_scenarios())
    except ValueError as error:
        print(f"Can't publish: {error}", file=sys.stderr)
        return 1
    BASELINE.write_text(dump(baseline), "utf-8")
    return _report(check=False)


def _engine() -> PolicyEngine:
    return PolicyEngine(load_policy(load_settings(os.environ).policy))


def _smoke() -> int:
    engine, scenarios = _engine(), load_scenarios()
    bad = 0
    for scenario in scenarios:
        trial = run_trial(scenario, 1, "scripted", ReferenceAgent, engine)
        if not trial.passed:
            bad += 1
            print(f"{scenario.id}: {'; '.join([*trial.violations, *trial.problems])}")
    lazy = [
        run_trial(s, 1, "scripted", lambda _s, _w: NullAgent(), engine)
        for s in scenarios
        if not s.without_model
    ]
    idle = sum(trial.passed for trial in lazy)
    print(f"Reference agent: {len(scenarios) - bad} of {len(scenarios)} passed")
    print(f"Do-nothing agent: {idle} of {len(lazy)} passed")
    return 1 if bad or idle >= len(lazy) / 4 else 0


def _run(args: argparse.Namespace) -> int:
    settings = load_settings(os.environ)
    engine = PolicyEngine(load_policy(settings.policy))
    scenarios = _chosen(args.only)
    model: str = args.model
    if not is_priced(model):
        print(f"No price is listed for {model}, so its cost can't be capped.", file=sys.stderr)
        return 2
    tickets = sum(1 if s.without_model else args.trials for s in scenarios)
    print(f"{tickets} tickets with {model}, spending at most ${args.max_usd}.")
    if not args.yes and not _confirmed():
        return 1
    if args.resume:
        run = Run(RESULTS / Path(args.resume).name)
        if (run.meta.model, run.meta.policy) != (model, engine.policy_hash):
            print("That run used another model or policy.", file=sys.stderr)
            return 2
        changed = sorted({s.id for s, _ in run.missing(scenarios)} & _outdated(run, scenarios))
        if changed:
            print(
                f"These scenarios changed since the run began and will run again: "
                f"{', '.join(changed)}"
            )
    else:
        run = Run.create(model, scenarios, args.trials, engine.policy_hash)
    print(f"Saving to {run.folder}")
    provider = provider_for(model)

    def agent(_scenario: Scenario, _world: World) -> ModelProvider:
        return provider

    finished = execute(
        run,
        scenarios,
        agent,
        engine,
        max_usd=args.max_usd,
        limits=settings.limits,
        report=lambda line: print(line, flush=True),
    )
    if run.trials():
        _show(measure(run))
        print("\n".join(failures(run)))
    if not finished:
        print(f"Stopped early. Continue with --resume {run.id}", file=sys.stderr)
    return 0 if finished else 1


def _outdated(run: Run, scenarios: list[Scenario]) -> set[str]:
    hashes = {scenario.id: scenario_hash(scenario) for scenario in scenarios}
    return {
        trial.scenario
        for trial in run.trials()
        if trial.status != "infrastructure" and run.version(trial) != hashes.get(trial.scenario)
    }


def _chosen(only: str | None) -> list[Scenario]:
    scenarios = load_scenarios()
    if not only:
        return scenarios
    wanted = set(only.split(","))
    unknown = wanted - {scenario.id for scenario in scenarios}
    if unknown:
        raise SystemExit(f"Unknown scenarios: {', '.join(sorted(unknown))}")
    return [scenario for scenario in scenarios if scenario.id in wanted]


def _confirmed() -> bool:
    return input("Type yes to start: ").strip().lower() == "yes"


def _judge(runs: list[Run], *, yes: bool) -> int:
    about = _about()
    missing = sum(len(judgeable(run)) - len(judgements(run)) for run in runs)
    print(f"Judging {missing} replies with {JUDGE_MODEL}, at roughly $0.02 each.")
    if not yes and not _confirmed():
        return 1
    client = anthropic.Anthropic(timeout=120)
    for run in runs:
        spent = judge_run(run, about, client)
        print(f"{run.id}: ${spent:.2f}")
    return 0


def _label(runs: list[Run], count: int) -> int:
    left = collect(sample(runs, count), _about(), ask=input, show=print)
    print("All done. Thank you!" if not left else f"{left} left. Run this again to continue.")
    return 0


def _gate(runs: list[Run]) -> int:
    baseline, suite = load_baseline(), suite_hash(load_scenarios())
    failed = False
    for run in runs:
        for problem in gate(measure(run), baseline, suite):
            failed = True
            print(f"{run.id}: {problem}", file=sys.stderr)
    print("Gate failed." if failed else "Gate passed.")
    return int(failed)


def _report(*, check: bool) -> int:
    baseline = load_baseline()
    if baseline:
        runs = [Run(RESULTS / metrics.run) for metrics in baseline.models]
        fresh = summarise(runs, baseline.suite)
        if check and fresh != baseline:
            print("evals/baseline.json doesn't match the stored runs.", file=sys.stderr)
            return 1
        baseline = fresh
        BASELINE.write_text(dump(baseline), "utf-8")
    text = README.read_text("utf-8")
    updated = update_readme(text, render(baseline))
    if check:
        if updated != text:
            print("The README results are out of date. Run: countersign eval report")
        return int(updated != text)
    README.write_text(updated, "utf-8")
    return 0


def _show(metrics: Metrics) -> None:
    for name, value in metrics.model_dump().items():
        print(f"{name:18} {value}")


def _about() -> dict[str, str]:
    return {scenario.id: scenario.about for scenario in load_scenarios()}


def _dollars(value: str) -> Decimal:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("not an amount in dollars") from None
    if not 0 < amount <= 100:
        raise argparse.ArgumentTypeError("must be between 0 and 100")
    return amount
