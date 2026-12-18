"""Stand-ins for the modules EDMC provides (config, myNotebook, monitor), and
a fresh copy of the plugin for each test."""

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any, Dict

import pytest

LOAD_PY = Path(__file__).resolve().parent.parent / "eddb2" / "load.py"


class Config:
    """EDMC's config: string and int settings."""

    def __init__(self) -> None:
        self.values: Dict[str, Any] = {}

    def get_str(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def get_int(self, key: str, default: int = 0) -> int:
        return int(self.values.get(key, default) or 0)

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value


class _Tk(types.ModuleType):
    """A stand-in for tkinter where Python was built without Tk: the tests
    never draw anything, but load.py names tkinter's classes."""

    def __getattr__(self, name: str) -> Any:
        return type(name, (), {})


@pytest.fixture(autouse=True)
def tkinter_available(monkeypatch: pytest.MonkeyPatch) -> None:
    try:
        import tkinter  # noqa: F401
        from tkinter import ttk  # noqa: F401
    except ImportError:
        tk = _Tk("tkinter")
        tk.ttk = _Tk("tkinter.ttk")  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "tkinter", tk)
        monkeypatch.setitem(sys.modules, "tkinter.ttk", tk.ttk)


@pytest.fixture
def config(monkeypatch: pytest.MonkeyPatch) -> Config:
    cfg = Config()
    mod = types.ModuleType("config")
    mod.appname = "EDMarketConnector"  # type: ignore[attr-defined]
    mod.config = cfg  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "config", mod)
    monkeypatch.setitem(sys.modules, "myNotebook", types.ModuleType("myNotebook"))
    return cfg


@pytest.fixture
def load(config: Config, tkinter_available: None) -> types.ModuleType:
    """A fresh copy of eddb2/load.py, loaded as EDMC loads it."""
    spec = importlib.util.spec_from_file_location("eddb2_load", LOAD_PY)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def drain(load: types.ModuleType) -> list:
    """Everything the plugin queued for sending, in order."""
    out = []
    while not load.plugin.queue.empty():
        out.append(load.plugin.queue.get_nowait())
    return out
