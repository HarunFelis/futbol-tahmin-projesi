"""PostgreSQL (ilişkisel) ve MongoDB (doküman) karşılaştırması.

Aynı veri iki yapıda tutulur, aynı model özellikleri iki yoldan üretilir:
  - PostgreSQL: compute_elo() PL/pgSQL + match_features view'ı (window function, LATERAL join)
  - MongoDB:    Elo uygulamada (Python) + aggregation pipeline ($setWindowFields, $lookup)
Sonra özelliklerin birebir aynı olduğu doğrulanır, süreler/boyutlar ölçülür ve aynı model
iki kaynaktan gelen veriyle eğitilip sonuçları karşılaştırılır.

Kullanım:  python -m ml.compare_mongo     (sezon simülasyonu bitmiş olmalı)
Çıktı:     docs/mongo_vs_postgres.md
"""
import os
import statistics
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import psycopg
from pymongo import ASCENDING, MongoClient, UpdateOne
from sklearn.base import clone

from ml.train import CLASSES, FEATURES, MODELS, PG_DSN, TEST_SEASON, load, metrics, proba_hda

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
REPEAT = 3  # her ölçüm 3 kez, medyan alınır
K, HOME_ADV = 20, 60
ATTRS = ["build_up_speed", "chance_creation_shooting", "defence_pressure"]
OUT = Path(__file__).resolve().parent.parent / "docs" / "mongo_vs_postgres.md"


def timed(fn):
    times, result = [], None
    for _ in range(REPEAT):
        t0 = time.perf_counter()
        result = fn()
        times.append(time.perf_counter() - t0)
    return result, statistics.median(times)


def dt(d):
    return datetime(d.year, d.month, d.day)  # BSON yalnızca datetime saklar


# ---------------------------------------------------------------- 1) PostgreSQL -> MongoDB
def copy_to_mongo(pg, db):
    """Veriyi doküman yapısına çevirerek MongoDB'ye yazar (CSV yok, doğrudan DB'den DB'ye)."""
    db.matches.drop()
    db.teams.drop()

    # teams: FIFA nitelikleri takım dokümanının içine gömülü dizi (1'e az ilişki, hep birlikte okunur)
    attrs = {}
    for team_id, d, *vals in pg.execute(
            f"SELECT team_id, recorded_on, {', '.join(ATTRS)} FROM team_attributes ORDER BY team_id, recorded_on"):
        attrs.setdefault(team_id, []).append({"date": dt(d), **dict(zip(ATTRS, vals))})
    db.teams.insert_many([
        {"_id": tid, "long_name": ln, "short_name": sn, "attributes": attrs.get(tid, [])}
        for tid, ln, sn in pg.execute("SELECT team_id, long_name, short_name FROM teams")])

    # matches: lig, takım adları ve oranlar maç dokümanına gömülü (join gerekmez)
    docs = []
    for r in pg.execute("""
            SELECT m.match_id, m.season, m.stage, m.match_date, l.league_id, l.name, l.country,
                   m.home_team_id, th.long_name, m.away_team_id, ta.long_name, m.home_goals, m.away_goals,
                   o.b365_home, o.b365_draw, o.b365_away
            FROM matches m JOIN leagues l USING (league_id)
            JOIN teams th ON th.team_id = m.home_team_id JOIN teams ta ON ta.team_id = m.away_team_id
            LEFT JOIN odds o USING (match_id)"""):
        doc = {"_id": r[0], "season": r[1], "stage": r[2], "date": dt(r[3]),
               "league": {"id": r[4], "name": r[5], "country": r[6]},
               "home": {"team_id": r[7], "name": r[8]}, "away": {"team_id": r[9], "name": r[10]},
               "home_goals": r[11], "away_goals": r[12]}
        if r[13] is not None:
            doc["odds"] = {"b365": {"home": float(r[13]), "draw": float(r[14]), "away": float(r[15])}}
        docs.append(doc)
    db.matches.insert_many(docs)
    db.matches.create_index([("date", ASCENDING), ("_id", ASCENDING)])  # Elo sırası ve window sıralaması


# ---------------------------------------------------------------- 2) Elo
def pg_elo(pg):
    pg.execute("SELECT compute_elo()")
    pg.commit()


