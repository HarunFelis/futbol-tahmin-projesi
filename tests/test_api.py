"""API uçtan uca testi: Flask test istemcisiyle gerçek veritabanına karşı çalışır.

DİKKAT: Simülasyonu sıfırlar ve bir hafta oynatır (panel de başa sarılmış olur).
Kullanım:  python tests/test_api.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api.app import app  # noqa: E402

c = app.test_client()


def get(url, code=200):
    r = c.get(url)
    assert r.status_code == code, f"GET {url} -> {r.status_code}: {r.get_json()}"
    return r.get_json()


def post(url, code=200):
    r = c.post(url)
    assert r.status_code == code, f"POST {url} -> {r.status_code}: {r.get_json()}"
    return r.get_json()


assert get("/api/health") == {"status": "ok"}

# Sezon başı: hiçbir şey oynanmamış, bekleyen tahmin yok
post("/api/simulation/reset")
s = get("/api/status")
assert s["played"] == 0 and s["total"] == 3326 and s["active_model"] is None

# 1) Tahmin: model eğitilir, haftanın maçları tahmin edilir
p = post("/api/simulation/predict")
assert p["predicted"] > 0 and p["retrained_reason"] == "sezon başı"
pending = get("/api/predictions?state=pending")
assert len(pending) == p["predicted"]
m = pending[0]
assert abs(m["prob_home"] + m["prob_draw"] + m["prob_away"] - 1) < 0.01  # olasılıklar toplamı 1
assert m["predicted"] in "HDA" and m["result"] is None                    # sonuç henüz yok
assert post("/api/simulation/predict")["predicted"] == 0                  # aynı hafta iki kez tahmin edilmez

# 2) Sonuçları gir: bekleyen maçların hepsi oynanır, sonuçları görünür
assert post("/api/simulation/play")["played"] == len(pending)
assert get("/api/predictions?state=pending") == []
last = get("/api/predictions?state=last")
assert len(last) == len(pending) and all(x["result"] in ("H", "D", "A") for x in last)
assert get("/api/status")["played"] == len(pending)
assert len(get("/api/model-runs")) == 1

# Geçersiz girdiler reddedilir
get("/api/predictions?state=xyz", 400)
post("/api/simulation/play?weeks=0", 400)
post("/api/simulation/play?weeks=abc", 400)

# Swagger belgesi üretiliyor ve bütün uçları içeriyor
spec = get("/apispec_1.json")
assert {"/api/status", "/api/predictions", "/api/simulation/play"} <= set(spec["paths"])

print(f"Tamam: API testleri geçti ({len(pending)} maçlık ilk hafta tahmin edilip oynandı).")
