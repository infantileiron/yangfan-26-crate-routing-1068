import json
import logging
import math
from datetime import timedelta

from sqlalchemy import and_, func, or_, select, update

from src.business.algorithm import analyze
from src.business.comparison import acceptance_index, evaluate_vehicle, reference_rows
from src.business.profile import PROFILE
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Stage, VehicleState
from src.models.base import new_id, utcnow
from src.models.comparison import Comparison, ComparisonVehicle
from src.models.dataset import Dataset
from src.models.run import Run
from src.services.audit import record
from src.services.comparisons import write_score
from src.services.exports import result_keys
from src.utils.csv_data import render_csv

log = logging.getLogger(__name__)
LEASE = timedelta(minutes=10)
MAX_ATTEMPTS = 3


def _run_stale(expired):
    return and_(Run.status == Stage.RUNNING.value, Run.started_at < expired)


def _comparison_stale(expired):
    return and_(Comparison.status == Stage.RUNNING.value, Comparison.started_at < expired)


def _run_available(expired):
    return or_(Run.status == Stage.QUEUED.value, _run_stale(expired))


def _comparison_retry():
    return and_(Comparison.status == Stage.QUEUED.value, Comparison.retry.is_(True))


def _comparison_available(expired):
    return or_(Comparison.status == Stage.QUEUED.value, _comparison_stale(expired))


def _comparison_eligible():
    """Attempts cap does not apply to a requeued per-vehicle retry."""
    return or_(Comparison.attempts < MAX_ATTEMPTS, _comparison_retry())


def claim():
    """Claim the oldest queued calculation or comparison, whichever was submitted first.

    A comparison that was interrupted (stale lease) is re-claimable; the per-vehicle
    checkpoints it left behind are kept so the rerun only fills in what was unfinished.
    """
    expired = utcnow() - LEASE
    with Session.begin() as db:
        _fail_exhausted(db, expired)
        first = _first_kind(db, expired)
    with Session.begin() as db:
        job = _claim_run(db, expired) if first == "run" else _claim_comparison(db, expired)
        if job is None:  # The queue we preferred drained; try the other one.
            job = _claim_comparison(db, expired) if first == "run" else _claim_run(db, expired)
        return job


def _fail_exhausted(db, expired):
    runs = db.scalars(select(Run).where(_run_stale(expired), Run.attempts >= MAX_ATTEMPTS)
                      .with_for_update(skip_locked=True))
    for run in runs:
        run.status = Stage.FAILED.value
        run.error = "后台任务多次中断。请提交新的计算单。"
        run.finished_at = utcnow()
        record(db, "worker", "run_failed", run.id)
    # A comparison requeued for retry after a per-vehicle error is also out of attempts.
    stuck = or_(_comparison_stale(expired),
                and_(Comparison.status == Stage.QUEUED.value, Comparison.attempts >= MAX_ATTEMPTS,
                     Comparison.retry.is_(False)))
    comparisons = db.scalars(select(Comparison).where(stuck)
                             .with_for_update(skip_locked=True))
    for comparison in comparisons:
        comparison.status = Stage.FAILED.value
        comparison.error = "后台任务多次中断。请提交新的对比任务。"
        comparison.finished_at = utcnow()
        record(db, "worker", "comparison_failed", comparison.id)


def _first_kind(db, expired):
    run_at = db.scalar(select(func.min(Run.created_at))
                       .where(_run_available(expired), Run.attempts < MAX_ATTEMPTS))
    comparison_at = db.scalar(select(func.min(Comparison.created_at))
                              .where(_comparison_available(expired), _comparison_eligible()))
    if comparison_at is not None and (run_at is None or comparison_at < run_at):
        return "comparison"
    return "run"


def _claim_run(db, expired):
    run = db.scalar(
        select(Run).where(_run_available(expired), Run.attempts < MAX_ATTEMPTS)
        .order_by(Run.created_at, Run.id).limit(1).with_for_update(skip_locked=True)
    )
    if run is None:
        return None
    run.status = Stage.RUNNING.value
    run.lease = new_id()
    run.started_at = utcnow()
    run.attempts += 1
    dataset = db.get(Dataset, run.dataset_id)
    return {"kind": "run", "id": run.id, "lease": run.lease, "parameter": run.parameter, "rows": dataset.rows}


def _claim_comparison(db, expired):
    comparison = db.scalar(
        select(Comparison).where(_comparison_available(expired), _comparison_eligible())
        .order_by(Comparison.created_at, Comparison.id).limit(1).with_for_update(skip_locked=True)
    )
    if comparison is None:
        return None
    comparison.status = Stage.RUNNING.value
    comparison.lease = new_id()
    comparison.started_at = utcnow()
    comparison.attempts += 1
    comparison.retry = False
    return {"kind": "comparison", "id": comparison.id, "lease": comparison.lease}


def verify_result(result):
    if not result["rows"]:
        raise ValueError("当前参数没有得到可交接的结果。请检查数据并调整参数。")
    samples = set()
    chart = PROFILE["chart"]["key"]
    for row in result["rows"]:
        if not set(result_keys()).issubset(row) or row["sample_id"] in samples:
            raise ValueError("算法结果包含重复样本或缺少导出列。")
        if not isinstance(row[chart], (float, int)) or not math.isfinite(row[chart]):
            raise ValueError("算法结果包含无效的图表数值。")
        samples.add(row["sample_id"])
    json.dumps(result, ensure_ascii=False, allow_nan=False)
    return result


