"""Vehicle-by-vehicle comparison of two reference-data versions.

Each acceptance vehicle is held out in turn: the same vehicle's crates are
removed from both versions' training samples, both models are refit, and both
predict the same acceptance crates. Predictions are stored per vehicle so that
an interrupted job can resume and a later acceptance-label revision can be
rescored without retraining.
"""
from collections import Counter, defaultdict

from sklearn.ensemble import ExtraTreesClassifier

from src.constants.workflow import SIDES

FEATURES = ("mass_delta", "residue", "rebound", "corner_gap")
CLASSES = ("可叠放", "先清洗", "锁扣返修")
SIDE_LABELS = {"baseline": "基线版", "candidate": "候选版"}


def reference_rows(rows):
    return [row for row in rows if row.get("split") == "参考"]


def acceptance_index(rows):
    """Vehicle -> its acceptance crates, in stable order."""
    index = defaultdict(list)
    for row in rows:
        index[row["vehicle"]].append(row)
    return {vehicle: sorted(index[vehicle], key=lambda row: row["sample_id"]) for vehicle in sorted(index)}


def missing_vehicles(rows):
    return sorted({row["sample_id"] for row in rows if not row.get("vehicle")})


def fit_side(train_rows, crates):
    counts = Counter(row["track"] for row in train_rows if row.get("track"))
    missing = [name for name in CLASSES if not counts.get(name)]
    if not train_rows:
        return {"ok": False, "missing": list(CLASSES), "reason": "剔除本车后没有训练样本"}
    if missing:
        return {"ok": False, "missing": missing, "reason": "剔除本车后缺少分线类别：" + "、".join(missing)}
    model = ExtraTreesClassifier(n_estimators=150, min_samples_leaf=3, class_weight="balanced",
                                 random_state=261129, n_jobs=1)
    model.fit([[row[key] for key in FEATURES] for row in train_rows], [row["track"] for row in train_rows])
    probabilities = model.predict_proba([[crate[key] for key in FEATURES] for crate in crates])
    predictions = {}
    for crate, scores in zip(crates, probabilities):
        highest = int(scores.argmax())
        predictions[crate["sample_id"]] = {
            "prediction": str(model.classes_[highest]),
            "confidence": round(float(scores[highest]), 5),
        }
    return {"ok": True, "predictions": predictions}


def evaluate_vehicle(vehicle, baseline_reference, candidate_reference, crates):
    """Hold out one vehicle's crates from both training sets and predict it."""
    sides = {
        "baseline": fit_side([row for row in baseline_reference if row.get("vehicle") != vehicle], crates),
        "candidate": fit_side([row for row in candidate_reference if row.get("vehicle") != vehicle], crates),
    }
    failed = {side: result for side, result in sides.items() if not result["ok"]}
    if failed:
        parts = [f"{SIDE_LABELS[side]}{result['reason']}" for side, result in failed.items()]
        return {
            "status": "skipped",
            "code": "training_missing_class",
            "reason": "；".join(parts),
            "detail": {"missing": {side: result["missing"] for side, result in failed.items()}},
        }
    return {
        "status": "scored",
        "code": None,
        "reason": None,
        "predictions": {side: sides[side]["predictions"] for side in SIDES},
    }


def _side_stats(confusion):
    support = {name: sum(confusion[name].values()) for name in CLASSES}
    recalls = {}
    for name in CLASSES:
        total = support[name]
        recalls[name] = None if total == 0 else round(confusion[name][name] / total, 5)
    available = [score for score in recalls.values() if score is not None]
    total = sum(support.values())
    correct = sum(confusion[name][name] for name in CLASSES)
    return {
        "recall": recalls,
        "support": support,
        "macro_recall": round(sum(available) / len(available), 5) if available else None,
        "accuracy": round(correct / total, 5) if total else None,
        "scored_crates": total,
    }


def score_vehicles(vehicle_rows, labels_by_vehicle, version, baseline_dataset_id, candidate_dataset_id):
    """Aggregate stored predictions against one acceptance-label revision."""
    confusion = {side: {name: Counter() for name in CLASSES} for side in SIDES}
    unscored = []
    details = []
    for record in sorted(vehicle_rows, key=lambda row: row.vehicle):
        if record.status != "scored" or not record.predictions:
            unscored.append({
                "vehicle": record.vehicle,
                "reason": record.reason or "未产生预测",
                "code": record.code or "training_missing_class",
            })
            continue
        labels = labels_by_vehicle.get(record.vehicle, {})
        per_side = {}
        matched = 0
        for side in SIDES:
            predictions = record.predictions.get(side, {})
            correct = 0
            total = 0
            for sample_id, predicted in predictions.items():
                truth = labels.get(sample_id)
                if truth is None:
                    continue
                total += 1
                confusion[side][truth][predicted["prediction"]] += 1
                if truth == predicted["prediction"]:
                    correct += 1
            matched = max(matched, total)
            per_side[side] = {"scored": total, "correct": correct,
                              "accuracy": round(correct / total, 5) if total else None}
        if matched == 0:
            unscored.append({
                "vehicle": record.vehicle,
                "reason": "验收筐没有可用的人工分线标注",
                "code": "no_acceptance_labels",
            })
            continue
        details.append({
            "vehicle": record.vehicle,
            "status": "scored",
            "crates": matched,
            "sides": per_side,
        })
    sides = {}
    for side, dataset_id in (("baseline", baseline_dataset_id), ("candidate", candidate_dataset_id)):
        sides[side] = {"label": SIDE_LABELS[side], "dataset_id": dataset_id,
                       **_side_stats(confusion[side])}
    scored = len(details)
    summary = _summarise(sides)
    return {
        "version": version,
        "vehicles": {"total": len(vehicle_rows), "scored": scored, "unscored": len(unscored)},
        "sides": sides,
        "unscored": unscored,
        "vehicles_detail": details,
        "summary": summary,
    }


def _summarise(sides):
    baseline, candidate = sides["baseline"], sides["candidate"]
    if baseline["macro_recall"] is None or candidate["macro_recall"] is None:
        return "两版中至少一版没有可计分的验收筐。"
    difference = round(candidate["macro_recall"] - baseline["macro_recall"], 5)
    if difference > 0:
        leader = f"候选版宏召回领先 {difference:+.5f}"
    elif difference < 0:
        leader = f"基线版宏召回领先 {-difference:+.5f}"
    else:
        leader = "两版宏召回持平"
    return f"{leader}（基线版 {baseline['macro_recall']:.5f}，候选版 {candidate['macro_recall']:.5f}）。"
