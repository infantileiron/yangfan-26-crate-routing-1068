"""Submission, label revisions and queries for two-version comparisons."""
import logging
from collections import Counter

from fastapi import HTTPException
from sqlalchemy import select

from src.business.comparison import CLASSES, acceptance_index, missing_vehicles
from src.config.settings import Session, redis
from src.constants.workflow import Stage, VehicleState
from src.models.comparison import Comparison, ComparisonLabel, ComparisonScore, ComparisonVehicle
from src.schemas.resources import comparison_view, score_view
from src.services import datasets
from src.services.audit import record
from src.services.runs import WAKE_KEY

logger = logging.getLogger(__name__)


def require(db, comparison_id):
    comparison = db.get(Comparison, comparison_id)
    if comparison is None:
        raise HTTPException(404, "对比任务不存在。")
    return comparison


def _validate(dataset):
    rows = dataset.rows
    without_vehicle = missing_vehicles(rows)
    if without_vehicle:
        sample = without_vehicle[0]
        raise HTTPException(422, f"数据版本「{dataset.name}」的样本 {sample} 缺少返仓车次，无法按车留出。")
    return rows


def _reference_missing_lanes(rows):
    counts = Counter(row.get("track") for row in rows if row.get("split") == "参考")
    return [name for name in CLASSES if not counts.get(name)]


def _require_lanes(version, rows):
    missing = _reference_missing_lanes(rows)
    if missing:
        raise HTTPException(422, f"{version}参考样本没有下列分线，无法训练：" + "、".join(missing))


def submit(body, actor):
    with Session.begin() as db:
        baseline = datasets.require(db, body.baseline_dataset_id)
        candidate = datasets.require(db, body.candidate_dataset_id)
        acceptance = datasets.require(db, body.acceptance_dataset_id)
        baseline_rows = _validate(baseline)
        candidate_rows = _validate(candidate)
        acceptance_rows = _validate(acceptance)
        for version, rows in (("基线版", baseline_rows), ("候选版", candidate_rows)):
            for row in rows:
                if row.get("split") == "参考" and not row.get("track"):
                    raise HTTPException(422, f"{version}参考筐 {row['sample_id']} 缺少人工分线，不能训练。")
            _require_lanes(version, rows)
        vehicles = acceptance_index(acceptance_rows)
        if not vehicles:
            raise HTTPException(422, "验收数据版本没有任何返仓车次。")
        comparison = Comparison(
            label=body.label,
            baseline_dataset_id=baseline.id,
            candidate_dataset_id=candidate.id,
            acceptance_dataset_id=acceptance.id,
            actor=actor,
        )
        db.add(comparison)
        db.flush()
        for vehicle in vehicles:
            db.add(ComparisonVehicle(comparison_id=comparison.id, vehicle=vehicle))
        db.add(ComparisonLabel(comparison_id=comparison.id, version=1, dataset_id=acceptance.id,
                               note="初始验收标注", author=actor))
        record(db, actor, "comparison_queued", comparison.id)
        response = comparison_view(comparison)
    _wake(comparison.id)
    return response


def _wake(comparison_id):
    try:
        with redis.pipeline() as commands:
            commands.lpush(WAKE_KEY, f"comparison:{comparison_id}")
            commands.ltrim(WAKE_KEY, 0, 99)
            commands.execute()
    except Exception:
        logger.warning("Redis wake signal failed for comparison %s. Worker will poll.", comparison_id)


def list_comparisons():
    with Session() as db:
        return [comparison_view(row) for row in
                db.scalars(select(Comparison).order_by(Comparison.created_at.desc(), Comparison.id.desc()))]


def latest_version(db, comparison):
    return db.scalar(
        select(ComparisonLabel.version)
        .where(ComparisonLabel.comparison_id == comparison.id)
        .order_by(ComparisonLabel.version.desc()).limit(1)
    )


def score_for(db, comparison_id, version: int | None = None):
    statement = select(ComparisonScore).where(ComparisonScore.comparison_id == comparison_id)
    if version is None:
        statement = statement.order_by(ComparisonScore.label_version.desc()).limit(1)
    else:
        statement = statement.where(ComparisonScore.label_version == version)
    return db.scalar(statement)


