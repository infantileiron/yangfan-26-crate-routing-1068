from datetime import datetime, timezone


def utc(value: datetime | None):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def dataset_view(dataset, include_rows=False):
    item = {
        "id": dataset.id, "name": dataset.name, "count": len(dataset.rows),
        "checksum": dataset.checksum, "author": dataset.author, "created_at": utc(dataset.created_at),
    }
    if include_rows:
        item["rows"] = dataset.rows
    return item


def run_view(run, include_result=False):
    item = {
        "id": run.id, "dataset_id": run.dataset_id, "label": run.label, "parameter": run.parameter,
        "status": run.status, "error": run.error, "actor": run.actor,
        "created_at": utc(run.created_at), "started_at": utc(run.started_at),
        "finished_at": utc(run.finished_at),
    }
    if include_result:
        item["result"] = run.result
    return item


def review_view(review):
    return {
        "id": review.id, "run_id": review.run_id, "decision": review.decision,
        "samples": review.samples, "note": review.note, "reviewer": review.reviewer,
        "created_at": utc(review.created_at),
    }


def audit_view(event):
    return {"actor": event.actor, "action": event.action, "subject": event.subject, "created_at": utc(event.created_at)}


def comparison_view(comparison, label_version=None):
    return {
        "id": comparison.id, "label": comparison.label, "actor": comparison.actor,
        "baseline_dataset_id": comparison.baseline_dataset_id,
        "candidate_dataset_id": comparison.candidate_dataset_id,
        "acceptance_dataset_id": comparison.acceptance_dataset_id,
        "status": comparison.status, "error": comparison.error,
        "label_version": label_version if label_version is not None else comparison.label_version,
        "attempts": comparison.attempts,
        "created_at": utc(comparison.created_at), "started_at": utc(comparison.started_at),
        "finished_at": utc(comparison.finished_at),
    }


def score_view(score):
    return {"label_version": score.label_version, "created_at": utc(score.created_at), **score.payload}
