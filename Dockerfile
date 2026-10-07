# Full (non-slim) image: includes ImageMagick `convert`, used to resize JPGs
FROM python:3.11

ENV PYTHONUNBUFFERED True

WORKDIR /app

COPY requirements.txt ./

RUN pip install --no-cache-dir -r requirements.txt

COPY main.py .

ENTRYPOINT ["python", "main.py"]
CMD ["--verbose"]
