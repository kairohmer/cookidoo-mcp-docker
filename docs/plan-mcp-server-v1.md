# Plan: Cookidoo MCP Server v1

Ziel: Rezepte aus einer Claude- oder Gemini-Session als Custom-Rezept zum Thermomix (Cookidoo) schicken. Der MCP-Server bringt die Anleitung zum korrekten Rezept-Aufbau selbst mit, damit sie nicht im User-Prompt stehen muss.

## Status

- 2026-07-19: Planung gestartet, Funktionsumfang mit Joerg geklaert.
- 2026-07-19: Recherche abgeschlossen (Beispielprojekt, cookidoo-api, FastMCP v3). Ergebnisse unten eingearbeitet.
- 2026-07-19: Zweites Referenzprojekt Xdev22/cookidoo-mcp ausgewertet (strukturierte Annotationen entdeckt), Design angepasst.
- 2026-07-19: Planung freigegeben, TM7 bestaetigt. Umsetzung gestartet (M1-M4 lokal, E2E wartet auf Credentials).
- 2026-07-19: M1-M4 lokal fertig implementiert (TDD-Workflow, 20 Agents): models/adapter/config/guidance/server, 51 Tests gruen, ruff clean. Adversariales Review fand 9 echte Defekte (u.a. falsche Rezept-URL, Zutaten-Matching ohne Wortgrenzen, fehlender Re-Login nach Session-Ablauf, Orphan-Rezept bei PATCH-Fehlschlag) - alle behoben.
- 2026-07-19: E2E gegen echtes Konto bestanden (de/de-DE). TTS-Speed-Enum live verifiziert, Modell korrigiert (soft/halbe Stufen/Turbo text-only), 58 Tests gruen. Commit ffe5d66.
- 2026-07-19: M5 Docker fertig: Dockerfile (python:3.13-slim + uv, non-root, MCP_HOST=0.0.0.0), docker-compose.yml, .dockerignore. Container-Smoke-Test bestanden (10 Tools ueber HTTP, Live-Login aus dem Container, 17 Rezepte gelistet), amd64-Crossbuild verifiziert.
- 2026-07-19: Veroeffentlicht: Repo public unter github.com/jsaedtler/cookidoo-mcp-docker (MIT). GitHub Action baut bei jedem Push auf main ein Multi-Arch-Image und pusht ghcr.io/jsaedtler/cookidoo-mcp-docker:latest (anonym pullbar verifiziert). Deployment auf dem Ubuntu-Server: /docker/cookidoo-mcp/.env anlegen, deploy/update-cookidoo-mcp.sh ausfuehren.
- 2026-07-20: Zwei Produktionsbugs nach dem ersten Live-Tag gefixt: (1) OAuth-Client-Registrierungen lagen nur im Speicher, jeder Neustart invalidierte verbundene Clients ("Client Not Registered") -> persistenter FileTreeStore via MCP_STATE_DIR + Volume. (2) FileTreeStore nutzte CIMD-Client-IDs (URLs) roh als Dateipfad -> 500 auf /authorize; Keys werden jetzt gehasht (AlwaysHashStrategy). Zusaetzlich cloudflared-DNS-Timeouts per eigener resolv.conf behoben.
- 2026-07-20: PROJEKT LIVE: claude.ai-Connector (auch Smartphone) verbunden ueber https://cookidoo.joergfliegt.de/mcp, authentifizierte Tool-Aufrufe laufen, State persistent (10 Dateien im Store). Einziger offener Punkt: visuelle Verifikation der TTS-Annotationen in der Cookidoo-App/am TM7 beim ersten echten Rezept.

## Rechercheergebnisse (Kurzfassung)

