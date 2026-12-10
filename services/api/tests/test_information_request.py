"""Which chat messages ask to learn about a topic and therefore need evidence."""

import pytest

from sixsentences_server.chat.information_request import information_request


@pytest.mark.parametrize(
    "message",
    [
        "Was ist terraform genau",
        "Wie funktioniert der Terraform State?",
        "Kannst du mir erklären, was Terraform ist?",
        "Kannst du mir sagen was Terraform ist",
        "Kannst du mir Terraform erklären?",
        "Ich möchte wissen, was Terraform ist",
        "Weißt du, was Terraform ist?",
        "Ist Terraform besser als Pulumi?",
        "Erzähl mir etwas über Terraform",
        "Wofür braucht man Terraform?",
        "Wo liegt Berlin?",
        "Warum brennt Holz?",
        "Was ist R?",
        "Frage: Was ist Terraform?",
        "Hallo\nWas ist Terraform?",
        "Danke! Was ist Terraform?",
        '"Was ist Terraform?"',
        "🤔 Was ist Terraform?",
        "What is Terraform exactly?",
        "Do you know what Terraform is",
        "Does Terraform support Azure",
        "Should I use Terraform or Pulumi?",
        "Can you explain Terraform?",
        "Could you tell me what Terraform does?",
        "I'd like to know what Terraform is",
        "Hi, what is Terraform?",
        "Give me an overview of infrastructure as code",
    ],
)
def test_questions_and_explanation_requests_need_evidence(message: str) -> None:
    assert information_request(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "Danke!",
        "Danke, wie immer super",
        "Hi, how's it going",
        "Wie geht es dir?",
        "That was helpful",
        "Mach es kürzer",
        "Kürze das, was ich geschrieben habe",
        "Erkläre das einfacher",
        "Kannst du das einfacher erklären?",
        "Could you explain it again?",
        "Can you shorten it?",
        "Erzähl mir mehr",
        "Tell me more about it",
        "Was meinst du?",
        "Ist das so?",
        "Is that right?",
        "Do it again",
        "What a great answer!",
        "Was für ein Unsinn!",
        "Übersetze: Wie spät ist es",
        "Übersetze bitte ins Englische: Wie spät ist es?",
        "Fasse diesen Abstract zusammen: What is the effect of sleep on memory?",
        "> Was ist Terraform?\nDanke",
        "```\nwhat is this\n```",
        "How do I upload a PDF?",
        "Wie kann ich ein PDF hochladen?",
    ],
)
def test_conversation_pasted_material_and_product_questions_need_no_search(
    message: str,
) -> None:
    assert information_request(message) is False
