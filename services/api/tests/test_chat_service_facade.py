"""The historical chat import path keeps serving the public chat API."""

import importlib

from sixsentences_server.chat import service
from sixsentences_server.chat.answer import answer_question


def test_the_historical_import_path_serves_answer_question() -> None:
    from sixsentences_server.chat.service import answer_question as historical

    assert historical is answer_question


def test_every_exported_function_and_class_is_the_object_its_module_defines() -> None:
    for name in service.__all__:
        value = getattr(service, name)
        if callable(value):
            home = importlib.import_module(value.__module__)
            assert getattr(home, name) is value, name
