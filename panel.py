"""Sezon simülasyonu paneli. Her şey veritabanından okunur.

Çalıştırma:  streamlit run panel.py
"""
import pandas as pd
import psycopg
import streamlit as st

from ml import simulate as sim

st.set_page_config(page_title="Maç Tahmini · Sezon Simülasyonu", page_icon="⚽", layout="wide")

LABEL = {"H": "1", "D": "X", "A": "2"}  # ev sahibi / beraberlik / deplasman


def query(sql, params=None):
    with psycopg.connect(sim.PG_DSN) as pg:
        cur = pg.execute(sql, params)
        return pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])


def run(fn):
    with psycopg.connect(sim.PG_DSN) as pg:  # her işlem kendi transaction'ı
        return fn(pg)


def predict():
    r = run(sim.predict_week)
    if not r:
        return "Bu haftanın tahminleri zaten hazır ya da sezon bitti."
    note = f" Model yeniden eğitildi: {r[2]}." if r[2] else ""
    return f"{r[1]} maç tahmin edildi (model #{r[0]}).{note}"


# ---------- Kenar çubuğu: işlemler (veriler bundan sonra okunur, böylece ekran güncel olur) ----------
with st.sidebar:
    st.header("Simülasyon")
    if st.button("1) Haftanın tahminlerini üret", width="stretch"):
        st.session_state.msg = predict()
    if st.button("2) Gerçek sonuçları gir", width="stretch", type="primary"):
        n = run(sim.play_week)
        st.session_state.msg = f"{n} maçın sonucu veritabanına yazıldı, Elo güncellendi." if n else "Sezon bitti."
    if st.button("5 hafta ileri sar", width="stretch"):
        notes = []
        for _ in range(5):
            notes.append(predict())
            if not run(sim.play_week):
                break
        retrains = [n for n in notes if "yeniden" in n]
        st.session_state.msg = f"5 hafta oynandı. {len(retrains)} kez yeniden eğitim yapıldı."
    st.divider()
    if st.button("Sezonu başa sar", width="stretch"):
        run(sim.reset)
        st.session_state.msg = "2015/16 sezonu başa sarıldı."
    st.caption(f"Yeniden eğitim kuralı: son {sim.RETRAIN_WINDOW} tahminde doğruluk "
               f"%{sim.RETRAIN_BELOW * 100:.0f} altına düşerse model, o güne kadar oynanmış "
               "bütün maçlarla yeniden eğitilir.")

st.title("⚽ 2015/16 Sezon Simülasyonu")
st.caption("Model her hafta maçlardan önce tahmin yapar ve tahminleri veritabanına yazar. "
           "Gerçek sonuçlar girilince doğruluk SQL view'larından hesaplanır.")
if msg := st.session_state.pop("msg", None):
    st.success(msg)

# ---------- Özet ----------
status = query("""SELECT count(*) FILTER (WHERE home_goals IS NOT NULL) AS played, count(*) AS total,
                         max(match_date) FILTER (WHERE home_goals IS NOT NULL) AS last_date
                  FROM matches WHERE season = %s""", (sim.SIM_SEASON,)).iloc[0]
weekly = query("SELECT * FROM sim_weekly_accuracy ORDER BY week")
runs = query("""SELECT model_run_id AS "Model", train_until AS "Eğitim verisi sonu",
                       (params->>'train_size')::int AS "Eğitim maçı", params->>'reason' AS "Neden",
                       l.accuracy AS "Canlı doğruluk", l.evaluated AS "Sonuçlanan tahmin"
                FROM model_runs r LEFT JOIN live_accuracy l USING (model_run_id)
                WHERE params->>'mode' = 'simulation' ORDER BY model_run_id""")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Oynanan maç", f"{status.played} / {status.total}",
          help=f"Son oynanan maç tarihi: {status.last_date or '-'}")
if len(weekly):
    last = weekly.iloc[-1]
    model, bookie = float(last.model_cumulative), float(last.bookmaker_cumulative)
    c2.metric("Model doğruluğu", f"%{model * 100:.1f}", f"{(model - bookie) * 100:+.1f} puan bahisçiye göre")
    c3.metric("Bahisçi (Bet365) doğruluğu", f"%{bookie * 100:.1f}")
