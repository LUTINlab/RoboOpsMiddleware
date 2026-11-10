import time
import pytest

from itertools import islice
from ros2_robot_bridge import nao_bridge, nao_behavior_tables
from ros2_robot_bridge.msg import RobotCmd
from helpers import wait_until_still, wait_for, StepSpy, clamp_to_limits, check_records


def test_posture_stand(real_bridge, witness, safe_robot):
    real_bridge.do_move(RobotCmd(motion_name="stand", speed=1))
    posture = witness.service("ALRobotPosture")
    motion = witness.service("ALMotion")
    robot_model = witness.service("ALRobotModel").getRobotType().lower()

    tolerance = 0.02 if robot_model == "nao" else 0.05
    wait_until_still(
        lambda: motion.getAngles("Body", True), tolerance, window=1.5
    )
    assert posture.getPosture() == "Stand"


def test_posture_lyingbelly(real_bridge, witness, safe_robot):
    real_bridge.do_move(RobotCmd(motion_name="lyingbelly", speed=1))
    posture = witness.service("ALRobotPosture")
    motion = witness.service("ALMotion")
    robot_model = witness.service("ALRobotModel").getRobotType().lower()

    tolerance = 0.02 if robot_model == "nao" else 0.05
    wait_until_still(
        lambda: motion.getAngles("Body", True), tolerance, window=1.5
    )
    assert posture.getPosture() == "LyingBelly"


def _overshadowed(name):
    if name in nao_bridge.QT_TO_NAO_BEHAVIOR:
        return "QT_TO_NAO_BEHAVIOR"
    if name in nao_bridge.BEHAVIORS:
        return "NAO_BEHAVIORS"
    return None


ONE_SHOTS = list(set(sorted(n for n, g in nao_behavior_tables.GESTURES.items()
                            if isinstance(g, list))) | set(sorted(n for n, g in nao_bridge.GESTURES.items()
                                                                  if isinstance(g, list))))


@pytest.mark.oneshot
@pytest.mark.parametrize("name", ONE_SHOTS)
def test_each_oneshot_gesture(name, real_bridge, witness, safe_robot):
    shadow = _overshadowed(name)

    if shadow:
        pytest.skip(f"'{name}' est capté dans {shadow} avant GESTURES")

    steps = nao_bridge.GESTURES[name]
    witness_motion = witness.service("ALMotion")

    spy = StepSpy(real_bridge._motion_proxy, witness_motion)
    real_bridge._motion_proxy = spy

    real_bridge.do_move(RobotCmd(motion_name=name, speed=1.0))
    time.sleep(1.0)

    max_time = 30.0 + sum(s[3] for s in steps)
    assert wait_for(lambda: len(spy.records) == len(steps), timeout=max_time), \
        f"{len(spy.records)}/{len(steps)} étapes exécutées"

    records = list(spy.records)
    errors = check_records(records, witness_motion)
    assert not errors, "\n".join(errors)


LOOPS = list(set(sorted(n for n, g in nao_behavior_tables.GESTURES.items()
                        if isinstance(g, dict))) | set(sorted(n for n, g in nao_bridge.GESTURES.items()
                                                              if isinstance(g, dict))))


@pytest.mark.loop
@pytest.mark.parametrize("name", LOOPS)
def test_repeating_gestures(name, real_bridge, witness, safe_robot):
    if (shadow := _overshadowed(name)):
        pytest.skip(f"'{name}' est capté dans {shadow} avant GESTURES")

    g = nao_bridge.GESTURES[name]
    init, loop, cleanup = g["init"], g["loop"], g["cleanup"]
    motion = witness.service("ALMotion")

    spy = StepSpy(real_bridge._motion_proxy, motion)
    real_bridge._motion_proxy = spy

    real_bridge.do_move(RobotCmd(motion_name=name, speed=1.0))

    step_before_stop = len(init) + 2 * len(loop)
    max_time = 30.0 + 2 * sum(s[3] for s in init + loop)
    assert wait_for(lambda: len(spy.records) >= step_before_stop, timeout=max_time), \
        f"{len(spy.records)}/{step_before_stop}"

    real_bridge.do_move((RobotCmd(motion_name="stop", speed=1.0)))

    def cleanup_done():
        tail = spy.records[-len(cleanup):]
        return (len(spy.records) >= step_before_stop + len(cleanup)
                and [r[1] for r in tail] == [list(s[1]) for s in cleanup])

    assert wait_for(cleanup_done, timeout=30.0), "cleanup non executé"

    records = list(spy.records)
    body = records[:-len(cleanup)]

    expected = [list(s[1]) for s in init]
    expected += [list(loop[i % len(loop)][1])
                 for i in range(len(body) - len(init))]
    assert [r[1]
            for r in body] == expected, "séquence init/loop inattendue"

    errors = check_records(records, motion)
    assert not errors, "\n".join(errors)


BEHAVIORS = nao_behavior_tables.BEHAVIORS
DANGEROUS_BEHAVIORS_PATH = [
    "animations/Stand/Waiting/Stretch_3", "animations/Stand/Waiting/SpaceShuttle_1"]


@pytest.mark.behavior
def test_behaviors_installed(witness):
    manager = witness.service("ALBehaviorManager")
    missing = {k: p for k, p in BEHAVIORS.items()
               if not manager.isBehaviorInstalled(p)}

    assert not missing, f"{len(missing)} absents: {sorted(missing)}"


@pytest.mark.behavior
@pytest.mark.parametrize("name", BEHAVIORS)
def test_behavior_runs_to_completion(name, real_bridge, witness, safe_robot):
    path = BEHAVIORS[name]
    robot_model = witness.service("ALRobotModel").getRobotType().lower()
    manager = witness.service("ALBehaviorManager")
    motion = witness.service("ALMotion")
    posture = witness.service("ALRobotPosture")
    audio = witness.service("ALAudioDevice")

    prev_volume = audio.getOutputVolume()
    try:
        audio.setOutputVolume(25)

        if not manager.isBehaviorInstalled(path):
            pytest.skip(f"{path} non installé sur le robot")

        if path in DANGEROUS_BEHAVIORS_PATH:
            pytest.skip(reason="Mouvement dangereux pour le robot")

        real_bridge.do_move(RobotCmd(motion_name=name, speed=1.0))

        started = wait_for(
            lambda: manager.isBehaviorRunning(path), timeout=5.0)

        assert started, f"{path} n'a jamais démarré"

        finished = wait_for(lambda: not manager.isBehaviorRunning(
            path), timeout=60.0, step=0.25)

        assert finished, f"{path} n'a pas terminé en 60s"

        # motion.waitUntilMoveIsFinished()
        tolerance = 0.02 if robot_model == "nao" else 0.05
        wait_until_still(lambda: motion.getAngles("Body", True),
                         tolerance, window=1.5, timeout=30.0)
        assert posture.getPostureFamily() == "Standing", \
            f"posture finale : {posture.getPosture()} (démarré : {started})"
    finally:
        audio.setOutputVolume(prev_volume)
