# base_sensor.py

class SensorBase:
    """Récupère le Node ros2 du bridge pour publish les données de capteurs"""

    def __init__(self, node):
        self._node = node
        self._log = node.get_logger()
        self._timer = None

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

    def _on_start(self, conn):
        raise NotImplementedError

    def _on_stop(self):
        pass
