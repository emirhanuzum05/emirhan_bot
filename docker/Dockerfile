FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

WORKDIR /app

RUN useradd --create-home --shell /bin/bash botuser

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY config ./config
COPY src ./src
COPY scripts ./scripts

RUN mkdir -p /app/data /app/logs && chown -R botuser:botuser /app

USER botuser

HEALTHCHECK --interval=5m --timeout=15s --retries=3 \
  CMD python -c "from pathlib import Path; import sys; sys.exit(0 if Path('data/paper_trading.db').exists() else 1)"

CMD ["python", "-m", "scripts.run_paper_bot", "--loop"]