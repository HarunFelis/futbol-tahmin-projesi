"""Docker'daki ilk kurulum adımı: veritabanı boşsa veriyi aktarır ve modelleri eğitir.

Veri zaten yüklüyse hiçbir şey yapmaz; böylece her `docker compose up` güvenle çalıştırılabilir.
Kullanım:  python -m etl.init_db
"""
import os

import psycopg

from etl.import_sqlite import main as import_sqlite
from ml.train import PG_DSN, main as train

SQLITE = os.getenv("SQLITE_PATH", "data/database.sqlite")

with psycopg.connect(PG_DSN) as pg:
    loaded = pg.execute("SELECT count(*) FROM matches").fetchone()[0]

if loaded:
    print(f"Veritabanında zaten {loaded} maç var, kurulum atlanıyor.")
else:
    import_sqlite(SQLITE)
    train()
    print("Kurulum tamam: veri aktarıldı, modeller eğitildi.")
