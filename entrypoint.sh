#!/bin/bash
set -e

# Wait for database
echo "Waiting for postgres..."
while ! nc -z db 5432; do
  sleep 0.1
done
echo "PostgreSQL started"

# Run migrations only for the web server, not for celery workers
if [ "$1" = "gunicorn" ]; then
    echo "Applying database migrations..."
    python manage.py migrate
fi

# Execute the command passed by Docker (gunicorn, celery worker, celery beat, etc.)
echo "Executing: $@"
exec "$@"