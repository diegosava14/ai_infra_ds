FROM python:3.12-slim

WORKDIR /app

COPY art.py .

CMD ["python", "art.py"]