else:
    c2.metric("Model doğruluğu", "-")
    c3.metric("Bahisçi (Bet365) doğruluğu", "-")
c4.metric("Aktif model", f"#{runs['Model'].iloc[-1]}" if len(runs) else "-",
          f"{max(len(runs) - 1, 0)} kez yeniden eğitildi", delta_color="off")

# ---------- Bu haftanın tahminleri ----------
MATCH_SQL = """
    SELECT l.name AS "Lig", m.match_date AS "Tarih", th.long_name AS "Ev sahibi", ta.long_name AS "Deplasman",
           p.prob_home, p.prob_draw, p.prob_away, p.predicted, b.predicted AS bookie,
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


def show(df, played):
    out = df[["Lig", "Tarih", "Ev sahibi", "Deplasman"]].copy()
    for col, name in (("prob_home", "1"), ("prob_draw", "X"), ("prob_away", "2")):
        out[f"P({name})"] = (df[col].astype(float) * 100).round().astype(int).astype(str) + "%"
    out["Model"] = df.predicted.map(LABEL)
    out["Bahisçi"] = df.bookie.map(LABEL).fillna("-")
    if played:
        out["Skor"] = df.home_goals.astype(str) + "-" + df.away_goals.astype(str)
        out["Sonuç"] = df.result.map(LABEL)
        out["✓"] = (df.predicted == df.result).map({True: "✅", False: "❌"})
    st.dataframe(out, hide_index=True, width="stretch", height=min(400, 38 + 35 * len(out)))


upcoming = query(MATCH_SQL.format(where="m.home_goals IS NULL"))
if len(upcoming):
    st.subheader(f"Bu haftanın tahminleri ({len(upcoming)} maç, sonuçlar henüz girilmedi)")
    show(upcoming, played=False)

last_week = query(MATCH_SQL.format(where="""m.result IS NOT NULL AND p.created_at = (
    SELECT max(p2.created_at) FROM predictions p2 JOIN model_runs r2 USING (model_run_id)
    JOIN matches m2 USING (match_id)
    WHERE r2.params->>'mode' = 'simulation' AND m2.result IS NOT NULL)"""))
if len(last_week):
    hit = (last_week.predicted == last_week.result).mean()
    st.subheader(f"Son oynanan hafta: {len(last_week)} maç, model %{hit * 100:.0f} doğru bildi")
    show(last_week, played=True)

if not len(upcoming) and not len(last_week):
    st.info("Başlamak için soldan **1) Haftanın tahminlerini üret** düğmesine bas.")

# ---------- Grafik ----------
if len(weekly):
    st.subheader("Kümülatif doğruluk: model ve bahisçi (bahis oranı olan aynı maçlar)")
    chart = weekly.rename(columns={"week": "Hafta", "model_cumulative": "Model",
                                   "bookmaker_cumulative": "Bahisçi"})
    st.line_chart(chart.set_index("Hafta")[["Model", "Bahisçi"]].astype(float), color=["#e4572e", "#9aa0a6"])

# ---------- Model sürümleri ----------
if len(runs):
    st.subheader("Model sürümleri (model_runs tablosu)")
    st.dataframe(runs, hide_index=True, width="stretch")

with st.expander("Bu panel veritabanından nasıl besleniyor?"):
    st.markdown("""
- **Tahmin et:** model `match_features` view'ından haftanın maçlarını çeker, olasılıkları `predictions` tablosuna yazar.
- **Sonuçları gir:** gerçek skorlar `result_feed` tablosundan `matches` tablosuna yazılır, `compute_elo()` çalışır.
- **Doğruluk:** `live_accuracy` ve `sim_weekly_accuracy` view'ları SQL ile hesaplar. Python yalnızca gösterir.
- **Yeniden eğitim:** son tahminlerin doğruluğu eşiğin altındaysa yeni model eğitilir, `model_runs`'a yeni satır eklenir.
""")
