import os

os.environ["BACKGROUND"] = "0"

import pytest

from app import config, db


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    db.init()
    return tmp_path
