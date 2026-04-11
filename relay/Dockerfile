FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# relay.py is copied into relay/ by the deploy script
COPY relay.py .

EXPOSE 8080

CMD ["uvicorn", "relay:app", "--host", "0.0.0.0", "--port", "8080"]
