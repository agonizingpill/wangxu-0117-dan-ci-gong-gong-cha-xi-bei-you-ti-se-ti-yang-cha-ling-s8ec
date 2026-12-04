"""Record and withdraw trial placements that compare two qualified cups.

A trial always references one archived candidate sheet (``candidate_snapshots``)
and the two cups that sheet ranked.  The staff's selected cup is the pairwise
label; the color and height deltas as seen on that sheet are frozen onto the
record so later remeasurements or vacancy edits cannot rewrite the evidence.
"""
from runtime.errors import BusinessError

from domain import matching, ranking, stock, vacancies
from domain.inputs import clock


def shape(row):
    record = dict(row)
    return {
        "trial": record["code"],
        "code": record["code"],
        "snapshot": record["snapshot"],
        "family": record["family"],
        "setting": record["setting"],
        "vacancy": record["vacancy"],
        "cup_a": record["cup_a"],
        "cup_b": record["cup_b"],
        "cups": [record["cup_a"], record["cup_b"]],
        "chosen": record["chosen"],
        "selected": record["chosen"],
        "state": record["state"],
        "note": record["note"],
        "recorded_by": record["recorded_by"],
        "created_at": record["created_at"],
        "withdrawn_at": record["withdrawn_at"],
        "withdraw_note": record["withdraw_note"],
        "delta_limit": record["delta_limit"],
        "height_limit": record["height_limit"],
        "a": {
            "cup": record["cup_a"],
            "delta_e": record["a_delta_e"],
            "height_delta": record["a_height_delta"],
            "distance": record["a_original_distance"],
            "measurement_fingerprint": record["a_measurement_fingerprint"],
            "color_ratio": record["a_delta_e"] / record["delta_limit"],
            "height_ratio": record["a_height_delta"] / record["height_limit"],
        },
        "b": {
            "cup": record["cup_b"],
            "delta_e": record["b_delta_e"],
            "height_delta": record["b_height_delta"],
            "distance": record["b_original_distance"],
            "measurement_fingerprint": record["b_measurement_fingerprint"],
            "color_ratio": record["b_delta_e"] / record["delta_limit"],
            "height_ratio": record["b_height_delta"] / record["height_limit"],
        },
        "a_delta_e": record["a_delta_e"],
        "a_height_delta": record["a_height_delta"],
        "b_delta_e": record["b_delta_e"],
        "b_height_delta": record["b_height_delta"],
        "delta_e_a": record["a_delta_e"],
        "height_delta_a": record["a_height_delta"],
        "delta_e_b": record["b_delta_e"],
        "height_delta_b": record["b_height_delta"],
        "features": {
            record["cup_a"]: {
                "delta_e": record["a_delta_e"],
                "height_delta": record["a_height_delta"],
                "color_ratio": record["a_delta_e"] / record["delta_limit"],
                "height_ratio": record["a_height_delta"] / record["height_limit"],
            },
            record["cup_b"]: {
                "delta_e": record["b_delta_e"],
                "height_delta": record["b_height_delta"],
                "color_ratio": record["b_delta_e"] / record["delta_limit"],
                "height_ratio": record["b_height_delta"] / record["height_limit"],
            },
        },
    }


def fetch(conn, code):
    row = conn.execute("SELECT * FROM trial_records WHERE code=?", (code,)).fetchone()
    if row is None:
        raise BusinessError("Trial placement record does not exist", 404, code="trial_missing")
    return row


def _pair_from_body(body):
    supplied = body.get("cups")
    if isinstance(supplied, list):
        if len(supplied) != 2:
            raise BusinessError("A trial placement compares exactly two cups", 422, code="input")
        first = ranking.identifier(supplied[0], "cup_a")
        second = ranking.identifier(supplied[1], "cup_b")
    else:
        first = ranking.field(body, "cup_a", "cupA", "first_cup", "cup1", "left", "first")
        second = ranking.field(body, "cup_b", "cupB", "second_cup", "cup2", "right", "other_cup", "second")
    if first == second:
        raise BusinessError("The two compared cups must be distinct", 422, code="trial_pair")
    chosen = ranking.field(body, "chosen", "selected", "selected_cup", "selection", "pick",
                           "winner", "chosen_cup")
    if chosen not in (first, second):
        raise BusinessError("The selected cup must be one of the two compared cups",
                            422, code="trial_choice")
    return first, second, chosen


def _optional_note(body, *keys, limit=150):
    for key in keys:
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            word = value.strip()
            if len(word) > limit or any(ord(ch) < 32 for ch in word):
                raise BusinessError(f"Invalid {key}", 422, code="input")
            return word
    return ""


