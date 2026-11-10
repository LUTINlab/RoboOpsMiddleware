import pytest
import threading

from ros2_robot_bridge import nao_bridge
from ros2_robot_bridge.msg import RobotCmd
from ros2_robot_bridge.nao_bridge import _parse_color


class TestParseColor:
    @pytest.mark.parametrize("entree, attendu", [
        ("red", (255, 0, 0)),
        ("green", (0, 255, 0)),
        ("blue", (0, 0, 255)),
        ("azerty", None)
    ])
    def test_valeurs(self, entree, attendu):
        assert _parse_color(entree) == attendu


class TestSpeak:
    def test_lang_fr(self, bridge):
        bridge.do_speak(RobotCmd(text="Bonjour, Monde", language="fr-FR"))

        bridge._tts_proxy.setLanguage.assert_called_once_with("French")
        bridge._tts_proxy.say.assert_called_once_with("Bonjour, Monde")


class TestVolume:
    def test_volume_moitie(self, bridge):
        bridge.do_volume(RobotCmd(speed=0.5))
        bridge._audio_proxy.setOutputVolume.assert_called_once_with(50)

    def test_volume_max(self, bridge):
        bridge.do_volume(RobotCmd(speed=1.0))
        bridge._audio_proxy.setOutputVolume.assert_called_once_with(100)

    def test_volume_capped(self, bridge):
        bridge.do_volume(RobotCmd(speed=2.0))
        bridge._audio_proxy.setOutputVolume.assert_called_once_with(100)

    def test_volume_zero_maps_to_fifty(self, bridge):
        bridge.do_volume(RobotCmd(speed=0.0))
        bridge._audio_proxy.setOutputVolume.assert_called_once_with(50)


class TestMove:
    def test_walk_forward(self, bridge):
        """test unitaire pour moveToward"""
        bridge.do_move(RobotCmd(motion_name="walk_forward", speed=1))

        bridge._motion_proxy.moveToward.assert_called_once()
        vx, vy, vth = bridge._motion_proxy.moveToward.call_args.args
        assert vx == pytest.approx(0.35)
        assert vy == pytest.approx(0.0)
        assert vth == pytest.approx(0.0)

    def test_sit_down(self, bridge):
        bridge.do_move(RobotCmd(motion_name="sit", speed=1))

        bridge._posture_proxy.goToPosture.assert_called_once_with(
            "Sit", pytest.approx(1.0))

    @pytest.mark.parametrize(
        "motion_name, speed, expected_joints, expected_angles",
        [
            (
                "RShoulderPitch:0.5",
                0.5,
                ["RShoulderPitch"],
                [0.5]
            ),
            (
                "RShoulderPitch:0.5, LElbowRoll:1.57",
                0.75,
                ["RShoulderPitch", "LElbowRoll"],
                [0.5, 1.57]
            ),
            (
                "RShoulderPitch:-0.5",
                1.0,
                ["RShoulderPitch"],
                [-0.5]
            ),
        ]
    )
    def test_raw_joint_control_no_hand(self, bridge, motion_name, speed, expected_joints, expected_angles):
        bridge.do_move(RobotCmd(motion_name=motion_name, speed=speed))

        bridge._motion_proxy.setAngles.assert_called_once_with(
            expected_joints, expected_angles, speed)

    @pytest.mark.parametrize(
        "motion_name, expected_hand, expected_angles",
        [
            (
                "RHand:0.1, LHand:-1.0",
                ["RHand", "LHand"],
                [[0.1], [-1.0]]
            )

        ]
    )
    def test_raw_hand_control(self, bridge, motion_name, expected_hand, expected_angles):
        bridge.do_move(RobotCmd(motion_name=motion_name))

        bridge._motion_proxy.angleInterpolation.assert_called_once_with(
            expected_hand, expected_angles, [[1.0]]*len(expected_angles), True
        )

    def test_raw_behavior_path(self, bridge):
        bridge.do_move(
            RobotCmd(motion_name="behavior:animations/Stand/Waiting/ScratchBack_1"))

        bridge._behavior_proxy.runBehavior.assert_called_once_with(
            "animations/Stand/Waiting/ScratchBack_1")

    def test_qt_to_nao_mapping(self, bridge):
        bridge.do_move(RobotCmd(motion_name="qt/touch-head-back", speed=1))

        bridge._behavior_proxy.runBehavior.assert_called_once_with(
            "animations/Stand/Waiting/ScratchHead_1")


class TestTables:
    def test_qt_to_nao_table(self):
        invalid = {
            src: dst
            for src, dst, in nao_bridge.QT_TO_NAO_MOTION.items()
            if dst is not None and
            dst not in nao_bridge.GESTURES and dst not in nao_bridge.BEHAVIORS
        }

        assert not invalid, f"Invalid Qt -> Nao mappings: {invalid}"

    def test_well_formed_gestures(self):
        for name, g in nao_bridge.GESTURES.items():
            if isinstance(g, dict):
                assert {"init", "loop", "cleanup"} <= g.keys(), name
                steps = g["init"] + g["loop"] + g["cleanup"]
            else:
                steps = g
            for joints, angles, speed, pause in steps:
                assert len(joints) == len(angles), name
                assert 0 < speed <= 1.0, name

    def test_no_duplicate(self):
        both = set(nao_bridge.GESTURES) & set(nao_bridge.BEHAVIORS)
        assert not both, both


class TestGestures:
    def test_gesture_oneshot_do_move(self, bridge):
        bridge.do_move(RobotCmd(motion_name="nod", speed=1))
        n_steps = len(nao_bridge.GESTURES["nod"])
        assert bridge._motion_proxy.angleInterpolationWithSpeed.call_count == n_steps

    def test_run_steps_args(self, bridge):
        steps = [(["HeadPitch"], [0.4], 0.5, 0.0)]
        assert bridge._run_steps(steps, 1.0, threading.Event())
        bridge._motion_proxy.angleInterpolationWithSpeed.assert_called_once_with(
            ["HeadPitch"], [0.4], 1.0)

    def test_run_steps_caps_speed(self, bridge):
        bridge._run_steps([(["HeadYaw"], [0.0], 0.3, 0.0)],
                          5.0, threading.Event())
        assert bridge._motion_proxy.angleInterpolationWithSpeed.call_args.args[2] == 1.0

    def test_run_steps_stops(self, bridge):
        stop = threading.Event()
        stop.set()
        assert bridge._run_steps(
            nao_bridge.GESTURES["nod"], 1.0, stop) is False
        bridge._motion_proxy.angleInterpolationWithSpeed.assert_not_called()
