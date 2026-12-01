from enum import Enum


class Role(str, Enum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class Stage(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Decision(str, Enum):
    APPROVE = "approve"
    HOLD = "hold"


class VehicleState(str, Enum):
    PENDING = "pending"
    SCORED = "scored"
    SKIPPED = "skipped"


class Side(str, Enum):
    BASELINE = "baseline"
    CANDIDATE = "candidate"


SIDES = (Side.BASELINE.value, Side.CANDIDATE.value)
