# Alternativa al deploy con venv: vedi docs/deploy-docker.md
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY VERSION ./VERSION
COPY fantabot ./fantabot
RUN useradd --system --uid 10001 fantabot && mkdir -p /data && chown fantabot:fantabot /data
USER fantabot

# Il bot aggiorna /data/heartbeat a ogni ciclo: oltre 5 minuti senza aggiornamenti = guasto
HEALTHCHECK --interval=2m --timeout=10s --start-period=2m \
  CMD python -c "import sys,time; sys.exit(0 if time.time()-int(open('/data/heartbeat').read())<300 else 1)"

CMD ["python", "-m", "fantabot", "run"]
