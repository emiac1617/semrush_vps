#!/usr/bin/env python3
import hashlib
import hmac
import http.client
import json
import os
import secrets
import shutil
import socket
import subprocess
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


DOCKER_SOCKET = os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock")
STATE_FILE = Path(os.environ.get("STATE_FILE", "/data/state.json"))
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "change-me-now")
LISTEN_HOST = os.environ.get("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8081"))
COOKIE_NAME = "semrush_admin_session"
USER_COOKIE_NAME = "semrush_user_session"
PROFILE_ROOT = Path(os.environ.get("PROFILE_ROOT", "/profiles"))
SYNC_SOURCE_USER = os.environ.get("SYNC_SOURCE_USER", "user1")
USER_AUTH_FILE = Path(os.environ.get("USER_AUTH_FILE", "/auth/.htpasswd"))


def load_user_map():
    raw = os.environ.get(
        "USER_MAP",
        "user1:chrome_u1,user2:chrome_u2,user3:chrome_u3,user4:chrome_u4,user5:chrome_u5",
    )
    user_map = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        user, container = item.split(":", 1)
        user_map[user.strip()] = container.strip()
    return user_map


USER_MAP = load_user_map()


def profile_dir_for(user):
    suffix = user.replace("user", "u", 1)
    return PROFILE_ROOT / suffix


def clear_directory(path):
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        return
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def cleanup_profile_artifacts(path):
    for pattern in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        for item in path.rglob(pattern):
            try:
                item.unlink()
            except FileNotFoundError:
                pass


def logout_user_profile(user):
    container = USER_MAP[user]
    status = DOCKER.inspect_container(container) or {"running": False}
    if status.get("running"):
        DOCKER.stop_container(container)
    target_path = profile_dir_for(user)
    clear_directory(target_path)
    cleanup_profile_artifacts(target_path)
    return {"logged_out": True, "message": f"{user} session cleared and container stopped."}


def logout_all_users():
    results = []
    for user in USER_MAP:
        results.append(logout_user_profile(user))
    state = read_state()
    for user in USER_MAP:
        state["users"][user]["allowed"] = False
    write_state(state)
    return results


def sync_profile_from_source(target_user):
    source_user = SYNC_SOURCE_USER
    if target_user == source_user:
        return {"synced": False, "message": f"{target_user} is the sync source."}
    if source_user not in USER_MAP:
        raise RuntimeError(f"Sync source user {source_user} is not configured.")

    source_container = USER_MAP[source_user]
    target_container = USER_MAP[target_user]

    source_status = DOCKER.inspect_container(source_container) or {"running": False}
    target_status = DOCKER.inspect_container(target_container) or {"running": False}
    source_was_running = bool(source_status.get("running"))
    target_was_running = bool(target_status.get("running"))

    if target_was_running:
        DOCKER.stop_container(target_container)
    if source_was_running:
        DOCKER.stop_container(source_container)

    source_path = profile_dir_for(source_user)
    target_path = profile_dir_for(target_user)
    if not source_path.exists():
        raise RuntimeError(f"Source profile path is missing: {source_path}")

    clear_directory(target_path)
    for child in source_path.iterdir():
        destination = target_path / child.name
        if child.is_dir() and not child.is_symlink():
            shutil.copytree(child, destination, symlinks=True)
        else:
            shutil.copy2(child, destination, follow_symlinks=False)
    cleanup_profile_artifacts(target_path)

    if source_was_running:
        DOCKER.start_container(source_container)

    return {
        "synced": True,
        "source_was_running": source_was_running,
        "target_was_running": target_was_running,
        "message": f"{target_user} refreshed from {source_user}.",
    }


def normalize_user(username):
    username = (username or "").strip()
    if username in USER_MAP:
        return username
    if username.startswith("user_"):
        alias = username.replace("user_", "user", 1)
        if alias in USER_MAP:
            return alias
    return username


