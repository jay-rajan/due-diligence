"""The question set: the bundled YAML, and the code that loads it.

Data and loader live in the same package deliberately -- `default.yaml` is
package data, and `importlib.resources` resolves it the same way whether we are
running from a source checkout or an installed wheel.

Kept out of models.py because this is I/O and error handling, and the failure
modes are user-facing: a typo in YAML should produce a readable message, not a
pydantic traceback.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import yaml
from pydantic import ValidationError

from ..models import Question


class QuestionLoadError(Exception):
    """Raised for anything wrong with the questions file."""


DEFAULT_QUESTIONS = "default.yaml"


def default_questions_path() -> Path:
    """The bundled question set, resolved from package data so it works from an
    installed wheel as well as a source checkout."""
    return Path(str(resources.files(__package__).joinpath(DEFAULT_QUESTIONS)))


def load_questions(path: str | Path | None = None) -> list[Question]:
    p = Path(path) if path else default_questions_path()

    if not p.is_file():
        raise QuestionLoadError(f"questions file not found: {p}")

    try:
        raw = yaml.safe_load(p.read_text())
    except yaml.YAMLError as e:
        raise QuestionLoadError(f"{p} is not valid YAML: {e}") from e

    if not isinstance(raw, dict) or "questions" not in raw:
        raise QuestionLoadError(f"{p} must contain a top-level 'questions:' list")

    items = raw["questions"]
    if not isinstance(items, list) or not items:
        raise QuestionLoadError(f"{p}: 'questions' must be a non-empty list")

    questions: list[Question] = []
    for i, item in enumerate(items, 1):
        try:
            questions.append(Question.model_validate(item))
        except ValidationError as e:
            first = e.errors()[0]
            field = ".".join(str(x) for x in first["loc"]) or "?"
            raise QuestionLoadError(
                f"{p}: question #{i} is invalid ({field}: {first['msg']})"
            ) from e

    seen: set[str] = set()
    for q in questions:
        if q.id in seen:
            raise QuestionLoadError(f"{p}: duplicate question id {q.id!r}")
        seen.add(q.id)

    return questions
