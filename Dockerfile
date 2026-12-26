FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libjpeg-turbo-progs libgomp1 libimage-exiftool-perl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ .
ENV PYTHONUNBUFFERED=1 PHOTOS_DIR=/photos DATA_DIR=/data
EXPOSE 8080
CMD ["python", "main.py"]
