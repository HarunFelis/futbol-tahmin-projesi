-- Model özellikleri: tamamı veritabanında hesaplanır.
-- Kural: bir maçın özellikleri yalnızca O MAÇTAN ÖNCEKİ maçlardan gelir (veri sızıntısı yok).

-- 1) Her maç iki satır: ev sahibinin ve deplasmanın gözünden
CREATE VIEW team_matches AS
SELECT match_id, match_date, home_team_id AS team_id,
       home_goals AS goals_for, away_goals AS goals_against
FROM matches
UNION ALL
SELECT match_id, match_date, away_team_id, away_goals, home_goals
FROM matches;

-- 2) Form: takımın bu maçtan önceki son 5 maçı (window function)
CREATE VIEW team_form AS
SELECT match_id, team_id,
       avg(points)        OVER w AS form_points,         -- maç başı puan (0-3)
       avg(goals_for)     OVER w AS form_goals_for,
       avg(goals_against) OVER w AS form_goals_against,
       count(points)      OVER w AS form_n                -- kaç maça bakılabildi (sezon başı < 5)
FROM (
    SELECT *, CASE WHEN goals_for > goals_against THEN 3
                   WHEN goals_for = goals_against THEN 1
                   WHEN goals_for < goals_against THEN 0 END AS points  -- oynanmamışsa NULL
    FROM team_matches
) t
WINDOW w AS (PARTITION BY team_id ORDER BY match_date, match_id
             ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING);  -- "1 PRECEDING": maçın kendisi dahil değil

-- 3) Elo: her maçtan ÖNCEKİ güç puanı. Sıralı hesap gerektirdiği için PL/pgSQL fonksiyonu.
CREATE TABLE match_elo (
    match_id INT PRIMARY KEY REFERENCES matches,
    home_elo NUMERIC(7,2) NOT NULL,
    away_elo NUMERIC(7,2) NOT NULL
);

CREATE FUNCTION compute_elo(k NUMERIC DEFAULT 20, home_adv NUMERIC DEFAULT 60)
RETURNS INT LANGUAGE plpgsql AS $$
DECLARE
    m        RECORD;
    rh       NUMERIC;
    ra       NUMERIC;
    expected NUMERIC;
    score    NUMERIC;
    n        INT := 0;
BEGIN
    CREATE TEMP TABLE IF NOT EXISTS elo_now (team_id INT PRIMARY KEY, rating NUMERIC) ON COMMIT DROP;
    TRUNCATE elo_now;
    TRUNCATE match_elo;

    FOR m IN SELECT match_id, home_team_id, away_team_id, home_goals, away_goals
             FROM matches ORDER BY match_date, match_id
    LOOP
        SELECT rating INTO rh FROM elo_now WHERE team_id = m.home_team_id;
        SELECT rating INTO ra FROM elo_now WHERE team_id = m.away_team_id;
        rh := coalesce(rh, 1500);   -- yeni takım 1500 ile başlar
        ra := coalesce(ra, 1500);

        INSERT INTO match_elo VALUES (m.match_id, rh, ra);   -- maç ÖNCESİ puan

        IF m.home_goals IS NOT NULL THEN                       -- oynanmamış maç puanı değiştirmez
            expected := 1 / (1 + power(10, (ra - rh - home_adv) / 400));
            score := CASE WHEN m.home_goals > m.away_goals THEN 1
                          WHEN m.home_goals = m.away_goals THEN 0.5
                          ELSE 0 END;
            INSERT INTO elo_now VALUES
                (m.home_team_id, rh + k * (score - expected)),
                (m.away_team_id, ra - k * (score - expected))
            ON CONFLICT (team_id) DO UPDATE SET rating = EXCLUDED.rating;
        END IF;
        n := n + 1;
    END LOOP;
    RETURN n;
END $$;

-- 4) Modelin okuduğu tek yer: her maç için bir satır özellik + gerçek sonuç
CREATE VIEW match_features AS
SELECT m.match_id, m.league_id, m.season, m.stage, m.match_date,
       m.home_team_id, m.away_team_id,
       e.home_elo, e.away_elo, e.home_elo - e.away_elo AS elo_diff,
       hf.form_points AS home_form_points, hf.form_goals_for AS home_form_gf,
       hf.form_goals_against AS home_form_ga, hf.form_n AS home_form_n,
       af.form_points AS away_form_points, af.form_goals_for AS away_form_gf,
       af.form_goals_against AS away_form_ga, af.form_n AS away_form_n,
       ha.build_up_speed AS home_build_up_speed, ha.chance_creation_shooting AS home_shooting,
       ha.defence_pressure AS home_defence_pressure,
       aa.build_up_speed AS away_build_up_speed, aa.chance_creation_shooting AS away_shooting,
       aa.defence_pressure AS away_defence_pressure,
       m.result                                            -- hedef: H / D / A (oynanmamışsa NULL)
FROM matches m
JOIN match_elo e USING (match_id)
JOIN team_form hf ON hf.match_id = m.match_id AND hf.team_id = m.home_team_id
JOIN team_form af ON af.match_id = m.match_id AND af.team_id = m.away_team_id
-- FIFA nitelikleri: maç tarihinden önceki en son kayıt
LEFT JOIN LATERAL (
    SELECT * FROM team_attributes t
    WHERE t.team_id = m.home_team_id AND t.recorded_on <= m.match_date
    ORDER BY t.recorded_on DESC LIMIT 1) ha ON true
LEFT JOIN LATERAL (
    SELECT * FROM team_attributes t
    WHERE t.team_id = m.away_team_id AND t.recorded_on <= m.match_date
    ORDER BY t.recorded_on DESC LIMIT 1) aa ON true;
