"""The historical Writer assistant import path keeps serving its public API."""

import importlib

from sixsentences_server.writer import assistant
from sixsentences_server.writer.assistant.turn import run_assistant_turn


def test_the_historical_import_path_serves_run_assistant_turn() -> None:
    from sixsentences_server.writer.assistant import run_assistant_turn as historical

    assert historical is run_assistant_turn


def test_every_exported_function_and_class_is_the_object_its_module_defines() -> None:
    for name in assistant.__all__:
        value = getattr(assistant, name)
        if callable(value):
            home = importlib.import_module(value.__module__)
            assert getattr(home, name) is value, name
