"""`entagon` command line: server control plus the menu tree from the product spec."""

from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import typer

from entagon import __version__
from entagon.config import get_settings

app = typer.Typer(
    add_completion=False,
    no_args_is_help=False,
    help="Entagon - AI trading bot for crypto and forex. Run `entagon` with no argument for the menu.",
)


# ---------------------------------------------------------------- config / API


def _token_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "entagon" / "token"


def _resolve_token() -> str | None:
    return os.environ.get("ENTAGON_API_TOKEN") or get_settings().api_token or _load_saved_token()


def _load_saved_token() -> str | None:
    path = _token_path()
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        return value or None
    return None


def _save_token(token: str) -> Path:
    path = _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path


class ApiError(RuntimeError):
    pass


class Client:
    def __init__(self) -> None:
        headers = {"User-Agent": f"entagon-cli/{__version__}"}
        token = _resolve_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.base = get_settings().api_url.rstrip("/") + "/api/v1"
        self._client = httpx.Client(timeout=30.0, headers=headers)

    def _handle(self, response: httpx.Response) -> Any:
        if response.status_code == 401:
            raise ApiError(
                "401 unauthorized: this server requires a token. Create one with "
                "`entagon users create --email you@example.com`, or start the server "
                "with ENTAGON_AUTH_DISABLED=true."
            )
        if response.status_code >= 400:
            try:
                error = response.json().get("error", {})
            except Exception:  # noqa: BLE001
                error = {"code": "http_error", "message": response.text[:200]}
            raise ApiError(
                f"{response.status_code} {error.get('code', 'error')}: {error.get('message', '')}"
            )
        return response.json()

    def get(self, path: str, params: dict | None = None) -> Any:
        try:
            return self._handle(self._client.get(self.base + path, params=params))
        except httpx.ConnectError as exc:
            raise ApiError(f"Cannot reach {self.base}. Is the API running? (`entagon serve`)") from exc

    def post(self, path: str, body: Any = None) -> Any:
        return self._handle(self._client.post(self.base + path, json=body))

    def put(self, path: str, body: Any = None) -> Any:
        return self._handle(self._client.put(self.base + path, json=body))

    def patch(self, path: str, body: Any = None) -> Any:
        return self._handle(self._client.patch(self.base + path, json=body))

    def delete(self, path: str) -> Any:
        return self._handle(self._client.delete(self.base + path))


# ---------------------------------------------------------------- formatting


def _paint(text: str, code: str) -> str:
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


def money(value: float, digits: int = 2) -> str:
    sign = "-" if value < 0 else ""
    return f"{sign}{abs(value):,.{digits}f}"


def table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(str(cell)))
    out = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))]
    out.append("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        out.append("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)))
    return "\n".join(out)


def echo_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def pause() -> None:
    try:
        input("\nPress Enter to continue...")
    except EOFError:
        pass


def banner() -> None:
    typer.echo(_paint(f"Entagon {__version__}", "1;36") + _paint("  crypto + forex AI EA", "2"))


# ---------------------------------------------------------------- screens


def screen_home(client: Client, as_json: bool = False) -> None:
    overview = client.get("/overview")
    if as_json:
        echo_json(overview)
        return
    banner()
    typer.echo(
        f"Balance: {money(overview['balances_total'])}   "
        f"Open trades: {overview['open_positions']}   "
        f"Unrealized: {money(overview['unrealized_pnl'])}"
    )
    typer.echo("")
    if not overview["platforms"]:
        typer.echo("No platform data yet. Add a platform key in Settings, or seed demo data.")
    else:
        typer.echo(
            table(
                ["Platform", "Kind", "Environments", "Equity", "Open", "Unrealized", "Bot", "AI EA"],
                [
                    [
                        item["name"],
                        item["kind"],
                        ",".join(item["environments"]),
                        money(item["equity"]),
                        item["open_positions"],
                        money(item["unrealized_pnl"]),
                        "on" if item["bot_enabled"] else "off",
                        "on" if item["ai_enabled"] else "off",
                    ]
                    for item in overview["platforms"]
                ],
            )
        )
    typer.echo("")
    typer.echo("Live trades")
    if not overview["positions"]:
        typer.echo("  (none open)")
    else:
        typer.echo(
            table(
                ["Platform", "Symbol", "Side", "Qty", "Entry", "Mark", "P&L", "Strategy"],
                [
                    [
                        pp["platform_id"],
                        pp["symbol"],
                        pp["side"],
                        pp["quantity"],
                        money(pp["entry_price"], 4),
                        money(pp["mark_price"], 4),
                        money(pp["unrealized_pnl"]),
                        pp["strategy"],
                    ]
                    for pp in overview["positions"]
                ],
            )
        )


