import os
import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import rclpy
import ros2_robot_bridge

SRC = Path(__file__).resolve().parents[1] / "ros2_robot_bridge"
TEST_RID = 9999


def pytest_addoption(parser):
    parser.addoption(
        "--naoqi-host",
        default=os.environ.get("NAOQI_HOST")
    )
    parser.addoption("--naoqi-port", default=9559, type=int)
    parser.addoption(
        "--max-gestures",
        type=int,
        default=None,
        help="pour tester que les N premières gestures de la table"
    )


def _load_script(name):
    full = f"ros2_robot_bridge.{name}"
    if full in sys.modules:
        return
    spec = importlib.util.spec_from_file_location(full, SRC / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    setattr(ros2_robot_bridge, name, mod)


_load_script("nao_bridge")
_load_script("nao_sensors")


@pytest.fixture(scope="session")
def ros():
    rclpy.init()
    yield
    rclpy.try_shutdown()


class SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


@pytest.fixture
def bridge(ros, monkeypatch):
    from ros2_robot_bridge import nao_bridge as nb

    monkeypatch.setattr(nb.threading, "Thread", SyncThread)
    monkeypatch.setattr(nb.time, "sleep", lambda s: None)

    bridge = nb.NaoBridge(TEST_RID, "127.0.0.1")
    bridge._tts_proxy = MagicMock()
    bridge._motion_proxy = MagicMock()
    bridge._posture_proxy = MagicMock()
    bridge._leds_proxy = MagicMock()
    bridge._behavior_proxy = MagicMock()
    bridge._audio_proxy = MagicMock()
    yield bridge
    bridge.destroy_node()
