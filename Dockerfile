# The listener that detects languages: whisper.cpp with its "base" model, both pinned and checked.
FROM python:3.12-alpine AS listen
RUN apk add --no-cache build-base cmake
WORKDIR /src
ADD --checksum=sha256:7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445 https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v1.9.6.tar.gz whisper.tar.gz
ADD --checksum=sha256:422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898 https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base-q5_1.bin /opt/listen/model.bin
COPY listen ./
RUN mkdir -p whisper /opt/listen/lib && tar xzf whisper.tar.gz -C whisper --strip-components=1 \
 && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j "$(nproc)" --target listen \
 && cp build/listen whisper/LICENSE /opt/listen/ \
 && cp -L build/bin/libwhisper.so.1 build/bin/libggml.so.1 build/bin/libggml-base.so.1 build/bin/libggml-cpu-*.so /opt/listen/lib/ \
 && strip /opt/listen/listen /opt/listen/lib/* && chmod -R a+rX /opt/listen

FROM python:3.12-alpine
RUN apk add --no-cache ffmpeg mkvtoolnix tzdata su-exec libstdc++
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY mendarr.py entrypoint.sh ./
COPY server ./server
COPY --from=listen /opt/listen /opt/listen
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME /config
EXPOSE 8787
HEALTHCHECK --start-period=20s CMD [ "$WEBHOOK_PORT" = 0 ] || wget -qO- "http://127.0.0.1:${WEBHOOK_PORT:-8787}/api/ping" || exit 1
ENTRYPOINT ["/bin/sh", "/app/entrypoint.sh"]