def mongo_elo(db):
    """MongoDB'de PL/pgSQL benzeri sıralı hesap yok: maçlar uygulamaya çekilir, sonuç geri yazılır."""
    rating, ops = {}, []
    for m in db.matches.find({}, {"home.team_id": 1, "away.team_id": 1, "home_goals": 1, "away_goals": 1},
                             sort=[("date", 1), ("_id", 1)]):
        h, a = m["home"]["team_id"], m["away"]["team_id"]
        rh, ra = rating.get(h, 1500.0), rating.get(a, 1500.0)
        ops.append(UpdateOne({"_id": m["_id"]}, {"$set": {"elo": {"home": rh, "away": ra}}}))
        if m["home_goals"] is not None:
            exp = 1 / (1 + 10 ** ((ra - rh - HOME_ADV) / 400))
            score = 1 if m["home_goals"] > m["away_goals"] else 0.5 if m["home_goals"] == m["away_goals"] else 0
            rating[h], rating[a] = rh + K * (score - exp), ra - K * (score - exp)
    db.matches.bulk_write(ops, ordered=False)


# ---------------------------------------------------------------- 3) Özellik çıkarma
def pg_features(pg):
    return pg.execute(f"SELECT match_id, {', '.join(FEATURES)} FROM match_features").fetchall()


WINDOW = {"documents": [-5, -1]}  # SQL'deki ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
PIPELINE = [
    # Her maçı iki satıra aç: ev sahibi ve deplasman gözünden (SQL'deki team_matches view'ı)
    {"$project": {"date": 1, "elo": 1, "rows": [
        {"side": "home", "team": "$home.team_id", "gf": "$home_goals", "ga": "$away_goals"},
        {"side": "away", "team": "$away.team_id", "gf": "$away_goals", "ga": "$home_goals"}]}},
    {"$unwind": "$rows"},
    {"$project": {"date": 1, "elo": 1, "side": "$rows.side", "team": "$rows.team",
                  "gf": "$rows.gf", "ga": "$rows.ga",
                  "points": {"$switch": {"branches": [
                      {"case": {"$eq": ["$rows.gf", None]}, "then": None},
                      {"case": {"$gt": ["$rows.gf", "$rows.ga"]}, "then": 3},
                      {"case": {"$eq": ["$rows.gf", "$rows.ga"]}, "then": 1}], "default": 0}}}},
    # Form: takımın önceki 5 maçı (SQL'deki window function)
    {"$setWindowFields": {"partitionBy": "$team", "sortBy": {"date": 1, "_id": 1}, "output": {
        "form_points": {"$avg": "$points", "window": WINDOW},
        "form_gf": {"$avg": "$gf", "window": WINDOW},
        "form_ga": {"$avg": "$ga", "window": WINDOW}}}},
    # FIFA nitelikleri: takım dokümanındaki gömülü diziden maç tarihinden önceki son kayıt
    {"$lookup": {"from": "teams", "localField": "team", "foreignField": "_id", "as": "t"}},
    {"$set": {"attr": {"$last": {"$filter": {"input": {"$first": "$t.attributes"},
                                             "cond": {"$lte": ["$$this.date", "$date"]}}}}}},
    # Tekrar maç başına tek satır
    {"$group": {"_id": "$_id", "elo": {"$first": "$elo"}, **{
        f"{side}_{name}": {"$max": {"$cond": [{"$eq": ["$side", side]}, expr, None]}}
        for side in ("home", "away")
        for name, expr in [("form_points", "$form_points"), ("form_gf", "$form_gf"), ("form_ga", "$form_ga"),
                           ("build_up_speed", "$attr.build_up_speed"),
                           ("shooting", "$attr.chance_creation_shooting"),
                           ("defence_pressure", "$attr.defence_pressure")]}}},
]


def mongo_features(db):
    rows = []
    for d in db.matches.aggregate(PIPELINE, allowDiskUse=True):
        e = d.pop("elo")  # $group alan adları FEATURES ile aynı, sadece Elo ayrı
        d.update(home_elo=e["home"], away_elo=e["away"], elo_diff=e["home"] - e["away"])
        rows.append((d["_id"], *(d[c] for c in FEATURES)))
    return rows


# ---------------------------------------------------------------- 4) Boyut
def pg_size(pg):
    return pg.execute("""SELECT sum(pg_total_relation_size(t)) FROM unnest(
        ARRAY['leagues','teams','matches','odds','team_attributes','match_elo']::regclass[]) t""").fetchone()[0]


def mongo_size(db):
    return sum(db.command("collStats", c)["totalSize"] for c in ("matches", "teams"))


def to_matrix(rows, ids):
    by_id = {r[0]: r[1:] for r in rows}
    return np.array([[np.nan if v is None else float(v) for v in by_id[i]] for i in ids])


