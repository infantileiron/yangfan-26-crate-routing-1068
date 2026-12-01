from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.constants.workflow import Stage, VehicleState
from src.models.base import Base, new_id, utcnow


class Comparison(Base):
    """Two reference-data versions scored vehicle by vehicle."""

    __tablename__ = "comparisons"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    label: Mapped[str] = mapped_column(String(100))
    baseline_dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"), index=True)
    candidate_dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"), index=True)
    acceptance_dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"), index=True)
    actor: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(20), default=Stage.QUEUED.value, index=True)
    label_version: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(Text)
    lease: Mapped[str | None] = mapped_column(String(36))
    attempts: Mapped[int] = mapped_column(default=0)
    retry: Mapped[bool] = mapped_column(default=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ComparisonVehicle(Base):
    """Checkpoint for one held-out vehicle. Re-running a vehicle overwrites its row."""

    __tablename__ = "comparison_vehicles"
    __table_args__ = (UniqueConstraint("comparison_id", "vehicle", name="one_vehicle_per_comparison"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    comparison_id: Mapped[str] = mapped_column(ForeignKey("comparisons.id"), index=True)
    vehicle: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default=VehicleState.PENDING.value)
    code: Mapped[str | None] = mapped_column(String(40))
    reason: Mapped[str | None] = mapped_column(Text)
    predictions: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class ComparisonLabel(Base):
    """An immutable upstream acceptance-label revision."""

    __tablename__ = "comparison_labels"
    __table_args__ = (UniqueConstraint("comparison_id", "version", name="one_label_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    comparison_id: Mapped[str] = mapped_column(ForeignKey("comparisons.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"))
    note: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ComparisonScore(Base):
    """Score snapshot for one label version. Older snapshots stay queryable."""

    __tablename__ = "comparison_scores"
    __table_args__ = (UniqueConstraint("comparison_id", "label_version", name="one_score_per_label_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    comparison_id: Mapped[str] = mapped_column(ForeignKey("comparisons.id"), index=True)
    label_version: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
