FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV D_AQUILA_PROMETHEUS_URL=http://localhost:9090
ENV D_AQUILA_ENABLE_SUBMIT=false

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
      ca-certificates \
      curl \
      munge \
      slurm-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# Many questions at once are answered by many threads. Without this each of them keeps memory of its own, which grows for weeks.
ENV MALLOC_ARENA_MAX=2

EXPOSE 8000

CMD ["python", "-m", "backend.serve"]
