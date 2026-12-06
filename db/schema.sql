-- Futbol maç sonucu tahmini: PostgreSQL şeması (3NF)

CREATE TABLE leagues (
    league_id  INT PRIMARY KEY,
    name       TEXT NOT NULL,
    country    TEXT NOT NULL
);

CREATE TABLE teams (
    team_id    INT PRIMARY KEY,          -- Kaggle'daki team_api_id
    long_name  TEXT NOT NULL,
    short_name TEXT
);

CREATE TABLE matches (
    match_id      INT PRIMARY KEY,       -- Kaggle'daki match_api_id
    league_id     INT NOT NULL REFERENCES leagues,
    season        TEXT NOT NULL,         -- örn. '2015/2016'
    stage         SMALLINT NOT NULL,     -- hafta
    match_date    DATE NOT NULL,
    home_team_id  INT NOT NULL REFERENCES teams,
    away_team_id  INT NOT NULL REFERENCES teams,
    home_goals    SMALLINT,              -- NULL = maç henüz oynanmadı (sezon simülasyonu)
    away_goals    SMALLINT,
    result        CHAR(1) GENERATED ALWAYS AS (
        CASE WHEN home_goals IS NULL OR away_goals IS NULL THEN NULL
             WHEN home_goals > away_goals THEN 'H'
             WHEN home_goals < away_goals THEN 'A'
             ELSE 'D' END) STORED
);
-- Form/Elo hesaplayan window function'lar takım + tarih üzerinden çalışır
CREATE INDEX ix_matches_home ON matches (home_team_id, match_date);
CREATE INDEX ix_matches_away ON matches (away_team_id, match_date);
CREATE INDEX ix_matches_league_season ON matches (league_id, season, stage);

-- Oranlar her maçta yok, bu yüzden ayrı tablo (NULL dolu kolonlar yerine)
CREATE TABLE odds (
    match_id   INT PRIMARY KEY REFERENCES matches,
    b365_home  NUMERIC(6,2),
    b365_draw  NUMERIC(6,2),
    b365_away  NUMERIC(6,2)
);

-- FIFA takım nitelikleri, yılda bir kez kaydedilmiş
CREATE TABLE team_attributes (
    team_id                  INT NOT NULL REFERENCES teams,
    recorded_on              DATE NOT NULL,
    build_up_speed           SMALLINT,
    build_up_dribbling       SMALLINT,
    build_up_passing         SMALLINT,
    chance_creation_passing  SMALLINT,
    chance_creation_crossing SMALLINT,
    chance_creation_shooting SMALLINT,
    defence_pressure         SMALLINT,
    defence_aggression       SMALLINT,
    defence_team_width       SMALLINT,
    PRIMARY KEY (team_id, recorded_on)
);

-- Model sürümleri: her eğitim bir satır
CREATE TABLE model_runs (
    model_run_id    SERIAL PRIMARY KEY,
    algorithm       TEXT NOT NULL,
    params          JSONB,
    train_until     DATE NOT NULL,       -- bu tarihe kadarki maçlarla eğitildi
    accuracy        NUMERIC(5,4),
    precision_macro NUMERIC(5,4),
    recall_macro    NUMERIC(5,4),
    f1_macro        NUMERIC(5,4),
    trained_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Modelin veritabanına geri yazdığı tahminler
CREATE TABLE predictions (
    prediction_id SERIAL PRIMARY KEY,
    match_id      INT NOT NULL REFERENCES matches,
    model_run_id  INT NOT NULL REFERENCES model_runs,
    prob_home     NUMERIC(5,4) NOT NULL,
    prob_draw     NUMERIC(5,4) NOT NULL,
    prob_away     NUMERIC(5,4) NOT NULL,
    predicted     CHAR(1) NOT NULL CHECK (predicted IN ('H','D','A')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (match_id, model_run_id)
);

-- Döngünün kapandığı yer: gerçek sonuç girildikçe canlı doğruluk güncellenir
CREATE VIEW live_accuracy AS
SELECT p.model_run_id,
       count(*)                                         AS evaluated,
       avg((p.predicted = m.result)::int)::numeric(5,4) AS accuracy
FROM predictions p
JOIN matches m USING (match_id)
WHERE m.result IS NOT NULL
GROUP BY p.model_run_id;
