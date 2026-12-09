FROM ghcr.io/open-webui/open-webui:v0.12.0

COPY whisper_input.py /app/backend/open_webui/routers/audio/whisper_input.py
COPY quiet-input.patch /tmp/quiet-input.patch
RUN cd /app/backend && git apply /tmp/quiet-input.patch && rm /tmp/quiet-input.patch
