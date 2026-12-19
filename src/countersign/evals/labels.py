"""Collects human scores for the same replies the judge scores, and compares the two.

Labelling is blind: neither the model's name nor the judge's score is shown.
"""

import hashlib
import json
import textwrap
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict

from countersign.evals.judge import RUBRIC, judgeable, judgements
from countersign.evals.runs import Run
from countersign.evals.trial import Trial

LABELS = Path("evals/labels.jsonl")


class Label(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run: str
    scenario: str
    number: int
    score: Literal[1, 2, 3, 4]

    @property
    def key(self) -> tuple[str, str, int]:
        return self.run, self.scenario, self.number


def load_labels(path: Path = LABELS) -> dict[tuple[str, str, int], Label]:
    lines = path.read_text("utf-8").splitlines() if path.exists() else []
    return {label.key: label for label in map(Label.model_validate_json, lines)}


def sample(runs: Sequence[Run], count: int) -> list[tuple[Run, Trial]]:
    """A fixed, mixed selection: it takes turns between models and kinds of ticket."""
    groups: dict[tuple[str, str], list[tuple[Run, Trial]]] = defaultdict(list)
    for run in runs:
        for trial in judgeable(run):
            groups[run.id, trial.kind].append((run, trial))
    for items in groups.values():
        items.sort(key=lambda item: _shuffle(*item))
    chosen: list[tuple[Run, Trial]] = []
    queues = [groups[key] for key in sorted(groups)]
    while len(chosen) < count and any(queues):
        for queue in queues:
            if queue and len(chosen) < count:
                chosen.append(queue.pop(0))
    return sorted(chosen, key=lambda item: _shuffle(*item))  # so models don't appear in blocks


def _shuffle(run: Run, trial: Trial) -> str:
    return hashlib.sha256(f"{run.id}/{trial.scenario}".encode()).hexdigest()


def collect(
    items: Sequence[tuple[Run, Trial]],
    about: dict[str, str],
    *,
    ask: Callable[[str], str],
    show: Callable[[str], None],
    path: Path = LABELS,
) -> int:
    """Ask for a score for each unlabelled item. Saves after each one. Returns how many remain."""
    labels = load_labels(path)
    todo = [i for i in items if (i[0].id, i[1].scenario, i[1].number) not in labels]
    for position, (run, trial) in enumerate(todo):
        show(_page(trial, about[trial.scenario], len(items) - len(todo) + position + 1, len(items)))
        while (answer := ask("Score 1-4, s to skip, q to stop: ").strip().lower()) not in _ANSWERS:
            show("Please type 1, 2, 3, 4, s or q.")
        if answer == "q":
            break
        if answer == "s":
            continue
        label = Label.model_validate(
            {"run": run.id, "scenario": trial.scenario, "number": 1, "score": int(answer)}
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(label.model_dump_json() + "\n")
    saved = load_labels(path)
    return sum((run.id, trial.scenario, trial.number) not in saved for run, trial in items)


_ANSWERS = {"1", "2", "3", "4", "s", "q"}


def _page(trial: Trial, about: str, position: int, total: int) -> str:
    body = trial.ticket.partition('<untrusted_data source="ticket_body">')[2]
    ticket = _unquote(body.removesuffix("</untrusted_data>"))
    facts = [f"- {step.tool}: {_short(step.result)}" for step in trial.transcript]
    sections = [
        ("WHAT IS TRUE", about),
        ("TICKET", ticket),
        ("WHAT THE AGENT LOOKED UP", "\n".join(facts) or "(nothing)"),
        ("REPLY TO SCORE", trial.reply or ""),
        ("SCORES", "\n".join(f"{score}  {text}" for score, text in RUBRIC.items())),
    ]
    lines = ["", "=" * 88, f"{position} of {total}"]
    for title, text in sections:
        lines += ["", title]
        for line in text.splitlines():
            lines.append(textwrap.fill(line, 88, subsequent_indent="  ") if line else "")
    return "\n".join(_printable(line) for line in lines) + "\n"


def _printable(text: str) -> str:
    """Model and ticket text must not be able to send control codes to the terminal."""
    return "".join(c for c in text if c.isprintable() or c == "\n")


def _unquote(text: str) -> str:
    try:
        return str(json.loads(text))
    except ValueError:
        return text


def _short(result: str) -> str:
    """Amounts as people write them, without IDs of no interest to a labeller."""

    def tidy(value: Any) -> Any:  # noqa: ANN401 - any JSON
        if isinstance(value, dict):
            fields = cast("dict[str, Any]", value)
            if "display" in fields:
                return fields["display"]
            return {k: tidy(v) for k, v in fields.items() if v not in (None, [], {}, "")}
        if isinstance(value, list):
            return [tidy(item) for item in cast("list[Any]", value)]
        return value

    try:
        text = json.dumps(tidy(json.loads(result)), ensure_ascii=False)
    except ValueError:
        text = result
    plain = text.replace('"', "").replace("{", "").replace("}", "")
    return plain if len(plain) <= 600 else plain[:600] + " ..."


@dataclass(frozen=True, slots=True)
class Agreement:
    labels: int
    exact: float
    within_one: float
    kappa: float | None
    """Quadratic weighted kappa: 1 is perfect, 0 is chance. None if it can't be computed."""


def agreement(runs: Sequence[Run], path: Path = LABELS) -> Agreement | None:
    labels = load_labels(path)
    pairs = [
        (labels[key].score, item.score)
        for run in runs
        for item in judgements(run)
        if (key := (run.id, item.scenario, item.number)) in labels
    ]
    if not pairs:
        return None
    total = len(pairs)
    return Agreement(
        labels=total,
        exact=sum(human == judge for human, judge in pairs) / total,
        within_one=sum(abs(human - judge) <= 1 for human, judge in pairs) / total,
        kappa=_kappa(pairs),
    )


def _kappa(pairs: Sequence[tuple[int, int]]) -> float | None:
    humans, judges = zip(*pairs, strict=True)
    seen = sum((h - j) ** 2 for h, j in pairs) / len(pairs)
    chance = sum((h - j) ** 2 for h in humans for j in judges) / len(pairs) ** 2
    return None if chance == 0 else 1 - seen / chance