def detail(comparison_id, version: int | None = None):
    with Session() as db:
        comparison = require(db, comparison_id)
        latest = latest_version(db, comparison)
        chosen = version if version is not None else latest
        item = comparison_view(comparison, label_version=latest)
        item["requested_version"] = chosen
        item["score"] = None
        item["stale"] = False
        if chosen is not None and chosen != latest and latest is not None:
            known = db.scalar(select(ComparisonLabel.version).where(
                ComparisonLabel.comparison_id == comparison_id, ComparisonLabel.version == chosen))
            if known is None:
                raise HTTPException(404, f"该任务没有标注版本 {chosen}。")
        if chosen is not None:
            snapshot = score_for(db, comparison_id, chosen)
            if snapshot is None:
                if comparison.status == Stage.FAILED.value:
                    raise HTTPException(409, f"计算失败，没有标注版本 {chosen} 的成绩：{comparison.error}")
                # Still queued/running (or a vehicle is being retried): report progress instead of failing.
                item["progress"] = _progress(db, comparison_id)
            else:
                item["score"] = score_view(snapshot)
                item["stale"] = chosen != latest
        return item


def _progress(db, comparison_id):
    counts = Counter()
    for status in db.scalars(select(ComparisonVehicle.status)
                             .where(ComparisonVehicle.comparison_id == comparison_id)):
        counts[status] += 1
    total = sum(counts.values())
    return {"total": total, "scored": counts[VehicleState.SCORED.value],
            "skipped": counts[VehicleState.SKIPPED.value],
            "pending": counts[VehicleState.PENDING.value],
            "done": counts[VehicleState.SCORED.value] + counts[VehicleState.SKIPPED.value]}


def versions(comparison_id):
    with Session() as db:
        require(db, comparison_id)
        labels = db.scalars(select(ComparisonLabel).where(ComparisonLabel.comparison_id == comparison_id)
                            .order_by(ComparisonLabel.version.desc()))
        scored = {row.label_version for row in
                  db.scalars(select(ComparisonScore).where(ComparisonScore.comparison_id == comparison_id))}
        return [{"version": label.version, "dataset_id": label.dataset_id, "note": label.note,
                 "author": label.author, "created_at": label.created_at.isoformat(), "scored": label.version in scored}
                for label in labels]


def add_labels(comparison_id, body, actor):
    """Attach a new acceptance-label dataset and rescore the stored predictions."""
    with Session.begin() as db:
        comparison = require(db, comparison_id)
        if comparison.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "两版计算完成后才能更新验收标注。")
        dataset = datasets.require(db, body.dataset_id)
        rows = _validate(dataset)
        if not all(row.get("vehicle") for row in rows):
            raise HTTPException(422, "验收标注必须填写返仓车次。")
        version = (latest_version(db, comparison) or 0) + 1
        db.add(ComparisonLabel(comparison_id=comparison_id, version=version, dataset_id=dataset.id,
                               note=body.note, author=actor))
        record(db, actor, "comparison_labels_updated", comparison_id)
        comparison.label_version = version
        db.flush()
        write_score(db, comparison, version)
        return {"version": version}


def write_score(db, comparison, version):
    from src.business.comparison import score_vehicles
    from src.models.dataset import Dataset

    label_row = db.scalar(select(ComparisonLabel).where(ComparisonLabel.comparison_id == comparison.id,
                                                        ComparisonLabel.version == version))
    if label_row is None:
        raise HTTPException(404, "标注版本不存在。")
    labels_rows = db.get(Dataset, label_row.dataset_id).rows
    labels_by_vehicle = {
        vehicle: {row["sample_id"]: row.get("track") for row in crates if row.get("track")}
        for vehicle, crates in acceptance_index(labels_rows).items()
    }
    vehicle_rows = db.scalars(select(ComparisonVehicle)
                              .where(ComparisonVehicle.comparison_id == comparison.id)).all()
    payload = score_vehicles(list(vehicle_rows), labels_by_vehicle, version,
                             comparison.baseline_dataset_id, comparison.candidate_dataset_id)
    existing = db.scalar(select(ComparisonScore).where(ComparisonScore.comparison_id == comparison.id,
                                                       ComparisonScore.label_version == version))
    if existing is not None:
        existing.payload = payload
    else:
        db.add(ComparisonScore(comparison_id=comparison.id, label_version=version, payload=payload))
    return payload


def rescore(comparison_id):
    with Session.begin() as db:
        comparison = require(db, comparison_id)
        if comparison.status != Stage.SUCCEEDED.value:
            raise HTTPException(409, "两版计算完成后才能重算成绩。")
        return write_score(db, comparison, comparison.label_version)
