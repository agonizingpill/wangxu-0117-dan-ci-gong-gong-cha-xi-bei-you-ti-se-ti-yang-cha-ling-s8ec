"""Retrieve neighboring ceramic color measurements after checking physical eligibility."""
import json
from math import sqrt

from runtime.errors import BusinessError

from domain import ranking, stock, vacancies
from domain.inputs import clock, number, pack, ref, sha

COLOR_AXES = ("lightness", "a_axis", "b_axis")


def delta_e(left, right):
    deltas = [left[key] - right[key] for key in COLOR_AXES]
    return sqrt(sum(value * value for value in deltas))


def active_hold(conn, key):
    row = conn.execute(
        "SELECT code,state FROM cup_holds WHERE cup=? AND (state='collected' OR (state='reserved' AND expires_at>?))",
        (key, clock(conn)),
    ).fetchone()
    return dict(row) if row else None


def explain(conn, goal, item, revision):
    distance = delta_e(goal, item)
    height = abs(goal["height_mm"] - item["height_mm"])
    reasons = []
    if item["family"] != goal["family"]:
        reasons.append("glaze_family")
    if item["glaze_revision"] != revision:
        reasons.append("obsolete_chart")
    if item["finish"] != goal["finish"]:
        reasons.append("surface_finish")
    if distance > goal["delta_limit"]:
        reasons.append("color_band")
    if height > goal["height_limit"]:
        reasons.append("height_band")
    if item["status"] != "stock":
        reasons.append("physical_state")
    if active_hold(conn, item["code"]):
        reasons.append("already_held")
    rank = distance / goal["delta_limit"] + .25 * height / goal["height_limit"]
    measurements = [item[name] for name in (*COLOR_AXES, "height_mm", "finish", "glaze_revision")]
    return {"cup": item["code"], "delta_e": round(distance, 5), "height_delta": round(height, 5),
            "distance": round(rank, 6), "eligible": not reasons, "exclusions": reasons,
            "measurement_fingerprint": sha(measurements)}


def query(conn, body, _role):
    setting = ref(body, "setting")
    vacancy = ref(body, "vacancy")
    snapshot = ref(body, "snapshot")
    limit = number(body, "limit", 1, 30, whole=True) if "limit" in body else 8
    goal = vacancies.vacancy(conn, setting, vacancy)
    if vacancies.consumed(conn, setting, vacancy):
        raise BusinessError("This display position has already been fulfilled", code="vacancy_filled")
    revision = stock.head(conn, goal["family"])["revision"]
    domain = conn.execute("SELECT * FROM spare_cups WHERE family=? ORDER BY code", (goal["family"],))
    eligible = []
    removed = {}
    for raw in domain:
        checked = explain(conn, goal, dict(raw), revision)
        if checked["eligible"]:
            eligible.append(checked)
        else:
            for reason in checked["exclusions"]:
                removed[reason] = removed.get(reason, 0) + 1
    method = ranking.current_method(conn, goal["family"])
    if method is not None:
        # A published learned 排法 re-scores only the qualified cups using the
        # family-specific coefficient learned from active trial evidence.
        color_weight = method["color_weight"]
        height_weight = method["height_weight"]
        for item in eligible:
            learned_score = (
                item["delta_e"] / goal["delta_limit"] * color_weight
                + item["height_delta"] / goal["height_limit"] * height_weight
            )
            item["original_distance"] = item["distance"]
            item["learned_score"] = learned_score
            item["distance"] = round(learned_score, 6)
            item["ranked_by"] = method["code"]
        ranked = sorted(eligible, key=lambda item: (item["learned_score"], item["cup"]))[:limit]
        method_detail = method
        rank_method_code = method["code"]
    else:
        ranked = sorted(eligible, key=lambda item: (item["distance"], item["cup"]))[:limit]
        method_detail = ranking.original_descriptor()
        rank_method_code = None
    bundle = {"candidates": ranked, "exclusion_counts": removed}
    fingerprint = sha([setting, vacancy, goal["revision"], revision, bundle])
    conn.execute(
        "INSERT INTO candidate_snapshots(code,setting,vacancy,vacancy_revision,glaze_revision,"
        "results,fingerprint,created_at,rank_method,rank_method_detail) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (snapshot, setting, vacancy, goal["revision"], revision, pack(bundle), fingerprint,
         clock(conn), rank_method_code, pack(method_detail)),
    )
    return {"snapshot": snapshot, "vacancy_revision": goal["revision"], "glaze_revision": revision,
            **bundle, "fingerprint": fingerprint,
            "rank_method": rank_method_code, "ranking_method": method_detail, "method": method_detail}


