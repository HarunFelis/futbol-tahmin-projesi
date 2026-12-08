"""Sezon simülasyonu paneli (frontend). Veritabanına doğrudan bağlanmaz, Flask API'yi çağırır.

Çalıştırma:  streamlit run panel.py      (önce API: python -m api.app)
"""
import os

import pandas as pd
import requests
import streamlit as st

API = os.getenv("API_URL", "http://localhost:5000")
SWAGGER = os.getenv("PUBLIC_API_URL", API) + "/apidocs"  # tarayıcının açacağı adres (Docker içi adres değil)
LABEL = {"H": "1", "D": "X", "A": "2"}  # ev sahibi / beraberlik / deplasman

st.set_page_config(page_title="Maç Tahmini · Sezon Simülasyonu", page_icon="⚽", layout="wide")


def api(method, path):
    try:
        r = requests.request(method, API + path, timeout=300)
    except requests.ConnectionError:
        st.error(f"API'ye ulaşılamadı ({API}). Önce API'yi başlatın: python -m api.app")
        st.stop()
    if not r.ok:
        st.error(f"API hatası {r.status_code}: {r.json().get('error', r.text)}")
        st.stop()
    return r.json()


def predict_msg(r):
    if not r["predicted"]:
        return r["message"]
    note = f" Model yeniden eğitildi: {r['retrained_reason']}." if r["retrained_reason"] else ""
    return f"{r['predicted']} maç tahmin edildi (model #{r['model_run_id']}).{note}"


# ---------- Kenar çubuğu: işlemler (veriler bundan sonra okunur, böylece ekran güncel olur) ----------
with st.sidebar:
    st.header("Simülasyon")
    if st.button("1) Haftanın tahminlerini üret", width="stretch"):
        st.session_state.msg = predict_msg(api("POST", "/api/simulation/predict"))
    if st.button("2) Gerçek sonuçları gir", width="stretch", type="primary"):
        r = api("POST", "/api/simulation/play")
        st.session_state.msg = (f"{r['played']} maçın sonucu veritabanına yazıldı, Elo güncellendi."
                                if r["played"] else "Sezon bitti.")
    if st.button("5 hafta ileri sar", width="stretch"):
        r = api("POST", "/api/simulation/play?weeks=5")
        st.session_state.msg = f"{r['played']} maç oynandı. {len(r['retrains'])} kez yeniden eğitim yapıldı."
    st.divider()
    if st.button("Sezonu başa sar", width="stretch"):
        st.session_state.msg = api("POST", "/api/simulation/reset")["message"]

status = api("GET", "/api/status")
rule = status["retrain_rule"]
st.sidebar.caption(f"Yeniden eğitim kuralı: son {rule['window']} tahminde doğruluk %{rule['below'] * 100:.0f} "
                   "altına düşerse model, o güne kadar oynanmış bütün maçlarla yeniden eğitilir.")
st.sidebar.caption(f"Veri kaynağı: [Flask API (Swagger)]({SWAGGER})")

st.title(f"⚽ {status['season']} Sezon Simülasyonu")
st.caption("Model her hafta maçlardan önce tahmin yapar ve tahminleri veritabanına yazar. "
           "Gerçek sonuçlar girilince doğruluk SQL view'larından hesaplanır.")
if msg := st.session_state.pop("msg", None):
    st.success(msg)

# ---------- Özet ----------
c1, c2, c3, c4 = st.columns(4)
c1.metric("Oynanan maç", f"{status['played']} / {status['total']}",
          help=f"Son oynanan maç tarihi: {status['last_played_date'] or '-'}")
if acc := status["accuracy"]:
    c2.metric("Model doğruluğu", f"%{acc['model'] * 100:.1f}",
              f"{(acc['model'] - acc['bookmaker']) * 100:+.1f} puan bahisçiye göre")
    c3.metric("Bahisçi (Bet365) doğruluğu", f"%{acc['bookmaker'] * 100:.1f}")
else:
    c2.metric("Model doğruluğu", "-")
    c3.metric("Bahisçi (Bet365) doğruluğu", "-")
c4.metric("Aktif model", f"#{status['active_model']}" if status["active_model"] else "-",
          f"{status['retrain_count']} kez yeniden eğitildi", delta_color="off")


# ---------- Maç tabloları ----------
def show(rows, played):
    df = pd.DataFrame(rows)
    out = pd.DataFrame({"Lig": df.league, "Tarih": df.date, "Ev sahibi": df.home_team, "Deplasman": df.away_team})
    for col, name in (("prob_home", "1"), ("prob_draw", "X"), ("prob_away", "2")):
        out[f"P({name})"] = (df[col] * 100).round().astype(int).astype(str) + "%"
    out["Model"] = df.predicted.map(LABEL)
    out["Bahisçi"] = df.bookmaker.map(LABEL).fillna("-")
    if played:
        out["Skor"] = df.home_goals.astype(str) + "-" + df.away_goals.astype(str)
        out["Sonuç"] = df.result.map(LABEL)
        out["✓"] = (df.predicted == df.result).map({True: "✅", False: "❌"})
    st.dataframe(out, hide_index=True, width="stretch", height=min(400, 38 + 35 * len(out)))


upcoming = api("GET", "/api/predictions?state=pending")
if upcoming:
    st.subheader(f"Bu haftanın tahminleri ({len(upcoming)} maç, sonuçlar henüz girilmedi)")
    show(upcoming, played=False)

last_week = api("GET", "/api/predictions?state=last")
if last_week:
    hit = sum(m["predicted"] == m["result"] for m in last_week) / len(last_week)
    st.subheader(f"Son oynanan hafta: {len(last_week)} maç, model %{hit * 100:.0f} doğru bildi")
    show(last_week, played=True)

if not upcoming and not last_week:
    st.info("Başlamak için soldan **1) Haftanın tahminlerini üret** düğmesine bas.")

# ---------- Grafik ----------
weekly = api("GET", "/api/accuracy/weekly")
if weekly:
    st.subheader("Kümülatif doğruluk: model ve bahisçi (bahis oranı olan aynı maçlar)")
    chart = pd.DataFrame(weekly).rename(columns={"week": "Hafta", "model_cumulative": "Model",
                                                 "bookmaker_cumulative": "Bahisçi"})
    st.line_chart(chart.set_index("Hafta")[["Model", "Bahisçi"]], color=["#e4572e", "#9aa0a6"])

# ---------- Model sürümleri ----------
if runs := api("GET", "/api/model-runs"):
    st.subheader("Model sürümleri (model_runs tablosu)")
    st.dataframe(pd.DataFrame(runs).rename(columns={
        "model_run_id": "Model", "algorithm": "Algoritma", "train_until": "Eğitim verisi sonu",
        "train_size": "Eğitim maçı", "reason": "Neden", "live_accuracy": "Canlı doğruluk",
        "evaluated": "Sonuçlanan tahmin"}), hide_index=True, width="stretch")

with st.expander("Bu panel nasıl çalışıyor?"):
    st.markdown(f"""
Panel veritabanına doğrudan bağlanmaz; her şeyi **Flask API** üzerinden ister ([Swagger]({SWAGGER})).
- **Tahmin et** → `POST /api/simulation/predict`: model `match_features` view'ından okur, `predictions` tablosuna yazar.
- **Sonuçları gir** → `POST /api/simulation/play`: skorlar `result_feed`'den `matches`'e yazılır, `compute_elo()` çalışır.
- **Doğruluk** → `GET /api/status`, `GET /api/accuracy/weekly`: `live_accuracy` ve `sim_weekly_accuracy` view'ları SQL ile hesaplar.
""")
