# rclone CLI (static binary) for streaming Gofile imports straight to the
# remote (`rclone rcat`), without staging whole files in the mount's VFS cache.
FROM rclone/rclone:1.76.1 AS rclone

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY cloud-panel/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY common ./common
RUN pip install --no-cache-dir ./common

COPY cloud-panel/cloud_panel ./cloud_panel
COPY cloud-panel/build.py ./build.py
RUN python build.py
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
RUN mkdir -p /app/data /run/secrets && chown nobody:nogroup /app/data

USER nobody

CMD ["python", "-m", "cloud_panel"]