class UnixHTTPConnection(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(DOCKER_SOCKET)


class DockerClient:
    def request(self, method, path, body=None):
        payload = None
        headers = {}
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))

        connection = UnixHTTPConnection("localhost")
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        response_body = response.read()
        connection.close()

        if response_body:
            try:
                parsed = json.loads(response_body.decode("utf-8"))
            except json.JSONDecodeError:
                parsed = response_body.decode("utf-8", errors="replace")
        else:
            parsed = None
        return response.status, parsed

    def inspect_container(self, container_name):
        status, body = self.request("GET", f"/containers/{container_name}/json")
        if status == 404:
            return None
        if status >= 400:
            raise RuntimeError(f"Docker inspect failed for {container_name}: {status} {body}")
        state = body.get("State", {})
        return {
            "name": container_name,
            "status": state.get("Status", "unknown"),
            "running": bool(state.get("Running")),
            "started_at": state.get("StartedAt", ""),
            "finished_at": state.get("FinishedAt", ""),
        }

    def start_container(self, container_name):
        return self.request("POST", f"/containers/{container_name}/start")

    def stop_container(self, container_name):
        return self.request("POST", f"/containers/{container_name}/stop?t=10")

    def restart_container(self, container_name):
        return self.request("POST", f"/containers/{container_name}/restart?t=10")


DOCKER = DockerClient()


def ensure_state():
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not STATE_FILE.exists():
        default_state = {
            "users": {user: {"allowed": False} for user in USER_MAP},
            "updated_at": int(time.time()),
        }
        STATE_FILE.write_text(json.dumps(default_state, indent=2))


def read_state():
    ensure_state()
    try:
        state = json.loads(STATE_FILE.read_text())
    except json.JSONDecodeError:
        state = {"users": {}, "updated_at": int(time.time())}
    users = state.setdefault("users", {})
    changed = False
    for user in USER_MAP:
        if user not in users:
            users[user] = {"allowed": False}
            changed = True
    if changed:
        write_state(state)
    return state


def write_state(state):
    state["updated_at"] = int(time.time())
    tmp_file = STATE_FILE.with_suffix(".tmp")
    tmp_file.write_text(json.dumps(state, indent=2))
    tmp_file.replace(STATE_FILE)


def load_user_credentials():
    credentials = {}
    if not USER_AUTH_FILE.exists():
        return credentials
    for line in USER_AUTH_FILE.read_text().splitlines():
        if not line or ":" not in line:
            continue
        username, password_hash = line.split(":", 1)
        credentials[username.strip()] = password_hash.strip()
    return credentials


def verify_apr1_password(password, stored_hash):
    if stored_hash.startswith("$apr1$"):
        parts = stored_hash.split("$")
        if len(parts) >= 4:
            salt = parts[2]
            result = subprocess.run(
                ["openssl", "passwd", "-apr1", "-salt", salt, password],
                check=False,
                capture_output=True,
                text=True,
            )
            return result.returncode == 0 and result.stdout.strip() == stored_hash
    return hmac.compare_digest(password, stored_hash)


def verify_user_credentials(username, password):
    stored_hash = load_user_credentials().get(username)
    if not stored_hash:
        return False
    return verify_apr1_password(password, stored_hash)


