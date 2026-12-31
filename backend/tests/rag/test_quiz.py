"""make_quiz(): what the model is given, and which of its questions survive the checks (a stand-in model)."""
import json

import pytest

from app.generation.llm import Reply
from app.generation.quiz import SYSTEM, make_mixed_quiz, make_quiz
from app.retrieval.index import Hit

HITS = [Hit("r1:3", "r1", "OOP Book", "Pointers", "p. 12", "A pointer stores the address of a variable.", 0.2),
        Hit("r1:4", "r1", "OOP Book", "Pointers > Dereferencing", "pp. 13–14",
            "The * operator gives the value stored at the address.", 0.3)]


class FakeModel:
    name = "fake-model"

    def __init__(self, *texts):
        self.texts, self.calls = list(texts), []

    def chat_json(self, system, user, schema):
        self.calls.append((system, user, schema))
        return Reply(self.texts.pop(0), self.name, 1.5, 700, 120)


def _q(question="What does a pointer store?", options=("An address", "A class", "A loop", "A file"), answer="A",
       sources=(1,), explanation="The material says a pointer stores an address."):
    return {"question": question, "options": list(options), "answer": answer, "explanation": explanation,
            "sources": list(sources)}


def _reply(*questions):
    return json.dumps({"questions": list(questions)})


def test_the_model_gets_numbered_material_with_citations_and_the_json_shape():
    model = FakeModel(_reply(_q()))
    make_quiz("pointers", HITS, model, n=3)
    system, user, schema = model.calls[0]
    assert system == SYSTEM and "ONLY" in system
    assert "Topic: pointers" in user and "Write 3 questions." in user
    assert "[1] (OOP Book > Pointers, p. 12)\nA pointer stores the address of a variable." in user
    assert "[2] (OOP Book > Pointers > Dereferencing, pp. 13–14)" in user
    assert "questions" in schema["properties"]


def test_a_good_question_is_kept_with_its_sources_and_the_answer_still_points_at_the_right_option():
    quiz = make_quiz("pointers", HITS, FakeModel(_reply(_q(sources=[2, 1, 2]))), n=1)
    [q] = quiz.questions
    assert q.options["ABCD".index(q.answer)] == "An address"
    assert sorted(q.options) == sorted(["An address", "A class", "A loop", "A file"])
    assert [s.chunk_id for s in q.sources] == ["r1:4", "r1:3"]        # in the model's order, each once
    assert quiz.dropped == [] and quiz.model == "fake-model" and len(quiz.replies) == 1


def test_the_shuffle_is_the_same_every_run():
    first = make_quiz("pointers", HITS, FakeModel(_reply(_q())), n=1).questions[0]
    second = make_quiz("pointers", HITS, FakeModel(_reply(_q())), n=1).questions[0]
    assert first == second


def test_questions_that_fail_a_check_are_dropped_with_the_reason():
    quiz = make_quiz("pointers", HITS, FakeModel(_reply(
        _q(),
        _q(question="Which operator dereferences?", options=("*", "&", "->")),
        _q(question="What is the address of a variable called?", options=("x", "y", "x", "z")),
        _q(question="What does * give?", sources=[3]),
        _q(question="What  does a POINTER store?"),
        _q(question="What does the * operator give?", answer="E"),
        _q(question="What does * return?", options=("Value", "Address", "Type", "Size"), sources=[2]),
        _q(question="One more question?"),
    )), n=2)
    assert [q.question for q in quiz.questions] == ["What does a pointer store?", "What does * return?"]
    assert len(quiz.dropped) == 6
    reasons = "\n".join(quiz.dropped)
    for expected in ("question 2: options:", "question 3: options: Value error, two options are the same",
                     "question 4: cites source 3, but only 1 to 2 were given", "question 5: the same question again",
                     "question 6: answer:", "question 8: more than the 2 asked for"):
        assert expected in reasons


def test_letters_written_in_front_of_options_and_answers_are_cleaned():
    quiz = make_quiz("pointers", HITS, FakeModel(_reply(
        _q(options=("A) An address", "B) A class", "(c) A loop", "D. A file"), answer="a) An address"))), n=1)
    [q] = quiz.questions
    assert sorted(q.options) == sorted(["An address", "A class", "A loop", "A file"])
    assert q.options["ABCD".index(q.answer)] == "An address"


def test_a_reply_wrapped_in_prose_or_fences_is_still_read():
    text = "Here is your quiz:\n```json\n" + _reply(_q()) + "\n```"
    assert len(make_quiz("pointers", HITS, FakeModel(text), n=1).questions) == 1


def test_a_reply_that_is_not_json_is_asked_for_once_more_then_reported():
    model = FakeModel("Sure! Question 1...", "Still not JSON")
    quiz = make_quiz("pointers", HITS, model, n=2)
    assert quiz.questions == [] and len(model.calls) == 2 and len(quiz.replies) == 2
    assert quiz.dropped == ["the model's reply was not JSON with a list of questions (2 tries)"]


def test_a_second_try_that_is_json_is_used():
    quiz = make_quiz("pointers", HITS, FakeModel("not json", _reply(_q())), n=1)
    assert len(quiz.questions) == 1 and len(quiz.replies) == 2


def test_no_material_means_no_call_and_a_reason():
    model = FakeModel()
    quiz = make_quiz("graphs", [], model)
    assert quiz.questions == [] and model.calls == [] and "no course material" in quiz.dropped[0]


