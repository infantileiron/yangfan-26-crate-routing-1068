import pytest
import itertools

from sqlalchemy import select

from migrations.bootstrap import migrate
from src.business.demo import comparison_rows
from src.business.profile import PROFILE
from src.config.settings import Session, engine
from src.constants.workflow import Stage, VehicleState
from src.models.comparison import Comparison, ComparisonLabel, ComparisonScore, ComparisonVehicle
from src.models.dataset import Dataset
from src.schemas.requests import ComparisonRequest, LabelRevision
from src.services import comparisons, exports
from src.services.datasets import save_in
from src.services.executor import claim, execute
from src.utils.csv_data import parse_csv, render_csv

KEYS = [column["key"] for column in PROFILE["columns"]]
NAMES = itertools.count()


@pytest.fixture(scope="module", autouse=True)
def schema():
    migrate(engine)


@pytest.fixture(autouse=True)
def clean_queue():
    """Each test starts with no queued jobs, so claim() only ever sees its own comparison."""
    with Session.begin() as db:
        for table in ("comparison_scores", "comparison_labels", "comparison_vehicles", "comparisons"):
            db.execute(Dataset.__table__.metadata.tables[table].delete())
    yield


def _dataset(db, name, plate):
    rows = parse_csv(render_csv(plate, KEYS), PROFILE["columns"])
    item, _ = save_in(db, name, rows, "test", audit=False)
    return item.id


@pytest.fixture()
def comparison_id():
    baseline, candidate, acceptance = comparison_rows()
    with Session.begin() as db:
        ids = {key: _dataset(db, f"t-{key}-{next(NAMES)}", plate)
               for key, plate in (("b", baseline), ("c", candidate), ("a", acceptance))}
        body = ComparisonRequest(label="两版对比", baseline_dataset_id=ids["b"],
                                 candidate_dataset_id=ids["c"], acceptance_dataset_id=ids["a"])
        response = comparisons.submit(body, "analyst@demo.local")
    return response["id"]


def drain(kind="comparison"):
    for _ in range(20):
        job = claim()
        if job is None:
            return
        if job["kind"] != kind:
            continue
        execute(job)


def test_comparison_runs_vehicle_by_vehicle_and_scores_both_versions(comparison_id):
    drain()
    with Session() as db:
        comparison = db.get(Comparison, comparison_id)
        assert comparison.status == Stage.SUCCEEDED.value, comparison.error
        vehicles = db.scalars(select(ComparisonVehicle)
                              .where(ComparisonVehicle.comparison_id == comparison_id)).all()
        skipped = [row for row in vehicles if row.status == VehicleState.SKIPPED.value]
        assert [row.vehicle for row in skipped] == ["TH-06"]
        assert "锁扣返修" in skipped[0].reason
        score = db.scalar(select(ComparisonScore)
                          .where(ComparisonScore.comparison_id == comparison_id,
                                 ComparisonScore.label_version == 1))
        payload = score.payload
        assert payload["vehicles"] == {"total": 5, "scored": 4, "unscored": 1}
        assert payload["unscored"][0]["vehicle"] == "TH-06"
        assert payload["sides"]["baseline"]["recall"]["锁扣返修"] is not None
        assert payload["sides"]["candidate"]["recall"]["锁扣返修"] is not None
        # A vehicle skipped for one side is not scored for the other either.
        assert payload["sides"]["baseline"]["scored_crates"] == payload["sides"]["candidate"]["scored_crates"]


def test_resume_only_fills_vehicles_and_never_double_counts(comparison_id, monkeypatch):
    drain()
    with Session.begin() as db:
        before = db.scalar(select(ComparisonScore)
                           .where(ComparisonScore.comparison_id == comparison_id,
                                  ComparisonScore.label_version == 1)).payload
        # Pretend an interruption left half the vehicles unfinished.
        for row in db.scalars(select(ComparisonVehicle)
                              .where(ComparisonVehicle.comparison_id == comparison_id)
                              .order_by(ComparisonVehicle.vehicle).limit(2)):
            row.status = VehicleState.PENDING.value
            row.predictions = None
        comparison = db.get(Comparison, comparison_id)
        comparison.status = Stage.QUEUED.value
        comparison.attempts = 1
    calls = []
    import src.services.executor as executor
    real = executor.evaluate_vehicle
    monkeypatch.setattr(executor, "evaluate_vehicle", lambda *args: calls.append(args[0]) or real(*args))
    drain()
    assert calls == ["AR-01", "AR-02"]  # only the interrupted vehicles were recomputed
    with Session() as db:
        after = db.scalar(select(ComparisonScore)
                          .where(ComparisonScore.comparison_id == comparison_id,
                                 ComparisonScore.label_version == 1)).payload
    assert after["sides"] == before["sides"]
    assert after["vehicles"] == before["vehicles"]


