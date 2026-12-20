# Futbol Maç Sonucu Tahmini — Veritabanı + Makine Öğrenmesi

Maç verisi PostgreSQL'de tutulur, model veriyi doğrudan veritabanından çeker,
tahminlerini (`predictions`) ve model sürümlerini (`model_runs`) yine veritabanına yazar.
Flask API bu veriyi HTTP/JSON olarak sunar; Streamlit paneli (frontend) yalnızca API'yi çağırır.

```
Tarayıcı ──► Panel (Streamlit :8501) ──HTTP/JSON──► Flask API (:5000) ──► PostgreSQL (:5432)
                                                        └── model (scikit-learn)
```

## Docker ile kurulum (tek komut)

1. Kaggle'dan **European Soccer Database** indir, `database.sqlite` dosyasını `data/` klasörüne koy.
2. Bütün sistemi başlat:
   ```
   docker compose up -d --build
   ```
   İlk açılışta `setup` servisi veriyi aktarır ve modelleri eğitir (~1,5 dk). Sonraki açılışlarda
   veri zaten yüklü olduğu için bu adım atlanır.
3. Aç:
   - Panel: http://localhost:8501
   - API dokümantasyonu (Swagger): http://localhost:5000/apidocs
   - Tablolar (pgAdmin): http://localhost:5050 — soldaki `Servers → futbol` hazır kayıtlı,
     ilk tıklamada veritabanı parolası sorulur: `futbol`. Tablolar: futbol → Databases → futbol →
     Schemas → public → Tables (sağ tık → View/Edit Data)

| Servis | Ne yapar |
|---|---|
| `postgres` | Ana veritabanı. Şema (`db/*.sql`) ilk açılışta otomatik kurulur |
| `mongo` | Karşılaştırma için doküman veritabanı |
| `setup` | Bir kez çalışıp biter: veri aktarımı + model eğitimi (`etl/init_db.py`) |
| `api` | Flask API, gunicorn ile (`api/app.py`) |
| `panel` | Streamlit paneli (`panel.py`) |
| `pgadmin` | Veritabanını tarayıcıda görmek için (tablolar, sorgu editörü). Sunucu kaydı: `db/pgadmin_servers.json` |

Durdurmak için `docker compose stop` (veriler kalır). Her şeyi silmek için `docker compose down -v`.

## Docker olmadan geliştirme

Veritabanları yine Docker'da, Python kodu bilgisayarda çalışır:
```
docker compose up -d postgres mongo
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python etl/import_sqlite.py data/database.sqlite
python ml/train.py
python -m api.app              # API: http://localhost:5000/apidocs
streamlit run panel.py         # ayrı bir terminalde
```

## API

| İstek | Ne yapar |
|---|---|
| `GET /api/health` | Servis ve veritabanı ayakta mı |
| `GET /api/status` | Oynanan maç, model/bahisçi doğruluğu, aktif model |
| `GET /api/predictions?state=pending\|last` | Bekleyen ya da son oynanan haftanın tahminleri |
| `GET /api/accuracy/weekly` | Hafta hafta doğruluk |
| `GET /api/model-runs` | Model sürümleri |
| `POST /api/simulation/predict` | Sıradaki haftayı tahmin et |
| `POST /api/simulation/play?weeks=1` | Sonuçları gir (weeks > 1: birkaç hafta ilerle) |
| `POST /api/simulation/reset` | Sezonu başa sar |

## Testler

```
python tests/check_features.py   # form/Elo SQL ile Python'da bağımsız hesap aynı mı, sızıntı var mı
python tests/test_api.py         # API uçtan uca (DİKKAT: simülasyonu sıfırlar)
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
```
Aynı işlemler panelden ve API'den de yapılabilir.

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
| `docker-compose.yml` | Bütün servisler: PostgreSQL 16, MongoDB 7, setup, API, panel |
| `Dockerfile` | API, panel ve setup'ın ortak imajı (Python 3.12) |
| `api/app.py` | Flask API ve Swagger |
| `etl/init_db.py` | Docker ilk kurulum adımı |
| `tests/test_api.py` | API uçtan uca testi |
| `db/schema.sql` | Tablolar, indeksler, `live_accuracy` view'ı |
| `db/features.sql` | Form/Elo hesabı ve `match_features` view'ı |
| `tests/check_features.py` | SQL özelliklerinin bağımsız doğrulaması |
| `ml/train.py` | Eğitim, test, sonuçları veritabanına yazma |
| `db/simulation.sql` | `result_feed` tablosu, `sim_weekly_accuracy` view'ı |
| `ml/simulate.py` | Hafta hafta tahmin, sonuç girişi, yeniden eğitim |
| `panel.py` | Streamlit paneli (frontend, API'yi çağırır) |
| `ml/compare_mongo.py` | PostgreSQL ve MongoDB karşılaştırması |
| `docs/mongo_vs_postgres.md` | Karşılaştırma sonuçları |
| `etl/import_sqlite.py` | SQLite → PostgreSQL aktarımı (CSV yok) |

## Veritabanına bağlanmak

```
docker compose exec postgres psql -U futbol
```