- cookidoo-api 0.17.2 (aktuellstes Release, verifiziert): kann Custom-Rezepte NICHT von Grund auf anlegen. Vorhanden: get_custom_recipe, add_custom_recipe_from (nur Kopie eines bestehenden Rezepts), remove_custom_recipe. list_custom_recipes ist auf master gemerged (PR #222), aber unreleased. Von-Grund-auf-Anlegen existiert nur als offener PR #179 (POST leeres Rezept, dann PATCH mit Details).
- Das Beispielprojekt alexandrepa/mcp-cookidoo loest das identisch selbst: POST {base}/created-recipes/{locale} mit {"recipeName"} liefert recipeId, danach PATCH {base}/created-recipes/{locale}/{id} mit dem kompletten Dokument (Bearer-Token und Session aus der cookidoo-api wiederverwendet). Payload-Struktur ist vollstaendig dokumentiert (siehe Recherche-Quellen). Wichtig: PATCH braucht ALLE Felder; Thermomix-Einstellungen (Zeit/Temperatur/Stufe) sind KEINE strukturierten Felder, sondern Freitext im Schritt-Text.
- Schwaechen des Beispielprojekts, die wir NICHT uebernehmen: verify_ssl=False, hartkodierte Locale (fr/fr-FR), blockierendes time.sleep(5) im Async-Code, stdio-only, Zutaten/Schritte als kommagetrennte Strings mit fehleranfaelligem Parsing, keine Tests, kein Docker.
- prompt.md des Beispielprojekts: Thermomix-Schreibregeln (Slash-Notation "Zeit / Temperatur / Linkslauf / Stufe" am Ende jedes Schritts, Vokabular fuer Modi und Zubehoer, ein Schritt pro Zeile, mit Verb beginnend) plus 5-Schritte-Workflow mit explizitem User-Approval vor dem Upload. Dient als inhaltliche Basis, wird eingedeutscht (Stufe, Linkslauf, Varoma, Teigmodus, Schmetterling, Gareinsatz).
- FastMCP ist bei v3 (3.4.4, Python >=3.10): mcp.run(transport="http", host, port), Endpoint-Pfad /mcp, host/port seit v3 an run() statt am Konstruktor. Prompts via @mcp.prompt, Resources via @mcp.resource. In-Memory-Tests: fastmcp.Client(server_instanz) direkt in pytest (asyncio_mode=auto), kein Netzwerk noetig. Docker-Muster: python-slim + uv sync, im Container host=0.0.0.0.
- Zweites Referenzprojekt Xdev22/cookidoo-mcp (2026-07-19 ausgewertet): importiert Web-Rezepte (recipe-scrapers, 200+ Seiten) und laedt sie mit demselben POST+PATCH-Flow hoch. Wichtigste Entdeckung: Der Cookidoo-Payload unterstuetzt STRUKTURIERTE Annotationen pro Schritt - {"type": "TTS", "position": {offset, length}, "data": {speed, time (Sekunden), temperature: {value: "100"|"varoma", unit: "C"}}} positioniert ueber dem Einstellungs-Text im Schritt, plus {"type": "INGREDIENT"}-Annotationen, die Zutaten im Schritt-Text verlinken, und "missedUsages": [] pro Instruction. Damit sehen Custom-Rezepte aus wie offizielle (Einstellungen als echte Werte, nicht nur Freitext). Zutaten dort strukturiert (name/quantity/unit/quantity_numeric), tools-Feld enthaelt Geraet + Zubehoer mit LOKALISIERTEN Namen (z.B. "TM7", "Varoma", "Fouet papillon"). Wertvolle Wording-Regeln aus den Server-Instructions: Mengen NIE im Schritt-Text wiederholen (Artikel verwenden, Mengen stehen in den Zutaten-Annotationen), immer "in den Mixtopf" statt "in den Thermomix". Enthaelt zudem eine Keyword-Tabelle mit offiziellen Vorwerk-Richtwerten (z.B. zerkleinern 5 Sek/Stufe 5, anbraten 120 Grad/Linkslauf/Stufe 1, Temperaturbereich 37-120 plus Varoma, Turbo fuer Eis). Schwaechen, die wir nicht uebernehmen: ssl=False (wie im ersten Projekt), fixes asyncio.sleep(3), fragile Regex-Heuristik zur Rezept-Konvertierung (brauchen wir nicht - bei uns liefert das LLM die Einstellungen direkt strukturiert).

## Entscheidungen

- Stack: Python + FastMCP v3 + cookidoo-api (Release, aktuell 0.17.2), Streamable HTTP, Docker (siehe CLAUDE.md).
- Vorgehen: Erst lokal entwickeln und testen, Docker-Packaging als letzter Meilenstein.
- Abhaengigkeitsstrategie: cookidoo-api (Release) fuer Login/Session/Localization/Lesen/Loeschen/Einkaufsliste/Kalender. Anlegen und Auflisten von Custom-Rezepten implementieren wir selbst in einem duennen Adapter-Modul (POST+PATCH bzw. GET auf created-recipes/{language}, Token und Session der Lib wiederverwendet) - gleiche Technik wie Beispielprojekt und PR #179. Sobald upstream create/list released, ersetzt der Adapter nur intern seine Implementierung. Kein Fork, kein Vendoring.
- Qualitaet gegenueber Beispielprojekt: TLS-Verifikation an, asyncio.sleep statt time.sleep (bzw. Poll auf das PATCH), Zutaten/Schritte als echte JSON-Arrays im Tool-Schema statt String-Parsing.
- Strukturierte Schritte statt Freitext (Inspiration Xdev22): upload_recipe nimmt pro Schritt text plus optionale Felder time_seconds, temperature (37-120 oder "varoma"), speed (1-10, "turbo" oder Ruehrstufe), reverse. Der SERVER haengt daraus die Einstellungs-Notation an den Schritt-Text an und berechnet die TTS-Annotation mit korrektem offset/length selbst - das LLM liefert nur Semantik, nie Zeichenpositionen. Zutaten ebenfalls strukturiert (name, quantity, unit); der Server formatiert den Anzeigetext und setzt INGREDIENT-Annotationen per Namens-Matching. Mengen-Wiederholung im Schritt-Text wird in der Guidance verboten (Artikel statt Menge, "in den Mixtopf" statt "in den Thermomix").
- Thermomix-Modell (tools-Feld) konfigurierbar per Env (THERMOMIX_MODEL), Default TM7 (Joergs Geraet). Zubehoer-Namen im tools-Feld erst nach Verifikation der deutschen Bezeichnungen ergaenzen.
- Server-Instructions: Kurzfassung der Schreibregeln zusaetzlich als FastMCP instructions=... (wird jedem Client beim Connect mitgeliefert).
- Funktionsumfang v1 (alle bestaetigt): Custom-Rezept hochladen (Kern), eigene Custom-Rezepte verwalten (list/get/delete), Rezeptsuche und -details, Einkaufsliste, Wochenplan.
- Guidance-Auslieferung: Ausfuehrliche Feldbeschreibungen im Tool-Schema (wirkt in jedem Client, auch Gemini) plus MCP-Prompt und Resource fuer Clients mit Prompt-Support. Guidance auf Deutsch (deutsche Thermomix-Notation), inhaltlich nach prompt.md-Vorbild inkl. Approval-Schritt vor dem Upload.
- Locale: konfigurierbar per Env (COOKIDOO_COUNTRY, COOKIDOO_LANGUAGE), Werte gegen get_localization_options() der Lib validiert. Vermutlich DE/de-DE, Apple-Passwort-Eintrag zeigt aber cookidoo.at - wird beim ersten Login-Test verifiziert.
- Credentials: nur per Env/.env (COOKIDOO_EMAIL, COOKIDOO_PASSWORD), .env gitignored, .env.example committed.
- Login-Handling: Server loggt sich beim Start bzw. lazy beim ersten Tool-Aufruf selbst ein (kein connect-Tool wie im Beispielprojekt noetig), Token-Refresh ueber die Lib.

## Geplante Tools

- upload_recipe(name, ingredients[{name, quantity, unit}], steps[{text, time_seconds?, temperature?, speed?, reverse?}], servings, prep_time_minutes, total_time_minutes, hints[]) - Kern; Schema-Beschreibungen enthalten die Thermomix-Schreibregeln; Server erzeugt Notation und TTS/INGREDIENT-Annotationen selbst.
- list_custom_recipes(), get_custom_recipe(id), delete_custom_recipe(id)
- get_recipe_details(id). Eine Rezeptsuche entfaellt in v1: cookidoo-api 0.17.2 bietet keine (per Quellcode-Inspektion verifiziert).
- get_shopping_list(), add_recipe_to_shopping_list(id), add_items_to_shopping_list(items[])
- get_meal_plan(week), add_recipe_to_meal_plan(day, id)
- MCP-Prompt "thermomix-rezept-erstellen" + Resource mit der vollstaendigen Schreibanleitung.

## Live verifizierte API-Fakten (2026-07-19, Probe gegen PATCH-Validierung)

- Konto-Locale ist de/de-DE (cookidoo.de); Login, Upload-Roundtrip, Liste, Loeschen funktionieren.
- TTS data.speed erlaubt numerische Werte in halben Stufen ("0.5" bis "10") und "soft" (= Ruehrstufe). Alle Turbo-Schreibweisen werden abgelehnt - Turbo bleibt reiner Text.
- temperature {"value": "varoma"} wird akzeptiert. Unbekannte data-Keys (rotation/reverse) akzeptiert die API kommentarlos, vermutlich ignoriert - wir senden sie nicht.
- Der GET-Endpunkt created-recipes/{language}/{id} liefert nur ein vereinfachtes Lesemodell (recipeContent mit Text-Zeilen), Annotationen sind nicht zurueckelesbar.
- Orphan-Cleanup nach fehlgeschlagenem PATCH funktioniert (Probe hinterliess keine Reste im Konto).

## Offene Punkte

- Ob TTS-Annotationen in App und Geraet wirklich strukturiert dargestellt werden, laesst sich per API nicht pruefen (der GET-Endpunkt liefert nur ein vereinfachtes Lesemodell ohne Annotationen). Beim naechsten echten Rezept visuell in der Cookidoo-App bzw. am TM7 verifizieren.
- Deutsche Thermomix-Notation vor M3 gegen 1-2 echte deutsche Cookidoo-Rezepte pruefen (get_recipe_details), damit die Guidance die echte Schreibweise trifft. Dabei auch die deutschen Namen fuer das tools-Feld ermitteln (Xdev22 nutzt franzoesische wie "Fouet papillon") und verifizieren, dass TTS-Annotationen mit de-Locale funktionieren.

## Teststrategie

- E2E zuerst: Test verbindet sich als MCP-Client (fastmcp.Client in-memory bzw. gegen den HTTP-Server), laedt ein Testrezept zum echten Cookidoo-Konto hoch, prueft per list/get dass es angekommen ist, loescht es wieder. Timeout nach sinnvoller Zeit. Nur mit echten Credentials (pytest-Marker, laeuft nicht ohne .env).
- Integration: MCP-Tools ueber fastmcp.Client in-memory gegen die Server-Instanz, Cookidoo-HTTP-Schicht gemockt (aioresponses/respx). Test prueft die abgesetzten Requests (z.B. korrektes PATCH-Payload).
- Unit: wenige, einfache Tests fuer Rezept-Validierung und Mapping (Tool-Input -> Cookidoo-PATCH-Payload).

## Meilensteine

1. Scaffolding (uv-Projekt, pytest, FastMCP-v3-Server-Skelett) + E2E-Login-Smoke-Test (klaert auch die Locale-Frage).
2. Custom-Rezept-Adapter (create/list via POST+PATCH/GET) + upload_recipe, list/get/delete-Tools, inkl. E2E-Roundtrip-Test.
3. Guidance: deutsche Schreibanleitung im Tool-Schema + MCP-Prompt/Resource.
4. Rezeptsuche/-details, Einkaufsliste, Wochenplan.
5. Docker-Packaging (uv-Image, host 0.0.0.0, Port per Env, linux/amd64) + Deployment auf dem Ubuntu-Server.

6. OAuth (2026-07-19): GitHub-Login via FastMCP GitHubProvider (OAuth-Proxy mit DCR-Fassade, kompatibel mit claude.ai-Connectors) plus Allowlist-Middleware (ALLOWED_GITHUB_USERS, Pflicht wenn Auth aktiv - der Provider selbst wuerde jeden GitHub-Account akzeptieren). Nur aktiv wenn GITHUB_CLIENT_ID gesetzt. Hintergrund: claude.ai/Smartphone-Connectors verbinden aus Anthropics Cloud, brauchen also oeffentliche Erreichbarkeit und damit zwingend Auth.
   7a. Nachtrag (2026-07-19 Abend): Der Tailscale-Funnel scheiterte fuer claude.ai-Connectors an intermittierenden TLS-Handshake-Abbruechen am Ingress (EOF in tailscaled-Logs; Anthropics Broker toleriert keine Aussetzer im mehrstufigen OAuth-Flow). Loesung: Cloudflare-Tunnel statt Funnel (cloudflared-Container). Test ueber trycloudflare-Quick-Tunnel: kompletter OAuth-Flow (Discovery, CIMD-Registrierung, authorize/consent/token) und Tool-Aufrufe erfolgreich.
   7b. Finale Architektur (2026-07-19): Domain joergfliegt.de (vorher ungenutzt bei Route53) per Nameserver-Wechsel zu Cloudflare (Free), komplett per API eingerichtet: benannter Tunnel "cookidoo" (remotely managed), Ingress cookidoo.joergfliegt.de -> http://localhost:8443, DNS-CNAME auf <tunnel-id>.cfargotunnel.com (proxied). cloudflared-Container auf u2 (--network host, restart unless-stopped, Token in /docker/cookidoo-mcp/cloudflared.env). MCP-URL: https://cookidoo.joergfliegt.de/mcp. MCP-Server-Container bindet nur localhost. Tailscale-Funnel deaktiviert (Tailscale selbst bleibt fuer SSH), FritzBox-Freigabe 8443 obsolet. Cert-Handling komplett bei Cloudflare.

7. Tailscale Funnel (2026-07-19): Joergs Anschluss ist DS-Lite (nur oeffentliches IPv6); Anthropics Connector-Egress spricht kein IPv6 (verifiziert: FritzBox-v6-Freigabe funktionierte von extern via Mobilfunk, aber kein einziges Anthropic-Paket kam an). Loesung: Tailscale Funnel auf u2 terminiert TLS auf der dual-stack Tailscale-Edge und proxied zu http://127.0.0.1:8443; der Container laeuft plain HTTP und ist nur noch auf localhost gebunden. Oeffentliche URL: https://u2.tail00f348.ts.net/mcp, MCP_BASE_URL und GitHub-App-Callback entsprechend. Zertifikate erneuert Tailscale selbst (kein Container-Restart mehr noetig), FritzBox-Freigabe 8443 kann entfallen. E2E verifiziert: Metadaten und 401 ueber die oeffentliche URL.

Backlog (nach v1): import_recipe_from_url mit recipe-scrapers (200+ Rezeptseiten) nach Vorbild Xdev22 - passt gut, weil das LLM den gescrapten Text ohnehin besser in Thermomix-Schritte uebersetzt als deren Regex-Heuristik.

## Recherche-Quellen

- https://github.com/alexandrepa/mcp-cookidoo (server.py, cookidoo_service.py, schemas.py, prompt.md)
- https://github.com/miaucl/cookidoo-api (Releases, PR #179, PR #222, const.py, docs/raw-api-requests/)
- https://gofastmcp.com (running-server, prompts, resources, tests) und PyPI fastmcp 3.4.4
- https://github.com/Xdev22/cookidoo-mcp (models.py: TTS/INGREDIENT-Annotationen, server.py: Wording-Regeln, constants.py: Vorwerk-Richtwerte)

## Local fork hardening

- Recipe-only MCP surface; destructive and unrelated tools removed.
- Full content update in place via the existing custom-recipe PATCH contract,
  omitting image/status fields; live verification pending.
- Disable URL-based image fetching at the client and MCP level.
- Localhost-only Compose publication, explicit non-loopback auth guard,
  and non-root container with dropped capabilities.
- No application image publication in this fork. ARM64 and AMD64 CI builds and starts the
  container locally and verifies MCP tool discovery without credentials. CI also runs
  locked offline tests, lint and runtime dependency audits. Deploy using Dockerfile
  and Compose on the target architecture.

- 2026-12-17: Initial CI audit identified 59 advisories in 11 runtime packages.
  Targeted lockfile upgrades retain FastMCP 3.x and MCP SDK 1.x; local
  lint, 112 offline tests and pip-audit passed after the upgrade.

- 2026-12-24: Ein isolierter Zutaten-PATCH an einem bestehenden eigenen
  Testrezept wurde live akzeptiert, ließ jedoch die verknüpfte Beschreibung
  und deren VOLUME-Menge unverändert. Ein folgender instructions-only-PATCH
  aktualisierte Beschreibung, Betrag und Länge der Mengenannotation. Das
  vollständige Rücklesen bestätigte alle übrigen Daten unverändert.
  Der neue Vollupdate-Pfad plant getrennte Feldgruppen, bewahrt bestehende
  Annotationen, prüft die Zwischenstände und meldet verifizierte bzw. offene
  Felder bei Fehlern. Mehrdeutige Zuordnungen werden vor dem Schreiben
  abgewiesen. Die serverseitige Vor-/Nachprüfung ist keine atomare
  Fremdänderungssperre. Der kombinierte Update-Pfad muss nach Deployment
  noch am aktiven Server überprüft werden.
