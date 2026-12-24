"""Test 1: the grounding check finds real quotes and visibly flags everything else."""

from __future__ import annotations

import pytest
from conftest import segment

from ascolta.ground import check, tokens

SEGMENTS = [
    segment(10, "So anyway, I will call the bank on Monday morning and ask about the loan."),
    segment(15, "Then we can talk about the house, maybe"),
    segment(19, "next week when you are back."),
    segment(
        40,
        "Je vais appeler la banque lundi matin.",
        en="I am going to call the bank on Monday morning.",
        lang="fr",
    ),
    segment(60, "The heating is broken again and nobody has fixed it.", flags=["mixed"]),
]


def label(quote: str, ts: str) -> str:
    return check({"quote": quote, "ts": ts}, SEGMENTS, duration=120)


def test_exact_quote_inside_a_long_segment_is_found() -> None:
    assert label("I will call the bank on Monday morning", "00:10") == "quote found"


def test_quote_spanning_two_segments_is_found() -> None:
    assert label("talk about the house maybe next week", "00:16") == "quote found"


def test_paraphrase_is_not_found() -> None:
    assert label("He promised to phone his bank early next week", "00:10") == "⚠ quote not found"


def test_right_quote_at_the_wrong_time_is_not_found() -> None:
    assert label("I will call the bank on Monday morning", "01:50") == "⚠ quote not found"


def test_uncited_item_is_flagged() -> None:
    assert check({"text": "A claim", "quote": "", "ts": ""}, SEGMENTS, duration=120) == "⚠ uncited"


def test_short_quote_is_flagged() -> None:
    assert label("call the bank", "00:10") == "⚠ quote too short"


def test_match_only_in_the_english_line_is_labelled_as_translation() -> None:
    assert label("going to call the bank on Monday morning", "00:40") == "found in translation"


def test_bad_timestamps_are_flagged() -> None:
    assert label("I will call the bank on Monday morning", "202:00") == "⚠ bad timestamp"
    assert label("I will call the bank on Monday morning", "00:75") == "⚠ bad timestamp"


def test_quote_on_a_flagged_segment_carries_the_flag() -> None:
    assert label("the heating is broken again and nobody", "01:00") == "quote found ⚠ mixed"


# "quote found" means the same words; a near match shows what was really said


def said_then_quoted(said: str, quote: str, en: str | None = None) -> str:
    return check({"quote": quote, "ts": "00:05"}, [segment(5, said, en=en)], duration=60)


@pytest.mark.parametrize(
    ("said", "quote"),
    [
        (
            "We will not renew the contract with them next year.",
            "We will now renew the contract with them next year",
        ),
        (
            "The total price is 15000 euros for the whole project.",
            "The total price is 18000 euros for the whole project",
        ),
        (
            "I can't send you the signed papers before Friday, sorry.",
            "I can send you the signed papers before Friday",
        ),
        (
            "She said the deadline is the tenth of March at the latest.",
            "She said the deadline is the tenth of May at the latest",
        ),
        (
            "It dropped to -5 degrees in the valley last night.",
            "It dropped to 5 degrees in the valley last night",
        ),
        (
            "They offered a raise of 5% for the whole team.",
            "They offered a raise of 5 for the whole team",
        ),
        (
            "The fee is $500 a month for the first year.",
            "The fee is €500 a month for the first year",
        ),
        (
            "We sold about 1.5 million units in the first quarter.",
            "We sold about 15 million units in the first quarter",
        ),
        ("The margin has to stay > 20 points for us.", "The margin has to stay < 20 points for us"),
    ],
    ids=[
        "not-now",
        "amount",
        "cant-can",
        "month",
        "minus",
        "percent",
        "currency",
        "decimal",
        "more-less",
    ],
)
def test_a_misquote_that_changes_the_meaning_is_a_near_match_showing_what_was_said(
    said: str, quote: str
) -> None:
    result = said_then_quoted(said, quote)
    assert result.startswith('⚠ near match; the transcript says: "')
    assert result.split('"')[1] in said  # the transcript's own words, as written


@pytest.mark.parametrize(
    ("said", "quote"),
    [
        (
            "So, I will call the bank on Monday morning.",
            "so i will call the BANK on monday morning",
        ),
        (
            "He said: “we can’t sign before the audit is done”.",
            "we can't sign before the audit is done",
        ),
        (
            "Fine — send it over (today, if you can) and we will look.",
            '"send it over today, if you can"',
        ),
        (
            "It dropped to −5 degrees in the valley last night.",
            "It dropped to -5 degrees in the valley",
        ),
        (
            "We sold about 1.5 million units in the first quarter.",
            "sold about 1.5 million units in the first quarter.",
        ),
    ],
    ids=["case", "quote-marks", "brackets-dash", "minus-sign", "decimal"],
)
def test_case_and_edge_punctuation_do_not_stop_a_quote_being_found(said: str, quote: str) -> None:
    assert said_then_quoted(said, quote) == "quote found"


def test_a_near_match_only_in_the_english_line_shows_the_translation() -> None:
    result = said_then_quoted(
        "Nous ne renouvellerons pas le contrat avec eux.",
        "We will now renew the contract with them next year",
        en="We will not renew the contract with them next year.",
    )
    assert result == (
        '⚠ near match; the translation says: "We will not renew the contract with them next year."'
    )


def test_the_same_words_nearby_win_over_a_near_match() -> None:
    segments = [
        segment(5, "We will not renew the contract with them next year."),
        segment(12, "We will now renew the contract with them next year, I mean."),
    ]
    item = {"quote": "We will now renew the contract with them next year", "ts": "00:08"}
    assert check(item, segments, duration=60) == "quote found"


def test_tokens_keep_what_carries_meaning() -> None:
    def compared(text: str) -> list[str]:
        return [word for word, _ in tokens(text)]

    assert compared('"Hello," she said... (Twice!)') == ["hello", "she", "said", "twice"]
    assert compared("can’t can't CAN'T") == ["can't"] * 3
    assert compared("-5 −5 –5 5 +5 5% $5 €5 .5 1.5 1,5 3/4") == [
        "-5", "-5", "-5", "5", "+5", "5%", "$5", "€5", ".5", "1.5", "1,5", "3/4",
    ]  # fmt: skip
    assert compared("well - no -really- a—b x > 5") == [
        "well",
        "no",
        "really",
        "a",
        "b",
        "x",
        ">",
        "5",
    ]
    assert tokens("“Fine,” he said.") == [("fine", "“Fine,”"), ("he", "he"), ("said", "said.")]