def main():
    mongo = MongoClient(MONGO_URI)
    db = mongo.futbol
    with psycopg.connect(PG_DSN) as pg:
        if pg.execute("SELECT count(*) FROM matches WHERE home_goals IS NULL").fetchone()[0]:
            raise SystemExit("Önce sezon simülasyonunu bitirin: python -m ml.simulate season")

        _, t_copy = timed(lambda: copy_to_mongo(pg, db))
        print(f"MongoDB'ye kopyalandı ({t_copy:.2f} sn)")
        _, t_pg_elo = timed(lambda: pg_elo(pg))
        _, t_mg_elo = timed(lambda: mongo_elo(db))
        pg_rows, t_pg_feat = timed(lambda: pg_features(pg))
        mg_rows, t_mg_feat = timed(lambda: mongo_features(db))
        print("Elo ve özellikler iki tarafta da üretildi")

        ids, season, dates, _, odds, y = load(pg)
        X_pg, X_mg = to_matrix(pg_rows, ids), to_matrix(mg_rows, ids)

        # Öz-kontrol: iki yoldan gelen özellikler aynı olmalı (Elo'da NUMERIC(7,2) yuvarlaması kadar fark)
        assert len(pg_rows) == len(mg_rows) == len(ids)
        assert (np.isnan(X_pg) == np.isnan(X_mg)).all(), "Eksik değerler farklı"
        diff = np.nanmax(np.abs(X_pg - X_mg), axis=0)
        for name, d in zip(FEATURES, diff):
            assert d < (0.011 if "elo" in name else 1e-6), f"{name} farklı: {d}"

        train = season < TEST_SEASON
        test = (season == TEST_SEASON) & ~np.isnan(odds).any(axis=1)
        results = {}
        for src, X in (("PostgreSQL", X_pg), ("MongoDB", X_mg)):
            model = clone(MODELS["random_forest"]).fit(X[train], y[train])
            pred = np.array(CLASSES)[proba_hda(model, X[test]).argmax(axis=1)]
            results[src] = metrics(y[test], pred)
        size_pg, size_mg = pg_size(pg), mongo_size(db)
        acc_gap = results["MongoDB"]["accuracy"] - results["PostgreSQL"]["accuracy"]

    rows = [
        ("Elo hesaplama + yazma (sn)", f"{t_pg_elo:.2f}", f"{t_mg_elo:.2f}",
         "PostgreSQL: PL/pgSQL fonksiyonu sunucuda. MongoDB: veri uygulamaya çekilir, bulk_write ile geri yazılır"),
        ("Özellik çıkarma (sn)", f"{t_pg_feat:.2f}", f"{t_mg_feat:.2f}",
         "SQL view (window function + LATERAL) / aggregation ($setWindowFields + $lookup)"),
        ("Depolama (MB, indeksler dahil)", f"{size_pg / 2**20:.1f}", f"{size_mg / 2**20:.1f}",
         "MongoDB lig/takım adlarını her maçta tekrar eder ama sıkıştırır (WiredTiger)"),
        ("Model accuracy", f"{results['PostgreSQL']['accuracy']:.4f}", f"{results['MongoDB']['accuracy']:.4f}",
         "Aynı Random Forest, aynı eğitim/test ayrımı"),
        ("Model F1 (macro)", f"{results['PostgreSQL']['f1_macro']:.4f}", f"{results['MongoDB']['f1_macro']:.4f}", ""),
    ]
    table = "| Ölçüm | PostgreSQL | MongoDB | Not |\n|---|---|---|---|\n" + \
            "\n".join(f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows)
    print("\n" + table)
    print(f"\nÖzellik farkı (en büyük): Elo {diff[:3].max():.4f}, diğerleri {diff[3:].max():.1e}")

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(
        "# PostgreSQL ve MongoDB karşılaştırması\n\n"
        f"Veri: {len(ids)} maç. Her süre {REPEAT} ölçümün medyanı. "
        f"MongoDB'ye kopyalama: {t_copy:.2f} sn.\n\n" + table +
        "\n\nİki yoldan üretilen form ve FIFA özellikleri birebir aynı. Elo'da en fazla "
        f"{diff[:3].max():.4f} fark var: PostgreSQL'de NUMERIC(7,2) olarak 2 ondalığa yuvarlanıyor, "
        "MongoDB'de yuvarlanmamış double olarak duruyor. Bu küçük fark Random Forest'ın bölme noktalarını "
        f"değiştirdiği için accuracy'de {abs(acc_gap):.4f} ({round(abs(acc_gap) * test.sum())} maç) fark oluştu. "
        "Yani veri yapısı (tablo ya da doküman) modelin bilgisini değiştirmiyor; asıl fark işleme süresinde, "
        "hesabın nerede çalıştığında (sunucu ya da uygulama) ve veri tipinin hassasiyetinde.\n",
        encoding="utf-8")
    print(f"Yazıldı: {OUT}")


if __name__ == "__main__":
    main()