def test_label_revision_rescores_stored_predictions_and_keeps_history(comparison_id):
    drain()
    with Session() as db:
        acceptance_id = db.get(Comparison, comparison_id).acceptance_dataset_id
        acceptance = db.get(Dataset, acceptance_id).rows
    # Upstream re-labelled one vehicle's washing crates as latch repairs.
    revised = [{**row, "track": "锁扣返修" if row["track"] == "先清洗" and row["vehicle"] == "AR-01"
                else row["track"]} for row in acceptance]
    with Session.begin() as db:
        dataset_id = _dataset(db, "t-revised", revised)
    body = LabelRevision(dataset_id=dataset_id, note="上游复核后修正先清洗标注")
    result = comparisons.add_labels(comparison_id, body, "analyst@demo.local")
    assert result["version"] == 2

    with Session() as db:
        versions = comparisons.versions(comparison_id)
        assert [item["version"] for item in versions] == [2, 1]
        assert all(item["scored"] for item in versions)
        old = comparisons.detail(comparison_id, version=1)["score"]
        new = comparisons.detail(comparison_id)["score"]
        assert old["label_version"] == 1 and new["label_version"] == 2
        # Same predictions, different labels: crate counts are unchanged, scores are not.
        assert old["vehicles"] == new["vehicles"]
        assert old["sides"]["candidate"]["scored_crates"] == new["sides"]["candidate"]["scored_crates"]
        assert (old["sides"]["candidate"]["recall"]["先清洗"]
                > new["sides"]["candidate"]["recall"]["先清洗"])
        assert db.scalar(select(ComparisonLabel)
                         .where(ComparisonLabel.comparison_id == comparison_id,
                                ComparisonLabel.version == 2)).dataset_id == dataset_id


def test_legacy_plate_without_vehicle_column_still_imports():
    legacy = "sample_id,split,mass_delta,residue,rebound,corner_gap,track\nA1,参考,10,5,7,2,可叠放\n"
    rows = parse_csv(legacy, PROFILE["columns"])
    assert rows[0]["vehicle"] is None


def test_acceptance_missing_vehicle_is_rejected(comparison_id):
    baseline, candidate, acceptance = comparison_rows()
    bare = [{key: row[key] for key in ("sample_id", "split", "track", "mass_delta", "residue",
                                        "rebound", "corner_gap")} for row in acceptance[:3]]
    csv_text = render_csv(bare, ["sample_id", "split", "mass_delta", "residue", "rebound",
                                 "corner_gap", "track"])  # the old single-plate header
    with Session.begin() as db:
        rows = parse_csv(csv_text, PROFILE["columns"])
        item, _ = save_in(db, f"bare-{next(NAMES)}", rows, "test", audit=False)
        dataset_id = item.id
    body = ComparisonRequest(label="缺车次", baseline_dataset_id=baseline_id(comparison_id),
                             candidate_dataset_id=candidate_id(comparison_id),
                             acceptance_dataset_id=dataset_id)
    with pytest.raises(Exception) as excinfo:
        comparisons.submit(body, "analyst@demo.local")
    assert "返仓车次" in str(excinfo.value)


def baseline_id(comparison_id):
    with Session() as db:
        return db.get(Comparison, comparison_id).baseline_dataset_id


def candidate_id(comparison_id):
    with Session() as db:
        return db.get(Comparison, comparison_id).candidate_dataset_id


def test_vehicle_error_requeues_then_retries_only_that_vehicle(comparison_id, monkeypatch):
    import src.services.executor as executor
    real = executor.evaluate_vehicle
    seen = []

    def flaky(vehicle, *args):
        seen.append(vehicle)
        if vehicle == "AR-02" and seen.count("AR-02") < 2:
            raise RuntimeError("sensor read timeout")
        return real(vehicle, *args)

    monkeypatch.setattr(executor, "evaluate_vehicle", flaky)
    execute(claim())  # one worker pass: stops after the requeued vehicle
    with Session() as db:
        comparison = db.get(Comparison, comparison_id)
        assert comparison.status == Stage.QUEUED.value and comparison.retry is True
        assert comparisons.detail(comparison_id)["progress"]["pending"] == 1
    while (job := claim()):
        execute(job)
    # The first pass failed AR-02; the retry only redid AR-02, never the finished vehicles.
    assert seen.count("AR-02") == 2
    assert len(seen) == 5 + 1  # 4 AR vehicles + TH-06 once, plus the AR-02 retry
    with Session() as db:
        assert db.get(Comparison, comparison_id).status == Stage.SUCCEEDED.value


def test_unknown_label_version_and_export_are_rejected(comparison_id):
    from fastapi import HTTPException

    drain()
    with pytest.raises(HTTPException) as excinfo:
        comparisons.detail(comparison_id, version=99)
    assert excinfo.value.status_code == 404
    with pytest.raises(HTTPException) as excinfo:
        exports.comparison_csv(comparison_id, version=99)
    assert excinfo.value.status_code == 404
    with Session() as db:
        assert comparisons.detail(comparison_id)["stale"] is False
