#!/bin/bash
set -e

# Wait for database (F-019: Belt-and-suspenders fallback).
# Docker Compose healthchecks already gate this container's start,
# but this loop provides an additional safety net in case the
# compose file is run without healthcheck support.
echo "Waiting for postgres..."
while ! nc -z db 5432; do
  sleep 0.1
done
echo "PostgreSQL started"

# Run migrations only for the web server, not for celery workers
if [ "$1" = "gunicorn" ]; then
    echo "Applying database migrations..."
    python manage.py migrate
    
    echo "Collecting static files..."
    python manage.py collectstatic --noinput
fi

# Execute the command passed by Docker (gunicorn, celery worker, celery beat, etc.)
echo "Executing: $@"
exec "$@"