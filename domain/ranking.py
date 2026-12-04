"""Learn and publish per-glaze-family ranking methods from trial placements.

The original rule (see :mod:`domain.matching`) scores an eligible cup as
``delta_e / delta_limit + 0.25 * height_delta / height_limit``.  A trial
record is a pairwise preference between two cups drawn from one candidate
sheet; the staff's choice is the label.  For every coherent trade-off pair
where the chosen cup is worse on color but better on height, the observation
implies a lower bound on the height coefficient ``w`` of

    score = color_ratio + w * height_ratio.

The learned coefficient is the largest implied bound (the original ``0.25``
stays the floor), plus a small strict margin so the recorded preference is
reproduced strictly after six-decimal presentation rounding.  Cups that
never appear in a trial supply no evidence and are never marked as losers;
the learned score is applied to the whole eligible set at query time.
"""
import json

from runtime.errors import BusinessError

from domain.inputs import clock, pack, sha

ORIGINAL_COLOR_WEIGHT = 1.0
ORIGINAL_HEIGHT_WEIGHT = 0.25
FORMULA = "delta_e/delta_limit + height_weight*height_delta/height_limit"
# Strict score margin so a fitted pair never lands on a code tie-break.
SCORE_MARGIN = 1e-4


def original_descriptor():
    return {
        "kind": "original",
        "code": None,
        "revision": None,
        "status": "original",
        "color_weight": ORIGINAL_COLOR_WEIGHT,
        "height_weight": ORIGINAL_HEIGHT_WEIGHT,
        "formula": FORMULA.replace("height_weight", repr(ORIGINAL_HEIGHT_WEIGHT)),
        "sources": [],
        "trials": [],
        "record_count": 0,
        "fingerprint": None,
    }


def identifier(value, key="code"):
    """Accept the project's ``[A-Z0-9-]+`` identifiers at any positive length."""
    if not isinstance(value, str):
        raise BusinessError(f"Invalid {key}", 422, code="input")
    word = value.strip()
    if not 1 <= len(word) <= 35 or any(ord(ch) < 32 for ch in word):
        raise BusinessError(f"Invalid {key}", 422, code="input")
    if any(not (ch.isascii() and (ch.isalnum() or ch == "-")) for ch in word) or not word[0].isalnum():
        raise BusinessError(f"Invalid {key}", 422, code="input")
    return word.upper()


def field(body, *names, required=True, key=None):
    for name in names:
        value = body.get(name)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            return identifier(value, key or names[0])
    if required:
        raise BusinessError("Missing required identifier", 422, code="input")
    return None


def pair_features(record):
    """Return normalized feature vectors for the chosen and other cup."""
    limit_color = record["delta_limit"]
    limit_height = record["height_limit"]
    if record["chosen"] == record["cup_a"]:
        chosen = {"cup": record["cup_a"], "delta_e": record["a_delta_e"],
                  "height_delta": record["a_height_delta"]}
        other = {"cup": record["cup_b"], "delta_e": record["b_delta_e"],
                 "height_delta": record["b_height_delta"]}
    else:
        chosen = {"cup": record["cup_b"], "delta_e": record["b_delta_e"],
                  "height_delta": record["b_height_delta"]}
        other = {"cup": record["cup_a"], "delta_e": record["a_delta_e"],
                 "height_delta": record["a_height_delta"]}
    for side in (chosen, other):
        side["color_ratio"] = side["delta_e"] / limit_color
        side["height_ratio"] = side["height_delta"] / limit_height
    return chosen, other


