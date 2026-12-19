FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/tmp/meterkeep

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src

RUN pip install --no-cache-dir . \
    && useradd --create-home --shell /usr/sbin/nologin meterkeep \
    && mkdir -p /tmp/meterkeep \
    && chown meterkeep:meterkeep /tmp/meterkeep

USER meterkeep

EXPOSE 8787

CMD ["meterkeep", "serve", "--host", "0.0.0.0", "--upstream", "mock", "--mode", "shadow", "--sim-clock", "--trusted-peer", "127.0.0.1", "--public-dashboard", "--demo-loop"]
