"""Question loading: the workflow is YAML-driven, so bad YAML is a user error
that must produce a readable message rather than a traceback."""

import pytest

from duediligence.questions import QuestionLoadError, default_questions_path, load_questions


def write(tmp_path, text):
    p = tmp_path / "q.yaml"
    p.write_text(text)
    return p


def test_bundled_default_loads():
    qs = load_questions()
    assert [q.id for q in qs][:3] == ["business", "moat", "management"]
    assert len(qs) == 7
    assert default_questions_path().is_file()


def test_custom_file(tmp_path):
    p = write(tmp_path, "questions:\n  - id: a\n    question: Why?\n")
    qs = load_questions(p)
    assert len(qs) == 1 and qs[0].id == "a"


def test_missing_file(tmp_path):
    with pytest.raises(QuestionLoadError, match="not found"):
        load_questions(tmp_path / "nope.yaml")


def test_malformed_yaml(tmp_path):
    p = write(tmp_path, "questions:\n  - id: a\n   question: bad indent\n")
    with pytest.raises(QuestionLoadError, match="not valid YAML"):
        load_questions(p)


def test_missing_top_level_key(tmp_path):
    p = write(tmp_path, "items:\n  - id: a\n")
    with pytest.raises(QuestionLoadError, match="top-level 'questions:'"):
        load_questions(p)


def test_empty_list(tmp_path):
    p = write(tmp_path, "questions: []\n")
    with pytest.raises(QuestionLoadError, match="non-empty"):
        load_questions(p)


def test_question_missing_field(tmp_path):
    p = write(tmp_path, "questions:\n  - id: a\n")
    with pytest.raises(QuestionLoadError, match="#1 is invalid"):
        load_questions(p)


def test_duplicate_ids(tmp_path):
    p = write(
        tmp_path, "questions:\n  - id: a\n    question: One?\n  - id: a\n    question: Two?\n"
    )
    with pytest.raises(QuestionLoadError, match="duplicate question id"):
        load_questions(p)


def test_bad_id_characters(tmp_path):
    p = write(tmp_path, "questions:\n  - id: 'a b!'\n    question: Why?\n")
    with pytest.raises(QuestionLoadError, match="alphanumeric"):
        load_questions(p)
