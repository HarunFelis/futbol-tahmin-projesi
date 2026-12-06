"""Kaggle European Soccer Database (SQLite) -> PostgreSQL aktarımı.

Arada CSV yok: SQLite'tan okunan satırlar doğrudan Postgres'e yazılır.
Tekrar çalıştırılabilir (ON CONFLICT DO NOTHING).

Kullanım:  python etl/import_sqlite.py data/database.sqlite
"""
import os
import sqlite3
import sys

import psycopg

PG_DSN = os.getenv("PG_DSN", "postgresql://futbol:futbol@localhost:5432/futbol")

# (Postgres tablosu, kolonlar, SQLite sorgusu)
STEPS = [
    ("leagues", "league_id, name, country",
     "SELECT l.id, l.name, c.name FROM League l JOIN Country c ON c.id = l.country_id"),
    ("teams", "team_id, long_name, short_name",
     "SELECT team_api_id, team_long_name, team_short_name FROM Team"),
    ("matches",
     "match_id, league_id, season, stage, match_date, home_team_id, away_team_id, home_goals, away_goals",
     "SELECT match_api_id, league_id, season, stage, substr(date, 1, 10), "
     "home_team_api_id, away_team_api_id, home_team_goal, away_team_goal FROM Match"),
    ("odds", "match_id, b365_home, b365_draw, b365_away",
     "SELECT match_api_id, B365H, B365D, B365A FROM Match "
     "WHERE B365H IS NOT NULL AND B365D IS NOT NULL AND B365A IS NOT NULL"),
    ("team_attributes",
     "team_id, recorded_on, build_up_speed, build_up_dribbling, build_up_passing, "
     "chance_creation_passing, chance_creation_crossing, chance_creation_shooting, "
     "defence_pressure, defence_aggression, defence_team_width",
     "SELECT team_api_id, substr(date, 1, 10), buildUpPlaySpeed, buildUpPlayDribbling, "
     "buildUpPlayPassing, chanceCreationPassing, chanceCreationCrossing, chanceCreationShooting, "
     "defencePressure, defenceAggression, defenceTeamWidth FROM Team_Attributes"),
]


def main(sqlite_path: str) -> None:
    if not os.path.isfile(sqlite_path):
        sys.exit(f"Dosya bulunamadı: {sqlite_path}")

    src = sqlite3.connect(sqlite_path)
    with psycopg.connect(PG_DSN) as pg, pg.cursor() as cur:
        for table, cols, query in STEPS:
            rows = src.execute(query).fetchall()
            placeholders = ", ".join(["%s"] * len(cols.split(",")))
            cur.executemany(
                f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) ON CONFLICT DO NOTHING",
                rows,
            )
            cur.execute(f"SELECT count(*) FROM {table}")
            in_pg = cur.fetchone()[0]
            print(f"{table:16} SQLite: {len(rows):6}  Postgres: {in_pg:6}")
            # Öz-kontrol: kaynaktaki her satır hedefte olmalı (tekrar eden anahtarlar hariç)
            unique_src = len({r[0] if table != "team_attributes" else r[:2] for r in rows})
            assert in_pg >= unique_src, f"{table}: eksik aktarım ({in_pg} < {unique_src})"
        cur.execute("SELECT compute_elo()")
        print(f"Elo hesaplandı: {cur.fetchone()[0]} maç")
    src.close()
    print("Aktarım tamam.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/database.sqlite")
