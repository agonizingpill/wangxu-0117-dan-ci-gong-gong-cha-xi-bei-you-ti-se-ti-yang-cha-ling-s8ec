-- 试摆与学排序：同张候选单内两只合格杯的 pairwise 试摆记录，
-- 按釉系从当时的色差/高度差学习的版本化排法，以及排法来源关联。
-- 撤回试摆记录会在同一事务内把引用它的排法置为 invalid 并摘除当前指针。

CREATE TABLE trial_records (
    code TEXT PRIMARY KEY,
    snapshot TEXT NOT NULL REFERENCES candidate_snapshots(code),
    family TEXT NOT NULL REFERENCES glaze_families(code),
    setting TEXT NOT NULL,
    vacancy TEXT NOT NULL,
    cup_a TEXT NOT NULL REFERENCES spare_cups(code),
    cup_b TEXT NOT NULL REFERENCES spare_cups(code),
    chosen TEXT NOT NULL,
    delta_limit REAL NOT NULL CHECK(delta_limit > 0),
    height_limit REAL NOT NULL CHECK(height_limit > 0),
    a_delta_e REAL NOT NULL,
    a_height_delta REAL NOT NULL,
    a_measurement_fingerprint TEXT NOT NULL,
    a_original_distance REAL NOT NULL,
    b_delta_e REAL NOT NULL,
    b_height_delta REAL NOT NULL,
    b_measurement_fingerprint TEXT NOT NULL,
    b_original_distance REAL NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active', 'withdrawn')),
    note TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    withdrawn_at INTEGER,
    withdraw_note TEXT NOT NULL DEFAULT '',
    CHECK(cup_a <> cup_b),
    CHECK(chosen = cup_a OR chosen = cup_b)
);

CREATE INDEX trial_records_family_state ON trial_records(family, state, created_at, code);
CREATE INDEX trial_records_snapshot ON trial_records(snapshot);

CREATE TABLE rank_methods (
    code TEXT PRIMARY KEY,
    family TEXT NOT NULL REFERENCES glaze_families(code),
    revision INTEGER NOT NULL CHECK(revision > 0),
    kind TEXT NOT NULL CHECK(kind IN ('learned')),
    status TEXT NOT NULL CHECK(status IN ('draft', 'published', 'superseded', 'invalid')),
    color_weight REAL NOT NULL,
    height_weight REAL NOT NULL,
    formula TEXT NOT NULL,
    evidence TEXT NOT NULL,
    record_count INTEGER NOT NULL CHECK(record_count >= 0),
    fingerprint TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    published_at INTEGER,
    invalidated_at INTEGER,
    invalidate_reason TEXT NOT NULL DEFAULT '',
    UNIQUE(family, revision)
);

CREATE INDEX rank_methods_family_status ON rank_methods(family, status, revision);

CREATE TABLE rank_method_sources (
    method TEXT NOT NULL REFERENCES rank_methods(code),
    trial TEXT NOT NULL REFERENCES trial_records(code),
    PRIMARY KEY(method, trial)
);

CREATE INDEX rank_method_sources_trial ON rank_method_sources(trial);

-- 每个釉系当前上线的排法指针；无行即回退原规则。
CREATE TABLE rank_current (
    family TEXT PRIMARY KEY REFERENCES glaze_families(code),
    method TEXT NOT NULL REFERENCES rank_methods(code)
);

-- 候选单冻结当时实际使用的排法（结果 JSON 本身已冻结排序结果）。
ALTER TABLE candidate_snapshots ADD COLUMN rank_method TEXT;
ALTER TABLE candidate_snapshots ADD COLUMN rank_method_detail TEXT;
