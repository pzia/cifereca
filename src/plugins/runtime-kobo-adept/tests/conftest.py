"""Integration fixtures for legacy readers with no attached manager."""

from contextlib import ExitStack

import pytest


@pytest.fixture
def make_detached_library(tmp_path_factory):
    from cifereca.config import Config
    from cifereca.diagnostics import Diagnostics
    from cifereca.services import LibraryService
    from cifereca.storage import Storage

    with ExitStack() as cleanup:
        def create():
            directory = tmp_path_factory.mktemp("runtime")
            config = Config(directory / "config.json")
            config.set("library.directory", str(directory / "books"))
            config.set("providers.accounts", [])
            storage = Storage(directory / "db.sqlite3")
            cleanup.callback(storage.close, final=True)
            library = LibraryService(config, storage, Diagnostics(level="detailed"))
            cleanup.callback(library.close)
            return library

        yield create
