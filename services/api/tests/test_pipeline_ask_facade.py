"""The historical ask pipeline import path keeps serving its public API."""

import importlib

from sixsentences_server.pipeline import ask
from sixsentences_server.pipeline.ask.run import execute_ask


def test_the_historical_import_path_serves_execute_ask() -> None:
    from sixsentences_server.pipeline.ask import execute_ask as historical

    assert historical is execute_ask


def test_every_exported_function_and_class_is_the_object_its_module_defines() -> None:
    for name in ask.__all__:
        value = getattr(ask, name)
        if callable(value):
            home = importlib.import_module(value.__module__)
            assert getattr(home, name) is value, name
