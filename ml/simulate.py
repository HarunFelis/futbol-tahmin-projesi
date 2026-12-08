"""2015/16 sezonunu canlıymış gibi hafta hafta oynatır.

Döngü (her hafta):
  1. Gerekirse modeli yeniden eğit (son 100 tahminde doğruluk eşiğin altına düştüyse)
  2. Haftanın maçlarını match_features'tan çek, tahmin et, predictions'a yaz
  3. Gerçek sonuçları result_feed'den matches'a yaz, Elo'yu yeniden hesapla
     -> live_accuracy / sim_weekly_accuracy view'ları kendiliğinden güncellenir

Önce ml/train.py çalışmış olmalı (bahisçi kıyası oradan gelir).
Kullanım:  python -m ml.simulate reset | week | season
"""
import json
import sys
from pathlib import Path

import joblib
import numpy as np
import psycopg
from sklearn.base import clone

from ml.train import CLASSES, FEATURES, MODELS, PG_DSN, load, proba_hda

SIM_SEASON = "2015/2016"
ALGO = "random_forest"
RETRAIN_WINDOW = 100   # yeniden eğitim kararı için bakılan son tahmin sayısı
RETRAIN_BELOW = 0.47   # bu doğruluğun altı -> yeniden eğit
MODEL_DIR = Path(__file__).resolve().parent.parent / "models"
IS_SIM = "r.params->>'mode' = 'simulation'"


def reset(pg):
    """Sezonu başa sar: 2015/16 sonuçlarını gizle, simülasyon modellerini sil."""
    # Önce daha önce gizlenmiş sonuçları geri koy, böylece reset tekrar tekrar çalıştırılabilir
    pg.execute("""UPDATE matches m SET home_goals = f.home_goals, away_goals = f.away_goals
                  FROM result_feed f WHERE f.match_id = m.match_id""")
    pg.execute(f"""DELETE FROM predictions p USING model_runs r
                   WHERE p.model_run_id = r.model_run_id AND {IS_SIM}""")
    pg.execute("DELETE FROM model_runs r WHERE " + IS_SIM)
    pg.execute("TRUNCATE result_feed")
    pg.execute("""INSERT INTO result_feed SELECT match_id, home_goals, away_goals
                  FROM matches WHERE season = %s""", (SIM_SEASON,))
    pg.execute("UPDATE matches SET home_goals = NULL, away_goals = NULL WHERE season = %s", (SIM_SEASON,))
    pg.execute("SELECT compute_elo()")
    for f in MODEL_DIR.glob("run_*.joblib"):
        f.unlink()


def pending(pg):
    """Tahmini yapılmış ama sonucu henüz girilmemiş maçlar."""
    return [r[0] for r in pg.execute(f"""
        SELECT p.match_id FROM predictions p JOIN model_runs r USING (model_run_id)
        JOIN matches m USING (match_id) WHERE {IS_SIM} AND m.home_goals IS NULL""")]


def _next_week(pg):
    return [r[0] for r in pg.execute("""
        SELECT match_id FROM matches
        WHERE season = %(s)s AND home_goals IS NULL
          AND match_date < (SELECT min(match_date) FROM matches
                            WHERE season = %(s)s AND home_goals IS NULL) + 7""", {"s": SIM_SEASON})]


def active_run(pg):
    return pg.execute("SELECT max(model_run_id) FROM model_runs r WHERE " + IS_SIM).fetchone()[0]


def _recent_accuracy(pg, run_id):
    return pg.execute("""
        SELECT count(*), avg((predicted = result)::int) FROM (
            SELECT p.predicted, m.result FROM predictions p JOIN matches m USING (match_id)
            WHERE p.model_run_id = %s AND m.result IS NOT NULL
            ORDER BY m.match_date DESC, m.match_id DESC LIMIT %s) t""",
        (run_id, RETRAIN_WINDOW)).fetchone()


