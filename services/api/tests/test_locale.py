"""User-facing response language contracts."""

import pytest

from sixsentences_server.core.locale import infer_response_language


def test_clear_german_followup_overrides_english_ui_preference() -> None:
    assert (
        infer_response_language(
            "fass es danach bitte erst ganz kurz für anfänger zusammen",
            "en",
        )
        == "de"
    )


def test_short_ambiguous_followup_retains_saved_preference() -> None:
    assert infer_response_language("continue", "de") == "de"


def test_explicit_language_instruction_wins_for_mixed_request() -> None:
    assert infer_response_language("Compare the papers und antworte auf deutsch", "en") == "de"


def test_german_web_followup_retains_german_with_an_english_interface() -> None:
    assert infer_response_language("SChau auch mal noch im Internet nach", "en") == "de"
    assert infer_response_language("Schau online nach, answer in English", "de") == "en"
    assert infer_response_language("Search the web for Terraform", "en") == "en"


def test_natural_specialist_questions_override_the_saved_ui_language() -> None:
    assert (
        infer_response_language(
            "Welche Aussage wurde genannt? Vergleiche die Stellen ohne etwas zu verändern.",
            "en",
        )
        == "de"
    )
    assert (
        infer_response_language(
            "Which statement was mentioned? Compare the passages without changing them.",
            "de",
        )
        == "en"
    )


def test_short_german_question_overrides_the_english_ui_preference() -> None:
    """The staging question contained no word the detector knew and got English."""
    assert infer_response_language("Was ist terraform genau", "en") == "de"
    assert infer_response_language("Was ist Terraform?", "en") == "de"
    assert infer_response_language("Wie funktioniert CRISPR?", "en") == "de"
    assert (
        infer_response_language("Was ist der Unterschied zwischen RAG und Fine Tuning?", "en")
        == "de"
    )


def test_short_english_question_overrides_the_german_ui_preference() -> None:
    assert infer_response_language("What is Terraform exactly?", "de") == "en"
    assert infer_response_language("Was the study peer reviewed?", "de") == "en"


def test_names_from_the_other_language_do_not_flip_the_question_language() -> None:
    assert infer_response_language("What did MIT researchers find?", "de") == "en"
    assert infer_response_language("Explain the von Neumann architecture", "de") == "en"
    assert infer_response_language("Was sagt die WHO zu Long Covid?", "en") == "de"


def test_a_bare_topic_keeps_the_saved_preference() -> None:
    assert infer_response_language("Terraform?", "de") == "de"
    assert infer_response_language("Terraform?", "en") == "en"


def test_one_signal_german_questions_are_answered_in_german() -> None:
    """A question word opening the sentence is strong evidence on its own."""
    assert infer_response_language("Wie viel kostet Terraform Cloud", "en") == "de"
    assert infer_response_language("Wie lange dauert ein Terraform Apply", "en") == "de"
    assert infer_response_language("Warum brennt Holz", "en") == "de"
    assert infer_response_language("Wo liegt Berlin", "en") == "de"


def test_the_instruction_decides_before_pasted_text_or_code() -> None:
    abstract = (
        "We propose a method that improves the accuracy of the model and reduces the "
        "cost of training for the community."
    )
    assert infer_response_language(f"Fasse diesen Abstract zusammen: {abstract}", "en") == "de"
    assert (
        infer_response_language(
            "Summarize this abstract: Wir schlagen eine Methode vor, die die Genauigkeit "
            "des Modells verbessert und die Kosten senkt.",
            "de",
        )
        == "en"
    )
    fenced = (
        "Was macht dieser Code?\n```python\nfor x in items:\n"
        "    if x is None and y or z:\n        print(x)\n```"
    )
    assert infer_response_language(fenced, "en") == "de"
    assert (
        infer_response_language(
            "Warum ist das langsam? for item in items: if item is None or item and other: pass",
            "en",
        )
        == "de"
    )


@pytest.mark.parametrize(
    "request_text",
    [
        "Qu'est-ce que le machine learning et des réseaux de neurones?",
        "Explique-moi du machine learning",
        "Wie is de uitvinder van Terraform?",
        "Wat is het verschil tussen Terraform en Pulumi?",
        "Is dit de beste methode of niet?",
        "Wat is my naam?",
        "DES vs AES encryption",
        "WHO ES DEM MIT",
    ],
)
@pytest.mark.parametrize("saved", ["en", "de"])
def test_french_dutch_afrikaans_and_acronyms_keep_the_saved_preference(
    request_text: str, saved: str
) -> None:
    assert infer_response_language(request_text, saved) == saved
