# CPU-only deployment image. Docker is a deployment artifact only; it is not tested locally.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QT_QPA_PLATFORM=offscreen \
    HOST=0.0.0.0 \
    PORT=8000 \
    MODEL_DIR=/models \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# fonts-noto-core supplies both Noto Sans and Noto Naskh Arabic. Font binaries
# are installed from the OS package; they are never copied into this repo.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      fontconfig \
      fonts-noto-core \
      libdbus-1-3 \
      libegl1 \
      libgl1 \
      libglib2.0-0 \
      libxkbcommon-x11-0 \
 && rm -rf /var/lib/apt/lists/*

RUN python -m pip install --no-cache-dir uv

WORKDIR /app
COPY .python-version pyproject.toml uv.lock ./
COPY src ./src
COPY web/dist ./web/dist
RUN uv sync --frozen --no-dev

# Models are downloaded lazily into MODEL_DIR on first use, one stage at a time.
VOLUME ["/models"]
EXPOSE 8000

# main.py builds the FastAPI app from Config.from_env() and starts uvicorn.
CMD ["python", "-m", "scanflow.main"]
