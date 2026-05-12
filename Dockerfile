FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY alphabet_poster_app.py alphabet_poster_generator.py ./
COPY comfyui_workflows ./comfyui_workflows
COPY reference_samples ./reference_samples

RUN mkdir -p /app/alphabet_posters

EXPOSE 8501

CMD ["streamlit", "run", "alphabet_poster_app.py", "--server.address", "0.0.0.0", "--server.port", "8501"]