def fit_weights(records):
    """Deterministically fit ``(color_weight, height_weight)`` from records."""
    lower_bounds = []
    upper_bounds = []
    evidence = []
    for record in records:
        chosen, other = pair_features(record)
        delta_color = chosen["color_ratio"] - other["color_ratio"]
        delta_height = chosen["height_ratio"] - other["height_ratio"]
        entry = {
            "trial": record["code"],
            "chosen": chosen["cup"],
            "other": other["cup"],
            "chosen_color_ratio": round(chosen["color_ratio"], 6),
            "chosen_height_ratio": round(chosen["height_ratio"], 6),
            "other_color_ratio": round(other["color_ratio"], 6),
            "other_height_ratio": round(other["height_ratio"], 6),
            "color_gap": round(delta_color, 6),
            "height_gap": round(delta_height, 6),
        }
        if delta_color > 0 and delta_height < 0:
            # Chosen accepts more color distance in exchange for less height
            # distance: w must be large enough to flip the original ordering.
            required = (delta_color + SCORE_MARGIN) / (-delta_height)
            lower_bounds.append(required)
            entry["pattern"] = "height_preferred"
            entry["required_height_weight"] = round(required, 6)
        elif delta_color < 0 and delta_height > 0:
            allowed = (-delta_color - SCORE_MARGIN) / delta_height
            if allowed > 0:
                upper_bounds.append(allowed)
            entry["pattern"] = "color_preferred"
            entry["max_height_weight"] = round(max(allowed, 0.0), 6)
        elif delta_color <= 0 and delta_height <= 0:
            entry["pattern"] = "chosen_dominates"
        else:
            entry["pattern"] = "chosen_dominated"
        evidence.append(entry)

    weight = ORIGINAL_HEIGHT_WEIGHT
    if lower_bounds:
        weight = max(weight, max(lower_bounds))
    conflict = False
    if upper_bounds:
        ceiling = min(upper_bounds)
        if weight > ceiling:
            # Contradictory pairwise evidence: settle on the feasible boundary
            # closest to the data while keeping a deterministic result.
            conflict = bool(lower_bounds)
            weight = ceiling if conflict else min(weight, ceiling)
    return ORIGINAL_COLOR_WEIGHT, weight, evidence, conflict


def method_dict(conn, row):
    if row is None:
        return None
    method = dict(row)
    try:
        method["evidence"] = json.loads(method.get("evidence") or "[]")
    except (ValueError, TypeError):
        method["evidence"] = []
    sources = [r[0] for r in conn.execute(
        "SELECT trial FROM rank_method_sources WHERE method=? ORDER BY trial", (method["code"],))]
    method["sources"] = sources
    method["trials"] = list(sources)
    method["color_weight"] = float(method["color_weight"])
    method["height_weight"] = float(method["height_weight"])
    return method


def get_method(conn, code):
    row = conn.execute("SELECT * FROM rank_methods WHERE code=?", (code,)).fetchone()
    if row is None:
        raise BusinessError("Ranking method does not exist", 404, code="ranking_missing")
    return method_dict(conn, row)


def current_method(conn, family):
    """The live published method for a family, or None for original rules."""
    row = conn.execute(
        "SELECT m.* FROM rank_current c JOIN rank_methods m ON m.code=c.method "
        "WHERE c.family=? AND m.status='published'",
        (family,),
    ).fetchone()
    return method_dict(conn, row)


def current_descriptor(conn, family):
    method = current_method(conn, family)
    return method or original_descriptor()


def next_revision(conn, family):
    row = conn.execute("SELECT COALESCE(MAX(revision),0) AS rev FROM rank_methods WHERE family=?",
                       (family,)).fetchone()
    return int(row["rev"]) + 1


def active_records(conn, family, codes=None):
    if codes is None:
        rows = conn.execute(
            "SELECT * FROM trial_records WHERE family=? AND state='active' ORDER BY created_at, code",
            (family,),
        ).fetchall()
        return [dict(row) for row in rows]
    records = []
    for raw_code in dict.fromkeys(codes):
        code = identifier(raw_code, "trial")
        row = conn.execute("SELECT * FROM trial_records WHERE code=?", (code,)).fetchone()
        if row is None:
            raise BusinessError("Trial placement record does not exist", 404, code="trial_missing")
        record = dict(row)
        if record["family"] != family:
            raise BusinessError("Trial record belongs to another glaze family", code="trial_family")
        if record["state"] != "active":
            raise BusinessError("A withdrawn trial record cannot teach a ranking",
                                 code="trial_withdrawn")
        records.append(record)
    records.sort(key=lambda item: (item["created_at"], item["code"]))
    return records