@pytest.mark.parametrize("n", [0, 16])
def test_the_number_of_questions_is_kept_sensible(n):
    with pytest.raises(ValueError):
        make_quiz("pointers", HITS, FakeModel(), n=n)


# ---- the other kinds, difficulty and the teacher's instructions ----

def test_the_teachers_choices_reach_the_model_under_the_rules():
    model = FakeModel(_reply())
    make_quiz("pointers", HITS, model, n=2, kind="true_false", difficulty="hard",
              instructions="Focus on const pointers. Use simple English.")
    system, user, schema = model.calls[0]
    assert "true or false" in user and "Difficulty: hard (analysis:" in user
    assert "Teacher's instructions:\nFocus on const pointers. Use simple English." in user
    assert "never break these rules" in system and '"statement"' in system
    assert "statement" in schema["properties"]["questions"]["items"]["properties"]


def test_no_instructions_says_so():
    model = FakeModel(_reply())
    make_quiz("pointers", HITS, model, n=1)
    assert "Teacher's instructions:\n(none)" in model.calls[0][1]


def test_true_false_statements_become_two_option_questions():
    quiz = make_quiz("pointers", HITS, FakeModel(_reply(
        {"statement": "A pointer stores the address of a variable.", "answer": True,
         "explanation": "The material says so.", "sources": [1]},
        {"statement": "The * operator gives the address of a variable.", "answer": "false",
         "explanation": "It gives the value stored at the address.", "sources": [2]},
        {"statement": "No answer here.", "explanation": "x", "sources": [1]},
    )), n=5, kind="true_false")
    assert [(q.kind, q.options, q.answer) for q in quiz.questions] == [
        ("true_false", ("True", "False"), "True"), ("true_false", ("True", "False"), "False")]
    assert quiz.dropped == ["question 3: answer: Field required"]


def test_short_answers_keep_the_model_answer_and_key_points():
    quiz = make_quiz("pointers", HITS, FakeModel(_reply(
        {"question": "What does a pointer store?", "model_answer": "The address of a variable.",
         "key_points": ["- address", " variable "], "sources": [1]},
        {"question": "What does * give?", "model_answer": "The value at the address.", "key_points": [],
         "sources": [2]},
    )), n=5, kind="short_answer")
    [q] = quiz.questions
    assert (q.kind, q.answer, q.key_points, q.options) == ("short_answer", "The address of a variable.",
                                                           ("address", "variable"), ())
    assert quiz.dropped[0].startswith("question 2: key_points:")


def test_fill_in_the_blank_answers_must_come_from_the_cited_material():
    quiz = make_quiz("pointers", HITS, FakeModel(_reply(
        {"sentence": "A pointer stores the ______ of a variable.", "answer": "address",
         "explanation": "Stated in the material.", "sources": [1]},
        {"sentence": "The * operator gives the ____ stored at the address.", "answer": "number",
         "explanation": "x", "sources": [2]},
        {"sentence": "A pointer stores the address of a ____.", "answer": "address", "explanation": "x",
         "sources": [1]},
        {"sentence": "A pointer stores ____ the ____ of a variable.", "answer": "address", "explanation": "x",
         "sources": [1]},
        {"sentence": "The ____ gives the value stored at the address.", "answer": "star operator in C plus plus",
         "explanation": "x", "sources": [2]},
    )), n=5, kind="fill_blank")
    [q] = quiz.questions
    assert (q.kind, q.question, q.answer) == ("fill_blank", "A pointer stores the ____ of a variable.", "address")
    reasons = "\n".join(quiz.dropped)
    assert 'question 2: the answer "number" is not in the material it cites' in reasons
    assert "question 3: the sentence already contains the answer" in reasons
    assert "question 4: sentence: Value error, the sentence must have exactly one blank" in reasons
    assert "question 5: answer: Value error, the answer is longer than four words" in reasons


@pytest.mark.parametrize(("kind", "difficulty", "instructions"),
                         [("essay", "medium", ""), ("mcq", "extreme", ""), ("mcq", "easy", "x" * 1001)])
def test_unknown_choices_are_refused(kind, difficulty, instructions):
    with pytest.raises(ValueError):
        make_quiz("pointers", HITS, FakeModel(), kind=kind, difficulty=difficulty, instructions=instructions)


def _tf(statement="A pointer stores an address.", answer=True, sources=(1,),
        explanation="The material says a pointer stores an address."):
    return {"statement": statement, "answer": answer, "explanation": explanation, "sources": list(sources)}


def test_a_mixed_quiz_combines_each_type_and_labels_itself_mixed():
    model = FakeModel(_reply(_q()), json.dumps({"questions": [_tf()]}))
    quiz = make_mixed_quiz("pointers", HITS, model, [("mcq", 1), ("true_false", 1)])
    assert quiz.kind == "mixed"
    assert [q.kind for q in quiz.questions] == ["mcq", "true_false"]
    assert len(model.calls) == 2                      # one call per type, same material
    assert len(quiz.replies) == 2


def test_a_mixed_quiz_of_one_type_keeps_that_type_as_its_label():
    quiz = make_mixed_quiz("pointers", HITS, FakeModel(_reply(_q())), [("mcq", 1)])
    assert quiz.kind == "mcq" and [q.kind for q in quiz.questions] == ["mcq"]


def test_a_mixed_quiz_needs_a_type():
    with pytest.raises(ValueError):
        make_mixed_quiz("pointers", HITS, FakeModel(), [])
