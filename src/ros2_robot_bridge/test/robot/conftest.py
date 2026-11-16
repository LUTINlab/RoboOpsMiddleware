import os
import time

import pytest

try:
    import qi
except ImportError:
    qi = None

TEST_RID = 9999


def pytest_collection_modifyitems(items):
    for item in items:
        if "robot/" in str(item.fspath).replace("\\", "/"):
            item.add_marker(pytest.mark.robot)


@pytest.fixture(scope="session")
def witness(pytestconfig):
    """Session qi indépendante du bridge, utilisée comme source de vérité dans les tests"""
    host = pytestconfig.getoption("--naoqi-host")

    if qi is None:
        pytest.skip("/!\\ module qi absent")
    if not host:
        pytest.skip("/!\\ --naoqi-host ou NAOQI_HOST non fourni")

    s = qi.Session()

    try:
        s.connect(f"tcp://{host}:{pytestconfig.getoption('--naoqi-port')}")
    except Exception as e:
        pytest.skip(f"robot injoignable : {e}")
    return s


@pytest.fixture(scope="session")
def host(pytestconfig):
    h = pytestconfig.getoption("--naoqi-host")
    if not h:
        pytest.skip("--naoqi-host ou NAOQI_HOST non fourni")
    return h


@pytest.fixture(scope="session", autouse=True)
def battery_ok(witness):
    charge = witness.service("ALMemory").getData(
        "Device/SubDeviceList/Battery/Charge/Sensor/Value")
    if charge is not None and charge < 0.1:
        pytest.exit("batterie < 10%, annulation...")


@pytest.fixture(scope="session", autouse=True)
def robot_session(witness, battery_ok):
    """Début de session : assis (état connu), puis debout. Fin : assis."""
    motion = witness.service("ALMotion")
    posture = witness.service("ALRobotPosture")

    target = "Crouch" if witness.service(
        "ALSystem").robotName().lower() == "pepper" else "Sit"

    motion.wakeUp()
    posture.goToPosture(target, 0.5)      # point de départ connu
    posture.goToPosture("Stand", 0.5)    # se lève une seule fois
    yield
    try:
        motion.stopMove()
        posture.goToPosture(target, 0.5)
        motion.rest()
    except Exception:
        pass


@pytest.fixture
def safe_robot(witness, robot_session):
    """Garantit que le robot est debout avant le test, et le remet debout après."""
    motion = witness.service("ALMotion")
    posture = witness.service("ALRobotPosture")

    if posture.getPosture() != "Stand":
        posture.goToPosture("Stand", 0.5)
    yield
    try:
        motion.stopMove()
        if posture.getPosture() != "Stand":
            posture.goToPosture("Stand", 0.5)
    except Exception:
        pass


@pytest.fixture
def real_bridge(ros, pytestconfig, witness, host):
    """Le bridge réellement connecté au robot"""
    import rclpy.parameter as rp
    from ros2_robot_bridge.msg import RobotConfig
    from ros2_robot_bridge.nao_bridge import NaoBridge

    bridge = NaoBridge(TEST_RID, host)
    bridge.set_parameters([rp.Parameter(
        "naoqi_host", rp.Parameter.Type.STRING,
        pytestconfig.getoption("--naoqi-host")
    )])
    cfg = RobotConfig(robot_type="nao", is_ready=True)
    bridge._active = True
    bridge._robot_type = "nao"
    bridge._on_activate(cfg)
    bridge.connect()

    assert bridge._qi_session is not None, "erreur lors de la connection du bridge"
    yield bridge

    bridge.destroy_node()
