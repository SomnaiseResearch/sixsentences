"""Extensions load only when listed, through installed entry points, and fail closed."""

from __future__ import annotations

import sys

import pytest
from extension_site import SAMPLE, VARIANTS, ExtensionSite

from sixsentences_server import extensions
from sixsentences_server.api.app import create_app
from sixsentences_server.api.services import create_deployable_app
from sixsentences_server.config import ExtensionSettings, Settings
from sixsentences_server.core.db import Base
from sixsentences_server.extensions import ExtensionError


def test_no_extension_is_enabled_by_default() -> None:
    assert ExtensionSettings(_env_file=None).extensions == ""
    assert "extensions" not in Settings.model_fields


def test_nothing_is_looked_up_or_imported_without_the_setting(
    extension_site: ExtensionSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable()

    def refuse(**_: object) -> None:
        raise AssertionError("entry points were read although SIX_EXTENSIONS is empty")

    monkeypatch.setattr(extensions, "entry_points", refuse)

    assert extensions.loaded() == ()
    assert "sample_extension" not in sys.modules
    assert "sample_notes" not in Base.metadata.tables


def test_installed_but_unlisted_extensions_are_ignored(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable("sample")

    assert [extension.name for extension in extensions.loaded()] == ["sample"]
    assert "sample_extension.variants" not in sys.modules
    create_app()


def test_extensions_load_in_the_listed_order_once_per_process(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable(" quiet ", "sample", "")

    first = extensions.loaded()

    assert [extension.name for extension in first] == ["quiet", "sample"]
    assert extensions.loaded() is first
    assert "sample_notes" in Base.metadata.tables


def test_a_listed_extension_that_is_not_installed_stops_startup(
    settings: object, extension_site: ExtensionSite
) -> None:
    del settings
    extension_site.enable("absent")

    for start in (extensions.loaded, create_app, lambda: create_deployable_app("identity")):
        with pytest.raises(ExtensionError, match="SIX_EXTENSIONS lists 'absent', but no installed"):
            start()


def test_two_packages_registering_the_same_name_stop_startup(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.install("sample-extension-fork", SAMPLE)
    extension_site.enable("sample")

    with pytest.raises(ExtensionError) as failure:
        extensions.loaded()

    assert "'sample' is registered by more than one installed package" in str(failure.value)
    assert "sample-extension 1.0, sample-extension-fork 1.0" in str(failure.value)
    assert "sample_extension" not in sys.modules


def test_a_name_listed_twice_stops_startup(extension_site: ExtensionSite) -> None:
    extension_site.install("sample-extension", SAMPLE)
    extension_site.enable("sample", "sample")

    with pytest.raises(ExtensionError, match="lists sample more than once"):
        extensions.loaded()


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("misnamed", "'misnamed' calls itself 'somebody_else'"),
        ("not_an_extension", "returned dict, not an Extension"),
        ("missing_migrations", "names .*no-such-directory as its migrations"),
        ("missing_models", r"models of extension 'missing_models' \(sample_extension.no_such"),
    ],
)
def test_an_invalid_extension_stops_startup(
    extension_site: ExtensionSite, variant: str, message: str
) -> None:
    extension_site.install("sample-variants", VARIANTS)
    extension_site.enable(variant)

    with pytest.raises(ExtensionError, match=message):
        extensions.loaded()


def test_an_extension_that_cannot_be_imported_stops_startup(
    extension_site: ExtensionSite,
) -> None:
    extension_site.install("broken-extension", {"broken": "sample_extension.absent:create"})
    extension_site.enable("broken")

    with pytest.raises(ExtensionError, match="'broken' could not be loaded") as failure:
        extensions.loaded()

    assert isinstance(failure.value.__cause__, ModuleNotFoundError)
