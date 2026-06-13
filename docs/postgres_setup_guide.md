# Native PostgreSQL Setup Guide (WSL Ubuntu)

If you are facing issues with Docker in WSL and prefer to run PostgreSQL directly on your Ubuntu subsystem, follow these steps exactly. This will configure the database to perfectly match the credentials we already set in your `.env` file.

### Step 1: Install PostgreSQL
Open your WSL Ubuntu terminal and run the following commands to update your package lists and install Postgres:

```bash
sudo apt update
sudo apt install postgresql postgresql-contrib -y
```
*(If prompted with `Do you want to continue? [Y/n]`, type `Y` and press Enter).*

### Step 2: Start the Database Service
In WSL, background services don't always start automatically. Start PostgreSQL manually:

```bash
sudo service postgresql start
```
*(You should see `* Starting PostgreSQL 14 database server` or similar).*

### Step 3: Access the Postgres Shell
Switch to the default `postgres` system user and open the database prompt:

```bash
sudo -i -u postgres
psql
```
*(Your prompt will change to `postgres=#`)*

### Step 4: Configure the User and Database
Now we need to create the database and set the password to match exactly what your Django `.env` file is looking for (`video_infra` and `postgrespassword`).

Run these exact commands one by one inside the `postgres=#` prompt:

1. **Set the password for the default 'postgres' user:**
   ```sql
   ALTER USER postgres WITH PASSWORD 'postgrespassword';
   ```
   *(You should see `ALTER ROLE`)*

2. **Create the Django database:**
   ```sql
   CREATE DATABASE video_infra;
   ```
   *(You should see `CREATE DATABASE`)*

3. **Grant permissions:**
   ```sql
   GRANT ALL PRIVILEGES ON DATABASE video_infra TO postgres;
   ```
   *(You should see `GRANT`)*

4. **Exit the Postgres prompt:**
   ```sql
   \q
   ```

5. **Exit the postgres system user:**
   ```bash
   exit
   ```

### Step 5: (Optional) Make sure it starts automatically
Because WSL doesn't use standard `systemd` on older versions, you may need to run `sudo service postgresql start` every time you restart your computer. 

To test that everything worked, you can now try running your Django migrations again!

```bash
pipenv run python manage.py migrate
```

> [!NOTE]
> **What about Redis and MinIO?**
> If you are dropping Docker completely, you will also need to natively install Redis (`sudo apt install redis-server`) and MinIO. If Docker is working for those, you can leave them in the `docker-compose.yml` and just comment out the `db:` section!
