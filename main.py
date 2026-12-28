from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_headers, get_http_request
from rate_limit import RateLimitMiddleware, client_ip, limiter
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse
import hashlib
import html
import os
import re
import secrets
import sqlite3
import sys
import tempfile

def database_path():
    app_dir = os.path.dirname(__file__)
    if os.access(app_dir, os.W_OK):
        return os.path.join(app_dir, "expenses.db")
    # Hosted platforms can make the code folder read-only. A temporary database lets the
    # server start, but its data is lost when the instance is replaced.
    print("WARNING: code folder is read-only; using a temporary database.", file=sys.stderr)
    return os.path.join(tempfile.gettempdir(), "expenses.db")

DB_PATH = database_path()
CATEGORIES_PATH = os.path.join(os.path.dirname(__file__), "categories.json")
OWNER_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{2,32}")

mcp = FastMCP("ExpenseTracker")

class InvalidInvite(ValueError):
    pass

@contextmanager
def db():
    '''Open a short-lived connection: commit on success, roll back on error, always close.'''
    # Each request gets its own connection; a writer waits up to 10s for another writer
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def init_db():
    with db() as c:
        # WAL lets users keep reading while another user is writing
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("""
            CREATE TABLE IF NOT EXISTS expenses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id TEXT NOT NULL DEFAULT '',
                date TEXT NOT NULL,
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                subcategory TEXT DEFAULT '',
                note TEXT DEFAULT ''
            )
        """)
        # Migrate databases created before owner_id existed
        columns = [row[1] for row in c.execute("PRAGMA table_info(expenses)")]
        if "owner_id" not in columns:
            c.execute("ALTER TABLE expenses ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''")
        c.execute("""
            CREATE TABLE IF NOT EXISTS invites(
                code_hash TEXT PRIMARY KEY,
                expires_at TEXT NOT NULL,
                used_by TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS api_keys(
                key_hash TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0
            )
        """)
        # Only one active key per owner; revoked keys remain for history
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_api_keys_active_owner
            ON api_keys(owner_id) WHERE revoked = 0
        """)

init_db()

def hash_secret(secret):
    return hashlib.sha256(secret.encode()).hexdigest()

def utc_now():
    return datetime.now(timezone.utc).isoformat()

def create_invite(days=7):
    '''Create a single-use invite code that expires after the given number of days.'''
    code = secrets.token_urlsafe(16)
    expires_at = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    with db() as c:
        c.execute("INSERT INTO invites(code_hash, expires_at) VALUES (?,?)", (hash_secret(code), expires_at))
    return code, expires_at

def register_owner(invite_code, owner_id):
    '''Consume an invite and create an API key for owner_id. Returns the raw key once.'''
    if not OWNER_ID_PATTERN.fullmatch(owner_id):
        raise ValueError("Owner ID must be 2-32 letters, digits, underscores or hyphens.")
    api_key = secrets.token_urlsafe(32)
    # db() commits on success and rolls back on error,
    # so a failed owner check does not burn the invite.
    with db() as c:
        cur = c.execute(
            "UPDATE invites SET used_by = ? WHERE code_hash = ? AND used_by IS NULL AND expires_at > ?",
            (owner_id, hash_secret(invite_code), utc_now())
        )
        if cur.rowcount == 0:
            raise InvalidInvite("Invite code is invalid, expired, or already used.")
        try:
            c.execute(
                "INSERT INTO api_keys(key_hash, owner_id, created_at) VALUES (?,?,?)",
                (hash_secret(api_key), owner_id, utc_now())
            )
        except sqlite3.IntegrityError:
            raise ValueError("That owner ID is already registered.")
    return api_key

def current_owner():
    '''Return the owner ID for the current request.'''
    # Set only on FastMCP Gateway with its Authentication on: the gateway then supplies the
    # signed-in user. Anywhere else a client could send this header and pose as anyone.
    if os.environ.get("TRUST_GATEWAY_IDENTITY", "").lower() == "true":
        actor = get_http_headers().get("horizon-actor")
        if not actor:
            raise PermissionError("No signed-in user. Check that Gateway Authentication is on.")
        # The colon keeps these separate from registered owner IDs
        return f"gateway:{actor}"
    auth = get_http_headers(include={"authorization"}).get("authorization", "")
    if not auth.startswith("Bearer "):
        raise PermissionError("Missing API key. Register at /register and send the key as a Bearer token.")
    with db() as c:
        row = c.execute(
            "SELECT owner_id FROM api_keys WHERE key_hash = ? AND revoked = 0",
            (hash_secret(auth[7:]),)
        ).fetchone()
    if row is None:
        limiter.record_failure(client_ip(get_http_request().scope))
        raise PermissionError("Invalid or revoked API key.")
    return row[0]

def register_page(message="", api_key=None):
    if api_key:
        body = f"<p><b>Your API key (shown once, save it now):</b></p><pre>{html.escape(api_key)}</pre>"
    else:
        body = f"<p style='color:#b00'>{html.escape(message)}</p>" if message else ""
    return f"""<!doctype html>