def assert_sources_active(conn, codes):
    """Publish-time guard: every source record must still be active.

    The surrounding dispatch transaction already holds ``BEGIN IMMEDIATE``, so
    a concurrent withdrawal is serialized with this check and the insert.
    """
    withdrawn = []
    missing = []
    for code in codes:
        row = conn.execute("SELECT state FROM trial_records WHERE code=?", (code,)).fetchone()
        if row is None:
            missing.append(code)
        elif row["state"] != "active":
            withdrawn.append(code)
    if missing:
        raise BusinessError("Ranking source trial records are missing: " + ",".join(missing),
                            409, code="trial_missing")
    if withdrawn:
        raise BusinessError("Ranking method contains withdrawn trial records: " + ",".join(withdrawn),
                            409, code="ranking_source_withdrawn")


def supersede_current(conn, family, new_code):
    conn.execute(
        "UPDATE rank_methods SET status='superseded' WHERE family=? AND status='published' AND code<>?",
        (family, new_code),
    )
    conn.execute(
        "INSERT INTO rank_current(family, method) VALUES(?,?) "
        "ON CONFLICT(family) DO UPDATE SET method=excluded.method",
        (family, new_code),
    )


def insert_method(conn, *, code, family, revision, color_weight, height_weight, evidence,
                  records, status, actor, now=None, published=False):
    now = now if now is not None else clock(conn)
    sources = [record["code"] for record in records]
    fingerprint = sha([family, revision, color_weight, height_weight, sorted(sources), evidence])
    conn.execute(
        "INSERT INTO rank_methods(code,family,revision,kind,status,color_weight,height_weight,"
        "formula,evidence,record_count,fingerprint,created_by,created_at,published_at) "
        "VALUES (?,?,?, 'learned', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (code, family, revision, status, color_weight, height_weight, FORMULA,
         pack(evidence), len(sources), fingerprint, actor, now, now if published else None),
    )
    conn.executemany("INSERT INTO rank_method_sources(method,trial) VALUES (?,?)",
                     [(code, source) for source in sources])
    return fingerprint


def invalidate_for_trial(conn, trial_code, reason="trial_withdrawn"):
    """Mark every method using a withdrawn trial invalid and drop live pointers."""
    rows = conn.execute("SELECT method FROM rank_method_sources WHERE trial=?", (trial_code,)).fetchall()
    invalidated = []
    now = clock(conn)
    for row in rows:
        method_code = row["method"]
        method = conn.execute("SELECT status FROM rank_methods WHERE code=?", (method_code,)).fetchone()
        if method is not None and method["status"] != "invalid":
            conn.execute(
                "UPDATE rank_methods SET status='invalid', invalidated_at=?, invalidate_reason=? "
                "WHERE code=?", (now, reason, method_code),
            )
            invalidated.append(method_code)
    conn.execute("DELETE FROM rank_current WHERE method IN "
                 "(SELECT code FROM rank_methods WHERE status='invalid')")
    return invalidated


def _requested_codes(body):
    for key in ("trials", "records", "sources", "trial_codes", "trial_ids"):
        value = body.get(key)
        if value is not None:
            return value
    return None


def learn(conn, body, role):
    family = field(body, "family", "glaze", "glaze_family")
    from domain import stock
    stock.family(conn, family)
    requested = _requested_codes(body)
    if requested is not None and (not isinstance(requested, list) or not 1 <= len(requested) <= 64):
        raise BusinessError("Provide between one and sixty-four trial record codes", 422, code="input")
    records = active_records(conn, family, requested)
    color_weight, height_weight, evidence, conflict = fit_weights(records)
    revision = next_revision(conn, family)
    code = field(body, "method", "method_code", "method_id", "code", "rank", "ranking",
                 required=False) or f"RANK-{family}-{revision}"
    if conn.execute("SELECT 1 FROM rank_methods WHERE code=?", (code,)).fetchone():
        raise BusinessError("Ranking method code already exists", code="ranking_exists")
    fingerprint = insert_method(
        conn, code=code, family=family, revision=revision,
        color_weight=color_weight, height_weight=height_weight, evidence=evidence,
        records=records, status="draft", actor=role,
    )
    method = get_method(conn, code)
    return {"family": family, "method": code, "code": code, "status": "draft",
            "revision": revision, "color_weight": color_weight, "height_weight": height_weight,
            "formula": FORMULA, "record_count": len(records), "trials": method["sources"],
            "sources": method["sources"], "evidence": evidence, "conflicting_evidence": conflict,
            "fingerprint": fingerprint, "ranking_method": method}