def execute(job):
    if job["kind"] == "comparison":
        return execute_comparison(job)
    return execute_run(job)


def execute_run(job):
    run_id, lease, parameter, rows = job["id"], job["lease"], job["parameter"], job["rows"]
    artifact = None
    result = None
    error = None
    try:
        result = verify_result(analyze(rows, parameter))
        artifact = f"{run_id}-{lease}.csv"
        path = ARTIFACTS / artifact
        temporary = path.with_suffix(".tmp")
        temporary.write_text("\ufeff" + render_csv(result["rows"], result_keys(), protect=True), encoding="utf-8")
        temporary.replace(path)
    except ValueError as exc:
        error = str(exc)
    except Exception:
        log.exception("Run %s failed", run_id)
        error = "计算或导出失败。请检查输入并重新提交。"
    if error:
        result = None
    stage = Stage.FAILED.value if error else Stage.SUCCEEDED.value
    with Session.begin() as db:
        change = db.execute(update(Run).where(Run.id == run_id, Run.lease == lease, Run.status == Stage.RUNNING.value).values(
            status=stage, result=result, artifact=artifact if not error else None, error=error, finished_at=utcnow(),
        ))
        if change.rowcount:
            record(db, "worker", f"run_{stage}", run_id)
    if artifact and (error or not change.rowcount):
        (ARTIFACTS / artifact).unlink(missing_ok=True)


def _still_running(db, comparison_id, lease):
    comparison = db.get(Comparison, comparison_id)
    return (comparison is not None and comparison.status == Stage.RUNNING.value
            and comparison.lease == lease)


def execute_comparison(job):
    comparison_id, lease = job["id"], job["lease"]
    error = None
    try:
        with Session() as db:
            comparison = db.get(Comparison, comparison_id)
            baseline = reference_rows(db.get(Dataset, comparison.baseline_dataset_id).rows)
            candidate = reference_rows(db.get(Dataset, comparison.candidate_dataset_id).rows)
            acceptance = db.get(Dataset, comparison.acceptance_dataset_id).rows
            label_version = comparison.label_version
        vehicles = acceptance_index(acceptance)
        with Session() as db:
            done = {row.vehicle: row.status for row in db.scalars(
                select(ComparisonVehicle).where(ComparisonVehicle.comparison_id == comparison_id))}
        for vehicle, crates in vehicles.items():
            # Resume: vehicles already scored are left untouched, so reruns never double-count.
            if done.get(vehicle) in (VehicleState.SCORED.value, VehicleState.SKIPPED.value):
                continue
            try:
                outcome = evaluate_vehicle(vehicle, baseline, candidate, crates)
            except Exception:
                log.exception("Vehicle %s in comparison %s failed", vehicle, comparison_id)
                outcome = {"status": VehicleState.PENDING.value, "code": "vehicle_error",
                           "reason": "本车计算失败，续跑时会重试。", "predictions": None}
            with Session.begin() as db:
                if not _still_running(db, comparison_id, lease):
                    return
                row = db.scalar(select(ComparisonVehicle).where(
                    ComparisonVehicle.comparison_id == comparison_id, ComparisonVehicle.vehicle == vehicle))
                row.status = outcome["status"]
                row.code = outcome.get("code")
                row.reason = outcome["reason"]
                row.predictions = outcome.get("predictions")
                row.updated_at = utcnow()
        with Session.begin() as db:
            if not _still_running(db, comparison_id, lease):
                return
            comparison = db.get(Comparison, comparison_id)
            # Rows are only written for vehicles attempted in this pass; a PENDING checkpoint is a
            # failure that the next pass retries, so never report success while one remains.
            failed_vehicles = db.scalars(select(ComparisonVehicle.vehicle).where(
                ComparisonVehicle.comparison_id == comparison_id,
                ComparisonVehicle.status == VehicleState.PENDING.value)).all()
            if failed_vehicles:
                # A vehicle error is treated as an interruption: requeue so the next pass retries
                # only that vehicle. Completed vehicles keep their checkpoints and are not rescored.
                comparison.status = Stage.QUEUED.value
                comparison.retry = True
                comparison.error = "车次失败待续跑：" + "、".join(failed_vehicles)
                comparison.lease = None
                comparison.started_at = None
                record(db, "worker", "comparison_requeued", comparison_id)
                return
            write_score(db, comparison, label_version)
            db.execute(update(Comparison).where(Comparison.id == comparison_id, Comparison.lease == lease).values(
                status=Stage.SUCCEEDED.value, error=None, finished_at=utcnow(),
            ))
            record(db, "worker", "comparison_succeeded", comparison_id)
    except Exception as exc:
        log.exception("Comparison %s failed", comparison_id)
        error = str(exc) if isinstance(exc, ValueError) else "对比计算失败。请检查数据并重新提交。"
    if error:
        with Session.begin() as db:
            change = db.execute(update(Comparison).where(
                Comparison.id == comparison_id, Comparison.lease == lease,
                Comparison.status == Stage.RUNNING.value,
            ).values(status=Stage.FAILED.value, error=error, finished_at=utcnow()))
            if change.rowcount:
                record(db, "worker", "comparison_failed", comparison_id)