def sign_value(value):
    return hmac.new(SESSION_SECRET.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def build_signed_cookie(username, ttl_seconds):
    expires = str(int(time.time()) + ttl_seconds)
    payload = f"{username}:{expires}"
    signature = sign_value(payload)
    return f"{payload}:{signature}"


def build_session_cookie(username):
    return build_signed_cookie(username, 60 * 60 * 12)


def build_user_session_cookie(username):
    expires = str(int(time.time()) + 60 * 60 * 12)
    payload = f"{username}:{expires}"
    signature = sign_value(payload)
    return f"{payload}:{signature}"


def verify_signed_cookie(raw_cookie):
    if not raw_cookie:
        return None
    parts = raw_cookie.split(":")
    if len(parts) != 3:
        return None
    username, expires, signature = parts
    payload = f"{username}:{expires}"
    if not hmac.compare_digest(sign_value(payload), signature):
        return None
    if int(expires) < int(time.time()):
        return None
    return username


def verify_session_cookie(raw_cookie):
    username = verify_signed_cookie(raw_cookie)
    if username != ADMIN_USERNAME:
        return None
    return username


def verify_user_session_cookie(raw_cookie):
    username = verify_signed_cookie(raw_cookie)
    if username not in USER_MAP:
        return None
    return username


def html_page(title, body):
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f4f1ea;
      --card: #fffdf8;
      --ink: #1f2937;
      --muted: #6b7280;
      --line: #e5dccf;
      --accent: #14532d;
      --accent-soft: #d1fae5;
      --warn: #92400e;
      --warn-soft: #fef3c7;
      --danger: #991b1b;
      --danger-soft: #fee2e2;
      --shadow: 0 12px 40px rgba(31, 41, 55, 0.08);
      font-family: Georgia, "Times New Roman", serif;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background:
        radial-gradient(circle at top left, rgba(20, 83, 45, 0.10), transparent 30%),
        radial-gradient(circle at top right, rgba(146, 64, 14, 0.10), transparent 25%),
        var(--bg);
      color: var(--ink);
    }}
    .shell {{
      max-width: 1100px;
      margin: 0 auto;
      padding: 32px 20px 48px;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--line);
      border-radius: 20px;
      box-shadow: var(--shadow);
      overflow: hidden;
    }}
    .hero {{
      padding: 28px 28px 18px;
      border-bottom: 1px solid var(--line);
    }}
    .hero h1 {{
      margin: 0;
      font-size: 34px;
      line-height: 1.05;
    }}
    .hero p {{
      margin: 10px 0 0;
      color: var(--muted);
      font-size: 16px;
    }}
    .content {{
      padding: 24px 28px 30px;
    }}
    .flash {{
      margin: 0 0 18px;
      padding: 14px 16px;
      border-radius: 14px;
      background: var(--warn-soft);
      color: var(--warn);
      border: 1px solid rgba(146, 64, 14, 0.20);
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
    }}
    th, td {{
      text-align: left;
      padding: 14px 12px;
      border-bottom: 1px solid var(--line);
      vertical-align: top;
    }}
    th {{
      color: var(--muted);
      font-size: 12px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 6px 10px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 700;
    }}
    .ready {{
      background: var(--accent-soft);
      color: var(--accent);
    }}
    .blocked {{
      background: var(--danger-soft);
      color: var(--danger);
    }}
    .idle {{
      background: #eef2ff;
      color: #3730a3;
    }}
    .controls {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .controls form {{
      margin: 0;
    }}
    button {{
      border: 1px solid var(--line);
      background: white;
      color: var(--ink);
      padding: 10px 14px;
      border-radius: 12px;
      font: inherit;
      cursor: pointer;
    }}
    button.primary {{
      background: var(--accent);
      color: white;
      border-color: var(--accent);
    }}
    button.danger {{
      background: white;
      color: var(--danger);
      border-color: rgba(153, 27, 27, 0.25);
    }}
    .topbar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
      margin-bottom: 18px;
    }}
    .muted {{
      color: var(--muted);
      font-size: 14px;
    }}
    .login {{
      max-width: 460px;
      margin: 64px auto 0;
    }}
    label {{
      display: block;
      margin: 0 0 14px;
      font-size: 14px;
      color: var(--muted);
    }}
    input {{
      width: 100%;
      margin-top: 6px;
      padding: 12px 14px;
      border-radius: 12px;
      border: 1px solid var(--line);
      font: inherit;
    }}
    .row-note {{
      color: var(--muted);
      font-size: 13px;
      margin-top: 6px;
    }}
  </style>
</head>
<body>
  <div class="shell">
    {body}
  </div>