def _choose(prompt: str, options: int) -> int | None:
    raw = input(prompt).strip()
    if raw in ("", "0", "q"):
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 1 <= value <= options else None


def _show_period_summary(client: Client, platform_id: str, kind: str) -> None:
    summary = client.get(f"/summaries/{kind}")
    rows = [row for row in summary["platforms"] if row["platform_id"] == platform_id]
    if not rows:
        typer.echo("  no data for this platform yet")
        return
    typer.echo(
        table(
            ["Env", "Capital", "Take profit", "Stop loss", "Trades", "Win rate"],
            [
                [
                    row["environment"],
                    money(row["capital"]),
                    money(row["take_profit"]),
                    money(row["stop_loss"]),
                    row["trades"],
                    f"{row['win_rate'] * 100:.0f}%",
                ]
                for row in rows
            ],
        )
    )


def _show_trade_history(client: Client, platform_id: str, bot: dict) -> None:
    page = client.get("/trades", params={"platform_id": platform_id, "limit": 20})
    if not page["items"]:
        typer.echo("  no closed trades yet")
        return
    typer.echo(
        table(
            ["Closed", "Symbol", "Side", "Qty", "Entry", "Exit", "P&L"],
            [
                [
                    row["closed_at"][:16].replace("T", " "),
                    row["symbol"],
                    row["side"],
                    row["quantity"],
                    money(row["entry_price"], 4),
                    money(row["exit_price"], 4),
                    money(row["realized_pnl"]),
                ]
                for row in page["items"]
            ],
        )
    )


def _toggle_bot_field(client: Client, platform_id: str, bot: dict, field: str, label: str) -> None:
    current = bool(bot.get(field))
    updated = client.patch(f"/bots/{platform_id}", {field: not current})
    typer.echo(f"  {label} {'on' if updated[field] else 'off'}")


def _prompt_and_patch(client: Client, platform_id: str, field: str, prompt: str, label: str) -> None:
    value = input(prompt).strip()
    updated = client.patch(f"/bots/{platform_id}", {field: value})
    typer.echo(f"  {label} set to {updated[field]}")


PLATFORM_ACTIONS = [
    ("Today's result", lambda client, platform_id, bot: _show_period_summary(client, platform_id, "daily")),
    ("Monthly result", lambda client, platform_id, bot: _show_period_summary(client, platform_id, "monthly")),
    ("Trade history", _show_trade_history),
    ("Toggle bot", lambda client, platform_id, bot: _toggle_bot_field(client, platform_id, bot, "enabled", "bot")),
    ("Toggle AI EA", lambda client, platform_id, bot: _toggle_bot_field(client, platform_id, bot, "ai_enabled", "ai ea")),
    ("Set strategy", lambda client, platform_id, bot: _prompt_and_patch(
        client, platform_id, "strategy", "strategy [momentum/mean_reversion/breakout/ai_discretionary/manual]: ", "strategy"
    )),
    ("Switch environment", lambda client, platform_id, bot: _prompt_and_patch(
        client, platform_id, "environment", "environment [paper/testnet/live]: ", "environment"
    )),
]


