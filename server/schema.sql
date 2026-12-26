CREATE TABLE IF NOT EXISTS sensor_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    temperature REAL,
    humidity REAL,
    co2_ppm REAL,
    voc_index REAL,
    light_lux REAL,
    max_lux REAL
);

CREATE TABLE IF NOT EXISTS csi_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    breathing_rate REAL,
    movement_power REAL,
    node_id TEXT,
    signal_quality REAL
);

CREATE TABLE IF NOT EXISTS radar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    event_type TEXT,
    presence INTEGER,
    still_distance REAL,
    moving_distance REAL,
    pi_timestamp REAL
);

CREATE TABLE IF NOT EXISTS audio_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    tier TEXT,
    duration_seconds REAL,
    file_path TEXT,
    pi_timestamp REAL
);

CREATE TABLE IF NOT EXISTS sleep_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bed_entry TEXT NOT NULL,
    bed_exit TEXT,
    duration_hours REAL,
    status TEXT DEFAULT 'COMPLETE',
    created_at REAL
);

CREATE TABLE IF NOT EXISTS morning_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    session_id INTEGER REFERENCES sleep_sessions(id),
    recovery INTEGER,
    energy INTEGER,
    clarity INTEGER,
    mood INTEGER,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS evening_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER REFERENCES sleep_sessions(id),
    timestamp TEXT NOT NULL,
    date TEXT NOT NULL,
    caffeine_last_dose TEXT,
    exercise INTEGER,
    exercise_intensity INTEGER,
    screen_off_time TEXT,
    stress INTEGER,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS feature_trends (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    computed_at TEXT NOT NULL,
    session_id INTEGER REFERENCES sleep_sessions(id),
    feature_name TEXT NOT NULL,
    slope_7 REAL,
    slope_14 REAL,
    mean_7 REAL,
    z_score REAL,
    shap_direction TEXT,
    is_persistent INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS personal_thresholds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    computed_at TEXT NOT NULL,
    nights_used INTEGER NOT NULL,
    movement_low REAL NOT NULL,
    movement_high REAL NOT NULL,
    breathing_low REAL NOT NULL,
    breathing_high REAL NOT NULL,
    breathing_mean REAL NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS recovery_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER REFERENCES sleep_sessions(id),
    timestamp TEXT NOT NULL,
    architecture_score REAL,
    continuity_score REAL,
    breathing_score REAL,
    environment_score REAL,
    total_score REAL,
    low_confidence_pct REAL
);

CREATE TABLE IF NOT EXISTS shap_values (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER REFERENCES sleep_sessions(id),
    timestamp TEXT NOT NULL,
    feature_name TEXT,   -- the sentence shown to the user
    shap_value REAL,     -- points gained (+) or lost (-) against a good night
    feature_key TEXT
);

-- 20 Hz per node; what the columns mean is in pipeline/csi_signal.py
CREATE TABLE IF NOT EXISTS csi_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    node_id TEXT NOT NULL,
    level REAL NOT NULL,
    shape1 REAL NOT NULL,
    shape2 REAL NOT NULL,
    shape3 REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS service_heartbeats (
    service_name TEXT PRIMARY KEY,
    last_heartbeat REAL,
    status TEXT
);

CREATE TABLE IF NOT EXISTS daemon_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL DEFAULT 'IDLE',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sleep_stages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    INTEGER NOT NULL,
    window_start  REAL NOT NULL,
    window_end    REAL NOT NULL,
    stage         TEXT NOT NULL,
    probable_rem  INTEGER DEFAULT 0,
    heuristic_stage TEXT NOT NULL,
    ml_stage      TEXT,
    ml_confidence REAL,
    source        TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sleep_sessions(id)
);

CREATE TABLE IF NOT EXISTS daemon_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    daemon_name TEXT NOT NULL,
    date TEXT NOT NULL,
    failure_count INTEGER NOT NULL DEFAULT 0,
    last_notified_at TEXT,
    UNIQUE(daemon_name, date)
);

CREATE TABLE IF NOT EXISTS night_features (
    session_id    INTEGER PRIMARY KEY REFERENCES sleep_sessions(id),
    computed_at   TEXT NOT NULL,
    features_json TEXT NOT NULL
);

-- Every nightly query filters on a time range, and the raw tables grow by
-- hundreds of thousands of rows a night.
CREATE INDEX IF NOT EXISTS idx_sensor_readings_ts ON sensor_readings(timestamp);
CREATE INDEX IF NOT EXISTS idx_csi_readings_ts    ON csi_readings(timestamp);
CREATE INDEX IF NOT EXISTS idx_csi_signals_ts     ON csi_signals(timestamp);
CREATE INDEX IF NOT EXISTS idx_radar_events_ts    ON radar_events(timestamp);
CREATE INDEX IF NOT EXISTS idx_audio_chunks_ts    ON audio_chunks(timestamp);
CREATE INDEX IF NOT EXISTS idx_sleep_sessions_ts  ON sleep_sessions(bed_entry);
CREATE INDEX IF NOT EXISTS idx_sleep_stages_sess  ON sleep_stages(session_id);
CREATE INDEX IF NOT EXISTS idx_scores_sess        ON recovery_scores(session_id);
CREATE INDEX IF NOT EXISTS idx_shap_sess          ON shap_values(session_id);
CREATE INDEX IF NOT EXISTS idx_trends_sess        ON feature_trends(session_id);
CREATE INDEX IF NOT EXISTS idx_morning_log_sess   ON morning_log(session_id);
CREATE INDEX IF NOT EXISTS idx_evening_log_date   ON evening_log(date);

-- Re-running the pipeline used to append a second score for the same night.
-- Readers go through this view so old duplicates never surface.
CREATE VIEW IF NOT EXISTS latest_scores AS
    SELECT * FROM recovery_scores
    WHERE id IN (SELECT MAX(id) FROM recovery_scores GROUP BY session_id);
