#!/bin/bash
set -e

# Wait for database
echo "Waiting for postgres..."
while ! nc -z postgres_db 5432; do
  sleep 0.1
done
echo "PostgreSQL started"

# Apply migrations
echo "Applying database migrations..."
python manage.py migrate

# Start the server using the gunicorn installed in the Dockerfile
echo "Starting production server..."
exec gunicorn --bind 0.0.0.0:8000 config.wsgi:application