def _print_menu(
    actions: list[tuple[str, object]], per_row: int = 3, back_label: str = "Back"
) -> None:
    cells = [f"{index}) {label}" for index, (label, _) in enumerate(actions, start=1)]
    for start in range(0, len(cells), per_row):
        row = "   ".join(cell.ljust(22) for cell in cells[start : start + per_row])
        typer.echo("  " + row.rstrip())
    typer.echo(f"  0) {back_label}")


def platform_detail(client: Client, platform_id: str, name: str) -> None:
    while True:
        platforms = {p["id"]: p for p in client.get("/platforms")["items"]}
        bots = {b["platform_id"]: b for b in client.get("/bots")}
        bot = bots.get(platform_id, {})
        creds = platforms.get(platform_id, {}).get("credentials", [])
        typer.echo(f"\n{name}  ({platform_id})")
        typer.echo(f"  environment: {bot.get('environment', 'paper')}")
        typer.echo(
            f"  bot: {'on' if bot.get('enabled') else 'off'}   "
            f"ai ea: {'on' if bot.get('ai_enabled') else 'off'}   "
            f"strategy: {bot.get('strategy', 'momentum')}"
        )
        typer.echo(
            f"  keys: {', '.join(c['environment'] + ' (' + c['key_hint'] + ')' for c in creds) or 'none'}"
        )
        _print_menu(PLATFORM_ACTIONS)
        choice = _choose("Choose: ", len(PLATFORM_ACTIONS))
        if choice is None:
            return
        action = PLATFORM_ACTIONS[choice - 1][1]
        try:
            action(client, platform_id, bot)
        except ApiError as exc:
            typer.echo(_paint(f"  {exc}", "31"))
        pause()


def screen_platforms(client: Client, as_json: bool = False) -> None:
    platforms = client.get("/platforms")["items"]
    bots = {b["platform_id"]: b for b in client.get("/bots")}
    if as_json:
        echo_json({"platforms": platforms, "bots": list(bots.values())})
        return
    banner()
    typer.echo("Select platform  (choose one to trade, or 'a' for all)")
    for index, platform in enumerate(platforms, start=1):
        bot = bots.get(platform["id"], {})
        envs = ",".join(c["environment"] for c in platform["credentials"]) or "-"
        typer.echo(
            f"  {index}) {platform['name']:<10} {platform['kind']:<6} keys: {envs:<18} "
            f"bot: {'on' if bot.get('enabled') else 'off'}"
        )
    typer.echo("  a) Start/stop every platform   0) Back")
    raw = input("Choose: ").strip().lower()
    if raw in ("", "0"):
        return
    if raw == "a":
        action = input("Start or stop all bots? [start/stop]: ").strip().lower()
        enable = action != "stop"
        changed = 0
        for platform in platforms:
            try:
                client.patch(f"/bots/{platform['id']}", {"enabled": enable})
                changed += 1
            except ApiError as exc:
                typer.echo(f"  {platform['id']}: {exc}")
        typer.echo(f"  {'started' if enable else 'stopped'} {changed} platform bot(s)")
        pause()
        return
    try:
        index = int(raw) - 1
        platform = platforms[index]
    except (ValueError, IndexError):
        return
    platform_detail(client, platform["id"], platform["name"])


def screen_summary(client: Client, as_json: bool = False) -> None:
    daily = client.get("/summaries/daily")
    monthly = client.get("/summaries/monthly")
    if as_json:
        echo_json({"daily": daily, "monthly": monthly})
        return
    banner()
    for title, summary in (("Daily summary", daily), ("Monthly summary", monthly)):
        typer.echo(f"{title}  {summary['period_start'][:10]} .. {summary['period_end'][:10]}")
        if not summary["platforms"]:
            typer.echo("  no records for this period")
        else:
            typer.echo(
                table(
                    ["Platform", "Env", "Capital", "Take profit", "Stop loss", "P&L", "Trades"],
                    [
                        [
                            row["platform_name"],
                            row["environment"],
                            money(row["capital"]),
                            money(row["take_profit"]),
                            money(row["stop_loss"]),
                            money(row["realized_pnl"]),
                            row["trades"],
                        ]
                        for row in summary["platforms"]
                    ],
                )
            )
        typer.echo("")
    totals = monthly["totals"]
    typer.echo(
        f"Month total: capital {money(totals['capital'])}  "
        f"TP {money(totals['take_profit'])}  SL {money(totals['stop_loss'])}  "
        f"net {money(totals['realized_pnl'])}  trades {totals['trades']}"
    )


