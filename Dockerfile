# Официальный образ Playwright: браузеры и системные зависимости уже внутри.
FROM mcr.microsoft.com/playwright/python:v1.44.0-jammy

WORKDIR /app

# Сначала зависимости — лучше кешируется
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

# Профиль браузера и БД монтируются как volume (см. docker-compose)
ENV BROWSER_PROFILE_DIR=/app/data/browser-profile \
    DB_PATH=/app/data/autopilot.db \
    CONFIG_PATH=/app/config/config.yaml

ENTRYPOINT ["autopilot"]
CMD ["run"]
