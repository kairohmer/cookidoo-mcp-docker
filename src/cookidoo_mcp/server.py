"""FastMCP server exposing Cookidoo tools for Thermomix TM7 recipes."""

import dataclasses
import logging
import socket
from contextlib import asynccontextmanager
from functools import wraps
from typing import Annotated, Any

import aiohttp
from cookidoo_api import CookidooAuthException, CookidooException
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from cookidoo_mcp.auth import GitHubUserAllowlist, build_auth
from cookidoo_mcp.config import load_settings
from cookidoo_mcp.cookidoo_client import CookidooClient, CookidooHTTPError
from cookidoo_mcp.guidance import RECIPE_GUIDE, SERVER_INSTRUCTIONS
from cookidoo_mcp.models import Ingredient, Recipe, RecipeStep, render_instructions
from cookidoo_mcp.recipe_update import apply_recipe_update

logger = logging.getLogger(__name__)

_client: CookidooClient | None = None


async def close_client() -> None:
    """Close and drop the module-level client."""
    global _client
    if _client is not None:
        await _client.close()
        _client = None


@asynccontextmanager
async def _lifespan(server: FastMCP):
    """Close the shared aiohttp session when the server shuts down."""
    try:
        yield {}
    finally:
        await close_client()


_startup_settings = load_settings()
_auth = build_auth(_startup_settings)

mcp = FastMCP("cookidoo", instructions=SERVER_INSTRUCTIONS, lifespan=_lifespan, auth=_auth)
if _startup_settings.github_client_id:
    mcp.add_middleware(GitHubUserAllowlist(_startup_settings.allowed_github_users))


def set_client(client: CookidooClient | None) -> None:
    """Replace the module-level client (used by tests)."""
    global _client
    _client = client


async def get_client() -> CookidooClient:
    """Return the logged-in Cookidoo client, constructing it lazily."""
    global _client
    if _client is None:
        settings = load_settings()
        _client = CookidooClient(
            email=settings.email,
            password=settings.password,
            country=settings.country,
            language=settings.language,
        )
    await _client.ensure_login()
    return _client