def record(conn, body, role):
    code = ranking.field(body, "trial", "trial_code", "trial_id", "record", "record_code",
                         "record_id", "code", "id")
    snapshot_code = ranking.field(body, "snapshot", "snapshot_code", "snapshot_id",
                                  "candidate_snapshot", "candidate")
    cup_a, cup_b, chosen = _pair_from_body(body)
    note = _optional_note(body, "note", "memo", "comment")

    if conn.execute("SELECT 1 FROM trial_records WHERE code=?", (code,)).fetchone():
        raise BusinessError("Trial placement record code already exists", code="trial_exists")

    sheet = matching.snapshot(conn, snapshot_code)
    goal = vacancies.vacancy(conn, sheet["setting"], sheet["vacancy"])
    family = goal["family"]

    # Both cups must be physical stock of the sheet's glaze family and must
    # have been on that exact candidate sheet (the compared pair).
    for cup_code in (cup_a, cup_b):
        material = stock.cup(conn, cup_code)
        if material["family"] != family:
            raise BusinessError("The compared cup belongs to another glaze family",
                                code="trial_family")
    listed = {item["cup"]: item for item in sheet["results"]["candidates"]}
    missing = [cup for cup in (cup_a, cup_b) if cup not in listed]
    if missing:
        raise BusinessError(
            "Both compared cups must come from the same candidate sheet: " + ",".join(missing),
            409, code="trial_cup_not_on_snapshot",
        )

    item_a = listed[cup_a]
    item_b = listed[cup_b]
    now = clock(conn)
    conn.execute(
        "INSERT INTO trial_records("
        "code,snapshot,family,setting,vacancy,cup_a,cup_b,chosen,"
        "delta_limit,height_limit,a_delta_e,a_height_delta,a_measurement_fingerprint,"
        "a_original_distance,b_delta_e,b_height_delta,b_measurement_fingerprint,"
        "b_original_distance,state,note,recorded_by,created_at,withdrawn_at,withdraw_note"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (code, snapshot_code, family, sheet["setting"], sheet["vacancy"],
         cup_a, cup_b, chosen, goal["delta_limit"], goal["height_limit"],
         item_a["delta_e"], item_a["height_delta"], item_a["measurement_fingerprint"],
         item_a["distance"], item_b["delta_e"], item_b["height_delta"],
         item_b["measurement_fingerprint"], item_b["distance"],
         "active", note, role, now, None, ""),
    )
    result = shape(fetch(conn, code))
    result["snapshot_fingerprint"] = sheet["fingerprint"]
    result["message"] = "Trial placement recorded"
    return result


def withdraw(conn, body, _role):
    code = ranking.field(body, "trial", "trial_code", "trial_id", "record", "record_code",
                         "record_id", "code", "id")
    reason = _optional_note(body, "reason", "note", "withdraw_note", limit=150) or "trial_withdrawn"
    row = fetch(conn, code)
    record = dict(row)

    if record["state"] == "withdrawn":
        current = ranking.current_method(conn, record["family"])
        return {**shape(row), "already_withdrawn": True,
                "invalidated_methods": [],
                "current_method": current,
                "ranking_method": current or ranking.original_descriptor(),
                "using_original_rules": current is None}

    now = clock(conn)
    conn.execute(
        "UPDATE trial_records SET state='withdrawn', withdrawn_at=?, withdraw_note=? WHERE code=?",
        (now, reason, code),
    )
    invalidated = ranking.invalidate_for_trial(conn, code)
    current = ranking.current_method(conn, record["family"])
    return {**shape(fetch(conn, code)), "already_withdrawn": False,
            "invalidated_methods": invalidated,
            "current_method": current,
            "rank_method": current["code"] if current else None,
            "ranking_method": current or ranking.original_descriptor(),
            "method": current or ranking.original_descriptor(),
            "using_original_rules": current is None,
            "message": "Trial record withdrawn; methods using it are invalid"}


def view(conn, body, _role):
    code = ranking.field(body, "trial", "trial_code", "trial_id", "record", "record_code",
                         "record_id", "code", "id")
    result = shape(fetch(conn, code))
    methods = [ranking.method_dict(conn, row) for row in conn.execute(
        "SELECT m.* FROM rank_methods m JOIN rank_method_sources s ON s.method=m.code "
        "WHERE s.trial=? ORDER BY m.revision DESC, m.code", (code,))]
    result["methods"] = [{"code": m["code"], "revision": m["revision"], "status": m["status"],
                         "family": m["family"]} for m in methods]
    result["ranking_methods"] = methods
    return result


def list_records(conn, body, _role):
    family = ranking.field(body, "family", "glaze", "glaze_family", required=False)
    snapshot_code = ranking.field(body, "snapshot", "snapshot_code", required=False)
    raw_state = body.get("state") if body.get("state") is not None else body.get("status")
    state = None
    if isinstance(raw_state, str) and raw_state.strip():
        state = raw_state.strip().lower()
        if state not in ("active", "withdrawn"):
            raise BusinessError("Unsupported trial state", 422, code="input")
    clauses, params = [], []
    if family:
        stock.family(conn, family)
        clauses.append("family=?")
        params.append(family)
    if snapshot_code:
        matching.snapshot(conn, snapshot_code)
        clauses.append("snapshot=?")
        params.append(snapshot_code)
    if state:
        clauses.append("state=?")
        params.append(state)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM trial_records{where} ORDER BY created_at DESC, code DESC", params).fetchall()
    return {"trials": [shape(row) for row in rows], "count": len(rows)}
