"""SQL'de hesaplanan form ve Elo özelliklerini Python'da bağımsız olarak yeniden hesaplar.

Python sürümü her maç için yalnızca daha önce oynanmış maçlara bakar. İki sonuç tutuyorsa
SQL hem doğru hesaplıyor hem de geleceği görmüyor (veri sızıntısı yok) demektir.

Kullanım:  python tests/check_features.py
"""
import os
from collections import defaultdict, deque

import psycopg

PG_DSN = os.getenv("PG_DSN", "postgresql://futbol:futbol@localhost:5432/futbol")
K, HOME_ADV = 20, 60

with psycopg.connect(PG_DSN) as pg:
    matches = pg.execute(
        "SELECT match_id, home_team_id, away_team_id, home_goals, away_goals "
        "FROM matches ORDER BY match_date, match_id").fetchall()
    sql = {r[0]: r[1:] for r in pg.execute(
        "SELECT match_id, home_elo, away_elo, home_form_points, away_form_points, "
        "home_form_n, away_form_n FROM match_features").fetchall()}

elo = defaultdict(lambda: 1500.0)
last5 = defaultdict(lambda: deque(maxlen=5))  # takımın son 5 maçındaki puanlar


def form(team):
    pts = [p for p in last5[team] if p is not None]
    return (sum(pts) / len(pts) if pts else None), len(pts)


for mid, h, a, hg, ag in matches:
    # 1) Maç öncesi değerler SQL ile aynı mı?
    s_he, s_ae, s_hp, s_ap, s_hn, s_an = sql[mid]
    (hp, hn), (ap, an) = form(h), form(a)
    assert abs(float(s_he) - elo[h]) < 0.01 and abs(float(s_ae) - elo[a]) < 0.01, f"Elo farklı: maç {mid}"
    assert (s_hn, s_an) == (hn, an), f"Form maç sayısı farklı: maç {mid}"
    for s, p in ((s_hp, hp), (s_ap, ap)):
        assert (s is None) == (p is None) and (p is None or abs(float(s) - p) < 1e-6), f"Form farklı: maç {mid}"

    # 2) Ancak bundan SONRA maç sonucunu öğren
    if hg is None:
        last5[h].append(None); last5[a].append(None)
        continue
    exp = 1 / (1 + 10 ** ((elo[a] - elo[h] - HOME_ADV) / 400))
    score = 1 if hg > ag else 0.5 if hg == ag else 0
    elo[h] += K * (score - exp)
    elo[a] -= K * (score - exp)
    last5[h].append(3 if hg > ag else 1 if hg == ag else 0)
    last5[a].append(3 if ag > hg else 1 if hg == ag else 0)

print(f"Tamam: {len(matches)} maçın Elo ve form değerleri SQL ile birebir aynı, sızıntı yok.")
