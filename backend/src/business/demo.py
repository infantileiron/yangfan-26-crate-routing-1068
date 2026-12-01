from random import Random

TRACKS = ("可叠放", "先清洗", "锁扣返修")
# Each lane lives in a band of the four measurements: (mass_delta, residue, rebound, corner_gap).
# The bands overlap at the edges so a few crates are genuinely ambiguous.
BANDS = {
    "可叠放": ((-15, 320), (0, 62), (6, 13), (0.5, 7)),
    "先清洗": ((0, 410), (20, 95), (5.5, 14), (1, 8)),
    "锁扣返修": ((-20, 330), (3, 74), (0.4, 8), (3.5, 16)),
}
BASELINE_RESIDUE_STEP = 10
REQUALIFIED_OFFSET = 4.0


def _crate(rng, track, coarse):
    mass, residue, rebound, gap = [rng.uniform(low, high) for low, high in BANDS[track]]
    if coarse:
        residue = float(round(residue / BASELINE_RESIDUE_STEP) * BASELINE_RESIDUE_STEP)
    else:
        residue += REQUALIFIED_OFFSET
    return mass, residue, rebound, gap


def demo_rows():
    """Original single-plate demo (reference 240 / holdout 75 / pending 7), unchanged."""
    rng = Random(261129)
    rows = []
    for split, tag, count in (("参考", "T", 240), ("留出", "H", 75), ("待处理", "P", 7)):
        for idx in range(count):
            track = TRACKS[idx % 3]
            if tag == "P":
                mass, residue, rebound, gap = [
                    (10, 8, 10, 2), (220, 83, 10, 3), (66, 15, 2, 12),
                    (130, 36, 6, 5), (300, 90, 2, 14), (220, 15, 11, 2), (170, 45, 9, 4),
                ][idx]
                track = None
            else:
                mass, residue, rebound, gap = _crate(rng, track, coarse=False)
            rows.append(dict(sample_id=f"QL-{tag}{idx+1:02d}", vehicle=None, split=split, track=track,
                             mass_delta=mass, residue=residue, rebound=rebound, corner_gap=gap))
    return rows


def _vehicle_rows(prefix, count, per_vehicle, rng, split, coarse, tracks=TRACKS, start=1):
    rows = []
    for vehicle in range(count):
        tag = f"{prefix}-{vehicle + start:02d}"
        for idx in range(per_vehicle):
            track = tracks[idx % len(tracks)]
            mass, residue, rebound, gap = _crate(rng, track, coarse)
            rows.append(dict(sample_id=f"{tag}-{idx + 1:03d}", vehicle=tag, split=split,
                             track=track, mass_delta=mass, residue=residue,
                             rebound=rebound, corner_gap=gap))
    return rows


def comparison_rows():
    """Baseline plate, candidate plate and acceptance plate, all tagged by return vehicle.

    * baseline: legacy plate, six return vehicles TH-01..TH-06 mixed across all three lanes,
      residue readings rounded to the nearest 10;
    * candidate: post-requalification pilot plate that only kept TH-04..TH-06 and re-zeroed
      its residue readings (shifted by +4), so it drifts on exactly the overlapping band
      edges. TH-04 and TH-05 are stacking/washing batches and TH-06 is a latch-repair batch,
      so TH-06 is the candidate's only 锁扣返修 source. Holding TH-06 out therefore leaves
      the candidate without that lane, and the vehicle is not scored for either version;
    * acceptance: fresh vehicles AR-01..AR-04 that neither version has seen, plus later crates
      from TH-06 (the same vehicle must also be removed from each training plate).
    """
    baseline = _vehicle_rows("TH", 6, 30, Random(261129), "参考", coarse=True)
    candidate = _vehicle_rows("TH", 2, 30, Random(261129), "参考", coarse=False,
                              tracks=("可叠放", "先清洗"), start=4)
    candidate += _vehicle_rows("TH", 1, 30, Random(261129), "参考", coarse=False,
                               tracks=("锁扣返修",), start=6)
    acceptance = _vehicle_rows("AR", 4, 10, Random(8804), "留出", coarse=False)
    acceptance += _vehicle_rows("TH", 1, 10, Random(5501), "留出", coarse=False, start=6)
    return baseline, candidate, acceptance
