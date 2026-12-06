# PostgreSQL ve MongoDB karşılaştırması

Veri: 25979 maç. Her süre 3 ölçümün medyanı. MongoDB'ye kopyalama: 0.60 sn.

| Ölçüm | PostgreSQL | MongoDB | Not |
|---|---|---|---|
| Elo hesaplama + yazma (sn) | 2.64 | 0.52 | PostgreSQL: PL/pgSQL fonksiyonu sunucuda. MongoDB: veri uygulamaya çekilir, bulk_write ile geri yazılır |
| Özellik çıkarma (sn) | 0.41 | 1.55 | SQL view (window function + LATERAL) / aggregation ($setWindowFields + $lookup) |
| Depolama (MB, indeksler dahil) | 10.2 | 1.7 | MongoDB lig/takım adlarını her maçta tekrar eder ama sıkıştırır (WiredTiger) |
| Model accuracy | 0.5053 | 0.5060 | Aynı Random Forest, aynı eğitim/test ayrımı |
| Model F1 (macro) | 0.3659 | 0.3666 |  |

İki yoldan üretilen form ve FIFA özellikleri birebir aynı. Elo'da en fazla 0.0100 fark var: PostgreSQL'de NUMERIC(7,2) olarak 2 ondalığa yuvarlanıyor, MongoDB'de yuvarlanmamış double olarak duruyor. Bu küçük fark Random Forest'ın bölme noktalarını değiştirdiği için accuracy'de 0.0007 (2 maç) fark oluştu. Yani veri yapısı (tablo ya da doküman) modelin bilgisini değiştirmiyor; asıl fark işleme süresinde, hesabın nerede çalıştığında (sunucu ya da uygulama) ve veri tipinin hassasiyetinde.
