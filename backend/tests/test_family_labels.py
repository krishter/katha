"""How the metrics page names a family: "<child>'s parent"."""

from __future__ import annotations

from types import SimpleNamespace as NS

from core.metrics import family_labels


def _world(*families):
    """families: (user_id, child_name, preferred_language)."""
    return NS(
        storytellers={u: NS(preferred_language=lang) for u, _, lang in families},
        families=[NS(user_id=u, child_name=child) for u, child, _ in families],
    )


def test_a_family_is_named_after_its_child():
    assert family_labels(_world(("user_1", "Asha", "hi-IN"))) == {
        "user_1": "Asha's parent"
    }


def test_two_children_with_one_name_are_told_apart_by_her_language():
    labels = family_labels(
        _world(("user_ml", "Vikram", "ml-IN"), ("user_en", "Vikram", "en-IN"))
    )
    assert labels == {
        "user_ml": "Vikram's parent (Malayalam)",
        "user_en": "Vikram's parent (English)",
    }


def test_same_name_and_language_falls_back_to_the_end_of_the_id():
    labels = family_labels(
        _world(("user_aaaaaa", "Vikram", "hi-IN"), ("user_bbbbbb", "Vikram", "hi-IN"))
    )
    assert labels["user_aaaaaa"] == "Vikram's parent (Hindi) · aaaaaa"
    assert labels["user_bbbbbb"] == "Vikram's parent (Hindi) · bbbbbb"


def test_no_child_name_reads_as_family_and_the_end_of_the_id():
    labels = family_labels(_world(("user_abc123", None, "ta-IN")))
    assert labels == {"user_abc123": "Family abc123"}


def test_a_storyteller_without_a_family_account_still_gets_a_label():
    world = _world(("user_1", "Asha", "hi-IN"))
    world.storytellers["user_lone12"] = NS(preferred_language="hi-IN")
    assert family_labels(world)["user_lone12"] == "Family lone12"
