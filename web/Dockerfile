# Usamos una imagen base de Python oficial ligera
FROM python:3.12-slim

# Instalamos solo la librería de runtime necesaria para PostgreSQL
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Directorio de trabajo
WORKDIR /app

# Copiamos requerimientos e instalamos
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Creamos usuario y grupo sin privilegios
RUN groupadd --system appgroup \
    && useradd --system --gid appgroup --no-create-home appuser \
    && chown appuser:appgroup /app

# Copiamos el resto del código asignando propiedad al usuario no privilegiado
COPY --chown=appuser:appgroup . .

# Variables de entorno para Python y logs en tiempo real sin buffer
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Exponemos el puerto
EXPOSE 5000

# Ejecutamos como usuario no privilegiado
USER appuser

# Inicializamos la BD de forma idempotente antes de lanzar Gunicorn (evita condición de carrera entre workers)
CMD ["sh", "-c", "python init_db.py && exec gunicorn --bind 0.0.0.0:5000 --workers 4 --access-logfile - --error-logfile - --capture-output --enable-stdio-inheritance app:app"]
