"""answer_question(): what the model is given, and how its reply becomes a cited answer (a stand-in model)."""
import json

import pytest

from app.generation.chat import SYSTEM, answer_question
from app.generation.llm import Reply
from app.retrieval.index import Hit

HITS = [Hit("r1:3", "r1", "OOP Book", "Pointers", "p. 12", "A pointer stores the address of a variable.", 0.2),
        Hit("r1:4", "r1", "OOP Book", "Pointers > Dereferencing", "pp. 13-14",
            "The * operator gives the value stored at the address.", 0.3)]


class FakeModel:
    name = "fake-model"

    def __init__(self, *texts):
        self.texts, self.calls = list(texts), []

    def chat_json(self, system, user, schema):
        self.calls.append((system, user, schema))
        return Reply(self.texts.pop(0), self.name, 1.2, 600, 90)


def _reply(answer="A pointer stores the address of a variable.", answered=True, sources=(1,)):
    return json.dumps({"answer": answer, "answered": answered, "sources": list(sources)})


def test_the_model_gets_numbered_material_the_question_and_the_json_shape():
    model = FakeModel(_reply())
    answer_question("What does a pointer store?", HITS, model)
    system, user, schema = model.calls[0]
    assert system == SYSTEM and "ONLY" in system
    assert "[1] (OOP Book > Pointers, p. 12)\nA pointer stores the address of a variable." in user
    assert "[2] (OOP Book > Pointers > Dereferencing, pp. 13-14)" in user
    assert "Student's question: What does a pointer store?" in user
    assert set(schema["required"]) == {"answer", "answered", "sources"}


def test_a_good_answer_keeps_its_text_and_maps_the_cited_sources_in_order():
    result = answer_question("what does a pointer store?", HITS, FakeModel(_reply(sources=[2, 1, 2])))
    assert result.answered is True
    assert result.text == "A pointer stores the address of a variable."
    assert [h.chunk_id for h in result.sources] == ["r1:4", "r1:3"]    # model's order, each once
    assert result.reply.model == "fake-model"


def test_a_refusal_carries_no_citations():
    result = answer_question("who won the world cup?", HITS,
                             FakeModel(_reply(answer="I couldn't find that in the course material.",
                                              answered=False, sources=[])))
    assert result.answered is False
    assert result.sources == []


def test_no_matching_material_answers_without_calling_the_model():
    model = FakeModel()        # would IndexError if a reply were pulled
    result = answer_question("anything", [], model)
    assert result.answered is False
    assert "couldn't find" in result.text.lower()
    assert model.calls == []


def test_answered_but_no_valid_source_numbers_falls_back_to_what_it_was_given():
    result = answer_question("explain pointers", HITS, FakeModel(_reply(sources=[9])))
    assert result.answered is True
    assert [h.chunk_id for h in result.sources] == ["r1:3", "r1:4"]


def test_earlier_turns_are_included_for_context():
    model = FakeModel(_reply())
    answer_question("and dereferencing it?", HITS, model,
                    history=[("user", "what is a pointer?"), ("assistant", "it stores an address")])
    _, user, _ = model.calls[0]
    assert "Earlier in this conversation:" in user
    assert "Student: what is a pointer?" in user and "You: it stores an address" in user


def test_a_reply_that_is_never_json_gives_a_polite_failure_after_two_tries():
    model = FakeModel("not json", "still not json")
    result = answer_question("explain pointers", HITS, model)
    assert result.answered is False
    assert len(model.calls) == 2
    assert result.text


def test_an_empty_question_is_rejected():
    with pytest.raises(ValueError):
        answer_question("   ", HITS, FakeModel(_reply()))