def screen_news(client: Client, as_json: bool = False, sync: bool = False) -> None:
    if sync:
        result = client.post("/news/sync")
        if not as_json:
            for source in result["sources"]:
                status = source["error"] or f"{source['inserted']} new of {source['fetched']}"
                typer.echo(f"  {source['source']}: {status}")
            typer.echo(f"Total new items: {result['inserted']}")
    page = client.get("/news", params={"limit": 12})
    if as_json:
        echo_json(page)
        return
    banner()
    typer.echo("News")
    if not page["items"]:
        typer.echo("  no news yet - press 's' in the News screen to sync feeds")
    for item in page["items"]:
        typer.echo(f"  {item['published_at'][:16].replace('T', ' ')}  [{item['source']}] {item['title']}")
        typer.echo(f"      {item['url']}")


def _find_credential(credentials: list[dict], prefix: str) -> dict | None:
    return next((row for row in credentials if row["id"].startswith(prefix)), None)


def _settings_set_ai_key(client: Client, credentials: list[dict]) -> None:
    provider = input("provider [openai/anthropic/gemini/openrouter/mlai/custom]: ").strip() or "openai"
    model = input("model [gpt-4o-mini]: ").strip() or "gpt-4o-mini"
    key = getpass.getpass("AI API key (hidden): ")
    updated = client.put(
        "/settings", {"ai_provider": provider, "ai_model": model, "ai_api_key": key}
    )
    typer.echo(f"  saved (key ****{updated['ai_key_hint']})")


def _settings_add_platform_key(client: Client, credentials: list[dict]) -> None:
    platform_id = input("platform id [binance/bybit/kraken/oanda/exness]: ").strip()
    environment = input("environment [paper/testnet/live]: ").strip() or "paper"
    body: dict[str, Any] = {
        "platform_id": platform_id,
        "environment": environment,
        "label": input("label (optional): ").strip(),
    }
    if environment != "paper":
        body["api_key"] = getpass.getpass("API key (hidden): ")
        body["api_secret"] = getpass.getpass("API secret (hidden): ")
    created = client.post("/credentials", body)
    typer.echo(
        f"  saved {created['platform_id']} {created['environment']} key {created['key_hint']}"
    )


def _settings_update_platform_key(client: Client, credentials: list[dict]) -> None:
    match = _find_credential(credentials, input("credential id (first 8 chars ok): ").strip())
    if match is None:
        typer.echo("  not found")
        return
    body: dict[str, Any] = {}
    key = getpass.getpass("new API key (enter to keep): ")
    secret = getpass.getpass("new API secret (enter to keep): ")
    if key:
        body["api_key"] = key
    if secret:
        body["api_secret"] = secret
    label = input("new label (enter to keep): ").strip()
    if label:
        body["label"] = label
    if not body:
        typer.echo("  nothing to update")
        return
    client.patch(f"/credentials/{match['id']}", body)
    typer.echo("  updated")


def _settings_delete_platform_key(client: Client, credentials: list[dict]) -> None:
    match = _find_credential(credentials, input("credential id (first 8 chars ok): ").strip())
    if match is None:
        typer.echo("  not found")
        return
    confirm = input(
        f"delete {match['platform_id']} {match['environment']}? [y/N]: "
    ).strip().lower()
    if confirm == "y":
        client.delete(f"/credentials/{match['id']}")
        typer.echo("  deleted")


