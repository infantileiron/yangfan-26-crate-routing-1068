from fastapi import HTTPException
from fastapi.responses import FileResponse, Response
from sqlalchemy import select

from src.business.profile import PROFILE
from src.config.settings import ARTIFACTS, Session
from src.constants.workflow import Decision
from src.models.comparison import ComparisonLabel
from src.services import comparisons, reviews, runs
from src.utils.csv_data import render_csv


def result_keys():
    return [column["key"] for column in PROFILE["result_columns"]]


def download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        if not run.artifact:
            raise HTTPException(409, "计算完成后才能导出。")
        path = ARTIFACTS / run.artifact
        if not path.is_file():
            raise HTTPException(409, "找不到导出产物，请创建新的计算单。")
        return FileResponse(path, media_type="text/csv; charset=utf-8", filename=f"{run_id}-analysis.csv")


def signed_download(run_id):
    with Session() as db:
        run = runs.require(db, run_id)
        review = reviews.lookup(db, run_id)
        if review is None or review.decision != Decision.APPROVE.value:
            raise HTTPException(409, "复核员签发后才能下载交接单。")
        selected = set(review.samples)
        rows = [
            {**row, "reviewer": review.reviewer, "review_note": review.note}
            for row in run.result["rows"] if row["sample_id"] in selected
        ]
        contents = render_csv(rows, result_keys() + ["reviewer", "review_note"], protect=True)
        return Response(
            "\ufeff" + contents,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{run_id}-handoff.csv"'},
        )


def comparison_csv(comparison_id, version: int | None = None):
    """Per-vehicle recall sheet for the requested (default latest) label revision."""
    with Session() as db:
        comparison = comparisons.require(db, comparison_id)
        latest = comparisons.latest_version(db, comparison)
        chosen = version if version is not None else latest
        if chosen is not None and db.scalar(select(ComparisonLabel.version).where(
                ComparisonLabel.comparison_id == comparison_id, ComparisonLabel.version == chosen)) is None:
            raise HTTPException(404, f"该任务没有标注版本 {chosen}。")
        snapshot = comparisons.score_for(db, comparison_id, chosen) if chosen is not None else None
        if snapshot is None:
            raise HTTPException(409, "该标注版本还没有成绩。")
        payload = snapshot.payload
    rows = []
    for vehicle in payload["vehicles_detail"]:
        row = {"vehicle": vehicle["vehicle"], "status": vehicle["status"], "crates": vehicle["crates"]}
        for side in ("baseline", "candidate"):
            stats = vehicle["sides"][side]
            row[f"{side}_correct"] = stats["correct"]
            row[f"{side}_scored"] = stats["scored"]
            row[f"{side}_accuracy"] = stats["accuracy"]
        rows.append(row)
    for item in payload["unscored"]:
        rows.append({"vehicle": item["vehicle"], "status": "未计分", "crates": "",
                     "reason": item["reason"]})
    for row in rows:
        for key in ("baseline_correct", "baseline_scored", "baseline_accuracy",
                    "candidate_correct", "candidate_scored", "candidate_accuracy", "reason"):
            row.setdefault(key, "")
    contents = render_csv(rows, ["vehicle", "status", "crates", "baseline_correct", "baseline_scored",
                                 "baseline_accuracy", "candidate_correct", "candidate_scored",
                                 "candidate_accuracy", "reason"], protect=True)
    return Response("\ufeff" + contents, media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{comparison_id}-v{payload["version"]}.csv"',
    })
