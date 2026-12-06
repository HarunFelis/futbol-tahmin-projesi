"""Maç sonucu modeli: veriyi PostgreSQL'den çeker, eğitir, test eder ve sonuçları
model_runs + predictions tablolarına geri yazar.

Eğitim: 2008/09 - 2014/15 sezonları.  Test: 2015/16 sezonu (bahis oranı olan maçlar,
böylece modeller ve bahisçi aynı maçlar üzerinde karşılaştırılır).

Kullanım:  python ml/train.py
"""
import json
import os
import time

import numpy as np
import psycopg
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix, precision_recall_fscore_support
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

PG_DSN = os.getenv("PG_DSN", "postgresql://futbol:futbol@localhost:5432/futbol")
TEST_SEASON = "2015/2016"
CLASSES = ["H", "D", "A"]  # ev sahibi / beraberlik / deplasman
FEATURES = [
    "home_elo", "away_elo", "elo_diff",
    "home_form_points", "home_form_gf", "home_form_ga",
    "away_form_points", "away_form_gf", "away_form_ga",
    "home_build_up_speed", "home_shooting", "home_defence_pressure",
    "away_build_up_speed", "away_shooting", "away_defence_pressure",
]

# Ön işleme pipeline'ın içinde: eksik değer -> medyan, ölçekleme (LR için gerekli)
MODELS = {
    "logistic_regression": make_pipeline(
        SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(max_iter=1000)),
    "random_forest": make_pipeline(
        SimpleImputer(strategy="median"),
        RandomForestClassifier(n_estimators=300, min_samples_leaf=20, random_state=42, n_jobs=-1)),
    # HistGradientBoosting eksik değerleri kendisi işler, doldurmaya gerek yok
    "gradient_boosting": HistGradientBoostingClassifier(
        max_iter=200, learning_rate=0.05, random_state=42),
}


def load(pg):
    t0 = time.perf_counter()
    rows = pg.execute(f"""
        SELECT f.match_id, f.season, f.match_date, {", ".join("f." + c for c in FEATURES)},
               o.b365_home, o.b365_draw, o.b365_away, f.result
        FROM match_features f
        LEFT JOIN odds o USING (match_id)
        WHERE f.result IS NOT NULL
        ORDER BY f.match_date, f.match_id""").fetchall()
    print(f"Veritabanından {len(rows)} maç çekildi ({time.perf_counter() - t0:.2f} sn)")
    ids = np.array([r[0] for r in rows])
    season = np.array([r[1] for r in rows])
    dates = np.array([r[2] for r in rows])
    X = np.array([[np.nan if v is None else float(v) for v in r[3:3 + len(FEATURES)]] for r in rows])
    odds = np.array([[np.nan if v is None else float(v) for v in r[-4:-1]] for r in rows])
    y = np.array([r[-1] for r in rows])
    return ids, season, dates, X, odds, y


def proba_hda(model, X):
    """Olasılıkları her zaman H, D, A sırasına koy (sklearn alfabetik sıralar)."""
    p = model.predict_proba(X)
    return p[:, [list(model.classes_).index(c) for c in CLASSES]]


def metrics(y_true, y_pred):
    p, r, f, _ = precision_recall_fscore_support(y_true, y_pred, average="macro", zero_division=0)
    return {"accuracy": accuracy_score(y_true, y_pred), "precision_macro": p,
            "recall_macro": r, "f1_macro": f}


def save_run(pg, algorithm, params, train_until, m, match_ids, probs):
    run_id = pg.execute(
        """INSERT INTO model_runs (algorithm, params, train_until, accuracy, precision_macro,
                                   recall_macro, f1_macro)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING model_run_id""",
        (algorithm, json.dumps(params), train_until, *(round(m[k], 4) for k in
         ("accuracy", "precision_macro", "recall_macro", "f1_macro")))).fetchone()[0]
    with pg.cursor() as cur:
        cur.executemany(
            """INSERT INTO predictions (match_id, model_run_id, prob_home, prob_draw, prob_away, predicted)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            [(int(mid), run_id, *(round(float(x), 4) for x in p), CLASSES[int(np.argmax(p))])
             for mid, p in zip(match_ids, probs)])
    return run_id


def main():
    with psycopg.connect(PG_DSN) as pg:
        ids, season, dates, X, odds, y = load(pg)

        train = season < TEST_SEASON                     # sezon adları kronolojik sıralanır
        test = (season == TEST_SEASON) & ~np.isnan(odds).any(axis=1)
        assert dates[train].max() < dates[test].min(), "Test verisi eğitimden önce olamaz"
        train_until = dates[train].max()
        print(f"Eğitim: {train.sum()} maç (<= {train_until})   Test: {test.sum()} maç ({TEST_SEASON})\n")

        results = {}

        # Kıyas 1: hep "ev sahibi kazanır" de
        freq = np.array([(y[train] == c).mean() for c in CLASSES])
        results["baseline_always_home"] = ({"baseline": True}, np.tile(freq, (test.sum(), 1)))

        # Kıyas 2: bahisçi. Oranları olasılığa çevir (1/oran), kâr payını atmak için normalize et
        implied = 1 / odds[test]
        results["baseline_bookmaker"] = ({"baseline": True, "source": "Bet365"},
                                         implied / implied.sum(axis=1, keepdims=True))

        for name, model in MODELS.items():
            t0 = time.perf_counter()
            model.fit(X[train], y[train])
            print(f"{name:20} eğitildi ({time.perf_counter() - t0:.1f} sn)")
            est = model[-1] if hasattr(model, "steps") else model
            params = {k: v for k, v in est.get_params().items()
                      if isinstance(v, (int, float, str, bool)) or v is None}
            results[name] = (params, proba_hda(model, X[test]))

        print(f"\n{'Model':22}{'Accuracy':>10}{'Precision':>11}{'Recall':>9}{'F1':>8}   run_id")
        best = None
        for name, (params, probs) in results.items():
            assert np.allclose(probs.sum(axis=1), 1, atol=1e-6)
            pred = np.array(CLASSES)[probs.argmax(axis=1)]
            m = metrics(y[test], pred)
            run_id = save_run(pg, name, params, train_until, m, ids[test], probs)
            print(f"{name:22}{m['accuracy']:>10.4f}{m['precision_macro']:>11.4f}"
                  f"{m['recall_macro']:>9.4f}{m['f1_macro']:>8.4f}   {run_id}")
            if not params.get("baseline") and (best is None or m["accuracy"] > best[1]):
                best = (name, m["accuracy"], pred)

        name, _, pred = best
        cm = confusion_matrix(y[test], pred, labels=CLASSES)
        print(f"\nEn iyi model: {name} — confusion matrix (satır: gerçek, sütun: tahmin)")
        print("      " + "".join(f"{c:>6}" for c in CLASSES))
        for c, row in zip(CLASSES, cm):
            print(f"{c:>6}" + "".join(f"{v:>6}" for v in row))


if __name__ == "__main__":
    main()