def _tool_errors(func):
    """Turn Cookidoo and network errors into readable German ToolErrors.

    On an auth error the client is invalidated and the call retried once, so
    an expired session triggers a fresh login instead of failing forever.
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            try:
                return await func(*args, **kwargs)
            except CookidooAuthException:
                logger.info(
                    "Cookidoo session invalid in %s, retrying with a fresh login",
                    func.__name__,
                )
                if _client is not None:
                    await _client.invalidate()
                return await func(*args, **kwargs)
        except CookidooHTTPError as exc:
            # This exception contains only the HTTP status, fixed operation
            # names and allowlisted diagnostic keywords, never the raw body.
            logger.warning("Cookidoo call in %s failed: %s", func.__name__, exc)
            raise ToolError(f"Cookidoo-Fehler in {func.__name__}: {exc}") from None
        except (CookidooException, aiohttp.ClientError, RuntimeError, ValueError) as exc:
            logger.warning("Cookidoo call in %s failed (%s)", func.__name__, type(exc).__name__)
            # Do not expose remote response bodies or credential-bearing exceptions.
            if isinstance(exc, ValueError):
                raise ToolError(f"Ungültige Eingabe in {func.__name__}") from None
            raise ToolError(f"Cookidoo-Fehler in {func.__name__} ({type(exc).__name__})") from None

    return wrapper


def _asdict(value: Any) -> dict:
    """Convert a cookidoo-api dataclass (or mapping) to a plain dict."""
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    return dict(value)


@mcp.tool()
@_tool_errors
async def upload_recipe(
    name: str,
    ingredients: list[Ingredient],
    steps: list[RecipeStep],
    servings: int = 4,
    prep_time_minutes: int = 30,
    total_time_minutes: int = 60,
    hints: list[str] | None = None,
    image_url: str | None = None,
    image_base64: str | None = None,
) -> dict:
    """Laedt ein Custom-Rezept fuer den Thermomix nach Cookidoo hoch.

    Regeln fuer den Aufbau (vollstaendige Anleitung: Resource
    cookidoo://rezept-anleitung):
    - Geraete-Einstellungen (Zeit, Temperatur, Stufe, Linkslauf) NIEMALS in
      den Schritt-Text schreiben. Nutze pro Schritt die strukturierten Felder
      time_seconds, temperature (37-120 oder "varoma"), speed (0.5-10 in
      halben Stufen, "turbo", "ruehrstufe") und reverse; der Server erzeugt die Notation und die
      Cookidoo-Annotationen selbst.
    - Schritt-Text im Imperativ, beginnt mit einem Verb, eine Aktion pro
      Schritt. Das Gefaess heisst immer "Mixtopf", niemals "Thermomix".
    - Zutatenmengen NIEMALS im Schritt-Text wiederholen; Artikel verwenden
      ("das Mehl zugeben", nicht "200 g Mehl zugeben"). Mengen stehen nur in
      der Zutatenliste mit getrennten Feldern quantity, unit und name.
    - Optionales Rezeptfoto als image_base64 (JPEG oder PNG, mindestens
      80x80 Pixel, maximal 10 MB). Externe URLs sind deaktiviert.
      Ein Bildfehler wird als image_warning gemeldet.
    - Das fertige Rezept zuerst dem Benutzer vollstaendig anzeigen und erst
      nach dessen ausdruecklicher Freigabe hochladen.
    """
    if image_url is not None:
        raise ToolError("Externe Bildquellen sind deaktiviert; nutze image_base64.")
    client = await get_client()
    settings = load_settings()
    recipe = Recipe(
        name=name,
        ingredients=ingredients,
        steps=steps,
        servings=servings,
        prep_time_minutes=prep_time_minutes,
        total_time_minutes=total_time_minutes,
        hints=hints or [],
    )
    payload = recipe.to_payload(settings.thermomix_model)
    result = await client.create_custom_recipe(name, payload)
    if image_base64 is not None:
        # A failing image must not fail the whole upload: the recipe exists
        # already, so the error is reported as a warning instead.
        try:
            image_result = await client.set_recipe_image(
                result["recipe_id"], image_url=image_url, image_base64=image_base64
            )
            result["image"] = image_result["image"]
            result["image_display_url"] = image_result["image_display_url"]
        except Exception as exc:
            logger.warning(
                "Recipe %s created, but setting the image failed",
                result["recipe_id"],
            )
            result["image_warning"] = (
                f"Das Rezept wurde angelegt, aber das Bild konnte nicht "
                f"gesetzt werden ({type(exc).__name__})."
            )
    return result


@mcp.tool()
@_tool_errors
async def update_recipe(
    recipe_id: str,
    name: str,
    ingredients: list[Ingredient],
    steps: list[RecipeStep],
    servings: int,
    prep_time_minutes: int,
    total_time_minutes: int,
    hints: list[str],
) -> dict:
    """Bearbeitet ein vorhandenes eigenes Rezept ohne neue Rezept-ID.

    Zuerst get_custom_recipe aufrufen, vorhandene Angaben übernehmen,
    Änderungen vollständig anzeigen und die Freigabe des Nutzers abwarten.
    Zutaten und Schritte gemeinsam vollständig übergeben. Schreibt nur
    geänderte Feldgruppen, Zutaten vor abhängigen Schrittbeschreibungen.
    Prüft nach jedem Schreibzugriff den gespeicherten Stand. Bei Teilerfolg
    verified und pending beachten. Bild und Sichtbarkeit bleiben erhalten.
    """
    recipe = Recipe(
        name=name, ingredients=ingredients, steps=steps, servings=servings,
        prep_time_minutes=prep_time_minutes, total_time_minutes=total_time_minutes,
        hints=hints,
    )
    client = await get_client()
    return await apply_recipe_update(client, recipe_id, recipe)


@mcp.tool()
@_tool_errors
async def update_recipe_hints(recipe_id: str, hints: list[str]) -> dict:
    """Ersetzt ausschließlich die Tipps eines eigenen Rezepts.

    Lies das Rezept zuerst mit get_custom_recipe. Hole die Freigabe für
    die Änderung ein und übergebe alle gewünschten Tipps in ihrer Reihenfolge.
    Lies das Rezept danach erneut und prüfe das Ergebnis.
    """
    client = await get_client()
    return await client.update_custom_recipe(recipe_id, {"hints": "\n".join(hints)})


def _volume_ingredient_texts(instructions: list[dict]) -> set[str]:
    """Collect ingredients whose existing step annotations carry a measured amount."""
    texts = set()
    for step in instructions:
        for annotation in step.get("annotations") or []:
            if annotation.get("type") != "INGREDIENT":
                continue
            description = (annotation.get("data") or {}).get("description")
            if (
                isinstance(description, dict)
                and isinstance(description.get("text"), str)
                and any(
                    volume.get("type") == "VOLUME"
                    for volume in description.get("annotations") or []
                )
            ):
                texts.add(description["text"])
    return texts


@mcp.tool()
@_tool_errors
async def update_recipe_steps(
    recipe_id: str,
    ingredients: list[Ingredient],
    steps: Annotated[list[RecipeStep], Field(min_length=1)],
) -> dict:
    """Ersetzt ausschließlich die Zubereitungsschritte eines eigenen Rezepts.

    Lies das Rezept zuerst, zeige die Änderungen und hole die Freigabe ein.
    Übergebe alle Schritte sowie die vorhandenen Zutaten als Kontext für die
    Verknüpfungen. Die Zutaten müssen im Text und in der Reihenfolge exakt
    zum gespeicherten Rezept passen. Lies das Ergebnis nach dem Speichern erneut.
    """
    client = await get_client()
    recipe = await client.get_custom_recipe(recipe_id)
    content = recipe.get("recipeContent")
    current = content.get("ingredients") if isinstance(content, dict) else None
    if not isinstance(current, list) or any(
        not isinstance(item, dict) or item.get("type") != "INGREDIENT" for item in current
    ):
        raise ToolError("Die gespeicherte Zutatenliste kann nicht sicher zugeordnet werden.")
    if [item.get("text") for item in current] != [ingredient.to_text() for ingredient in ingredients]:
        raise ToolError("Die Zutaten stimmen nicht mit dem gespeicherten Rezept überein.")
    volume_texts = _volume_ingredient_texts(content.get("instructions") or [])
    instructions = render_instructions(steps, ingredients, include_volume=volume_texts)
    return await client.update_custom_recipe(recipe_id, {"instructions": instructions})


@mcp.tool()
@_tool_errors
async def set_recipe_image(
    recipe_id: str,
    image_url: str | None = None,
    image_base64: str | None = None,
) -> dict:
    """Ersetzt das Foto eines eigenen Rezepts ausschließlich per image_base64."""
    if image_url is not None or image_base64 is None:
        raise ToolError("Bildquelle muss image_base64 sein; URLs sind deaktiviert.")
    client = await get_client()
    return await client.set_recipe_image(
        recipe_id, image_url=image_url, image_base64=image_base64
    )


@mcp.tool()
@_tool_errors
async def list_custom_recipes() -> list[dict]:
    """Listet alle eigenen Custom-Rezepte mit id, Name, Gesamtzeit und URL."""
    client = await get_client()
    return await client.list_custom_recipes()


@mcp.tool()
@_tool_errors
async def get_custom_recipe(recipe_id: str) -> dict:
    """Liest ein eigenes Custom-Rezept mit Zutaten, Schritten und Annotationen."""
    client = await get_client()
    return await client.get_custom_recipe(recipe_id)


@mcp.tool()
@_tool_errors
async def get_recipe_details(recipe_id: str) -> dict:
    """Liest die Details eines offiziellen Cookidoo-Rezepts."""
    client = await get_client()
    return _asdict(await client.api.get_recipe_details(recipe_id))


@mcp.prompt(name="thermomix-rezept-erstellen")
def recipe_prompt(gericht: str = "") -> str:
    """Vollstaendige Schreibanleitung fuer Thermomix-Rezepte, optional mit Gericht."""
    if gericht:
        return (
            f"{RECIPE_GUIDE}\n"
            f"Erstelle nach diesen Regeln ein Thermomix-Rezept fuer: {gericht}"
        )
    return RECIPE_GUIDE


@mcp.resource("cookidoo://rezept-anleitung")
def recipe_guide() -> str:
    """Die vollstaendige Schreibanleitung fuer Thermomix-Rezepte."""
    return RECIPE_GUIDE


def _bind_socket(host: str, port: int) -> socket.socket:
    """Bind the listening socket ourselves.

    asyncio forces IPV6_V6ONLY on AF_INET6 sockets, so letting uvicorn bind
    "::" would silently drop all IPv4 connections. Docker with ip6tables
    DNATs published ports to the container over both families, so the
    socket must be dual-stack.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.bind((host, port))
    return sock


def main() -> None:
    """Run the server with transport settings from the environment."""
    settings = load_settings()
    if settings.transport != "http":
        mcp.run()
        return

    settings.validate_http_binding()

    # Clients like Claude Desktop require https for remote MCP servers;
    # terminate TLS directly in uvicorn with the mounted certificate.
    import uvicorn

    ssl_kwargs = {}
    if settings.ssl_certfile:
        ssl_kwargs = {
            "ssl_certfile": settings.ssl_certfile,
            "ssl_keyfile": settings.ssl_keyfile,
        }
    server = uvicorn.Server(uvicorn.Config(mcp.http_app(), **ssl_kwargs))
    server.run(sockets=[_bind_socket(settings.host, settings.port)])


if __name__ == "__main__":
    main()
