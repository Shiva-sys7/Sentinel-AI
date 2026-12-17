FROM python:3.13-slim AS build
WORKDIR /src
RUN python -m venv /venv
# Dependencies first, so code changes do not reinstall them.
COPY requirements.lock ./
RUN /venv/bin/pip install --no-cache-dir -r requirements.lock

FROM python:3.13-slim
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --system --uid 10001 sentinel
COPY --from=build /venv /venv
WORKDIR /srv
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
USER sentinel
EXPOSE 8000
# The API is only reachable through nginx, which overwrites X-Forwarded-For.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--proxy-headers", "--forwarded-allow-ips", "*"]
