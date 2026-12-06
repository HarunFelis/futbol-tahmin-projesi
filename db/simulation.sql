-- Sezon simülasyonu: 2015/16 sonuçları "henüz gelmemiş" gibi bu tabloda saklanır,
-- her hafta oynandıkça matches tablosuna geri yazılır.
CREATE TABLE result_feed (
    match_id   INT PRIMARY KEY REFERENCES matches,
    home_goals SMALLINT NOT NULL,
    away_goals SMALLINT NOT NULL
);

-- Panelin grafiği: hafta hafta model ve bahisçi doğruluğu (aynı maçlar üzerinde)
CREATE VIEW sim_weekly_accuracy AS
WITH w AS (
    SELECT date_trunc('week', m.match_date)::date AS week,
           (p.predicted = m.result)::int AS model_ok,
           (b.predicted = m.result)::int AS bookmaker_ok
    FROM predictions p
    JOIN model_runs r USING (model_run_id)
    JOIN matches m USING (match_id)
    JOIN predictions b ON b.match_id = m.match_id
     AND b.model_run_id = (SELECT max(model_run_id) FROM model_runs
                           WHERE algorithm = 'baseline_bookmaker')
    WHERE r.params->>'mode' = 'simulation' AND m.result IS NOT NULL
)
SELECT week,
       count(*)                          AS matches,
       avg(model_ok)::numeric(5,4)       AS model_week,
       avg(bookmaker_ok)::numeric(5,4)   AS bookmaker_week,
       (sum(sum(model_ok))     OVER (ORDER BY week) / sum(count(*)) OVER (ORDER BY week))::numeric(5,4)
                                         AS model_cumulative,
       (sum(sum(bookmaker_ok)) OVER (ORDER BY week) / sum(count(*)) OVER (ORDER BY week))::numeric(5,4)
                                         AS bookmaker_cumulative
FROM w
GROUP BY week;
