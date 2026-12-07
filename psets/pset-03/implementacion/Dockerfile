FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY dominio ./dominio
COPY casos_de_uso ./casos_de_uso
COPY adaptadores ./adaptadores
COPY simulacion.py .
USER 65534:65534
CMD ["python", "simulacion.py"]
