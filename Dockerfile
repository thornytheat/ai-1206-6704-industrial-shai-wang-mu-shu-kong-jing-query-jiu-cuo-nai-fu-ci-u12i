FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    SMQ_HOST=0.0.0.0 \
    SMQ_PORT=8000 \
    SMQ_DB_PATH=/app/data/sieve_mesh_vocab.sqlite3 \
    SMQ_STANDARDS_PATH=/app/configs/sieve_standards.json \
    SMQ_POLICIES_PATH=/app/configs/corrosion_policies.json \
    SMQ_EXPORT_DIR=/app/data/exports

COPY pyproject.toml requirements.txt README.md ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests

RUN mkdir -p /app/data/exports

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).read()"

CMD ["python3", "-m", "sieve_mesh_query.server"]
