from src.business.comparison import CLASSES, evaluate_vehicle, reference_rows, score_vehicles
from src.business.demo import TRACKS, _vehicle_rows
from random import Random


class VehicleRecord:
    def __init__(self, vehicle, outcome):
        self.vehicle = vehicle
        self.status = outcome["status"]
        self.code = outcome.get("code")
        self.reason = outcome["reason"]
        self.predictions = outcome.get("predictions")


def plate(track="可叠放", coarse=False, vehicles=4, per_vehicle=9, seed=11):
    return _vehicle_rows("X", vehicles, per_vehicle, Random(seed), "参考", coarse=coarse,
                         tracks=(track,))


def acceptance(vehicles=("A-01", "A-02"), per_vehicle=9, seed=21):
    return _vehicle_rows("A", len(vehicles), per_vehicle, Random(seed), "留出", coarse=False)


def labels_for(rows):
    result = {}
    for row in rows:
        result.setdefault(row["vehicle"], {})[row["sample_id"]] = row["track"]
    return result


def test_holds_out_same_vehicle_from_both_versions():
    baseline = plate("可叠放") + plate("先清洗") + plate("锁扣返修")
    candidate = plate("可叠放", seed=12) + plate("先清洗", seed=12) + plate("锁扣返修", seed=12)
    crates = acceptance(["A-01"])
    outcome = evaluate_vehicle("X-02", reference_rows(baseline), reference_rows(candidate), crates)
    assert outcome["status"] == "scored"
    for side in ("baseline", "candidate"):
        assert set(outcome["predictions"][side]) == {row["sample_id"] for row in crates}


def test_missing_class_skips_entire_vehicle():
    baseline = plate("可叠放") + plate("先清洗") + plate("锁扣返修")
    # The candidate version dropped every 锁扣返修 reference crate.
    candidate = plate("可叠放", seed=12) + plate("先清洗", seed=12)
    crates = acceptance(["A-01"])
    outcome = evaluate_vehicle("X-01", reference_rows(baseline), reference_rows(candidate), crates)
    assert outcome["status"] == "skipped"
    assert "锁扣返修" in outcome["reason"]
    report = score_vehicles([VehicleRecord("A-01", outcome)], labels_for(crates), 1, "b", "c")
    assert report["vehicles"]["scored"] == 0
    assert report["unscored"][0]["code"] == "training_missing_class"
    assert report["sides"]["baseline"]["recall"] == {name: None for name in CLASSES}


def test_predictions_are_reused_for_new_label_version():
    baseline = plate("可叠放") + plate("先清洗") + plate("锁扣返修")
    candidate = plate("可叠放", seed=12) + plate("先清洗", seed=12) + plate("锁扣返修", seed=12)
    crates = acceptance(["A-01", "A-02"])
    records = [VehicleRecord(v, evaluate_vehicle(v, reference_rows(baseline),
                                                 reference_rows(candidate),
                                                 [row for row in crates if row["vehicle"] == v]))
               for v in ("A-01", "A-02")]
    original = labels_for(crates)
    first = score_vehicles(records, original, 1, "b", "c")
    vehicle = next(iter(original))
    sample = next(iter(original[vehicle]))
    flipped = {v: dict(labels) for v, labels in original.items()}
    flipped[vehicle][sample] = next(name for name in TRACKS if name != original[vehicle][sample])
    second = score_vehicles(records, flipped, 2, "b", "c")
    assert first["sides"]["baseline"]["scored_crates"] == second["sides"]["baseline"]["scored_crates"]
    assert first["sides"]["baseline"]["recall"] != second["sides"]["baseline"]["recall"]


def test_vehicle_without_labels_is_unscored():
    baseline = plate("可叠放") + plate("先清洗") + plate("锁扣返修")
    candidate = plate("可叠放", seed=12) + plate("先清洗", seed=12) + plate("锁扣返修", seed=12)
    crates = acceptance(["A-01"])
    outcome = evaluate_vehicle("X-99", reference_rows(baseline), reference_rows(candidate), crates)
    report = score_vehicles([VehicleRecord("A-09", outcome)], {}, 1, "b", "c")
    assert report["vehicles"]["unscored"] == 1
    assert report["unscored"][0]["code"] == "no_acceptance_labels"
