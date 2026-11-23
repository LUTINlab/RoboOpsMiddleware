# base_sensor.py

from abc import ABC, abstractmethod


class SensorBase(ABC):
    """
        Récupère le Node ros2 du bridge pour publish les données de capteurs
        Est étendue dans NaoSensor et QTSensor.
    """

    def __init__(self, node):
        self._node = node
        self._log = node.get_logger()

    def start(self, conn):
        self.stop()
        try:
            self._on_start(conn)
        except Exception as exc:
            self._log.error(f"[{type(self).__name__}] start failed: {exc}")

    def stop(self):
        try:
            self._on_stop()
        except Exception as exc:
            self._log.warning(f"[{type(self).__name__}] stop error: {exc}")

    @abstractmethod
    def _on_start(self, conn) -> None:
        """Crée abonnements et publishers à la connexion"""

    @abstractmethod
    def _on_stop(self) -> None:
        """Désabonne et libère"""
