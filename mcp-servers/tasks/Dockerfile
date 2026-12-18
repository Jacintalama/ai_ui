FROM python:3.11-slim

# Install Node.js (for @anthropic-ai/claude-code) and git
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates git openssh-client rsync ffmpeg \
        fontconfig fonts-inter fonts-liberation2 \
    && fc-cache -f \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && npm install -g @anthropic-ai/claude-code \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY provision_pdfjs.sh .
RUN bash provision_pdfjs.sh
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Chromium for server-side site capture (video URL auto-capture). Installed at
# build time so runtime only pays a transient, serialized memory spike.
RUN python -m playwright install --with-deps chromium
# Piper TTS for in-container animated-video narration. Best-effort: a download
# blip must NOT break the build, and the render falls back to silent video if
# /opt/piper/piper or the voice model is missing. ALL curated voices are baked
# in (the ids/stems MUST match video_voices.py + provision_piper_voices.sh) —
# else picking a non-default voice yields a silent video. Each voice is fetched
# independently so one bad download only drops that voice, not the whole set.
# PINNED to the library's v1.0.0 release (2026-12-03): on its main branch the
# amy, joe and alba settings files moved to a format this 2023 binary cannot
# read ("Phonemes must be one codepoint"), and those voices crashed Piper.
RUN mkdir -p /opt/piper/voices && \
    ( curl -fsSL "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_$(uname -m).tar.gz" -o /tmp/piper.tgz \
      && tar -xzf /tmp/piper.tgz -C /opt && rm -f /tmp/piper.tgz \
      && for spec in \
           "en/en_US/amy/medium|en_US-amy-medium" \
           "en/en_US/ryan/high|en_US-ryan-high" \
           "en/en_US/lessac/medium|en_US-lessac-medium" \
           "en/en_US/joe/medium|en_US-joe-medium" \
           "en/en_GB/alan/medium|en_GB-alan-medium" \
           "en/en_GB/alba/medium|en_GB-alba-medium" ; do \
             rel="${spec%|*}" ; stem="${spec#*|}" ; \
             ( curl -fsSL "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/$rel/$stem.onnx" -o "/opt/piper/voices/$stem.onnx" \
               && curl -fsSL "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/$rel/$stem.onnx.json" -o "/opt/piper/voices/$stem.onnx.json" ) \
               || echo "voice $stem skipped" ; \
           done \
      && echo "piper installed" ) \
    || echo "piper install skipped (animated narration disabled)"
# Seven more voices (2026-12-03, for the meeting), free for anything: each
# was trained on public domain or Apache 2.0 recordings. A layer of their
# own, so the build keeps the one above and the server's disk grows by
# these 427 MB only, not by all the voices again.
RUN if [ -x /opt/piper/piper ]; then \
      for spec in \
           "en/en_GB/cori/medium|en_GB-cori-medium" \
           "en/en_US/kristin/medium|en_US-kristin-medium" \
           "en/en_US/ljspeech/medium|en_US-ljspeech-medium" \
           "en/en_US/bryce/medium|en_US-bryce-medium" \
           "en/en_US/john/medium|en_US-john-medium" \
           "en/en_US/norman/medium|en_US-norman-medium" \
           "en/en_US/sam/medium|en_US-sam-medium" ; do \
             rel="${spec%|*}" ; stem="${spec#*|}" ; \
             ( curl -fsSL "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/$rel/$stem.onnx" -o "/opt/piper/voices/$stem.onnx" \
               && curl -fsSL "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/$rel/$stem.onnx.json" -o "/opt/piper/voices/$stem.onnx.json" ) \
               || { rm -f "/opt/piper/voices/$stem.onnx" "/opt/piper/voices/$stem.onnx.json" ; echo "voice $stem skipped" ; } ; \
           done ; \
    fi
COPY . .
EXPOSE 8210
# Use standard asyncio event loop — uvloop has issues with async subprocess
# pipes which breaks the claude CLI integration.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8210", "--loop", "asyncio"]
