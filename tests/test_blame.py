"""The answer must never be stronger than the evidence."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from datatrail.blame import CAUSES, Known, explain, headline, normal, wilson

SAID = "a person reviewed it"


def cause(answer, known, others=(), failed=True):
    return explain(1, "fog", answer, known, others, failed).cause


def test_a_settled_label_decides():
    assert cause("rain", Known(settled={1: ("rain", SAID)})) == "data"
    assert cause("rain", Known(settled={1: ("fog", SAID)})) == "agent"
    assert cause("sun", Known(settled={1: ("rain", SAID)})) == "both"


def test_a_confirmed_label_outweighs_every_hint():
    known = Known(settled={1: ("fog", SAID)}, broken={1: ["r"]}, doubted={1: ("rain", 0.99)})
    assert cause("rain", known, ["rain", "rain", "rain"]) == "agent"


def test_hints_only_raise_a_suspicion():
    assert cause("rain", Known(broken={1: ["rain without water"]})) == "data_suspected"
    assert cause("rain", Known(doubted={1: ("rain", 0.99)})) == "data_suspected"


def test_agreeing_agents_are_mentioned_but_accuse_nobody():
    found = explain(1, "fog", "rain", Known(), ["rain", "Rain.", " rain "])
    assert found.cause == "open"
    assert found.evidence[-1].startswith("All 3 agents answer 'rain'")


def test_without_evidence_nobody_is_blamed():
    assert cause("rain", Known()) == "open"
    assert len(explain(1, "fog", "rain", Known(), ["rain", "rain"]).evidence) == 1  # two agents are too few
    assert len(explain(1, "fog", "rain", Known(), ["rain", "rain", "sun"]).evidence) == 1
    assert cause("rain", Known(broken={2: ["another row"]})) == "open"


def test_evidence_is_given_in_words():
    found = explain(1, "fog", "rain", Known(settled={1: ("rain", SAID)}, broken={1: ["No sun with rain"]}))
    assert found.right_label == "rain"
    assert "'rain' is right: a person reviewed it" in found.evidence[0]
    assert found.evidence[1] == "The row breaks a rule: No sun with rain"


@pytest.mark.parametrize(
    ("counts", "text"),
    [
        ({}, "No case failed."),
        ({"data": 47, "agent": 32}, "47 of 79 failures came from the data and 32 from the agent."),
        (
            {"data": 1, "agent": 2, "both": 3, "open": 4},
            "1 of 10 failures came from the data, 2 from the agent and 3 from both. 4 are not settled yet.",
        ),
        (
            {"agent": 2, "data_suspected": 8, "open": 115},
            "123 of 125 failures are not settled yet. Of the 2 others, 0 came from the data, 2 from the agent.",
        ),
        (
            {"data_suspected": 5, "open": 7},
            "Not settled yet. The data is suspected in 5 of 12 failures. Review those rows first.",
        ),
        ({"open": 7}, "Not settled yet. Nothing speaks against the data in 7 failures, and nobody has confirmed it."),
    ],
)
def test_headline(counts, text):
    assert headline(dict.fromkeys(CAUSES, 0) | counts) == text


def test_answers_are_compared_like_agentops_does():
    assert normal("  Rain.\n") == normal("rain") == "rain"
    assert normal("'rain'") != "rain"
    assert normal(None) == ""
    assert normal(5) == "5"


def test_the_range_matches_published_values():
    low, high = wilson(35, 40)
    assert (round(low, 3), round(high, 3)) == (0.739, 0.945)
    assert wilson(0, 0) is None


@given(st.integers(1, 500), st.data())
def test_the_range_always_holds_the_rate(total, data):
    passed = data.draw(st.integers(0, total))
    low, high = wilson(passed, total)
    assert 0 <= low <= passed / total + 1e-9
    assert passed / total - 1e-9 <= high <= 1