SETTINGS_ACTIONS = [
    ("Set AI key", _settings_set_ai_key),
    ("Add platform key", _settings_add_platform_key),
    ("Update platform key", _settings_update_platform_key),
    ("Delete key", _settings_delete_platform_key),
]


def screen_settings(client: Client, as_json: bool = False) -> None:
    while True:
        settings = client.get("/settings")
        credentials = client.get("/credentials")
        if as_json:
            echo_json({"settings": settings, "credentials": credentials})
            return
        banner()
        typer.echo("Settings")
        typer.echo(
            f"  AI provider: {settings['ai_provider']}   model: {settings['ai_model']}   "
            f"key: {'set ****' + (settings['ai_key_hint'] or '') if settings['ai_key_set'] else 'not set'}"
        )
        typer.echo("  Platform keys:")
        if credentials:
            for row in credentials:
                typer.echo(
                    f"    {row['platform_id']:<8} {row['environment']:<8} {row['label'] or '-':<14} "
                    f"key {row['key_hint']}  id {row['id'][:8]}"
                )
        else:
            typer.echo("    (none)")
        _print_menu(SETTINGS_ACTIONS, per_row=2)
        choice = _choose("Choose: ", len(SETTINGS_ACTIONS))
        if choice is None:
            return
        action = SETTINGS_ACTIONS[choice - 1][1]
        try:
            action(client, credentials)
        except ApiError as exc:
            typer.echo(_paint(f"  {exc}", "31"))
        pause()


def _menu_home(client: Client) -> None:
    screen_home(client)
    pause()


def _menu_news(client: Client) -> None:
    screen_news(client)
    raw = input("Enter to go back, 's' to sync feeds: ").strip().lower()
    if raw == "s":
        screen_news(client, sync=True)
        pause()


def _menu_summary(client: Client) -> None:
    screen_summary(client)
    pause()


MAIN_ACTIONS = [
    ("Home", _menu_home),
    ("Select Platform", screen_platforms),
    ("Summary", _menu_summary),
    ("News", _menu_news),
    ("Settings", screen_settings),
]


def main_menu(client: Client) -> None:
    while True:
        banner()
        _print_menu(MAIN_ACTIONS, back_label="Quit")
        raw = input("Choose: ").strip().lower()
        if raw in ("0", "q", ""):
            return
        try:
            action = MAIN_ACTIONS[int(raw) - 1][1]
        except (ValueError, IndexError):
            continue
        try:
            action(client)
        except ApiError as exc:
            typer.echo(_paint(f"error: {exc}", "31"))
            pause()


# ---------------------------------------------------------------- commands


