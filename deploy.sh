#!/bin/bash
set -e
# --- NEW: Docker Dependency Check ---
echo "🔍 Checking for Docker and Dependencies..."

# Check for Docker
if ! [ -x "$(command -v docker)" ]; then
    echo "⚠️  Docker is not installed."
    read -p "Do you want to install Docker now? (y/n): " INSTALL_DOCKER
    if [[ $INSTALL_DOCKER =~ ^[Yy]$ ]]; then
        echo "Installing Docker..."
        curl -fsSL https://get.docker.com -o get-docker.sh
        sudo sh get-docker.sh
        sudo usermod -aG docker $USER
        echo "✅ Docker installed. You might need to log out and back in for group changes."
    else
        echo "❌ Docker is required. Exiting."
        exit 1
    fi
fi

# Check for htpasswd (apache2-utils)
if ! [ -x "$(command -v htpasswd)" ]; then
    echo "⚠️  htpasswd command not found."
    sudo apt-get update && sudo apt-get install -y apache2-utils
    echo "✅ htpasswd installed."
fi

# Get the directory where THIS script is located
PROJECT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"

echo "-------------------------------------------------------"
echo "   🛡️  Titan Semrush VPS - Setup Wizard"
echo "-------------------------------------------------------"
echo "📍 Project Directory: $PROJECT_DIR"

# 1. Ask for the Number of Users
read -p "👥 How many users do you want to create? [5]: " USER_COUNT
USER_COUNT=${USER_COUNT:-5}

# 2. Admin Credentials
read -p "🛠️  Enter admin username [admin]: " ADMIN_USERNAME
ADMIN_USERNAME=${ADMIN_USERNAME:-admin}
read -s -p "🔐 Enter admin password [admin123]: " ADMIN_PASSWORD
echo
ADMIN_PASSWORD=${ADMIN_PASSWORD:-admin123}
SESSION_SECRET=$(openssl rand -hex 24 2>/dev/null || date +%s%N)

# 3. Collect Passwords for each user
declare -A USER_CREDS
for ((i=1; i<=$USER_COUNT; i++)); do
    read -p "🔑 Enter password for user$i [0011]: " PASS
    USER_CREDS["user$i"]=${PASS:-0011}
done

# 4. Show Summary and Confirm
echo -e "\n--- Setup Summary ---"
echo "Admin: $ADMIN_USERNAME"
for USER in "${!USER_CREDS[@]}"; do
    echo "$USER: ${USER_CREDS[$USER]}"
done
echo "----------------------"
read -p "Press Enter to create these users and start deployment..."

# 5. Setup .htpasswd
HTPASSWD_FILE="$PROJECT_DIR/.htpasswd"
echo "🔐 Generating .htpasswd file..."

# Create/Overwrite file with first user
FIRST_USER="user1"
htpasswd -bc "$HTPASSWD_FILE" "$FIRST_USER" "${USER_CREDS[$FIRST_USER]}"

# Add remaining users
for ((i=2; i<=$USER_COUNT; i++)); do
    USER_NAME="user$i"
    htpasswd -b "$HTPASSWD_FILE" "$USER_NAME" "${USER_CREDS[$USER_NAME]}"
done
chmod 644 "$HTPASSWD_FILE"

# 6. Create admin env and state
USER_MAP_ENTRIES=""
for ((i=1; i<=$USER_COUNT; i++)); do
    USER_MAP_ENTRIES+="user$i:chrome_u$i,"
done
USER_MAP_ENTRIES="${USER_MAP_ENTRIES%,}"

cat <<EOF > "$PROJECT_DIR/.admin.env"
ADMIN_USERNAME=$ADMIN_USERNAME
ADMIN_PASSWORD=$ADMIN_PASSWORD
SESSION_SECRET=$SESSION_SECRET
STATE_FILE=/data/state.json
USER_MAP=$USER_MAP_ENTRIES
LISTEN_PORT=8081
EOF
chmod 600 "$PROJECT_DIR/.admin.env"

mkdir -p "$PROJECT_DIR/admin-data"
cat <<EOF > "$PROJECT_DIR/admin-data/state.json"
{
  "users": {
$(for ((i=1; i<=$USER_COUNT; i++)); do
    comma=","
    if [ "$i" -eq "$USER_COUNT" ]; then
        comma=""
    fi
    echo "    \"user$i\": {\"allowed\": false}$comma"
done)
  },
  "updated_at": $(date +%s)
}
EOF

# 7. Create data directories
echo "📂 Creating data folders..."
for ((i=1; i<=$USER_COUNT; i++)); do
    mkdir -p "$PROJECT_DIR/data/u$i"
done

# 8. Generate Sync Script (sync_users.sh)
# Note: We build the array string dynamically based on user count
SYNC_USERS_LIST=""
for ((i=2; i<=$USER_COUNT; i++)); do SYNC_USERS_LIST+="\"u$i\" "; done

cat <<EOF > "$PROJECT_DIR/sync_users.sh"
#!/bin/bash
set -e
PROJECT_DIR="$PROJECT_DIR"
SOURCE="\$PROJECT_DIR/data/u1"
USERS=($SYNC_USERS_LIST)

echo "--- Syncing Semrush Session from u1 to \${#USERS[@]} users ---"
for USER in "\${USERS[@]}"; do
    DEST="\$PROJECT_DIR/data/\$USER"
    echo "Copying to \$USER..."
    cp -ax "\$SOURCE/." "\$DEST/"
    find "\$DEST" -name "SingletonLock" -delete
    find "\$DEST" -name "SingletonCookie" -delete
    find "\$DEST" -name "SingletonSocket" -delete
done
chmod -R 777 "\$PROJECT_DIR/data"
RUNNING_SERVICES=\$(docker compose ps --services --status running | grep '^u[2-9]\$' || true)
if [ -n "\$RUNNING_SERVICES" ]; then
    cd "\$PROJECT_DIR" && docker compose restart \$RUNNING_SERVICES
else
    echo "No user containers are currently running, so no restart was needed."
fi
echo "✅ Sync Complete!"
EOF
chmod +x "$PROJECT_DIR/sync_users.sh"

# 9. Final Permissions and Launch
echo "🔒 Finalizing permissions..."
sudo chmod -R 777 "$PROJECT_DIR/data"

echo "🐳 Launching gateway and admin panel..."
cd "$PROJECT_DIR"

SERVICES="gateway admin"

# Check if we can run docker without sudo; if not, use sudo
if docker ps >/dev/null 2>&1; then
    docker compose pull
    docker compose up -d --force-recreate --remove-orphans $SERVICES
    docker compose stop $(for ((i=1; i<=$USER_COUNT; i++)); do echo -n "u$i "; done) || true
else
    sudo docker compose pull
    sudo docker compose up -d --force-recreate --remove-orphans $SERVICES
    sudo docker compose stop $(for ((i=1; i<=$USER_COUNT; i++)); do echo -n "u$i "; done) || true
fi

echo "-------------------------------------------------------"
echo "✅ DEPLOYMENT SUCCESSFUL"
echo "Portal URL: http://$(curl -s ifconfig.me):8080"
echo "Admin URL: http://$(curl -s ifconfig.me):8080/admin/"
echo "Users stay blocked until admin enables them."
echo "To sync users later, run: ./sync_users.sh"
echo "-------------------------------------------------------"
