import time


def wait_for(pred, timeout=5.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def wait_until_still(read, tol=0.1, window=2.0, timeout=60.0, step=0.25):
    end = time.time() + timeout
    ref, ref_time = read(), time.time()
    while time.time() < end:
        time.sleep(step)
        cur = read()
        if max(abs(a - b) for a, b in zip(cur, ref)) > tol:
            ref, ref_time = cur, time.time()
        elif time.time() - ref_time >= window:
            return cur

    raise TimeoutError(f"Robot non stabilisé après {timeout} secondes")


def gesture_steps(g):
    return g if isinstance(g, list) else g["init"] + g["loop"] + g["cleanup"]


def clamp_to_limits(motion, joint, value):
    lo, hi = motion.getLimits(joint)[0][:2]
    return min(max(value, lo), hi)


def check_records(records, motion, tol=0.2, offset=0):
    """Compare angles mesurés et demandés. Renvoie la liste des différences"""
    errors = []
    for i, (joints, commanded, measured) in enumerate(records, start=offset + 1):
        for joint, cmd, got in zip(joints, commanded, measured):
            target = clamp_to_limits(motion, joint, cmd)
            if abs(got - target) > tol:
                errors.append(f"étape {i} {joint}: lu {
                              got:.2f}, attendu {target:.2f}")
    return errors


class StepSpy:
    def __init__(self, real_proxy, witness_motion):
        self._real = real_proxy
        self._witness = witness_motion
        self.records = []

    def __getattr__(self, name):
        return getattr(self._real, name)

    def angleInterpolationWithSpeed(self, joints, angles, speed):
        self._real.angleInterpolationWithSpeed(joints, angles, speed)
        time.sleep(0.3)
        measured = self._witness.getAngles(list(joints), True)
        self.records.append((list(joints), list(angles), list(measured)))
