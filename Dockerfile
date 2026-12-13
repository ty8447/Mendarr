FROM python:3.12-alpine
RUN apk add --no-cache ffmpeg mkvtoolnix tzdata su-exec
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY audiofix.py entrypoint.sh ./
COPY server ./server
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME /config
EXPOSE 8787
HEALTHCHECK --start-period=20s CMD [ "$WEBHOOK_PORT" = 0 ] || wget -qO- "http://127.0.0.1:${WEBHOOK_PORT:-8787}/api/ping" || exit 1
ENTRYPOINT ["/bin/sh", "/app/entrypoint.sh"]
