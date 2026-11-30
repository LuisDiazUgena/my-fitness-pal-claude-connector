#!/usr/bin/env python3
"""
MyFitnessPal connector for Claude: a remote MCP server (Streamable HTTP) with tools to read the
food diary and to log calorie estimates as "Quick add" entries on a given date and meal.

Configuration comes from .env (see .env.example). The MCP endpoint is
http://HOST:PORT/mcp/CONNECTOR_TOKEN: the token in the path is what keeps it private, so serve
it only over HTTPS (for example, behind a Cloudflare tunnel).

`server.py --check` only checks (and renews) the MyFitnessPal session, for a daily timer: when the
session has expired, it emails NOTIFY_TO (as the tools do) and exits with status 1.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Annotated

import anyio
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.responses import PlainTextResponse
from starlette.routing import Route

import mfp
import notify

ROOT = Path(__file__).resolve().parent
SESSION_FILE = ROOT / ".mfp-session.json"
EXPIRY_MARKER = ROOT / ".expiry-notified"

INSTRUCTIONS = """\
Tools for the user's MyFitnessPal food diary.

When the user asks for a calorie estimate of something they ate, estimate the calories and the
macros (protein, carbohydrates, fat, in grams) and show them. Log it with log_quick_add only when
the user asks to add it to the diary, with the date and meal they say; if they did not say which,
ask. Dates are YYYY-MM-DD; "today" and "yesterday" are also accepted and the tool returns the
date it used. After logging, tell the user the entry id, so it can be undone with delete_entry.
Quick add entries have no description in MyFitnessPal: they show as "Quick add" with their
calories and macros.
"""


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env(ROOT / ".env")
cookies = mfp.CookieStore(os.environ.get("MFP_SESSION_COOKIE", ""), SESSION_FILE)
notifier = notify.ExpiryNotifier(EXPIRY_MARKER, cookies.configured)
TIMEZONE = os.environ.get("TIMEZONE") or None

server = MCPServer(name="MyFitnessPal", instructions=INSTRUCTIONS, version="1.0.0")


def with_mfp(action):
    """Runs action(client) with a logged-in session, saving the renewed cookie afterwards."""
    if not cookies.configured:
        raise ToolError("MFP_SESSION_COOKIE is not set on the connector server")
    try:
        client = mfp.MyFitnessPal(cookies.current())
        notifier.session_ok()
        try:
            return action(client)
        finally:
            cookies.save(client.cookie())
    except mfp.SessionExpired as e:
        notifier.session_expired(str(e))
        raise ToolError(f"{e}: the MyFitnessPal session expired; a new browser cookie has to be set "
                        "in the connector's .env (MFP_SESSION_COOKIE) and the connector restarted") from e
    except mfp.InvalidInput as e:
        raise ToolError(str(e)) from e
    except Exception as e:  # network errors, unexpected answers: let the model explain them
        raise ToolError(f"MyFitnessPal request failed: {e}") from e


DateArg = Annotated[str, Field(description="YYYY-MM-DD, or 'today' / 'yesterday'")]
MealArg = Annotated[str, Field(description="Meal name as in the diary (e.g. Breakfast, Lunch, Dinner, Snacks), "
                                           "a Spanish name (desayuno, comida, cena, merienda) or its position from 0")]


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
async def get_meals() -> dict:
    """The meals of the user's diary, in order, and today's date where the connector runs."""
    def action(client: mfp.MyFitnessPal) -> dict:
        return {"meals": client.meal_names(), "today": mfp.today_local(TIMEZONE).isoformat()}
    return await anyio.to_thread.run_sync(with_mfp, action)


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
async def get_diary(date: DateArg = "today") -> dict:
    """The food logged on a day, grouped by meal, with calories and macros, and the day's totals."""
    def action(client: mfp.MyFitnessPal) -> dict:
        day = mfp.resolve_date(date, mfp.today_local(TIMEZONE))
        return mfp.summarize_day(day, client.diary(day), client.meal_names())
    return await anyio.to_thread.run_sync(with_mfp, action)


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False))
async def log_quick_add(
    date: DateArg,
    meal: MealArg,
    calories: Annotated[float, Field(gt=0, le=mfp.MAX_CALORIES, description="kcal")],
    protein_g: Annotated[float | None, Field(ge=0, description="grams of protein")] = None,
    carbs_g: Annotated[float | None, Field(ge=0, description="grams of carbohydrates")] = None,
    fat_g: Annotated[float | None, Field(ge=0, description="grams of fat")] = None,
) -> dict:
    """Adds a "Quick add" entry (calories and, optionally, macros) to the diary on a date and meal.

    Each call adds a new entry: calling it twice logs the food twice.
    """
    def action(client: mfp.MyFitnessPal) -> dict:
        day = mfp.resolve_date(date, mfp.today_local(TIMEZONE))
        meal_name = mfp.resolve_meal(meal, client.meal_names())
        created = client.add(mfp.quick_add_item(day, meal_name, calories, protein_g, carbs_g, fat_g))
        logged = mfp.summarize_entry(created) if created else {"meal": meal_name}
        day_total = mfp.summarize_day(day, client.diary(day), [])["total"]
        return {"logged": logged, "date": day, "day_total": day_total}
    return await anyio.to_thread.run_sync(with_mfp, action)


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True))
async def delete_entry(entry_id: Annotated[str, Field(description="The id of a diary entry, from get_diary or log_quick_add")]) -> dict:
    """Deletes one food entry from the diary (to undo a wrong log). Ask the user before deleting
    anything they did not just ask to remove."""
    def action(client: mfp.MyFitnessPal) -> dict:
        client.delete(entry_id)
        return {"deleted": entry_id}
    return await anyio.to_thread.run_sync(with_mfp, action)


def build_app():
    token = os.environ.get("CONNECTOR_TOKEN", "")
    if len(token) < 24:
        sys.exit("CONNECTOR_TOKEN must be set in .env (at least 24 characters): "
                 "python3 -c 'import secrets; print(secrets.token_urlsafe(32))'")
    allowed_hosts = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    app = server.streamable_http_app(
        streamable_http_path=f"/mcp/{token}",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=bool(allowed_hosts), allowed_hosts=allowed_hosts),
    )
    app.router.routes.append(Route("/health", lambda request: PlainTextResponse("ok")))
    return app


def check_session() -> int:
    """Checks and renews the session; emails when it has expired."""
    try:
        with_mfp(lambda client: None)
    except ToolError as e:
        print(e, file=sys.stderr)
        return 1
    print("MyFitnessPal session OK")
    return 0


def main() -> None:
    if not cookies.configured:
        sys.exit("MFP_SESSION_COOKIE must be set in .env")
    if "--check" in sys.argv[1:]:
        sys.exit(check_session())
    uvicorn.run(build_app(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8791")),
                log_level="info", proxy_headers=True, access_log=False)


if __name__ == "__main__":
    main()
