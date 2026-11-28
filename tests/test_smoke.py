import importlib

import pytest


@pytest.mark.parametrize(
    "module", ["edge", "relay", "center", "loadgen", "codecs", "eval", "gateway"]
)
def test_packages_import(module: str) -> None:
    importlib.import_module(f"kadem.{module}")
