FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir paho-mqtt==2.1.0
WORKDIR /app
COPY aton_bridge.py /app/aton_bridge.py
VOLUME ["/data"]
CMD ["python", "/app/aton_bridge.py", "/config/config.ini"]
