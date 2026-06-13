# Native Setup Guide — No Docker Required (WSL Ubuntu)

Since Docker image pulls are failing due to WSL2 networking issues, here is how to install everything natively. Run these commands in your **WSL Ubuntu terminal**, one section at a time.

---

## 1. PostgreSQL

```bash
# Install
sudo apt update
sudo apt install postgresql postgresql-contrib -y

# Start the service
sudo service postgresql start

# Configure the user and database to match your .env
sudo -u postgres psql -c "ALTER USER postgres WITH PASSWORD 'postgrespassword';"
sudo -u postgres psql -c "CREATE DATABASE video_infra;"
```

**Verify it works:**
```bash
sudo -u postgres psql -d video_infra -c "SELECT 1;"
```
You should see a table with `1` in it.

---

## 2. Redis

```bash
# Install
sudo apt install redis-server -y

# Start the service
sudo service redis-server start
```

**Verify it works:**
```bash
redis-cli ping
```
You should see `PONG`.

---

## 3. MinIO (S3 Mock)

```bash
# Download the MinIO binary
wget https://dl.min.io/server/minio/release/linux-amd64/minio -O ~/minio
chmod +x ~/minio

# Create a data directory
mkdir -p ~/minio-data

# Start MinIO in the background
MINIO_ROOT_USER=minioadmin MINIO_ROOT_PASSWORD=minioadminpassword ~/minio server ~/minio-data --console-address ":9001" &
```

**Verify it works:**
Open your Windows browser and go to `http://localhost:9001`. You should see the MinIO login page. Login with `minioadmin` / `minioadminpassword`.

> [!TIP]
> MinIO runs in the background with `&`. If you close the terminal, MinIO stops. To keep it running permanently, you can use `nohup`:
> ```bash
> nohup bash -c 'MINIO_ROOT_USER=minioadmin MINIO_ROOT_PASSWORD=minioadminpassword ~/minio server ~/minio-data --console-address ":9001"' > ~/minio.log 2>&1 &
> ```

---

## 4. Start Services Every Time You Open WSL

WSL doesn't auto-start services on boot. Add this to your `~/.bashrc` so they start automatically:

```bash
echo '# Auto-start dev services
sudo service postgresql start > /dev/null 2>&1
sudo service redis-server start > /dev/null 2>&1' >> ~/.bashrc
```

---

## 5. Run Django Migrations

Once all three services are running, go to your project and run:

```bash
cd /mnt/d/Video\ Infra
pipenv run python manage.py makemigrations
pipenv run python manage.py migrate
```

No changes to `.env` or `settings.py` are needed — the ports and credentials already match!