@app.callback(invoke_without_command=True)
def root(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    try:
        main_menu(Client())
    except ApiError as exc:
        typer.echo(_paint(f"error: {exc}", "31"))
        raise typer.Exit(code=1)
    except (KeyboardInterrupt, EOFError):
        typer.echo("")


@app.command()
def version() -> None:
    """Show the Entagon version."""
    typer.echo(__version__)


@app.command()
def init() -> None:
    """Apply database migrations and seed the platform catalog."""
    from entagon.services.catalog import seed_platforms
    from entagon.db import get_session_factory

    result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=False)
    if result.returncode != 0:
        raise typer.Exit(code=1)
    with get_session_factory()() as db:
        count = seed_platforms(db)
    typer.echo(f"database ready, {count} platforms in the catalog")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the API server."""
    import uvicorn

    uvicorn.run("entagon.main:app", host=host, port=port, log_level="info")


users_app = typer.Typer(help="Manage operator accounts and API tokens.")
app.add_typer(users_app, name="users")


@users_app.command("create")
def users_create(
    email: str = typer.Option(..., prompt=True),
    name: str = typer.Option("", help="Display name"),
    save: bool = typer.Option(True, help="Save the token to the CLI config directory"),
) -> None:
    """Create an operator and print its API token once."""
    from sqlalchemy import select

    from entagon.db import get_session_factory
    from entagon.models import User
    from entagon.security import hash_token, new_token

    token = new_token()
    with get_session_factory()() as db:
        existing = db.scalar(select(User).where(User.email == email))
        if existing is not None:
            typer.echo(f"user {email} already exists", err=True)
            raise typer.Exit(code=1)
        db.add(
            User(email=email, display_name=name or email.split("@")[0], token_hash=hash_token(token))
        )
        db.commit()
    typer.echo(f"created {email}")
    typer.echo(f"API token (shown once): {token}")
    if save:
        path = _save_token(token)
        typer.echo(f"saved to {path}")


@users_app.command("rotate")
def users_rotate(email: str = typer.Option(..., prompt=True)) -> None:
    """Issue a new API token for an operator; the old one stops working."""
    from sqlalchemy import select

    from entagon.db import get_session_factory
    from entagon.models import User
    from entagon.security import hash_token, new_token

    token = new_token()
    with get_session_factory()() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            typer.echo(f"no user {email}", err=True)
            raise typer.Exit(code=1)
        user.token_hash = hash_token(token)
        db.commit()
    typer.echo(f"API token (shown once): {token}")
    _save_token(token)


db_app = typer.Typer(help="Database maintenance.")
app.add_typer(db_app, name="db")


@db_app.command("seed")
def db_seed(
    demo: bool = typer.Option(False, help="Also load the labelled demo dataset (paper accounts)"),
    email: str = typer.Option("", help="Operator email for --demo"),
) -> None:
    """Seed the platform catalog; with --demo also load demo paper data for one user."""
    from sqlalchemy import select

    from entagon.db import get_session_factory
    from entagon.demo import seed_demo
    from entagon.models import User
    from entagon.services.catalog import seed_platforms

    with get_session_factory()() as db:
        count = seed_platforms(db)
        typer.echo(f"catalog: {count} platforms")
        if demo:
            if not email:
                typer.echo("--demo needs --email so the data is attached to a user", err=True)
                raise typer.Exit(code=2)
            user = db.scalar(select(User).where(User.email == email))
            if user is None:
                typer.echo(f"no user {email}, run `entagon users create` first", err=True)
                raise typer.Exit(code=1)
            typer.echo(seed_demo(db, user))


@app.command()
def home(as_json: bool = typer.Option(False, "--json", help="Machine readable output")) -> None:
    """Home: balances, open trades and platforms."""
    with _client_ctx() as client:
        screen_home(client, as_json)


@app.command()
def platforms(as_json: bool = typer.Option(False, "--json")) -> None:
    """Select a platform, see its daily result and toggle its bot."""
    with _client_ctx() as client:
        screen_platforms(client, as_json)


@app.command()
def summary(as_json: bool = typer.Option(False, "--json")) -> None:
    """Daily and monthly capital, take profit and stop loss per platform."""
    with _client_ctx() as client:
        screen_summary(client, as_json)


@app.command()
def news(
    sync: bool = typer.Option(False, "--sync", help="Fetch the configured feeds first"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """News from the supported platforms."""
    with _client_ctx() as client:
        screen_news(client, as_json, sync)


@app.command(name="settings")
def settings_command(as_json: bool = typer.Option(False, "--json")) -> None:
    """AI key and platform API keys (testnet and live are separate)."""
    with _client_ctx() as client:
        screen_settings(client, as_json)


@app.command()
def kill(as_json: bool = typer.Option(False, "--json")) -> None:
    """Kill switch: stop every bot and the AI EA in one call."""
    with _client_ctx() as client:
        payload = client.post("/bots/kill", json={})
        if as_json:
            typer.echo(json.dumps(payload, indent=2))
            return
        typer.echo(f"killed: {payload['disabled']} bot(s) stopped, none enabled now")


@app.command()
def worker(
    interval: int = typer.Option(60, help="Longest wait between passes (it also wakes at each candle close)"),
    once: bool = typer.Option(False, "--once", help="Run a single pass and exit"),
) -> None:
    """Run the trading worker: manager pass every interval, one AI decision per candle."""
    from entagon.services import worker as worker_service

    worker_service.run_forever(interval=interval, once=once)


@app.command()
def strategies(as_json: bool = typer.Option(False, "--json")) -> None:
    """The strategy registry bots can run."""
    from entagon.services import strategies as registry

    specs = [registry.get(name).as_dict() for name in registry.names()]
    if as_json:
        typer.echo(json.dumps(specs, indent=2))
        return
    typer.echo(table(
        ["strategy", "timeframe", "symbols", "sl/tp (ATR)", "ai"],
        [
            [
                spec["name"],
                spec["timeframe"],
                ", ".join(spec["symbols"].get("crypto", [])[:2]),
                f"{spec['sl_atr']:g}/{spec['tp_atr']:g}",
                "yes" if spec["uses_llm"] else "no",
            ]
            for spec in specs
        ],
    ))


brain_app = typer.Typer(help="Hybrid brain: XGBoost probability + LLM risk manager.")
app.add_typer(brain_app, name="brain")


@brain_app.command("train")
def brain_train(
    symbol: str = typer.Option(..., help="Instrument, e.g. BTC/USDT or XAUUSD"),
    platform_id: str = typer.Option("binance", "--platform", help="Platform id the data comes from"),
    timeframe: str = typer.Option("1h", help="1m, 5m, 15m, 1h, 4h or 1d"),
    years: float = typer.Option(4.0, help="Years of history to train on (~8,760 H1 candles per year)"),
    horizon: int = typer.Option(5, help="Candles ahead the label looks"),
    market: str = typer.Option("spot", help="spot or futures"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Scrape history, fit on the oldest 80%, gate the model on the newest 20% out of sample."""
    with _client_ctx() as client:
        result = client.post(
            "/brain/train",
            {
                "platform_id": platform_id,
                "symbol": symbol,
                "timeframe": timeframe,
                "years": years,
                "horizon": horizon,
                "market": market,
            },
        )
        if as_json:
            typer.echo(json.dumps(result, indent=2))
            return
        metrics = result.get("metrics", {})
        holdout = metrics.get("holdout", {})
        baseline = metrics.get("baseline", {})
        split = metrics.get("split", {})
        typer.echo(f"trained {result['symbol']} {result['timeframe']} h{result['horizon']} "
                   f"on {result['rows']} rows ({result['data_from'][:10]} to {result['data_to'][:10]})")
        typer.echo(f"version {result['model_version']}  base rate {result['base_rate']:.3f}  "
                   f"features {result['features']}")
        typer.echo(f"split: oldest {split.get('train_rows')} rows fit / newest "
                   f"{split.get('test_rows')} rows out-of-sample from {str(split.get('test_from'))[:10]}")
        typer.echo(f"out-of-sample: auc {holdout.get('auc')}  acc {holdout.get('accuracy')}  "
                   f"brier {holdout.get('brier')}")
        typer.echo(f"baseline: majority acc {baseline.get('majority_share_test')}  "
                   f"constant brier {baseline.get('brier_constant')}  coin-flip auc 0.5")
        typer.echo(f"gate: accepted={result.get('accepted')}  shipped {metrics.get('shipped_model') or 'not shipped'}")
        typer.echo(f"metrics file: {result.get('metrics_path')}")
        typer.echo(f"walk-forward: mean auc {metrics.get('fold_mean_auc')} over "
                   f"{metrics.get('walk_forward_folds')} folds")
        typer.echo("top features: " + ", ".join(f["name"] for f in result["top_features"][:5]))