def _train(pg, reason):
    """Şu ana kadar oynanmış bütün maçlarla eğit (veri yine veritabanından)."""
    _, _, dates, X, _, y = load(pg)
    model = clone(MODELS[ALGO]).fit(X, y)
    run_id = pg.execute(
        "INSERT INTO model_runs (algorithm, params, train_until) VALUES (%s, %s, %s) RETURNING model_run_id",
        (ALGO, json.dumps({"mode": "simulation", "reason": reason, "train_size": len(y)}),
         dates.max())).fetchone()[0]
    MODEL_DIR.mkdir(exist_ok=True)
    joblib.dump(model, MODEL_DIR / f"run_{run_id}.joblib")
    return run_id


def predict_week(pg):
    """Sıradaki haftayı tahmin et. Döner: (run_id, maç sayısı, yeniden eğitim nedeni) ya da None."""
    week = [] if pending(pg) else _next_week(pg)
    if not week:
        return None  # ya bu hafta zaten tahmin edildi ya da sezon bitti

    run_id, reason = active_run(pg), None
    if run_id is None:
        reason = "sezon başı"
    elif not (MODEL_DIR / f"run_{run_id}.joblib").exists():
        reason = "model dosyası bulunamadı"  # örn. model yerelde eğitildi, API Docker'da çalışıyor
    else:
        n, acc = _recent_accuracy(pg, run_id)
        if n >= RETRAIN_WINDOW and acc < RETRAIN_BELOW:
            reason = f"son {n} tahminde doğruluk {acc:.3f} < {RETRAIN_BELOW}"
    if reason:
        run_id = _train(pg, reason)

    model = joblib.load(MODEL_DIR / f"run_{run_id}.joblib")
    rows = pg.execute(f"SELECT match_id, {', '.join(FEATURES)} FROM match_features WHERE match_id = ANY(%s)",
                      (week,)).fetchall()
    X = np.array([[np.nan if v is None else float(v) for v in r[1:]] for r in rows])
    probs = proba_hda(model, X)
    with pg.cursor() as cur:
        cur.executemany(
            """INSERT INTO predictions (match_id, model_run_id, prob_home, prob_draw, prob_away, predicted)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            [(r[0], run_id, *(round(float(x), 4) for x in p), CLASSES[int(np.argmax(p))])
             for r, p in zip(rows, probs)])
    return run_id, len(rows), reason


def play_week(pg):
    """Tahmin edilen haftanın gerçek sonuçlarını gir. Döner: oynanan maç sayısı."""
    ids = pending(pg)
    if not ids and predict_week(pg):
        ids = pending(pg)
    if not ids:
        return 0
    pg.execute("""UPDATE matches m SET home_goals = f.home_goals, away_goals = f.away_goals
                  FROM result_feed f WHERE f.match_id = m.match_id AND m.match_id = ANY(%s)""", (ids,))
    pg.execute("SELECT compute_elo()")  # yeni sonuçlarla Elo güncellenir, sonraki haftanın özellikleri değişir
    return len(ids)


def main(cmd):
    with psycopg.connect(PG_DSN) as pg:
        if cmd == "reset":
            reset(pg)
            print(f"{SIM_SEASON} sezonu başa sarıldı.")
            return
        if not pg.execute("SELECT 1 FROM model_runs WHERE algorithm = 'baseline_bookmaker'").fetchone():
            sys.exit("Bahisçi kıyası bulunamadı: önce python ml/train.py çalıştırın.")
        while True:
            pred = predict_week(pg)
            played = play_week(pg)
            if not played:
                print("Sezon bitti.")
                break
            if pred and pred[2]:
                print(f"  -> model yeniden eğitildi (run {pred[0]}): {pred[2]}")
            last = pg.execute("SELECT week, matches, model_cumulative, bookmaker_cumulative "
                              "FROM sim_weekly_accuracy ORDER BY week DESC LIMIT 1").fetchone()
            if last:  # sezonun ilk günlerinde oranlı maç olmayabilir
                print(f"{played:3} maç oynandı | hafta {last[0]} | kümülatif doğruluk model {last[2]}  bahisçi {last[3]}")
            else:
                print(f"{played:3} maç oynandı (bahis oranı olan maç yok)")
            pg.commit()
            if cmd == "week":
                break


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "week")
