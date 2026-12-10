FROM python:3.12-slim-bookworm
WORKDIR /opt/mercury
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY fold fold
COPY web web
COPY exercise exercise
ENV PYTHONUNBUFFERED=1