def snapshot(conn, key):
    record = conn.execute("SELECT * FROM candidate_snapshots WHERE code=?", (key,)).fetchone()
    if record is None:
        raise BusinessError("No archived candidate search for this setting", 404, code="snapshot_missing")
    found = dict(record)
    found["results"] = json.loads(found["results"])
    return found


def fresh(conn, key):
    record = snapshot(conn, key)
    target = vacancies.current_receipt(conn, record["setting"], record["vacancy"], record["vacancy_revision"])
    chart = stock.head(conn, target["family"])
    if chart["revision"] != record["glaze_revision"]:
        raise BusinessError("The candidate search uses an older glaze chart", code="glaze_obsolete")
    return record, target, chart


def verify_candidate(conn, key, cup_key):
    record, desired, chart = fresh(conn, key)
    candidate = next((item for item in record["results"]["candidates"] if item["cup"] == cup_key), None)
    if candidate is None:
        raise BusinessError("The cup is not on the measured candidate shortlist", code="candidate_outside")
    match = explain(conn, desired, stock.cup(conn, cup_key), chart["revision"])
    if not match["eligible"]:
        raise BusinessError("The selected cup is no longer an available match", code=match["exclusions"][0])
    if match["measurement_fingerprint"] != candidate["measurement_fingerprint"]:
        raise BusinessError("Repeat the color search after rechecking this specimen", code="candidate_remeasured")
    return record, match


def _frozen_method(record):
    detail = record["rank_method_detail"] if "rank_method_detail" in record.keys() else None
    if detail:
        try:
            return json.loads(detail)
        except (ValueError, TypeError):
            pass
    return ranking.original_descriptor()


def inspect(conn, body, _role):
    key = ref(body, "snapshot")
    record, target, chart = fresh(conn, key)
    visible = []
    for item in record["results"]["candidates"]:
        result = explain(conn, target, stock.cup(conn, item["cup"]), chart["revision"])
        if result["eligible"] and result["measurement_fingerprint"] == item["measurement_fingerprint"]:
            visible.append(item)
    return {"snapshot": key, "original_candidates": len(record["results"]["candidates"]),
            "current_candidates": visible, "fingerprint": record["fingerprint"],
            "rank_method": record["rank_method"] if "rank_method" in record.keys() else None,
            "ranking_method": _frozen_method(record), "method": _frozen_method(record)}


def archive(conn, body, _role):
    """Return the frozen historical ordering and the method that produced it."""
    key = ref(body, "snapshot")
    record = snapshot(conn, key)
    detail = _frozen_method(record)
    return {"snapshot": key, "code": key,
            "setting": record["setting"], "vacancy": record["vacancy"],
            "vacancy_revision": record["vacancy_revision"],
            "glaze_revision": record["glaze_revision"],
            "results": record["results"], "candidates": record["results"]["candidates"],
            "exclusion_counts": record["results"].get("exclusion_counts", {}),
            "fingerprint": record["fingerprint"], "created_at": record["created_at"],
            "rank_method": record["rank_method"], "ranking_method": detail, "method": detail}


def compare_item(conn, body, _role):
    location = vacancies.vacancy(conn, ref(body, "setting"), ref(body, "vacancy"))
    item = stock.cup(conn, ref(body, "cup"))
    chart = stock.head(conn, location["family"])
    result = explain(conn, location, item, chart["revision"])
    return {"setting": location["setting"], "vacancy": location["code"], "chart_ref": chart["chart_ref"], **result}


def validate_saved(conn, body, _role):
    key = ref(body, "snapshot")
    saved = snapshot(conn, key)
    frozen = sha([saved["setting"], saved["vacancy"], saved["vacancy_revision"], saved["glaze_revision"], saved["results"]])
    return {"snapshot": key, "matches_measurements": frozen == saved["fingerprint"],
            "candidate_count": len(saved["results"]["candidates"])}


def shortlist_preview(conn, body, _role):
    target = vacancies.vacancy(conn, ref(body, "setting"), ref(body, "vacancy"))
    chart = stock.head(conn, target["family"])
    supplied = body.get("cups")
    if not isinstance(supplied, list) or not 1 <= len(supplied) <= 16:
        raise BusinessError("Provide between one and sixteen definite sample-cup marks", 422, code="input")
    checked = []
    for key in dict.fromkeys(ref({"cup": candidate}, "cup") for candidate in supplied):
        checked.append(explain(conn, target, stock.cup(conn, key), chart["revision"]))
    return {"setting": target["setting"], "vacancy": target["code"], "chart": chart["chart_ref"],
            "reviewed": sorted(checked, key=lambda row: (not row["eligible"], row["distance"], row["cup"]))}
