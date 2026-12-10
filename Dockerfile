FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Build the embedded Relate store and pre-compute eval results
RUN python scripts/build_world.py --force && python scripts/run_eval.py

# Hugging Face Spaces uses port 7860 by default; Render overrides via $PORT
ENV PORT=7860
EXPOSE 7860

CMD ["python", "server/main.py"]
