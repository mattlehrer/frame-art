import os

os.environ["BACKGROUND"] = "0"
os.environ["TV_HOST"] = "192.0.2.1"  # reserved for documentation, so never a real TV
os.environ["IMAGE_PROXY"] = ""  # tests never reach wsrv.nl

import pytest

from app import config, db


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    db.init()
    return tmp_path
