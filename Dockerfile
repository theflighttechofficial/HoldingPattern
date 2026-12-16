FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HP_CONFIG=/app/config/maa.yaml

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[live,fuel,explain,web]"

COPY config ./config
COPY data/ref ./data/ref
COPY models ./models
RUN mkdir -p /app/data /app/reports

EXPOSE 8000
# default: the website on the live adsb.lol feed, on $PORT when the host sets one (Render, Railway, ...)
ENV HP_WEB__LIVE=adsblol
ENTRYPOINT ["hp"]
CMD ["serve"]