<title>Expense Tracker registration</title>
<h2>Expense Tracker registration</h2>
{body}
<form method="post" action="/register">
<label>Invite code <input name="invite" required></label><br><br>
<label>Owner ID <input name="owner_id" required pattern="[A-Za-z0-9_-]{{2,32}}"></label><br><br>
<button type="submit">Register</button>
</form>"""

@mcp.custom_route("/register", methods=["GET", "POST"])
async def register(request: Request) -> HTMLResponse:
    if request.method == "GET":
        return HTMLResponse(register_page())
    form = await request.form()
    try:
        # Database work runs in a worker thread so it cannot stall other users' requests
        api_key = await run_in_threadpool(
            register_owner, str(form.get("invite", "")).strip(), str(form.get("owner_id", "")).strip()
        )
    except ValueError as e:
        if isinstance(e, InvalidInvite):
            limiter.record_failure(client_ip(request.scope))
        return HTMLResponse(register_page(str(e)), status_code=400)
    return HTMLResponse(register_page(api_key=api_key))

@mcp.tool()
def add_expense(date, amount, category, subcategory="", note=""):
    '''Add a new expense entry to the database.'''
    owner_id = current_owner()
    with db() as c:
        cur = c.execute(
            "INSERT INTO expenses(owner_id, date, amount, category, subcategory, note) VALUES (?,?,?,?,?,?)",
            (owner_id, date, amount, category, subcategory, note)
        )
        return {"status": "ok", "id": cur.lastrowid}

def no_expenses_message(c, owner_id):
    if c.execute("SELECT 1 FROM expenses WHERE owner_id = ? LIMIT 1", (owner_id,)).fetchone():
        return "No expenses found for the selected dates or category."
    return "No expenses are registered with you."

@mcp.tool()
def list_expenses(start_date, end_date):
    '''List your expense entries within an inclusive date range.'''
    owner_id = current_owner()
    with db() as c:
        cur = c.execute(
            """
            SELECT id, owner_id, date, amount, category, subcategory, note
            FROM expenses
            WHERE owner_id = ? AND date BETWEEN ? AND ?
            ORDER BY id ASC
            """,
            (owner_id, start_date, end_date)
        )
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        return rows or no_expenses_message(c, owner_id)

@mcp.tool()
def summarize(start_date, end_date, category=None):
    '''Summarize your expenses by category within an inclusive date range.'''
    owner_id = current_owner()
    with db() as c:
        query = (
            """
            SELECT category, SUM(amount) AS total_amount
            FROM expenses
            WHERE owner_id = ? AND date BETWEEN ? AND ?
            """
        )
        params = [owner_id, start_date, end_date]

        if category:
            query += " AND category = ?"
            params.append(category)

        query += " GROUP BY category ORDER BY category ASC"

        cur = c.execute(query, params)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        return rows or no_expenses_message(c, owner_id)

@mcp.resource("expense://categories", mime_type="application/json")
def categories():
    # Read fresh each time so you can edit the file without restarting
    with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
        return f.read()

if __name__ == "__main__":
    mcp.run(
        transport="http",
        host=os.environ.get("MCP_HOST", "127.0.0.1"),
        port=int(os.environ.get("MCP_PORT", "8000")),
        middleware=[Middleware(RateLimitMiddleware)],
    )
