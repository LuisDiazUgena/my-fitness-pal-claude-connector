# MyFitnessPal connector for Claude

A small [MCP](https://modelcontextprotocol.io) server that lets any Claude conversation read your **MyFitnessPal** food diary and log food in it. Ask Claude for a calorie estimate of what you ate, tell it the date and meal, and it adds it to your diary:

> **You:** How many calories in a plate of lentils with chorizo, about 400 g?
> **Claude:** About 560 kcal: 32 g protein, 55 g carbs, 22 g fat.
> **You:** Add it to yesterday's dinner.
> **Claude:** Done: logged in Dinner on 2026-03-01 (entry `c405…`). Yesterday's total is now 2,140 kcal.

## Tools

| Tool | What it does |
|---|---|
| `log_quick_add` | Adds a **Quick add** entry (calories and, optionally, protein, carbs and fat in grams) on a date and meal. |
| `get_diary` | The food logged on a day, by meal, with calories, macros and the day's totals. |
| `get_meals` | The meals of your diary (e.g. Breakfast, Lunch, Dinner, Snacks) and today's date. |
| `delete_entry` | Deletes one entry, to undo a wrong log. |

Dates are `YYYY-MM-DD`, or `today` / `yesterday` (also `hoy` / `ayer`). Meals can be given by their name in your diary, by position (0 = the first one) or with a common name in English or Spanish (`desayuno`, `comida`, `cena`, `merienda`…).

Quick add entries have no description in MyFitnessPal: they show up as "Quick add" with their calories and macros. MyFitnessPal lists Quick add as a Premium feature; it may not work on free accounts.

## How it works

MyFitnessPal has no public API. The connector uses the endpoints of MyFitnessPal's own web app with the session cookie of a logged-in browser:

- `GET /api/services/diary/read_diary` reads a day of the diary.
- `POST /api/services/diary` adds an entry (`type: quick_add`).
- `DELETE /api/services/diary/{id}` deletes one.
- `GET /api/services/users` reads your meal names.

MyFitnessPal renews the session cookie on every visit; the renewed cookie is saved in `.mfp-session.json`, so the session lasts as long as the connector keeps being used. If it expires anyway (for example, after logging out in the browser), the tools answer with an error until a new cookie is set.

The server speaks MCP over Streamable HTTP. Claude reaches it at `https://<your domain>/mcp/<CONNECTOR_TOKEN>`: the random token in the URL is what keeps the connector private, so only serve it over HTTPS and never share the URL.

## Setup

Requires Python 3.10 or newer, and a way to reach the server from the internet over HTTPS (Claude connects to it from Anthropic's servers), such as a [Cloudflare tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/).

```bash
git clone https://github.com/LuisDiazUgena/my-fitness-pal-claude-connector.git ~/my-fitness-pal-claude-connector
cd ~/my-fitness-pal-claude-connector
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env    # then fill it in
.venv/bin/python server.py
curl http://127.0.0.1:8791/health         # → ok
```

### Settings (`.env`)

| Setting | What it is |
|---|---|
| `MFP_SESSION_COOKIE` | Log in at [myfitnesspal.com](https://www.myfitnesspal.com), open the developer tools (F12) → **Network**, reload, click a request to `www.myfitnesspal.com` and copy the value of its `Cookie` request header. The `__Secure-next-auth.session-token` value alone is enough. |
| `CONNECTOR_TOKEN` | A long random secret for the URL: `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. |
| `HOST`, `PORT` | Where the server listens (default `127.0.0.1:8791`). Use `0.0.0.0` if the tunnel runs on another machine of your network. |
| `TIMEZONE` | Time zone for `today` / `yesterday`, e.g. `Europe/Madrid` (default: the machine's). |
| `ALLOWED_HOSTS` | Optional. Comma-separated `Host` headers to accept (e.g. `mfp.example.com`); others are rejected. |
| `SMTP_USER`, `SMTP_PASSWORD`, `NOTIFY_TO` | Optional. When set, an email is sent to `NOTIFY_TO` when the MyFitnessPal session expires: once per expiry, found by a tool call or by the daily check. Gmail is used by default, with an [app password](https://myaccount.google.com/apppasswords); for another provider, also set `SMTP_HOST` and `SMTP_PORT` (SSL). |

`.env` and `.mfp-session.json` are in `.gitignore`: they are credentials, so never commit them.

### Run it as a service (systemd)

```bash
cp deploy/systemd/mfp-claude-connector.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mfp-claude-connector
sudo loginctl enable-linger $USER                   # keep it running when you are not logged in
journalctl --user -u mfp-claude-connector -n 20
```

The units expect the project at `~/my-fitness-pal-claude-connector`.

A daily check at 08:30 renews the session and, if it has expired, emails you (see `SMTP_*` above) before you find out from Claude:

```bash
cp deploy/systemd/mfp-claude-connector-check.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mfp-claude-connector-check.timer
.venv/bin/python server.py --check                  # check now
```

**One session per program.** If another program also uses your MyFitnessPal account with a session cookie, do not copy its cookie: when two programs keep renewing the same session, MyFitnessPal invalidates it. Log in in a private window, copy the cookie from there and close the window without logging out.

### Publish it

Point a hostname of your tunnel to the server, e.g. `mfp.example.com` → `http://localhost:8791`. Then `https://mfp.example.com/health` should answer `ok`.

If the hostname is behind Cloudflare Access, add a **Bypass** policy for the path `/mcp/` (or leave the hostname out of Access): Claude cannot complete an Access login.

### Add it to Claude

In [claude.ai](https://claude.ai): **Settings → Connectors → Add custom connector**, with any name (e.g. *MyFitnessPal*) and the URL `https://mfp.example.com/mcp/<CONNECTOR_TOKEN>`. Leave the OAuth fields empty. Then enable it in a conversation from the tools menu. Connectors added on claude.ai are also available in the Claude mobile and desktop apps.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests
```

## Caveats

- MyFitnessPal's web endpoints are not a public API: they may change without notice. If logging starts failing with an HTTP error, check the requests of the diary's Quick add page in your browser's developer tools.
- Anyone with the connector URL can read and write your diary. If it leaks, change `CONNECTOR_TOKEN`, restart the service and update the connector in Claude.
