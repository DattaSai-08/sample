FROM python:3.13-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

# Set work directory
WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install python dependencies
RUN pip install --upgrade pip && pip install pipenv
COPY Pipfile Pipfile.lock /app/
RUN pipenv install --system --deploy

# Install gunicorn for production
RUN pip install gunicorn

# Copy project files
COPY . /app/

# Expose Django port
EXPOSE 8000

# Run entrypoint
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "config.wsgi:application"]