def publish(conn, body, role):
    supplied_family = field(body, "family", "glaze", "glaze_family", required=False)
    from domain import stock
    code = field(body, "method", "method_code", "method_id", "code", "rank", "ranking", required=False)
    existing = None
    existing_row = None
    if code is not None:
        existing_row = conn.execute("SELECT * FROM rank_methods WHERE code=?", (code,)).fetchone()
        if existing_row is not None:
            existing = method_dict(conn, existing_row)
    family = supplied_family or (existing["family"] if existing is not None else None)
    if not family:
        raise BusinessError("Missing required family identifier", 422, code="input")
    stock.family(conn, family)

    if existing is not None:
        if existing["status"] == "published":
            return {"family": family, "method": code, "code": code, **existing,
                    "already_published": True, "using_original_rules": False}
        if existing["status"] == "invalid":
            raise BusinessError("This ranking method used a withdrawn trial record and is invalid",
                                code="ranking_invalid")
        sources = existing["sources"]
        assert_sources_active(conn, sources)
        conn.execute(
            "UPDATE rank_methods SET status='published', published_at=? WHERE code=?",
            (clock(conn), code),
        )
        supersede_current(conn, family, code)
        method = get_method(conn, code)
        return {"family": family, "method": code, "code": code, **method,
                "already_published": False, "using_original_rules": False}

    # Direct learn-and-publish from the currently active evidence.  The source
    # set is chosen inside the write transaction; the guard below is the
    # concurrency barrier against a concurrent withdrawal.
    requested = _requested_codes(body)
    if requested is not None and (not isinstance(requested, list) or not 1 <= len(requested) <= 64):
        raise BusinessError("Provide between one and sixty-four trial record codes", 422, code="input")
    records = active_records(conn, family, requested)
    if not records:
        raise BusinessError("No active trial placement evidence for this glaze family",
                            code="ranking_no_evidence")
    color_weight, height_weight, evidence, conflict = fit_weights(records)
    revision = next_revision(conn, family)
    if code is None:
        code = f"RANK-{family}-{revision}"
    if conn.execute("SELECT 1 FROM rank_methods WHERE code=?", (code,)).fetchone():
        raise BusinessError("Ranking method code already exists", code="ranking_exists")
    assert_sources_active(conn, [record["code"] for record in records])
    insert_method(
        conn, code=code, family=family, revision=revision,
        color_weight=color_weight, height_weight=height_weight, evidence=evidence,
        records=records, status="published", actor=role, published=True,
    )
    supersede_current(conn, family, code)
    method = get_method(conn, code)
    return {"family": family, "method": code, "code": code, **method,
            "already_published": False, "conflicting_evidence": conflict,
            "using_original_rules": False}


def current(conn, body, _role):
    family = field(body, "family", "glaze", "glaze_family")
    from domain import stock
    stock.family(conn, family)
    method = current_method(conn, family)
    descriptor = method or original_descriptor()
    return {"family": family, "active": method, "method": descriptor,
            "ranking": descriptor, "ranking_method": descriptor,
            "rank_method": descriptor["code"],
            "using_original_rules": method is None}


def list_methods(conn, body, _role):
    family = field(body, "family", "glaze", "glaze_family", required=False)
    if family:
        from domain import stock
        stock.family(conn, family)
        rows = conn.execute(
            "SELECT * FROM rank_methods WHERE family=? ORDER BY revision DESC, code", (family,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM rank_methods ORDER BY family, revision DESC, code").fetchall()
    current_rows = {row["family"]: row["method"] for row in conn.execute("SELECT family,method FROM rank_current")}
    methods = []
    for row in rows:
        item = method_dict(conn, row)
        item["is_current"] = current_rows.get(item["family"]) == item["code"]
        methods.append(item)
    return {"methods": methods, "rankings": methods}