</body>
</html>"""


def render_login(error_message=""):
    flash = f'<div class="flash">{error_message}</div>' if error_message else ""
    body = f"""
    <div class="card login">
      <div class="hero">
        <h1>Semrush Admin</h1>
        <p>Control which users can log in and when each browser container is allowed to run.</p>
      </div>
      <div class="content">
        {flash}
        <form method="post" action="/admin/login">
          <label>Username
            <input type="text" name="username" autocomplete="username" required>
          </label>
          <label>Password
            <input type="password" name="password" autocomplete="current-password" required>
          </label>
          <button class="primary" type="submit">Sign In</button>
        </form>
      </div>
    </div>
    """
    return html_page("Semrush Admin Login", body)


def render_portal_login(error_message=""):
    flash = f'<div class="flash">{error_message}</div>' if error_message else ""
    body = f"""
    <div class="card login">
      <div class="hero">
        <h1>Semrush Portal</h1>
        <p>Sign in with your assigned user account to open your browser workspace.</p>
      </div>
      <div class="content">
        {flash}
        <form method="post" action="/login">
          <label>Username
            <input type="text" name="username" autocomplete="username" required>
          </label>
          <label>Password
            <input type="password" name="password" autocomplete="current-password" required>
          </label>
          <button class="primary" type="submit">Open Workspace</button>
        </form>
      </div>
    </div>
    """
    return html_page("Semrush Portal Login", body)


def render_user_logout_page(user):
    body = f"""
    <div class="card login">
      <div class="hero">
        <h1>Session Closed</h1>
        <p>{user} has been logged out.</p>
      </div>
      <div class="content">
        <div class="muted">Your browser session was cleared and access was blocked. Ask the admin to start your session again when you need access.</div>
      </div>
    </div>
    """
    return html_page("Session Closed", body)


def render_dashboard(state, statuses, flash_message=""):
    rows = []
    for user, container in USER_MAP.items():
        allowed = state["users"].get(user, {}).get("allowed", False)
        status = statuses.get(user, {"status": "missing", "running": False})
        state_text = status.get("status", "unknown")
        access_badge = (
            '<span class="badge ready">Allowed</span>'
            if allowed
            else '<span class="badge blocked">Blocked</span>'
        )
        container_badge_class = "ready" if status.get("running") else "idle"
        rows.append(
            f"""
            <tr>
              <td>
                <strong>{user}</strong>
                <div class="row-note">{container}</div>
              </td>
              <td>{access_badge}</td>
              <td><span class="badge {container_badge_class}">{state_text}</span></td>
              <td>
                <div class="controls">
                  <form method="post" action="/admin/users/{user}/toggle">
                    <button type="submit" class="primary">{'Disable Login' if allowed else 'Enable Login'}</button>
                  </form>
                  <form method="post" action="/admin/users/{user}/start">
                    <button type="submit">Start</button>
                  </form>
                  <form method="post" action="/admin/users/{user}/restart">
                    <button type="submit">Restart</button>
                  </form>
                  <form method="post" action="/admin/users/{user}/logout">
                    <button type="submit" class="danger">Logout</button>
                  </form>
                  <form method="post" action="/admin/users/{user}/stop">
                    <button type="submit" class="danger">Stop</button>
                  </form>
                </div>
              </td>
            </tr>
            """
        )

    flash = f'<div class="flash">{flash_message}</div>' if flash_message else ""
    body = f"""
    <div class="card">
      <div class="hero">
        <div class="topbar">
          <div>
            <h1>Semrush Control Room</h1>
            <p>Users stay blocked until you explicitly enable them. Container state and login access are managed independently.</p>
          </div>
          <div class="controls">
            <form method="post" action="/admin/users/logout-all">
              <button type="submit" class="danger">Logout All Users</button>
            </form>
            <form method="post" action="/admin/logout">
              <button type="submit">Log Out</button>
            </form>
          </div>
        </div>
      </div>
      <div class="content">
        {flash}
        <div class="muted">Start enables login access and boots the user's browser. Stop blocks access again and powers the container down. Logout clears the saved browser session and blocks access until the admin starts the user again. Users can also open /logout to end their own session.</div>
        <table>
          <thead>
            <tr>
              <th>User</th>
              <th>Login Gate</th>
              <th>Container</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {''.join(rows)}
          </tbody>
        </table>
      </div>
    </div>
    """
    return html_page("Semrush Admin", body)


class AdminHandler(BaseHTTPRequestHandler):
    server_version = "SemrushAdmin/1.0"

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} - {fmt % args}")

    def send_html(self, status_code, html, headers=None):
        encoded = html.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(encoded)

    def send_text(self, status_code, text, headers=None):
        encoded = text.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(encoded)

    def redirect(self, location, headers=None):
        self.send_response(302)
        self.send_header("Location", location)
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()

    def read_form(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        return {key: values[0] for key, values in parse_qs(raw).items()}

    def get_cookie(self, name):
        raw_cookie = self.headers.get("Cookie")
        if not raw_cookie:
            return None
        jar = cookies.SimpleCookie()
        jar.load(raw_cookie)
        morsel = jar.get(name)
        return morsel.value if morsel else None

    def admin_session(self):
        return verify_session_cookie(self.get_cookie(COOKIE_NAME))

    def user_session(self):
        return verify_user_session_cookie(self.get_cookie(USER_COOKIE_NAME))

    def require_admin(self):
        session = self.admin_session()
        if session:
            return session
        self.redirect("/admin/")
        return None

    def user_statuses(self):
        statuses = {}
        for user, container in USER_MAP.items():
            try:
                statuses[user] = DOCKER.inspect_container(container) or {
                    "status": "missing",
                    "running": False,
                }
            except RuntimeError as exc:
                statuses[user] = {"status": f"error: {exc}", "running": False}
        return statuses

    def handle_user_auth(self):
        username = self.user_session()
        if not username:
            self.send_text(401, "Login required.\n")
            return
        state = read_state()
        if username not in USER_MAP:
            self.send_text(403, "Unknown user.\n")
            return
        allowed = state["users"].get(username, {}).get("allowed", False)
        if not allowed:
            self.send_text(403, "Access blocked by admin.\n")
            return
        container = USER_MAP[username]
        try:
            status = DOCKER.inspect_container(container)
        except RuntimeError:
            self.send_text(403, "Container status check failed.\n")
            return
        if not status or not status.get("running"):
            self.send_text(403, "Container is offline. Ask admin to start it.\n")
            return
        self.send_text(200, "ok\n", headers={"X-Auth-User": username})

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self.send_text(200, "ok\n")
            return
        if parsed.path == "/login":
            self.send_html(200, render_portal_login())
            return
        if parsed.path == "/logout":
            username = self.user_session()
            headers = {
                "Set-Cookie": f"{USER_COOKIE_NAME}=deleted; Max-Age=0; Path=/; SameSite=Lax"
            }
            if not username:
                self.redirect("/login", headers=headers)
                return
            state = read_state()
            state["users"][username]["allowed"] = False
            write_state(state)
            logout_user_profile(username)
            self.send_html(200, render_user_logout_page(username), headers=headers)
            return
        if parsed.path == "/auth/user":
            self.handle_user_auth()
            return
        if parsed.path in ("/admin", "/admin/"):
            if self.admin_session():
                state = read_state()
                html = render_dashboard(state, self.user_statuses())
                self.send_html(200, html)
            else:
                self.send_html(200, render_login())
            return
        if parsed.path.startswith("/admin"):
            if not self.admin_session():
                self.redirect("/admin/")
                return
            state = read_state()
            self.send_html(200, render_dashboard(state, self.user_statuses()))
            return
        self.send_text(404, "Not found\n")

    def do_POST(self):
        parsed = urlparse(self.path)

        if parsed.path == "/login":
            form = self.read_form()
            username = normalize_user(form.get("username", ""))
            password = form.get("password", "")
            if not verify_user_credentials(username, password):
                self.send_html(401, render_portal_login("Invalid user credentials."))
                return
            user_cookie = build_user_session_cookie(username)
            headers = {
                "Set-Cookie": f"{USER_COOKIE_NAME}={user_cookie}; HttpOnly; Path=/; SameSite=Lax"
            }
            self.redirect("/", headers=headers)
            return

        if parsed.path == "/admin/login":
            form = self.read_form()
            if (
                form.get("username") == ADMIN_USERNAME
                and form.get("password") == ADMIN_PASSWORD
            ):
                session_cookie = build_session_cookie(ADMIN_USERNAME)
                headers = {
                    "Set-Cookie": f"{COOKIE_NAME}={session_cookie}; HttpOnly; Path=/; SameSite=Lax"
                }
                self.redirect("/admin/", headers=headers)
                return
            self.send_html(401, render_login("Invalid admin credentials."))
            return

        if parsed.path == "/admin/logout":
            headers = {
                "Set-Cookie": f"{COOKIE_NAME}=deleted; Max-Age=0; Path=/; SameSite=Lax"
            }
            self.redirect("/admin/", headers=headers)
            return

        if not self.require_admin():
            return

        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) == 3 and parts[0] == "admin" and parts[1] == "users" and parts[2] == "logout-all":
            logout_all_users()
            state = read_state()
            self.send_html(
                200,
                render_dashboard(
                    state,
                    self.user_statuses(),
                    "All user sessions were cleared and access was blocked.",
                ),
            )
            return
        if len(parts) == 4 and parts[0] == "admin" and parts[1] == "users":
            user = normalize_user(parts[2])
            action = parts[3]
            if user not in USER_MAP:
                self.send_text(404, "Unknown user\n")
                return

            flash = ""
            state = read_state()

            if action == "toggle":
                current = state["users"][user].get("allowed", False)
                state["users"][user]["allowed"] = not current
                write_state(state)
                flash = f"{user} login gate set to {'allowed' if not current else 'blocked'}."
            else:
                container = USER_MAP[user]
                if action == "start":
                    state["users"][user]["allowed"] = True
                    write_state(state)
                    sync_message = ""
                    if user != SYNC_SOURCE_USER:
                        try:
                            sync_result = sync_profile_from_source(user)
                            if sync_result.get("synced"):
                                sync_message = f"{sync_result['message']} "
                        except RuntimeError as exc:
                            sync_message = f"Profile sync warning: {exc}. "
                    status, _ = DOCKER.start_container(container)
                    flash = f"{sync_message}{user} access enabled and container start requested."
                    if status not in (204, 304):
                        flash = f"{sync_message}{user} access enabled, but container start returned status {status}."
                elif action == "stop":
                    state["users"][user]["allowed"] = False
                    write_state(state)
                    status, _ = DOCKER.stop_container(container)
                    flash = f"{user} access blocked and container stop requested."
                    if status not in (204, 304):
                        flash = f"{user} access blocked, but container stop returned status {status}."
                elif action == "restart":
                    status, _ = DOCKER.restart_container(container)
                    flash = f"{user} container restart requested."
                    if status not in (204, 304):
                        flash = f"{user} container restart returned status {status}."
                elif action == "logout":
                    state["users"][user]["allowed"] = False
                    write_state(state)
                    logout_user_profile(user)
                    flash = f"{user} session cleared, container stopped, and access blocked."
                else:
                    self.send_text(404, "Unknown action\n")
                    return

            state = read_state()
            self.send_html(200, render_dashboard(state, self.user_statuses(), flash))
            return

        self.send_text(404, "Not found\n")


def main():
    ensure_state()
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), AdminHandler)
    print(f"Semrush admin listening on http://{LISTEN_HOST}:{LISTEN_PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
