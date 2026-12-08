# API, panel ve kurulum adımı aynı imajı kullanır; hangisinin çalışacağını docker-compose seçer.
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1

# Önce sadece bağımlılıklar: kod değişince bu katman önbellekten gelir, kurulum tekrarlanmaz
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 5000
# Varsayılan: Flask API (gunicorn ile). Model yeniden eğitimi uzun sürebilir, bu yüzden timeout yüksek.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--timeout", "300", "api.app:app"]
