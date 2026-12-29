FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHROME_BIN=/usr/bin/chromium \
    CHROMEDRIVER_PATH=/usr/bin/chromedriver

WORKDIR /app

# Install Chromium and its matching ChromeDriver for Selenium.
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    chromium-driver \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies first to make rebuilds more efficient.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN pip uninstall -y websocket && pip install --no-cache-dir --force-reinstall --no-deps websocket-client

# Copy the application source.
COPY . .

EXPOSE 10000

# Render supplies PORT. The fallback is useful for local Docker runs.
ENV NO_BROWSER=1

CMD ["sh", "-c", "streamlit run 'ANV Dashboard.py' --server.port ${PORT:-10000} --server.address 0.0.0.0"]
