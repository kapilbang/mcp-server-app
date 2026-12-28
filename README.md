# Expense Tracker MCP Server

A multi-user expense tracker exposed as a [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server, built with [FastMCP](https://gofastmcp.com) and SQLite. Add, list and summarize expenses by chatting with an MCP client such as VS Code.

## Features

- MCP over HTTP, for local or remote clients
- Per-user API keys, issued through single-use invite codes
- Each user sees only their own expenses
- Concurrent access using SQLite WAL mode
- Per-IP rate limiting and temporary blocking after repeated failures

## Tools

| Tool | Arguments | Description |
|---|---|---|
| `add_expense` | `date`, `amount`, `category`, `subcategory?`, `note?` | Add an expense |
| `list_expenses` | `start_date`, `end_date` | List expenses in a date range |
| `summarize` | `start_date`, `end_date`, `category?` | Total expenses by category |

Dates use the `YYYY-MM-DD` format and ranges include both ends. Suggested categories and subcategories are in [categories.json](categories.json), also available as the `expense://categories` resource. They are not enforced.

## Quick start

You need Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kapilbang/mcp-server-app.git
cd mcp-server-app
uv run main.py
```

The server listens on `http://127.0.0.1:8000`, with the MCP endpoint at `/mcp`. The database, `expenses.db`, is created on first run.

## Register a user

1. On the server machine, create an invite code:

   ```bash
   uv run manage_keys.py invite
   ```

2. Open `http://127.0.0.1:8000/register` and enter the invite code and an owner ID (2-32 letters, digits, `_` or `-`; case-sensitive).
3. Save the API key. It is shown only once.

Clients send the key with every request as `Authorization: Bearer <key>`.

## Connect from VS Code

Start the server first. VS Code does not start an HTTP server for you.

### Copilot sessions

Copilot sessions cannot prompt for a header value, so store the key in an environment variable named `EXPENSE_API_KEY`. Then add this to `~/.copilot/mcp-config.json`:

```json
{
  "mcpServers": {
    "ExpenseTracker": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer ${EXPENSE_API_KEY}" },
      "tools": ["*"]
    }
  }
}
```

Restart VS Code so it picks up the variable.

### Local sessions

The included [.vscode/mcp.json](.vscode/mcp.json) prompts for the key when the server starts. Run **MCP: List Servers**, choose **ExpenseTracker**, then **Start Server**. VS Code has deprecated the Local harness.

## Manage keys

| Command | Description |
|---|---|
| `uv run manage_keys.py invite --days 7` | Create a single-use invite code (default: 7 days) |
| `uv run manage_keys.py list` | List users and key status |
| `uv run manage_keys.py revoke <owner_id>` | Revoke a user's key |

After revoking, the same owner ID can be registered again with a new invite, and it keeps the existing expenses.

## Configuration

Set these environment variables before starting the server.

| Variable | Default | Description |
|---|---|---|
| `MCP_HOST` | `127.0.0.1` | Address to listen on |
| `MCP_PORT` | `8000` | Port to listen on |
| `MCP_REQUESTS_PER_MINUTE` | `10` | HTTP requests allowed per IP per minute |
| `MCP_MAX_FAILURES` | `3` | Wrong keys or invite codes before an IP is blocked |
| `MCP_BLOCK_MINUTES` | `5` | Block length, and the period over which failures are counted |
| `MCP_PROXY_HOPS` | `1` | Trusted proxies in front of the server |
| `TRUST_GATEWAY_IDENTITY` | off | Set to `true` only on FastMCP Gateway, to identify users by their Gateway sign-in |

One tool call can take several HTTP requests, so the default of 10 per minute is strict. Raise it if normal use returns HTTP 429.

## Deploy to FastMCP Gateway

On [FastMCP Gateway](https://docs.horizon.prefect.io), users are identified by their Gateway sign-in, so invite codes, API keys and `/register` are not used.

1. Deploy the repository with the entrypoint `main.py:mcp`.
2. Keep **Gateway Authentication** turned on.
3. Add the environment variable `TRUST_GATEWAY_IDENTITY` with the value `true`, then redeploy.
4. To give someone access, invite them to your Gateway organization.

Connect a client to `https://<server-name>.fastmcp.app/mcp` and sign in when asked.

**Never set `TRUST_GATEWAY_IDENTITY` with Gateway Authentication off, or on your own server.** Clients could then pose as any user.

The hosted database is temporary: expenses can disappear, or differ between requests. Use it for testing only.

## Security notes

- **Proxy setting:** if clients connect directly, set `MCP_PROXY_HOPS=0`. Otherwise they can fake their IP with an `X-Forwarded-For` header and avoid blocking.
- **HTTPS:** the server speaks plain HTTP. For remote access, put it behind a reverse proxy that provides HTTPS.
- **Rate limits:** they are kept in memory and reset on restart. They apply only when you start the server with `main.py`, not when a hosting platform imports `main.py:mcp`.
- **Invites:** anyone with an invite can claim an owner ID that has no active key, including a revoked one, and see its expenses. Share invites only with people you trust.
- **Storage:** API keys and invite codes are stored as SHA-256 hashes. Do not commit `expenses.db`.
- **Hosted platforms:** if the code folder is read-only, the server uses a temporary database. Users, keys and expenses in it can be lost at any time, so this is for trial deployments only.
- **Scaling:** SQLite allows one write at a time. Use a database server if you need several server instances or heavy writing.

## Project structure

| File | Purpose |
|---|---|
| `main.py` | MCP tools, authentication and registration page |
| `rate_limit.py` | Per-IP rate limiting and blocking |
| `manage_keys.py` | Admin commands for invites and keys |
| `categories.json` | Expense categories |
