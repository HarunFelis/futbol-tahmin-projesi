"""Flask backend: tahminleri, doğruluğu ve sezon simülasyonunu HTTP/JSON olarak sunar.

Veritabanıyla konuşan tek bileşen budur; panel (frontend) yalnızca bu API'yi çağırır.

Çalıştırma:  python -m api.app
Swagger:     http://localhost:5000/apidocs
"""
import psycopg
from flasgger import Swagger
from flask import Flask, jsonify, request
from psycopg.rows import dict_row

from ml import simulate as sim

app = Flask(__name__)
app.json.sort_keys = False
app.config["SWAGGER"] = {"auth": {}}  # flasgger hatası: boşken sayfaya JS'de geçersiz "None" yazıyor
Swagger(app, template={"info": {
    "title": "Futbol Maç Sonucu Tahmin API",
    "version": "1.0",
    "description": "PostgreSQL'deki tahminleri, doğruluk ölçümlerini ve 2015/16 sezon simülasyonunu sunar.",
}})


def query(sql, params=None):
    with psycopg.connect(sim.PG_DSN, row_factory=dict_row) as pg:
        return pg.execute(sql, params).fetchall()


def run(fn):
    with psycopg.connect(sim.PG_DSN) as pg:  # her işlem kendi transaction'ı: hata olursa geri alınır
        return fn(pg)


@app.errorhandler(psycopg.OperationalError)
def db_down(err):
    return jsonify(error="Veritabanına bağlanılamadı", detail=str(err).strip()), 503


# ------------------------------------------------------------------ okuma
@app.get("/api/health")
def health():
    """Servis ve veritabanı ayakta mı?
    ---
    tags: [Durum]
    responses:
      200: {description: Her şey çalışıyor}
      503: {description: Veritabanına bağlanılamadı}
    """
    query("SELECT 1")
    return jsonify(status="ok")


@app.get("/api/status")
def status():
    """Simülasyonun genel durumu: oynanan maç, doğruluklar, aktif model
    ---
    tags: [Durum]
    responses:
      200: {description: Özet bilgiler}
    """
    s = query("""SELECT count(*) FILTER (WHERE home_goals IS NOT NULL) AS played, count(*) AS total,
                        max(match_date) FILTER (WHERE home_goals IS NOT NULL)::text AS last_played_date
                 FROM matches WHERE season = %s""", (sim.SIM_SEASON,))[0]
    acc = query("""SELECT model_cumulative::float AS model, bookmaker_cumulative::float AS bookmaker
                   FROM sim_weekly_accuracy ORDER BY week DESC LIMIT 1""")
    runs = query("SELECT count(*) AS n, max(model_run_id) AS active FROM model_runs WHERE params->>'mode' = 'simulation'")[0]
    return jsonify(
        season=sim.SIM_SEASON, **s,
        accuracy=acc[0] if acc else None,
        active_model=runs["active"], retrain_count=max(runs["n"] - 1, 0),
        retrain_rule={"window": sim.RETRAIN_WINDOW, "below": sim.RETRAIN_BELOW},
    )


MATCH_SQL = """
    SELECT m.match_id, l.name AS league, m.match_date::text AS date,
           th.long_name AS home_team, ta.long_name AS away_team,
           p.prob_home::float, p.prob_draw::float, p.prob_away::float,
           p.predicted, b.predicted AS bookmaker,
           m.home_goals, m.away_goals, m.result
    FROM predictions p
    JOIN model_runs r USING (model_run_id)
    JOIN matches m USING (match_id)
    JOIN leagues l USING (league_id)
    JOIN teams th ON th.team_id = m.home_team_id
    JOIN teams ta ON ta.team_id = m.away_team_id
    LEFT JOIN predictions b ON b.match_id = m.match_id
     AND b.model_run_id = (SELECT max(model_run_id) FROM model_runs WHERE algorithm = 'baseline_bookmaker')
    WHERE r.params->>'mode' = 'simulation' AND {where}
    ORDER BY l.name, m.match_date"""

STATES = {
    "pending": "m.home_goals IS NULL",
    # son oynanan hafta = sonucu girilmiş en son tahmin grubu (aynı transaction'da yazıldılar)
    "last": """m.result IS NOT NULL AND p.created_at = (
        SELECT max(p2.created_at) FROM predictions p2 JOIN model_runs r2 USING (model_run_id)
        JOIN matches m2 USING (match_id)
        WHERE r2.params->>'mode' = 'simulation' AND m2.result IS NOT NULL)""",
}


