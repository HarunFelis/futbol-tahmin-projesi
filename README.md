# Futbol Maç Sonucu Tahmini — Veritabanı + Makine Öğrenmesi

Maç verisi PostgreSQL'de tutulur, model veriyi doğrudan veritabanından çeker,
tahminlerini (`predictions`) ve model sürümlerini (`model_runs`) yine veritabanına yazar.

## Kurulum

1. Kaggle'dan **European Soccer Database** indir, `database.sqlite` dosyasını `data/` klasörüne koy.
2. Veritabanlarını başlat (şema ilk açılışta otomatik kurulur):
   ```
   docker compose up -d
   ```
3. Python bağımlılıkları ve veri aktarımı (sanal ortam önerilir: `python -m venv .venv`, sonra `.venv\Scripts\activate`):
   ```
   pip install -r requirements.txt
   python etl/import_sqlite.py data/database.sqlite
   ```
4. Özelliklerin doğruluğunu kontrol et (form ve Elo Python'da yeniden hesaplanıp SQL ile karşılaştırılır):
   ```
   python tests/check_features.py
   ```
5. Modelleri eğit; sonuçlar `model_runs` ve `predictions` tablolarına yazılır:
   ```
   python ml/train.py
   ```

## Model sonuçları (test: 2015/16 sezonu, bahis oranı olan 2.905 maç)

| Model | Accuracy | Precision (macro) | Recall (macro) | F1 (macro) |
|---|---|---|---|---|
| Kıyas: hep ev sahibi | 0.4434 | 0.1478 | 0.3333 | 0.2048 |
| **Kıyas: bahisçi (Bet365)** | **0.5201** | 0.3441 | 0.4410 | 0.3799 |
| Logistic Regression | 0.5050 | 0.3312 | 0.4279 | 0.3679 |
| Random Forest | 0.5053 | 0.3334 | 0.4257 | 0.3659 |
| Gradient Boosting | 0.5026 | 0.3733 | 0.4229 | 0.3662 |

Eğitim: 2008/09 - 2014/15 (22.653 maç). Zamana göre ayrıldı: test maçlarının hepsi eğitimdeki maçlardan sonra.

## Sezon simülasyonu ve panel

2015/16 sezonu canlıymış gibi hafta hafta oynatılır. Sonuçlar `result_feed` tablosunda saklanır;
her hafta model önce tahmin yapar (`predictions`), sonra gerçek sonuçlar `matches` tablosuna yazılır
ve Elo yeniden hesaplanır. Son 100 tahminde doğruluk %47'nin altına düşerse model, o güne kadar
oynanmış bütün maçlarla yeniden eğitilir (`model_runs` tablosuna yeni satır).

```
python -m ml.simulate reset     # sezonu başa sar
python -m ml.simulate week      # bir hafta oynat
python -m ml.simulate season    # bütün sezonu oynat (~2 dk)
streamlit run panel.py          # panel: http://localhost:8501
```

`ml/train.py` simülasyondan önce ya da sezon bittikten sonra çalıştırılmalı: simülasyon ortasında
2015/16 sonuçları gizli olduğu için test seti boş kalır.

Tam sezon sonucu: model **%50,4**, bahisçi **%52,0** (aynı 2.905 maç), model 9 kez yeniden eğitildi.
Yeniden eğitim, tek seferlik eğitime göre (%50,5) belirgin bir fark yaratmadı.

## Model özellikleri (`db/features.sql`)

Model veriyi yalnızca `match_features` view'ından okur. Her özellik sadece o maçtan **önceki** maçlardan hesaplanır.

| Özellik | Nasıl hesaplanıyor |
|---|---|
| `home_elo`, `away_elo`, `elo_diff` | `compute_elo()` PL/pgSQL fonksiyonu, maçları tarih sırasıyla işler (K=20, ev avantajı 60) |
| `*_form_points`, `*_form_gf`, `*_form_ga` | Son 5 maçta puan ve gol ortalaması, window function (`ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING`) |
| `*_build_up_speed`, `*_shooting`, `*_defence_pressure` | Maç tarihinden önceki en son FIFA takım niteliği (`LATERAL` join) |

## PostgreSQL ve MongoDB karşılaştırması

Aynı veri MongoDB'ye doküman olarak kopyalanır (lig, takım adları ve oranlar maç dokümanına gömülü;
FIFA nitelikleri takım dokümanında dizi). Aynı özellikler iki yoldan üretilir ve birebir aynı
oldukları doğrulanır. Sezon simülasyonu bitmiş olmalı.

```
python -m ml.compare_mongo
```

Sonuçlar `docs/mongo_vs_postgres.md` dosyasına yazılır. Özet: SQL özellik çıkarmada
yaklaşık 3,5 kat hızlı (0,41 ve 1,49 sn). Sıralı Elo hesabında ise uygulamadaki Python döngüsü,
satır satır çalışan PL/pgSQL'den yaklaşık 4,5 kat hızlı (0,52 ve 2,42 sn). MongoDB veriyi
sıkıştırdığı için 6 kat daha az yer kaplıyor (1,7 ve 10,2 MB). Model sonucu neredeyse aynı;
yalnızca Elo yuvarlaması yüzünden 2 maçlık fark var.

## Klasörler

| Yol | İçerik |
|---|---|
| `docker-compose.yml` | PostgreSQL 16 + MongoDB 7 |
| `db/schema.sql` | Tablolar, indeksler, `live_accuracy` view'ı |
| `db/features.sql` | Form/Elo hesabı ve `match_features` view'ı |
| `tests/check_features.py` | SQL özelliklerinin bağımsız doğrulaması |
| `ml/train.py` | Eğitim, test, sonuçları veritabanına yazma |
| `db/simulation.sql` | `result_feed` tablosu, `sim_weekly_accuracy` view'ı |
| `ml/simulate.py` | Hafta hafta tahmin, sonuç girişi, yeniden eğitim |
| `panel.py` | Streamlit paneli |
| `ml/compare_mongo.py` | PostgreSQL ve MongoDB karşılaştırması |
| `docs/mongo_vs_postgres.md` | Karşılaştırma sonuçları |
| `etl/import_sqlite.py` | SQLite → PostgreSQL aktarımı (CSV yok) |

## Veritabanına bağlanmak

```
docker compose exec postgres psql -U futbol
```