@brain_app.command("analyze")
def brain_analyze(
    symbol: str = typer.Option(..., help="Instrument, e.g. BTC/USDT or XAUUSD"),
    platform_id: str = typer.Option("binance", "--platform"),
    timeframe: str = typer.Option("1h"),
    environment: str = typer.Option("paper", help="paper, testnet or live"),
    bars: int = typer.Option(400, help="Candles fetched for inference"),
    execute: bool = typer.Option(False, "--execute", help="Place the order if the risk gate passes"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Ask the brain for one decision on one instrument."""
    with _client_ctx() as client:
        result = client.post(
            "/brain/analyze",
            {
                "platform_id": platform_id,
                "symbol": symbol,
                "timeframe": timeframe,
                "environment": environment,
                "bars": bars,
                "execute": execute,
            },
        )
        if as_json:
            typer.echo(json.dumps(result, indent=2))
            return
        decision = result["decision"]
        ml = result["ml"]
        colour = {"BUY": "32", "SELL": "31", "WAIT": "33"}.get(decision["action"], "0")
        typer.echo(f"{result['symbol']} {result['timeframe']}  close {ml['close']:.6g}  "
                   f"P(up) {ml['probability_up']:.2%} over {ml['horizon']} bars")
        typer.echo(_paint(decision["action"], colour) + f"  sl {decision['sl_price']}  "
                   f"tp {decision['tp_price']}")
        typer.echo(f"reason: {decision['reason']}")
        for problem in result["risk_problems"]:
            typer.echo(_paint(f"blocked: {problem}", "33"))
        usage = result["usage"]
        typer.echo(f"{usage['provider']}/{usage['model']}  {usage['prompt_tokens']}+"
                   f"{usage['completion_tokens']} tokens  ${usage['cost_usd']:.6f}  "
                   f"{usage['latency_ms']} ms")
        if result.get("order"):
            order = result["order"]
            typer.echo(f"order {order['status']} {order['side']} {order['quantity']} @ "
                       f"{order['entry_price']:.6g}")


@brain_app.command("runs")
def brain_runs(
    limit: int = typer.Option(20, help="How many traces"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Recent decision traces: action, risk verdict, tokens, cost, latency."""
    with _client_ctx() as client:
        rows = client.get("/brain/runs", {"limit": limit})
        if as_json:
            typer.echo(json.dumps(rows, indent=2))
            return
        if not rows:
            typer.echo("no brain runs yet")
            return
        table_rows = [
            [
                row["created_at"][:19].replace("T", " "),
                row["symbol"],
                row["action"] or "-",
                row["status"],
                f"{row['ml'].get('probability_up', 0):.2f}",
                f"{row['cost_usd']:.6f}",
                f"{row['latency_ms']}",
                (row["error"] or "")[:40],
            ]
            for row in rows
        ]
        typer.echo(table(["when", "symbol", "action", "status", "p(up)", "cost", "ms", "note"], table_rows))


@brain_app.command("guardrails")
def brain_guardrails(as_json: bool = typer.Option(False, "--json")) -> None:
    """The hardcoded safety limits and any account paused by the daily drawdown rule."""
    with _client_ctx() as client:
        payload = client.get("/brain/guardrails")
        if as_json:
            typer.echo(json.dumps(payload, indent=2))
            return
        typer.echo(_paint(f"hardcoded guardrails ({payload['version']})", "1"))
        for rule in payload["rules"]:
            typer.echo(f"  {rule['rule']:<24} {rule['value']}")
        typer.echo(f"  {'editable at runtime':<24} no  ({payload['source']})")
        pauses = payload["pauses"]
        if not pauses:
            typer.echo("no accounts paused")
            return
        typer.echo("")
        rows = [
            [
                row["platform_id"],
                row["environment"],
                row["paused_until"][:19].replace("T", " "),
                f"{row['loss_pct']:.2f}%",
            ]
            for row in pauses
        ]
        typer.echo(table(["platform", "env", "resumes (UTC)", "day loss"], rows))


@contextmanager
def _client_ctx():
    try:
        yield Client()
    except ApiError as exc:
        typer.echo(_paint(f"error: {exc}", "31"), err=True)
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
