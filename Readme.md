🛡️ Semrush VPS Portal
An automated, multi-user Semrush access portal using Nginx as a gateway and Docker for isolated browser environments. This setup allows multiple users to share a single Semrush session securely and independently.

📦 Package Contents
deploy.sh: The interactive setup wizard that configures the environment, users, and security.

nginx.conf: The gateway configuration that routes users to their specific browser instances.

docker-compose.yml: The container architecture for the isolated browser environments.

🚀 Installation
1. Preparation
Upload the ZIP file to your VPS (preferably in your Home directory, e.g., /home/username/).

2. Deployment
Bash
# 1. Unzip the files
unzip semrush-vps.zip -d semrush-portal
cd semrush-portal

# 2. Make the script executable
chmod +x deploy.sh

# 3. Run the installer
./deploy.sh
🛠️ Usage Guide
Step 1: Initialize the Master Session (User1)
Open the URL provided by the script (e.g., http://your-vps-ip:8080).

Log in as user1 using the password you created during setup.

Inside the browser interface, log in to your Semrush Master Account.

Once successfully logged in, you can close the browser tab.

Step 2: Sync Sessions to Other Users
To propagate the login session to all other users (user2, user3, etc.):

Return to your terminal.

Run the newly generated sync script:

Bash
./sync_users.sh
All other users can now log in; they will find themselves already authenticated in Semrush.

💡 Technical Notes
Persistent Data: User data and cookies are stored in the data/ directory created by the script.

Security: The portal is protected via HTTP Basic Authentication. Passwords are encrypted in the .htpasswd file.

Scaling: To change the number of users or reset passwords, simply re-run ./deploy.sh.