@app.get("/api/predictions")
def predictions():
    """Haftanın tahminleri
    ---
    tags: [Tahminler]
    parameters:
      - name: state
        in: query
        type: string
        enum: [pending, last]
        default: pending
        description: "pending = tahmin edildi, sonuç bekleniyor; last = sonucu girilen son hafta"
    responses:
      200: {description: "Maç listesi: olasılıklar (H=1, D=X, A=2), model ve bahisçi tahmini, varsa sonuç"}
      400: {description: Geçersiz state}
    """
    state = request.args.get("state", "pending")
    if state not in STATES:
        return jsonify(error="state 'pending' ya da 'last' olmalı"), 400
    return jsonify(query(MATCH_SQL.format(where=STATES[state])))


@app.get("/api/accuracy/weekly")
def weekly_accuracy():
    """Hafta hafta model ve bahisçi doğruluğu (sim_weekly_accuracy view'ı)
    ---
    tags: [Doğruluk]
    responses:
      200: {description: Haftalık ve kümülatif doğruluk}
    """
    return jsonify(query("""SELECT week::text, matches, model_week::float, bookmaker_week::float,
                                   model_cumulative::float, bookmaker_cumulative::float
                            FROM sim_weekly_accuracy ORDER BY week"""))


@app.get("/api/model-runs")
def model_runs():
    """Simülasyonda eğitilen model sürümleri (model_runs tablosu)
    ---
    tags: [Modeller]
    responses:
      200: {description: Sürüm listesi ve canlı doğrulukları}
    """
    return jsonify(query("""
        SELECT r.model_run_id, r.algorithm, r.train_until::text,
               (r.params->>'train_size')::int AS train_size, r.params->>'reason' AS reason,
               l.accuracy::float AS live_accuracy, l.evaluated
        FROM model_runs r LEFT JOIN live_accuracy l USING (model_run_id)
        WHERE r.params->>'mode' = 'simulation' ORDER BY r.model_run_id"""))


# ------------------------------------------------------------------ simülasyon (yazma)
@app.post("/api/simulation/predict")
def predict():
    """Sıradaki haftanın tahminlerini üret ve veritabanına yaz
    ---
    tags: [Simülasyon]
    responses:
      200: {description: "Tahmin edilen maç sayısı; gerekirse model yeniden eğitilir"}
    """
    r = run(sim.predict_week)
    if not r:
        return jsonify(predicted=0, message="Bu haftanın tahminleri zaten hazır ya da sezon bitti.")
    return jsonify(predicted=r[1], model_run_id=r[0], retrained_reason=r[2])


@app.post("/api/simulation/play")
def play():
    """Gerçek sonuçları gir (gerekirse önce tahmin eder). weeks > 1 ise hafta hafta ilerler.
    ---
    tags: [Simülasyon]
    parameters:
      - name: weeks
        in: query
        type: integer
        default: 1
        minimum: 1
        maximum: 50
    responses:
      200: {description: Oynanan maç sayısı ve yapılan yeniden eğitimler}
      400: {description: Geçersiz weeks}
    """
    weeks = request.args.get("weeks", "1")
    if not weeks.isdigit() or not 1 <= int(weeks) <= 50:
        return jsonify(error="weeks 1 ile 50 arasında bir tam sayı olmalı"), 400

    def advance(pg):
        played, retrains = 0, []
        for _ in range(int(weeks)):
            r = sim.predict_week(pg)
            if r and r[2]:
                retrains.append({"model_run_id": r[0], "reason": r[2]})
            n = sim.play_week(pg)
            if not n:
                break
            played += n
            pg.commit()  # her hafta kalıcı olsun
        return played, retrains

    played, retrains = run(advance)
    return jsonify(played=played, retrains=retrains, season_over=played == 0)


@app.post("/api/simulation/reset")
def reset():
    """Sezonu başa sar: 2015/16 sonuçlarını gizle, simülasyon modellerini sil
    ---
    tags: [Simülasyon]
    responses:
      200: {description: Sıfırlandı}
    """
    run(sim.reset)
    return jsonify(message=f"{sim.SIM_SEASON} sezonu başa sarıldı.")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
