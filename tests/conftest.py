"""Shared fixtures."""

from __future__ import annotations

import pytest

from foci import db
from foci.config import Settings, StorageConfig


@pytest.fixture
def mem_db():
    db._db.init(":memory:")
    db._db.connect(reuse_if_open=True)
    db._db.create_tables(db.MODELS, safe=True)
    yield
    db._db.drop_tables(db.MODELS, safe=True)
    db._db.close()


@pytest.fixture
def tmp_settings(tmp_path):
    return Settings(
        storage=StorageConfig(
            data_dir=tmp_path / "data",
            cache_dir=tmp_path / "data" / "cache",
            downloads_dir=tmp_path / "data" / "downloads",
        )
    )
