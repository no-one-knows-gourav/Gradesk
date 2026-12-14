FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY services/api/pyproject.toml services/api/pyproject.toml
COPY services/api/src services/api/src
COPY supabase supabase
RUN pip install --no-cache-dir ./services/api
ENV REPO_ROOT=/app
EXPOSE 8000
CMD ["sh", "-c", "bluescholar serve --host 0.0.0.0 --port ${PORT:-8000}"]
