import ipaddress
import base64
import hashlib
import hmac
import http.client
import io
import json
import os
import random
import secrets
import re
import socket
import sqlite3
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from html import escape as escape_html
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import urlopen

from flask import Flask, Response, abort, jsonify, make_response, redirect, render_template, request, session, url_for
# itsdangerous ist eine harte Abhaengigkeit von Flask und damit ohne neue
# Anforderung in requirements.txt verfuegbar.
from itsdangerous import BadData, URLSafeTimedSerializer
from scaleway import ScalewayAPIError, ScalewayConfig, ScalewayManager
try:
    import dns.exception
    import dns.resolver
except ImportError:  # pragma: no cover - fallback until dependencies are installed
    dns = None

def get_env_default(key: str, default: str) -> str:
    value = os.getenv(key, "").strip()
    return value or default


def parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get_required_secret_key() -> str:
    secret_key = os.getenv("SECRET_KEY", "").strip()
    if not secret_key:
        raise RuntimeError(
            "SECRET_KEY is required. Set a stable random value in .env before starting the app."
        )
    if len(secret_key) < 32:
        raise RuntimeError(
            "SECRET_KEY is too short. Use at least 32 characters to keep sessions stable and secure."
        )
    return secret_key


app = Flask(__name__)
app.config["SECRET_KEY"] = get_required_secret_key()


STREAM_NAME = os.getenv("STREAM_NAME", "live")
STREAM_KEY = os.getenv("STREAM_KEY", "").strip()
HLS_DIR = os.getenv("HLS_DIR", "/var/www/hls")
HLS_STALE_SECONDS = int(os.getenv("HLS_STALE_SECONDS", "15"))
STATE_DB = os.getenv("STATE_DB", "/app/state.db").strip() or "/app/state.db"
STATE_CACHE_SECONDS = max(
    5.0,
    float(os.getenv("STATE_CACHE_SECONDS", "10")),
)
STATS_SAMPLE_SECONDS = int(os.getenv("STATS_SAMPLE_SECONDS", "60"))
HLS_ACCESS_LOG = os.getenv("HLS_ACCESS_LOG", "").strip()
HLS_VIEWER_WINDOW = max(
    5.0,
    float(os.getenv("HLS_VIEWER_WINDOW", "15")),
)
HLS_LOG_TAIL_BYTES = max(
    65536,
    int(os.getenv("HLS_LOG_TAIL_BYTES", str(1024 * 1024))),
)
NGINX_STATUS_URL = os.getenv("NGINX_STATUS_URL", "").strip()
HLS_VIEWER_COOKIE = "stream_viewer"
HLS_INTERNAL_VIEWER_PREFIX = "__internal__:"
HLS_STATUS_PROBE_VIEWER_ID = f"{HLS_INTERNAL_VIEWER_PREFIX}status-probe"
HLS_VIEWER_COOKIE_DOMAIN = os.getenv("HLS_VIEWER_COOKIE_DOMAIN", "").strip().lstrip(".")
# ---------------------------------------------------------------------------
# Zugangsschutz per geheimem Link
#
# Im Auslieferungszustand AUS: ohne ACCESS_TOKENS und ohne die Einstellung
# access_control_enabled verhaelt sich jede Seite exakt wie bisher.
# ACCESS_TOKENS ist eine kommaseparierte Liste statischer Token aus der .env.
# Diese Token gelten zusaetzlich zu den in der Datenbank verwalteten und lassen
# sich bewusst NICHT ueber die Oberflaeche widerrufen (Konfiguration als Code).
# ---------------------------------------------------------------------------
ACCESS_TOKENS = tuple(
    entry.strip() for entry in os.getenv("ACCESS_TOKENS", "").split(",") if entry.strip()
)
ACCESS_COOKIE_NAME = "stream_access"
# Eigener Salt: das Zugangs-Cookie ist damit von der Flask-Session getrennt,
# obwohl beide denselben SECRET_KEY nutzen.
ACCESS_COOKIE_SALT = "stream-access-cookie"
ACCESS_COOKIE_MAX_AGE = 60 * 60 * 24 * 30
ACCESS_SETTING_KEY = "access_control_enabled"
# Kennzeichnet im Cookie einen Zugang ueber ACCESS_TOKENS (dazu gibt es keine
# Datenbankzeile). Der Token selbst landet nie im Cookie.
ACCESS_ENV_SOURCE = "env"
ACCESS_DB_SOURCE = "db"
ACCESS_TOKEN_BYTES = 24
ACCESS_LABEL_MAX_LEN = 120
AUDIO_STREAM_NAME = os.getenv("AUDIO_STREAM_NAME", "").strip()
AUDIO_HLS_URL = os.getenv("AUDIO_HLS_URL", "").strip()
AUDIO_ONLY = parse_bool(os.getenv("AUDIO_ONLY", ""))
# The site uses a single theme defined entirely in static/css/theme.css. There
# is no theme selection — to change the look, edit the variables in that file.
SITE_TITLE = get_env_default("SITE_TITLE", "docker streaming")
SITE_THEME = get_env_default("SITE_THEME", "default")
SITE_SUBTITLE = get_env_default("SITE_SUBTITLE", "")
PAGE_TITLE = get_env_default("PAGE_TITLE", f"Live Stream - {SITE_TITLE}")
LOGO_URL = get_env_default("LOGO_URL", "")
LOGO_ALT = get_env_default("LOGO_ALT", "Your Logo Here")
FAVICON_URL = os.getenv("FAVICON_URL", "").strip()
FAVICON_TYPE = get_env_default("FAVICON_TYPE", "image/svg+xml")
# Open Graph preview image for link unfurls (Telegram, WhatsApp, etc.). Must be a
# raster format (PNG/JPEG) — SVG is not rendered by these services.
OG_IMAGE_URL = os.getenv("OG_IMAGE_URL", "").strip()
FOOTER_URL = get_env_default("FOOTER_URL", "")
FOOTER_TEXT = get_env_default("FOOTER_TEXT", "Your Footers Here")
FOOTER_TAGLINE = get_env_default("FOOTER_TAGLINE", "Live-Stream")
# Optional link to a recorded audio version of the current event. Shown as a card
# on the start page when set. The token-bearing URL can be swapped per event.
AUDIO_RECORDING_URL = get_env_default("AUDIO_RECORDING_URL", "")
AUDIO_RECORDING_TEXT = get_env_default(
    "AUDIO_RECORDING_TEXT", "Audioaufzeichnung dieser Veranstaltung"
)
# Optional link to the organisation's website. Shown as a card on the start page
# when set.
ORGANISATION_URL = get_env_default("ORGANISATION_URL", "")
ORGANISATION_TEXT = get_env_default(
    "ORGANISATION_TEXT", "Zur Website der Organisation"
)
# Optional donation link, shown alongside the other links on the start page.
DONATION_URL = get_env_default("DONATION_URL", "")
DONATION_TEXT = get_env_default("DONATION_TEXT", "Jetzt spenden")
SCHEDULE_BASE_URL = get_env_default("SCHEDULE_BASE_URL", "")
# Selects which schedule-<name>.json file in SCHEDULE_BASE_URL is loaded. The
# frontend reads this from the <html data-theme> attribute (app.js).
SCHEDULE_NAME = get_env_default("SCHEDULE_NAME", "default")
# Local filesystem path of that same schedule file, used by the admin editor to
# read and write entries. Defaults to the nginx-served data directory.
SCHEDULE_FILE = get_env_default(
    "SCHEDULE_FILE", f"/var/www/data/schedule-{SCHEDULE_NAME}.json"
)
# Ablageort der vom Admin hochgeladenen Custom-Startseite. Liegt per Default im
# bereits vorhandenen Bind-Mount ./data und ueberlebt damit Container-Neubauten.
CUSTOM_ASSETS_DIR = Path(
    os.getenv("CUSTOM_ASSETS_DIR", "").strip() or "/var/www/data/custom"
)
# Die Beispieldateien werden mit dem Image ausgeliefert und nur gelesen.
CUSTOM_EXAMPLES_DIR = Path(__file__).parent / "custom_examples"
# Maximale Groesse je hochgeladener Datei (Default 512 KiB).
CUSTOM_MAX_UPLOAD_BYTES = max(
    1024,
    int(os.getenv("CUSTOM_MAX_UPLOAD_BYTES", str(512 * 1024))),
)
# Whitelist: Art der Datei -> Dateiname. Der vom Client gelieferte <kind> wird
# ausschliesslich als Schluessel dieses Dicts benutzt und niemals in einen Pfad
# interpoliert -> Path-Traversal ist damit ausgeschlossen.
CUSTOM_ASSET_FILES = {
    "html": "custom.html",
    "css": "custom.css",
    "js": "custom.js",
}
CUSTOM_CONFIG_FILENAME = "config.json"
# Ohne diese drei Platzhalter fehlt der Custom-Seite der Player-Kontrakt aus
# app.js. Fehlen sie, warnt die Admin-Oberflaeche (kein harter Fehler).
CUSTOM_REQUIRED_PLACEHOLDERS = (
    "STREAM_BODY_ATTRS",
    "STREAM_PLAYER",
    "STREAM_SCRIPTS",
)
# Alle vom Renderer unterstuetzten Platzhalter.
CUSTOM_PLACEHOLDER_NAMES = (
    "HTML_ATTRS",
    "STREAM_BODY_ATTRS",
    "STREAM_HEAD",
    "STREAM_PLAYER",
    "STREAM_SCRIPTS",
    "STREAM_STATUS",
    "STREAM_SCHEDULE",
    "BASE_CSS",
    "SITE_TITLE",
    "SITE_SUBTITLE",
    "PAGE_TITLE",
    "LOGO_URL",
    "LOGO_ALT",
    "FOOTER_TEXT",
    "FOOTER_URL",
    "FOOTER_TAGLINE",
)
# Erkennt alle Platzhalter in EINEM Durchlauf. Das ist zwingend: bei
# nacheinander ausgefuehrten str.replace()-Aufrufen wuerde der bereits
# eingesetzte Inhalt in den folgenden Durchgaengen erneut durchsucht. Ein
# Platzhalterwert enthaelt aber teilweise Daten aus der Anfrage (z.B. die aus
# X-Forwarded-Host abgeleitete og:url in {{STREAM_HEAD}}), und escape_html()
# neutralisiert { und } nicht -- ein Angreifer koennte darueber unauthentifiziert
# weitere serverseitige Bloecke in die Seite einschleusen. Mit einem einzigen
# Durchlauf wird eingesetzter Inhalt nie wieder als Platzhalter interpretiert.
_CUSTOM_PLACEHOLDER_RE = re.compile(
    r"\{\{(" + "|".join(re.escape(name) for name in CUSTOM_PLACEHOLDER_NAMES) + r")\}\}"
)
# Beispieldateien duerfen nur diese Endungen haben und nur aus diesen Zeichen
# bestehen; der angeforderte Name wird zusaetzlich gegen die real vorhandenen
# Dateinamen geprueft (Whitelist) -> kein Path-Traversal, keine Header-Injection.
CUSTOM_EXAMPLE_SUFFIXES = {".html", ".css", ".js", ".json", ".md", ".txt"}
CUSTOM_EXAMPLE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CUSTOM_EXAMPLE_MIMETYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}
STREAMING_HOST = os.getenv("STREAMING_HOST", "").strip()
# External RTMP ingest port and application name (see nginx.conf `application`),
# used to show the upload/ingest link in the admin area.
RTMP_PORT = get_env_default("RTMP_PORT", "1935")
RTMP_APP = get_env_default("RTMP_APP", "stream")
SATELLITE_API_KEY = os.getenv("SATELLITE_API_KEY", "").strip()
SATELLITE_BOOTSTRAP_TOKEN = os.getenv("SATELLITE_BOOTSTRAP_TOKEN", "").strip()
ADMIN_TOKEN = (
    os.getenv("ADMIN_TOKEN", "").strip()
    or os.getenv("SCW_MANAGE_TOKEN", "").strip()
)
SATELLITE_BOOTSTRAP_ORIGIN_URL = (
    os.getenv("SATELLITE_BOOTSTRAP_ORIGIN_URL", "").strip()
    or os.getenv("PUBLIC_BASE_URL", "").strip()
    or os.getenv("MAIN_SERVER_URL", "").strip()
)
SATELLITE_HEARTBEAT_INTERVAL = int(os.getenv("SATELLITE_HEARTBEAT_INTERVAL", "10"))
SATELLITE_UNHEALTHY_SECONDS = int(os.getenv("SATELLITE_UNHEALTHY_SECONDS", "30"))
SATELLITE_PRUNE_SECONDS = int(os.getenv("SATELLITE_PRUNE_SECONDS", "120"))
LOCAL_SATELLITE_NAME = get_env_default("LOCAL_SATELLITE_NAME", "main")
DNS_CHECK_CACHE_SECONDS = max(10.0, float(os.getenv("DNS_CHECK_CACHE_SECONDS", "60")))
DNS_CHECK_TIMEOUT_SECONDS = max(1.0, float(os.getenv("DNS_CHECK_TIMEOUT_SECONDS", "3")))
DNS_CHECK_NAMESERVERS = [
    entry.strip()
    for entry in os.getenv("DNS_CHECK_NAMESERVERS", "1.1.1.1,8.8.8.8,9.9.9.9").split(",")
    if entry.strip()
]
DNS_CHECK_QUORUM = max(1, min(len(DNS_CHECK_NAMESERVERS), int(os.getenv("DNS_CHECK_QUORUM", "2"))))
SATELLITE_BOOTSTRAP_INSTALL_DIR = (
    os.getenv("SATELLITE_BOOTSTRAP_INSTALL_DIR", "/opt/streaming-satellite").strip()
    or "/opt/streaming-satellite"
)
SATELLITE_BOOTSTRAP_NAME_PREFIX = get_env_default("SATELLITE_BOOTSTRAP_NAME_PREFIX", "node")
SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE = os.getenv(
    "SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE", ""
).strip()
SATELLITE_BOOTSTRAP_DIR = Path(
    os.getenv("SATELLITE_BOOTSTRAP_DIR", "/bootstrap/satellite").strip() or "/bootstrap/satellite"
)
SATELLITE_NODE_MAP_PATH = Path(
    os.getenv("SATELLITE_NODE_MAP_PATH", "").strip()
    or str(Path(STATE_DB).with_name("satellite-nodes.json"))
)
SATELLITE_CERT_CACHE_DIR = Path(
    os.getenv("SATELLITE_CERT_CACHE_DIR", "").strip()
    or str(Path(STATE_DB).with_name("satellite-certs"))
)
SATELLITE_CERT_CACHE_MAX_FILE_BYTES = 1024 * 1024
SATELLITE_CERT_CACHE_MAX_TOTAL_BYTES = 5 * 1024 * 1024
SATELLITE_PROBE_TIMEOUT_SECONDS = max(
    1.0,
    float(os.getenv("SATELLITE_PROBE_TIMEOUT_SECONDS", "5")),
)
SATELLITE_PROBE_CACHE_SECONDS = max(
    5.0,
    float(os.getenv("SATELLITE_PROBE_CACHE_SECONDS", "15")),
)
SATELLITE_ASSIGN_TIMEOUT_SECONDS = max(
    0.5,
    float(os.getenv("SATELLITE_ASSIGN_TIMEOUT_SECONDS", "3")),
)
APP_DEBUG = parse_bool(os.getenv("APP_DEBUG", "0"))
PUBLIC_ORIGIN_URL = (
    os.getenv("PUBLIC_BASE_URL", "").strip()
    or SATELLITE_BOOTSTRAP_ORIGIN_URL
    or (f"https://{STREAMING_HOST}" if STREAMING_HOST else "")
).rstrip("/")

db_lock = Lock()
db_ready = False
state_lock = Lock()
state_snapshot = {
    "live": False,
    "audio_live": False,
    "count": 0,
    "local_count": 0,
}
state_task_started = False
maintenance_task_started = False
dns_cache_lock = Lock()
dns_cache: dict[str, tuple[float, dict[str, object]]] = {}
probe_cache_lock = Lock()
probe_cache: dict[str, tuple[float, dict[str, object]]] = {}
node_map_lock = Lock()


class FixedAddressHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, connect_host: str, *args, **kwargs):
        self._connect_host = connect_host
        super().__init__(host, *args, **kwargs)

    def connect(self):
        self.sock = socket.create_connection(
            (self._connect_host, self.port),
            self.timeout,
            self.source_address,
        )


class FixedAddressHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, connect_host: str, *args, **kwargs):
        self._connect_host = connect_host
        super().__init__(host, *args, **kwargs)

    def connect(self):
        sock = socket.create_connection(
            (self._connect_host, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def connect_db() -> sqlite3.Connection:
    conn = sqlite3.connect(STATE_DB, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db() -> None:
    global db_ready
    if db_ready:
        return
    with db_lock:
        if db_ready:
            return
        db_path = Path(STATE_DB)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with connect_db() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS viewer_stats (
                    ts INTEGER PRIMARY KEY,
                    count INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS satellites (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL,
                    observed_ip TEXT NOT NULL DEFAULT '',
                    cpu_percent REAL NOT NULL DEFAULT 0,
                    bandwidth_mbps REAL NOT NULL DEFAULT 0,
                    viewer_count INTEGER NOT NULL DEFAULT 0,
                    capacity_max_viewers INTEGER NOT NULL DEFAULT 100,
                    last_heartbeat REAL NOT NULL,
                    registered_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_satellites_last_heartbeat "
                "ON satellites(last_heartbeat)"
            )
            scaleway.ensure_db(conn)
            # Zugangs-Token gehoeren in die Datenbank und NICHT nach data/ --
            # data/ wird von nginx oeffentlich unter /data/ ausgeliefert.
            # 'expires_at = 0' bedeutet unbegrenzt gueltig.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS access_tokens (
                    id TEXT PRIMARY KEY,
                    token TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL DEFAULT 0,
                    last_used_at REAL NOT NULL DEFAULT 0,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    revoked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            satellite_columns = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(satellites)").fetchall()
            }
            if "observed_ip" not in satellite_columns:
                conn.execute(
                    "ALTER TABLE satellites ADD COLUMN observed_ip TEXT NOT NULL DEFAULT ''"
                )
        db_ready = True

def render_page_context(debug_enabled: bool) -> dict[str, object]:
    audio_hls_url = None
    if AUDIO_HLS_URL:
        audio_hls_url = AUDIO_HLS_URL
    elif AUDIO_STREAM_NAME:
        audio_hls_url = f"/hls/{AUDIO_STREAM_NAME}.m3u8"
    favicon_url = FAVICON_URL or url_for("static", filename="favicon.svg")
    return {
        "hls_url": f"/hls/{STREAM_NAME}.m3u8",
        "audio_hls_url": audio_hls_url,
        "local_satellite_name": LOCAL_SATELLITE_NAME,
        "site_title": SITE_TITLE,
        "site_theme": SITE_THEME,
        "site_subtitle": SITE_SUBTITLE,
        "page_title": PAGE_TITLE,
        "logo_url": LOGO_URL,
        "logo_alt": LOGO_ALT,
        "favicon_url": favicon_url,
        "favicon_type": FAVICON_TYPE,
        "og_image_url": OG_IMAGE_URL,
        "og_url": request_external_base_url(),
        "audio_only": AUDIO_ONLY,
        "debug_enabled": debug_enabled,
        "footer_url": FOOTER_URL,
        "footer_text": FOOTER_TEXT,
        "footer_tagline": FOOTER_TAGLINE,
        "audio_recording_url": AUDIO_RECORDING_URL,
        "audio_recording_text": AUDIO_RECORDING_TEXT,
        "organisation_url": ORGANISATION_URL,
        "organisation_text": ORGANISATION_TEXT,
        "donation_url": DONATION_URL,
        "donation_text": DONATION_TEXT,
        "schedule_base_url": SCHEDULE_BASE_URL,
        "schedule_name": SCHEDULE_NAME,
        "show_schedule": bool(SCHEDULE_BASE_URL),
        "scaleway_enabled": scaleway.feature_enabled(),
        "scaleway_default_zone": scaleway.config.default_zone,
        "scaleway_default_type": scaleway.config.default_commercial_type,
        "scaleway_server_limit": scaleway.config.server_limit,
        "scaleway_allowed_zones": scaleway.config.allowed_zones,
        "scaleway_zone_options": scaleway.available_zones(),
        "scaleway_server_types": scaleway.available_server_types(),
    }


def apply_viewer_cookie(response):
    """Setzt das Zuschauer-Cookie. Ohne dieses Cookie verwirft
    parse_hls_log_line() jede Log-Zeile und der Zaehler bleibt bei 0."""
    current_viewer_cookie = request.cookies.get(HLS_VIEWER_COOKIE, "").strip()
    should_set_viewer_cookie = (not current_viewer_cookie) or bool(HLS_VIEWER_COOKIE_DOMAIN)
    if should_set_viewer_cookie:
        response.set_cookie(
            HLS_VIEWER_COOKIE,
            current_viewer_cookie or secrets.token_urlsafe(18),
            max_age=60 * 60 * 24 * 30,
            httponly=True,
            secure=not APP_DEBUG,
            samesite="Lax",
            path="/",
            domain=HLS_VIEWER_COOKIE_DOMAIN or None,
        )
    return response


def render_index(debug_enabled: bool):
    response = make_response(
        render_template(
            "index.html",
            **render_page_context(debug_enabled),
        )
    )
    return apply_viewer_cookie(response)


def admin_authenticated() -> bool:
    return bool(session.get("admin_authenticated"))


def require_admin() -> None:
    if not ADMIN_TOKEN:
        abort(503, "Admin token is not configured")
    if not admin_authenticated():
        abort(403, "Admin token required")


def render_admin_login(login_error: str, status_code: int = 200):
    context = render_page_context(False)
    context["page_title"] = f"{context['page_title']} Admin Login"
    context["login_error"] = login_error
    return render_template("admin_login.html", **context), status_code


# ---------------------------------------------------------------------------
# Zugangsschutz per geheimem Link
#
# Der Schutz betrifft ausschliesslich '/' (Standard- UND Custom-Startseite).
# /status und /audio-status bleiben oeffentlich -- daran haengen der
# Docker-Healthcheck, die Satelliten und das Monitoring, und sie verraten nur
# live ja/nein und Zuschauerzahlen. /admin, die Satelliten- und
# Scaleway-Endpunkte haben ihre eigene Authentifizierung.
#
# Der eigentliche Schutz der Segmente ist das Zurueckhalten des
# Zuschauer-Cookies: nginx liefert /hls/ nur mit gesetztem stream_viewer aus.
# Die Sperrseite ruft apply_viewer_cookie() daher bewusst nicht auf.
# ---------------------------------------------------------------------------

access_setting_lock = Lock()
# Zuletzt erfolgreich gelesener Stand der Einstellung. Dient als Rueckfallebene,
# wenn die Datenbank fehlt oder sich nicht lesen laesst -- sonst wuerde ein
# solcher Aussetzer eine geschuetzte Seite oeffnen (siehe
# access_setting_enabled()).
access_setting_last_known = False
# Kurzzeit-Cache der Einstellung: (Zeitpunkt aus time.monotonic(), Wert).
# '/' fragt sie bei JEDEM Aufruf ab; ohne Cache waere das pro Zuschauer ein
# blockierender sqlite3-Zugriff auf dem heissesten Pfad -- und bei
# Sendungsbeginn treffen alle Zuschauer gleichzeitig ein. Ein Zeitpunkt von 0.0
# heisst "noch nie gefuellt" (time.monotonic() startet je nach System nahe
# null, deshalb wird der Marker explizit geprueft und nicht nur das Alter).
access_setting_cache: tuple[float, bool] = (0.0, False)
# Datenbankdatei, aus der der zwischengespeicherte Wert stammt. STATE_DB ist im
# Betrieb konstant, der Vergleich also praktisch immer wahr; zeigt der Pfad
# woanders hin, gehoert der Eintrag zu einer anderen Datenbank und wird
# verworfen.
access_setting_cache_db = ""


def read_app_setting(key: str, default: str | None = "") -> str | None:
    """Liest einen Wert aus app_settings. Fehlt die Zeile, kommt 'default'
    zurueck -- mit default=None laesst sich "Zeile fehlt" von einem
    gespeicherten Leerstring unterscheiden."""
    init_db()
    with connect_db() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (key,),
        ).fetchone()
    return str(row["value"]) if row is not None else default


def invalidate_access_setting_cache() -> None:
    """Verwirft den Kurzzeit-Cache der Einstellung im EIGENEN Prozess, damit
    eine gerade geschriebene Aenderung hier sofort sichtbar ist."""
    global access_setting_cache, access_setting_cache_db
    with access_setting_lock:
        access_setting_cache = (0.0, False)
        access_setting_cache_db = ""


def write_app_setting(key: str, value: str) -> None:
    """Schreibt einen Wert nach app_settings (Upsert)."""
    init_db()
    with connect_db() as conn:
        with conn:
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
    if key == ACCESS_SETTING_KEY:
        # Umschalten ueber POST /api/access/enabled laeuft hier durch: der
        # eigene Prozess soll den neuen Stand sofort sehen, nicht erst nach
        # Ablauf des Caches.
        invalidate_access_setting_cache()


def access_setting_enabled() -> bool:
    """Nur der Schalter aus der Datenbank, ohne ACCESS_TOKENS.

    Abwaegung bei Stoerungen -- bewusst so und nicht anders: Fehlt die
    Datenbankdatei, laesst sie sich nicht lesen oder fehlt die Zeile mit der
    Einstellung, dann gilt der zuletzt erfolgreich gelesene Stand. Eine
    laufende, geschuetzte Instanz bleibt damit geschuetzt, wenn die Datei im
    Betrieb verschwindet (Wartung, falsch gemountetes Volume) oder wenn der
    Healthcheck ueber /status eine LEERE state.db neu anlegt. Frueher stand hier
    ein hartes False -- der Schutz schaltete sich dann lautlos ab, '/' lieferte
    wieder 200 samt Zuschauer-Cookie und damit auch /hls/.

    Wurde dagegen NOCH NIE erfolgreich gelesen, bleibt es bei False, der Schutz
    also aus. Das ist Absicht: fail-closed wuerde die unkonfigurierten Instanzen
    bei einem Datenbank-Schluckauf aussperren und die Rueckwaertskompatibilitaet
    brechen. Wer den Schutz unabhaengig von der Datenbank braucht, setzt
    ACCESS_TOKENS in der .env -- der Weg fasst state.db nie an.

    Regulaeres Ausschalten schreibt eine '0' und ist davon unberuehrt: nur die
    voellig fehlende Zeile zaehlt als "keine Aussage"."""
    global access_setting_last_known, access_setting_cache, access_setting_cache_db
    now = time.monotonic()
    with access_setting_lock:
        cached_at, cached_value = access_setting_cache
        if (
            cached_at > 0.0
            and access_setting_cache_db == STATE_DB
            and now - cached_at < STATE_CACHE_SECONDS
        ):
            return cached_value
    if not Path(STATE_DB).exists():
        # '/' darf im Auslieferungszustand keine Datenbank anlegen, deshalb hier
        # kein init_db(). Das Ergebnis wird NICHT zwischengespeichert: sobald die
        # Datei wieder da ist, soll der echte Stand ohne Verzoegerung greifen.
        with access_setting_lock:
            return access_setting_last_known
    try:
        stored = read_app_setting(ACCESS_SETTING_KEY, None)
    except sqlite3.Error as exc:
        app.logger.warning("Access control setting could not be read: %s", exc)
        with access_setting_lock:
            return access_setting_last_known
    with access_setting_lock:
        if stored is None:
            # Zeile fehlt ganz: entweder nie etwas eingestellt (dann ist der
            # zuletzt bekannte Stand False und alles bleibt wie bisher) oder die
            # Datenbank wurde frisch angelegt und die Einstellung ist weg. Der
            # Wert wird trotzdem zwischengespeichert -- auf den drei
            # unkonfigurierten Instanzen ist das der Normalfall auf '/'.
            enabled = access_setting_last_known
        else:
            enabled = stored == "1"
            access_setting_last_known = enabled
        access_setting_cache = (time.monotonic(), enabled)
        access_setting_cache_db = STATE_DB
    return enabled


def access_control_enabled() -> bool:
    """Der Schutz ist aktiv, sobald ACCESS_TOKENS gesetzt ist ODER die
    Einstellung access_control_enabled auf '1' steht. Die Einstellung wird nur
    kurz zwischengespeichert (STATE_CACHE_SECONDS), weil gunicorn mit mehreren
    Arbeitsprozessen laeuft: der umschaltende Prozess ist sofort aktuell, die
    uebrigen ziehen spaetestens nach dieser Zeitspanne nach. Diese Verzoegerung
    beim Umschalten ist bewusst in Kauf genommen -- sonst laege auf jedem
    Aufruf von '/' ein blockierender Datenbankzugriff."""
    if ACCESS_TOKENS:
        return True
    return access_setting_enabled()


def access_serializer() -> URLSafeTimedSerializer:
    """Signierer des Zugangs-Cookies. Wird pro Aufruf erzeugt, damit ein
    geaenderter SECRET_KEY sofort greift (und Tests ihn patchen koennen)."""
    return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt=ACCESS_COOKIE_SALT)


def apply_access_cookie(response, token_id: str, source: str):
    """Setzt das signierte Zugangs-Cookie. Es enthaelt nur die Kennung des
    Tokens, nie den Token selbst -- so wirkt ein Widerruf sofort.
    Bewusst OHNE domain: anders als das Zuschauer-Cookie wird es nur hier
    geprueft und darf nicht an die Satelliten-Subdomains wandern."""
    response.set_cookie(
        ACCESS_COOKIE_NAME,
        access_serializer().dumps({"tid": token_id, "src": source}),
        max_age=ACCESS_COOKIE_MAX_AGE,
        httponly=True,
        secure=not APP_DEBUG,
        samesite="Lax",
        path="/",
    )
    return response


def access_cookie_payload() -> dict | None:
    """Liest das Zugangs-Cookie. Fehlend, manipuliert oder zu alt -> None."""
    raw = request.cookies.get(ACCESS_COOKIE_NAME, "").strip()
    if not raw:
        return None
    try:
        data = access_serializer().loads(raw, max_age=ACCESS_COOKIE_MAX_AGE)
    except BadData:
        # BadData ist die Basisklasse aller itsdangerous-Fehler (falsche
        # Signatur, abgelaufener Zeitstempel, kaputter Payload).
        return None
    return data if isinstance(data, dict) else None


def tokens_equal(supplied: str, candidate: str) -> bool:
    """Zeitkonstanter Vergleich ueber Bytes -- compare_digest wirft bei
    Text mit Nicht-ASCII-Zeichen sonst einen TypeError."""
    return secrets.compare_digest(supplied.encode("utf-8"), candidate.encode("utf-8"))


def env_token_fingerprint(token: str) -> str:
    """Kennung eines Tokens aus ACCESS_TOKENS fuer das Cookie. Zu diesen Token
    gibt es keine Datenbankzeile, deshalb ein HMAC mit dem SECRET_KEY: der
    Token selbst landet nie im Cookie, und nach einer Rotation der .env gelten
    die damit ausgestellten Cookies nicht mehr."""
    digest = hmac.new(
        str(app.config["SECRET_KEY"]).encode("utf-8"),
        token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{ACCESS_ENV_SOURCE}:{digest[:32]}"


def access_token_row_active(row, now: float) -> bool:
    """Widerrufene und abgelaufene Token gelten nicht. expires_at 0 = unbegrenzt."""
    if int(row["revoked"] or 0):
        return False
    expires_at = float(row["expires_at"] or 0)
    return not (expires_at > 0 and expires_at <= now)


def has_valid_access_cookie() -> bool:
    """Prueft das Zugangs-Cookie gegen den aktuellen Stand der Token."""
    payload = access_cookie_payload()
    if payload is None:
        return False
    source = str(payload.get("src") or "")
    token_id = str(payload.get("tid") or "")
    if source == ACCESS_ENV_SOURCE:
        # Wird der Token aus der .env entfernt oder ausgetauscht, verfaellt
        # auch das damit ausgestellte Cookie.
        matches = [
            tokens_equal(token_id, env_token_fingerprint(candidate))
            for candidate in ACCESS_TOKENS
        ]
        return any(matches)
    if source != ACCESS_DB_SOURCE or not token_id:
        return False
    if not Path(STATE_DB).exists():
        return False
    try:
        init_db()
        with connect_db() as conn:
            row = conn.execute(
                "SELECT expires_at, revoked FROM access_tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
    except sqlite3.Error as exc:
        app.logger.warning("Access cookie could not be verified: %s", exc)
        return False
    if row is None:
        return False
    return access_token_row_active(row, time.time())


def read_access_token_rows() -> list:
    """Alle Token aus der Datenbank. Fehlt die Datenbank, gibt es keine."""
    if not Path(STATE_DB).exists():
        return []
    try:
        init_db()
        with connect_db() as conn:
            return conn.execute(
                "SELECT id, token, expires_at, revoked FROM access_tokens"
            ).fetchall()
    except sqlite3.Error as exc:
        app.logger.warning("Access tokens could not be read: %s", exc)
        return []


def touch_access_token(token_id: str, now: float) -> None:
    """Schreibt Nutzungszeitpunkt und Zaehler fort. Ein Fehler dabei darf die
    Freischaltung nicht verhindern."""
    try:
        init_db()
        with connect_db() as conn:
            with conn:
                conn.execute(
                    "UPDATE access_tokens SET last_used_at = ?, use_count = use_count + 1 "
                    "WHERE id = ?",
                    (now, token_id),
                )
    except sqlite3.Error as exc:
        app.logger.warning("Access token usage could not be recorded: %s", exc)


def consume_access_token(raw_token: str) -> tuple[str, str, str]:
    """Loest einen Zugangscode ein.

    Rueckgabe: (Kennung, Quelle, Fehlertext). Bei Erfolg ist der Fehlertext
    leer, sonst sind Kennung und Quelle leer. Es werden IMMER alle Kandidaten
    verglichen -- kein frueher Rueckspruch, der ueber die Laufzeit verriete,
    wie weit der Vergleich gekommen ist."""
    supplied = (raw_token or "").strip()
    invalid_message = "Der Zugangscode ist ungültig."
    if not supplied:
        return "", "", invalid_message
    matched_id = ""
    matched_source = ""
    seen_revoked = False
    seen_expired = False
    for candidate in ACCESS_TOKENS:
        if tokens_equal(supplied, candidate):
            matched_id = env_token_fingerprint(candidate)
            matched_source = ACCESS_ENV_SOURCE
    now = time.time()
    for row in read_access_token_rows():
        if not tokens_equal(supplied, str(row["token"])):
            continue
        if int(row["revoked"] or 0):
            seen_revoked = True
            continue
        expires_at = float(row["expires_at"] or 0)
        if expires_at > 0 and expires_at <= now:
            seen_expired = True
            continue
        matched_id = str(row["id"])
        matched_source = ACCESS_DB_SOURCE
    if not matched_source:
        if seen_revoked:
            return "", "", "Dieser Zugangslink wurde widerrufen."
        if seen_expired:
            return "", "", "Dieser Zugangslink ist abgelaufen."
        return "", "", invalid_message
    if matched_source == ACCESS_DB_SOURCE:
        touch_access_token(matched_id, now)
    return matched_id, matched_source, ""


def render_locked_page(access_error: str = "", status_code: int = 403):
    """Sperrseite mit deutscher Meldung. Ruft bewusst NICHT
    apply_viewer_cookie() auf -- ohne stream_viewer-Cookie gibt nginx die
    HLS-Segmente nicht heraus."""
    context = render_page_context(False)
    context["access_error"] = access_error
    context["access_form_action"] = url_for("access_submit")
    response = make_response(render_template("locked.html", **context), status_code)
    # Die Sperrseite darf nie aus einem Cache beantwortet werden -- sonst haengt
    # der Besucher nach der Freischaltung weiter darauf fest.
    response.headers["Cache-Control"] = "no-store"
    return response


def access_grant_response(raw_token: str):
    """Prueft einen Zugangscode und schaltet bei Erfolg frei."""
    if not access_control_enabled():
        # Ist der Schutz aus, gibt es nichts freizuschalten. Ein alter
        # Einladungslink auf einer wieder oeffentlichen Seite darf keine
        # Sperrseite zeigen -- '/access/<token>', POST /access und '?access='
        # verhalten sich damit einheitlich wie GET /access.
        return redirect(url_for("index"))
    token_id, source, error = consume_access_token(raw_token)
    if not source:
        return render_locked_page(error)
    # 302 auf '/': der Token darf nicht in der Adresszeile stehen bleiben,
    # sonst leakt er ueber Referer, Screenshots und Verlauf.
    response = redirect(url_for("index"))
    return apply_access_cookie(response, token_id, source)


@app.get("/access/<token>")
def access_redeem(token):
    """Freischaltung ueber den geheimen Link."""
    return access_grant_response(token)


@app.get("/access")
def access_page():
    """Landeseite des Eingabeformulars. Wer ohnehin schon hineindarf -- oder
    wo gar kein Schutz aktiv ist -- landet direkt auf der Startseite."""
    if not access_control_enabled():
        return redirect(url_for("index"))
    if admin_authenticated() or has_valid_access_cookie():
        return redirect(url_for("index"))
    return render_locked_page("")


@app.post("/access")
def access_submit():
    """Freischaltung ueber das Eingabefeld der Sperrseite."""
    return access_grant_response(request.form.get("token", ""))


def access_invite_url(token: str) -> str:
    """Fertige Einladungs-URL zu einem Token."""
    return f"{request_external_base_url()}/access/{quote(token, safe='')}"


def access_token_record(row, now: float) -> dict[str, object]:
    """Ein Token fuer die Admin-Oberflaeche, inklusive Einladungs-URL."""
    token = str(row["token"])
    expires_at = float(row["expires_at"] or 0)
    revoked = bool(int(row["revoked"] or 0))
    expired = bool(expires_at > 0 and expires_at <= now)
    return {
        "id": str(row["id"]),
        "token": token,
        "label": str(row["label"] or ""),
        "created_at": float(row["created_at"] or 0),
        "expires_at": expires_at,
        "last_used_at": float(row["last_used_at"] or 0),
        "use_count": int(row["use_count"] or 0),
        "revoked": revoked,
        "expired": expired,
        "active": not revoked and not expired,
        "url": access_invite_url(token),
    }


def list_access_tokens() -> list[dict[str, object]]:
    """Alle Token, neueste zuerst."""
    init_db()
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT id, token, label, created_at, expires_at, last_used_at, use_count, revoked "
            "FROM access_tokens ORDER BY created_at DESC, id DESC"
        ).fetchall()
    now = time.time()
    return [access_token_record(row, now) for row in rows]


def access_state_payload() -> dict[str, object]:
    """Vollstaendiger Status fuer die Admin-Oberflaeche. Auch die schreibenden
    Endpunkte geben ihn zurueck, damit das UI keinen zweiten Aufruf braucht.
    'enabled' ist der tatsaechliche Zustand (Einstellung ODER ACCESS_TOKENS),
    'setting_enabled' nur der umschaltbare Teil davon."""
    setting_enabled = access_setting_enabled()
    return {
        "enabled": setting_enabled or bool(ACCESS_TOKENS),
        "setting_enabled": setting_enabled,
        "env_tokens_active": bool(ACCESS_TOKENS),
        "env_token_count": len(ACCESS_TOKENS),
        "tokens": list_access_tokens(),
    }


def parse_access_expiry(value) -> float:
    """Liest 'expires_at' als Unix-Zeit in Sekunden. null, leer oder 0 sowie
    negative Werte bedeuten unbegrenzt gueltig."""
    message = 'Das Feld "expires_at" muss eine Unix-Zeit in Sekunden sein.'
    if value is None:
        return 0.0
    if isinstance(value, bool):
        abort(400, message)
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return 0.0
        try:
            number = float(text)
        except ValueError:
            abort(400, message)
    else:
        abort(400, message)
    # NaN und Unendlich abweisen: beides ist kein gueltiges JSON und wuerde
    # spaeter jede Ablaufpruefung verwirren.
    if number != number or number in (float("inf"), float("-inf")):
        abort(400, message)
    return number if number > 0 else 0.0


def access_api_response(payload: dict[str, object]):
    """Antwort der Admin-Endpunkte. Immer 'no-store': die Nutzlast enthaelt die
    Zugangscodes im Klartext, die haben in keinem Cache etwas verloren."""
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/access")
def access_status():
    require_admin()
    return access_api_response(access_state_payload())


@app.post("/api/access/enabled")
def access_set_enabled():
    require_admin()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or "enabled" not in payload:
        abort(400, 'Es wird ein JSON-Objekt mit dem Feld "enabled" erwartet.')
    value = payload.get("enabled")
    if isinstance(value, bool):
        enabled = value
    elif isinstance(value, int):
        enabled = bool(value)
    elif isinstance(value, str):
        enabled = parse_bool(value)
    else:
        abort(400, 'Das Feld "enabled" muss ein Wahrheitswert sein.')
    # write_app_setting() verwirft dabei den Cache dieses Prozesses; die
    # uebrigen gunicorn-Arbeitsprozesse ziehen innerhalb von
    # STATE_CACHE_SECONDS nach.
    write_app_setting(ACCESS_SETTING_KEY, "1" if enabled else "0")
    return access_api_response(access_state_payload())


@app.post("/api/access/tokens")
def access_create_token():
    require_admin()
    # Nur echtes JSON annehmen: ein einfaches Formular von einer fremden Seite
    # kann diesen Content-Type nicht setzen und laeuft damit ins Leere, statt
    # unbemerkt einen Zugangslink anzulegen (wie POST /api/access/enabled).
    if not request.is_json:
        abort(400, "Es wird ein JSON-Objekt erwartet.")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400, "Es wird ein JSON-Objekt erwartet.")
    label_value = payload.get("label", "")
    if label_value is None:
        label_value = ""
    if not isinstance(label_value, str):
        abort(400, 'Das Feld "label" muss Text sein.')
    label = shorten(label_value, ACCESS_LABEL_MAX_LEN)
    expires_at = parse_access_expiry(payload.get("expires_at"))
    init_db()
    now = time.time()
    token_id = ""
    for _ in range(5):
        candidate_id = str(uuid.uuid4())
        candidate_token = secrets.token_urlsafe(ACCESS_TOKEN_BYTES)
        try:
            with connect_db() as conn:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO access_tokens(
                            id, token, label, created_at, expires_at,
                            last_used_at, use_count, revoked
                        ) VALUES(?, ?, ?, ?, ?, 0, 0, 0)
                        """,
                        (candidate_id, candidate_token, label, now, expires_at),
                    )
        except sqlite3.IntegrityError:
            # Praktisch unmoeglich (UNIQUE auf token) -- trotzdem neu wuerfeln,
            # statt dem Admin einen Fehler zu zeigen.
            continue
        token_id = candidate_id
        break
    if not token_id:
        abort(500, "Der Zugangslink konnte nicht angelegt werden.")
    state = access_state_payload()
    tokens = state["tokens"]
    state["created"] = next(
        (entry for entry in tokens if entry["id"] == token_id),
        None,
    )
    return access_api_response(state)


@app.delete("/api/access/tokens/<token_id>")
def access_revoke_token(token_id):
    require_admin()
    init_db()
    with connect_db() as conn:
        with conn:
            cur = conn.execute(
                "UPDATE access_tokens SET revoked = 1 WHERE id = ?",
                (token_id,),
            )
    if cur.rowcount == 0:
        abort(404, "Unbekannter Zugangslink.")
    state = access_state_payload()
    state["revoked"] = token_id
    return access_api_response(state)


@app.get("/")
def index():
    # Der Zugangsschutz greift VOR der Custom-Startseite: sonst wuerde
    # render_custom_page() die Seite samt Zuschauer-Cookie ausliefern, bevor
    # die Sperre wirkt. Ist der Schutz aus, wird hier nichts weiter geprueft --
    # die Seite verhaelt sich dann exakt wie bisher. Ohne vorhandene state.db
    # wird auch keine angelegt, und dank des Caches in access_setting_enabled()
    # kostet die Abfrage nicht jeden Aufruf einen Datenbankzugriff.
    if access_control_enabled():
        # Zuerst pruefen, wer ohnehin schon hineindarf: ein '?access=' aus dem
        # Verlauf oder aus einem alten Link darf einen berechtigten Gast oder
        # den angemeldeten Admin nicht mitten in der Uebertragung aussperren.
        already_allowed = admin_authenticated() or has_valid_access_cookie()
        supplied_token = request.args.get("access", "").strip()
        if supplied_token and not already_allowed:
            return access_grant_response(supplied_token)
        if not already_allowed:
            return render_locked_page("")
    # Die Custom-Startseite ersetzt index.html nur, wenn sie aktiviert und
    # lesbar ist. Jeder Fehler faellt still auf die Standardseite zurueck --
    # eine kaputte Custom-Datei darf die Startseite nie unbrauchbar machen.
    # /admin ist davon ohnehin nicht betroffen, es rendert immer admin.html.
    custom_html = active_custom_html()
    if custom_html is not None:
        try:
            return render_custom_page(False, custom_html)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            app.logger.warning("Custom start page could not be rendered: %s", exc)
    return render_index(False)


@app.route("/admin", methods=["GET", "POST"])
def admin_index():
    if request.method == "POST":
        if not ADMIN_TOKEN:
            abort(503, "Admin token is not configured")
        submitted = request.form.get("token", "").strip()
        if submitted and secrets.compare_digest(submitted, ADMIN_TOKEN):
            session["admin_authenticated"] = True
            return redirect(url_for("admin_index"))
        return render_admin_login("Ungültiger Admin-Token.", 403)
    if not admin_authenticated():
        return render_admin_login("", 200)
    return render_admin()


@app.post("/admin/logout")
def admin_logout():
    session.pop("admin_authenticated", None)
    return redirect(url_for("admin_index"))


def render_admin():
    context = render_page_context(True)
    context["page_title"] = f"{context['page_title']} Admin"
    # Encoder config: Server = the app URL with the auth key as a query string,
    # Stream Key = the stream name ("live").
    rtmp_server = f"rtmp://{STREAMING_HOST}:{RTMP_PORT}/{RTMP_APP}" if STREAMING_HOST else ""
    context["rtmp_url"] = (
        f"{rtmp_server}?key={STREAM_KEY}" if rtmp_server and STREAM_KEY else rtmp_server
    )
    context["rtmp_stream_key"] = STREAM_NAME
    response = make_response(
        render_template(
            "admin.html",
            **context,
        )
    )
    return apply_viewer_cookie(response)


# ---------------------------------------------------------------------------
# Custom-Startseite
#
# Der Admin kann eine eigene custom.html (plus custom.css/custom.js) hinterlegen.
# Die Datei wird NICHT von Jinja gerendert, sondern nur per literaler
# String-Ersetzung (str.replace) mit fertigen HTML-Bloecken befuellt. Damit ist
# Server Side Template Injection ausgeschlossen, auch wenn das Custom-HTML
# Jinja-aehnliche Konstrukte enthaelt.
# ---------------------------------------------------------------------------


def custom_asset_path(kind: str) -> Path:
    """Pfad zur Custom-Datei fuer <kind>. <kind> dient nur als Schluessel der
    Whitelist CUSTOM_ASSET_FILES und wird nie in einen Pfad interpoliert."""
    filename = CUSTOM_ASSET_FILES.get(kind)
    if filename is None:
        raise ValueError(f"unknown custom asset kind: {kind}")
    return CUSTOM_ASSETS_DIR / filename


def custom_config_path() -> Path:
    """Pfad der config.json mit dem Aktiv-Schalter."""
    return CUSTOM_ASSETS_DIR / CUSTOM_CONFIG_FILENAME


def load_custom_config() -> dict[str, object]:
    """Liest config.json. Fehlt oder bricht die Datei, gilt die Custom-Seite
    als deaktiviert -- die Standardseite bleibt so immer erreichbar."""
    try:
        with open(custom_config_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"enabled": False}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        app.logger.warning("Unable to read custom config %s: %s", custom_config_path(), exc)
        return {"enabled": False}
    if not isinstance(data, dict):
        return {"enabled": False}
    return {"enabled": bool(data.get("enabled", False))}


def save_custom_config(config: dict[str, object]) -> dict[str, object]:
    """Schreibt config.json atomar (tmp-Datei + os.replace)."""
    payload = {"enabled": bool(config.get("enabled", False))}
    target = custom_config_path()
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, target)
    except OSError as exc:
        abort(500, f"Konfiguration konnte nicht gespeichert werden: {exc}")
    return payload


def read_custom_asset_text(kind: str) -> str:
    """Liest eine Custom-Datei als UTF-8-Text. Fehler werden bewusst an den
    Aufrufer durchgereicht, damit index() sauber zurueckfallen kann."""
    return custom_asset_path(kind).read_text(encoding="utf-8")


def write_custom_asset(kind: str, text: str) -> None:
    """Schreibt eine Custom-Datei atomar (tmp-Datei + os.replace)."""
    target = custom_asset_path(kind)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except OSError as exc:
        abort(500, f"Datei konnte nicht gespeichert werden: {exc}")


def delete_custom_asset(kind: str) -> bool:
    """Loescht eine Custom-Datei. True, wenn wirklich etwas geloescht wurde."""
    target = custom_asset_path(kind)
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        abort(500, f"Datei konnte nicht gelöscht werden: {exc}")
    return True


def missing_required_placeholders(html: str) -> list[str]:
    """Liefert die Pflicht-Platzhalter, die im Custom-HTML fehlen."""
    return [
        f"{{{{{name}}}}}"
        for name in CUSTOM_REQUIRED_PLACEHOLDERS
        if f"{{{{{name}}}}}" not in html
    ]


def duplicate_required_placeholders(html: str) -> list[tuple[str, int]]:
    """Liefert die Pflicht-Platzhalter, die mehr als einmal im Custom-HTML
    stehen, samt Fundzahl. Jeder Platzhalter wird an allen Fundstellen ersetzt;
    doppelte Bloecke bedeuten doppelte Element-IDs bzw. doppelt geladene
    Skripte und damit eine kaputte Seite."""
    duplicates: list[tuple[str, int]] = []
    for name in CUSTOM_REQUIRED_PLACEHOLDERS:
        placeholder = f"{{{{{name}}}}}"
        count = html.count(placeholder)
        if count > 1:
            duplicates.append((placeholder, count))
    return duplicates


def custom_asset_status() -> dict[str, object]:
    """Status der Custom-Dateien: Groesse, mtime, enabled und Warnungen."""
    files: dict[str, object] = {}
    for kind, filename in CUSTOM_ASSET_FILES.items():
        entry: dict[str, object] = {
            "name": filename,
            "exists": False,
            "size": 0,
            "mtime": 0.0,
            "mtime_text": "",
        }
        try:
            info = custom_asset_path(kind).stat()
        except OSError:
            pass
        else:
            entry["exists"] = True
            entry["size"] = info.st_size
            entry["mtime"] = info.st_mtime
            entry["mtime_text"] = time.strftime(
                "%d.%m.%Y %H:%M", time.localtime(info.st_mtime)
            )
        files[kind] = entry

    enabled = bool(load_custom_config().get("enabled"))
    warnings: list[str] = []
    html_text: str | None = None
    if files["html"]["exists"]:
        try:
            html_text = read_custom_asset_text("html")
        except UnicodeDecodeError:
            warnings.append(
                "custom.html ist nicht UTF-8-kodiert und kann nicht ausgeliefert werden."
            )
        except OSError as exc:
            warnings.append(f"custom.html konnte nicht gelesen werden: {exc}")

    if html_text is not None and not html_text.strip():
        # Leere Datei = kein Inhalt zum Ausliefern. '/' faellt still auf die
        # Standardseite zurueck, deshalb ist auch "active" unten false.
        warnings.append(
            "custom.html ist leer. Es wird weiterhin die Standardseite ausgeliefert."
        )
    elif html_text is not None:
        for placeholder in missing_required_placeholders(html_text):
            warnings.append(
                f"Pflicht-Platzhalter {placeholder} fehlt -- der Player funktioniert "
                "ohne ihn nicht vollständig."
            )
        for placeholder, count in duplicate_required_placeholders(html_text):
            warnings.append(
                f"Pflicht-Platzhalter {placeholder} steht {count}-mal in custom.html. "
                "Er wird an jeder Fundstelle eingesetzt, das erzeugt doppelte "
                "Element-IDs bzw. doppelt geladene Skripte -- bitte nur einmal "
                "verwenden."
            )
        if "data-admin" in html_text:
            warnings.append(
                'custom.html enthält "data-admin". Im Admin-Modus startet der '
                "Player nicht -- bitte entfernen."
            )
    elif enabled and not files["html"]["exists"]:
        warnings.append(
            "Die Custom-Seite ist aktiviert, aber es ist keine custom.html hinterlegt. "
            "Es wird weiterhin die Standardseite ausgeliefert."
        )

    return {
        "enabled": enabled,
        # "active" muss exakt dem entsprechen, was '/' tatsaechlich ausliefert
        # (siehe custom_page_active): ohne lesbaren, nicht leeren Inhalt bleibt
        # es bei der Standardseite.
        "active": bool(enabled and html_text is not None and html_text.strip()),
        "directory": str(CUSTOM_ASSETS_DIR),
        "max_bytes": CUSTOM_MAX_UPLOAD_BYTES,
        "placeholders": [f"{{{{{name}}}}}" for name in CUSTOM_PLACEHOLDER_NAMES],
        "required_placeholders": [
            f"{{{{{name}}}}}" for name in CUSTOM_REQUIRED_PLACEHOLDERS
        ],
        "files": files,
        "warnings": warnings,
    }


def active_custom_html() -> str | None:
    """Liefert den Inhalt der Custom-Startseite, wenn sie ausgeliefert werden
    soll -- sonst None. Aktivierungspruefung und Lesen stecken bewusst in einer
    Funktion, damit die Datei pro Anfrage nur einmal gelesen wird."""
    if not load_custom_config().get("enabled"):
        return None
    try:
        source = read_custom_asset_text("html")
    except (OSError, UnicodeDecodeError):
        return None
    return source if source.strip() else None


def custom_page_active() -> bool:
    """True, wenn die oeffentliche Startseite die Custom-Seite ausliefern soll.
    Eine fehlende, unlesbare oder inhaltlich leere custom.html gilt als nicht
    hinterlegt -- sonst wuerde '/' eine weisse Seite mit HTTP 200 ausliefern,
    statt wie zugesagt still auf index.html zurueckzufallen."""
    return active_custom_html() is not None


def build_custom_placeholders(context: dict[str, object]) -> dict[str, str]:
    """Baut alle Platzhalterwerte aus demselben Kontext wie die Standardseite,
    damit Custom- und index.html-Variante identisch versorgt sind."""
    hls_url = str(context.get("hls_url") or "")
    audio_hls_url = str(context.get("audio_hls_url") or "")
    audio_only = bool(context.get("audio_only"))
    debug_enabled = bool(context.get("debug_enabled"))
    has_audio = bool(audio_hls_url or audio_only)
    show_audio_toggle = bool(audio_hls_url and not audio_only)
    schedule_base_url = str(context.get("schedule_base_url") or "")
    schedule_name = str(context.get("schedule_name") or "")
    site_theme = str(context.get("site_theme") or "")
    site_title = str(context.get("site_title") or "")
    site_subtitle = str(context.get("site_subtitle") or "")
    page_title = str(context.get("page_title") or "")
    logo_url = str(context.get("logo_url") or "")
    logo_alt = str(context.get("logo_alt") or "")
    og_image_url = str(context.get("og_image_url") or "")
    og_url = str(context.get("og_url") or "")
    favicon_url = str(context.get("favicon_url") or "")
    favicon_type = str(context.get("favicon_type") or "")

    # --- {{HTML_ATTRS}} ---------------------------------------------------
    # Exakt die Attribute, die index.html ans <html>-Tag schreibt: data-theme
    # waehlt das Programm (app.js liest es aus), data-palette die Farbpalette
    # aus theme.css (:root[data-palette="..."]). Ohne diesen Platzhalter ginge
    # eine konfigurierte Palette auf der Custom-Seite still verloren.
    html_attr_parts: list[str] = []
    if schedule_name:
        html_attr_parts.append(f'data-theme="{escape_html(schedule_name, quote=True)}"')
    if site_theme and site_theme != "default":
        html_attr_parts.append(f'data-palette="{escape_html(site_theme, quote=True)}"')
    html_attrs = " ".join(html_attr_parts)

    # --- {{STREAM_BODY_ATTRS}} -------------------------------------------
    # Exakt die Attribute aus index.html, zusaetzlich data-schedule-url (macht
    # das Programm unabhaengig vom <html data-theme>). data-admin wird bewusst
    # NIE gesetzt: im Admin-Modus startet der Player nicht.
    attrs: list[str] = []
    if not audio_only:
        attrs.append(f'data-hls-url="{escape_html(hls_url, quote=True)}"')
    if audio_hls_url:
        attrs.append(f'data-audio-hls-url="{escape_html(audio_hls_url, quote=True)}"')
    attrs.append(f'data-audio-only="{"1" if audio_only else "0"}"')
    attrs.append(
        'data-local-node-name="'
        f'{escape_html(str(context.get("local_satellite_name") or ""), quote=True)}"'
    )
    attrs.append(f'data-status-url="{escape_html(url_for("status"), quote=True)}"')
    attrs.append(
        f'data-audio-status-url="{escape_html(url_for("audio_status"), quote=True)}"'
    )
    attrs.append(
        f'data-client-log-url="{escape_html(url_for("client_log"), quote=True)}"'
    )
    attrs.append(f'data-debug="{"1" if debug_enabled else "0"}"')
    if schedule_base_url:
        attrs.append(
            f'data-schedule-base-url="{escape_html(schedule_base_url, quote=True)}"'
        )
        schedule_url = f'{schedule_base_url.rstrip("/")}/schedule-{schedule_name}.json'
        attrs.append(f'data-schedule-url="{escape_html(schedule_url, quote=True)}"')
    attrs.append(
        f'data-scaleway-enabled="{"1" if context.get("scaleway_enabled") else "0"}"'
    )
    attrs.append(
        'data-scaleway-default-zone="'
        f'{escape_html(str(context.get("scaleway_default_zone") or ""), quote=True)}"'
    )
    attrs.append(
        'data-scaleway-default-type="'
        f'{escape_html(str(context.get("scaleway_default_type") or ""), quote=True)}"'
    )
    attrs.append(
        'data-scaleway-server-limit="'
        f'{escape_html(str(context.get("scaleway_server_limit") or ""), quote=True)}"'
    )
    body_attrs = " ".join(attrs)

    # --- {{BASE_CSS}} / {{STREAM_HEAD}} ----------------------------------
    base_css = "\n".join(
        [
            '<link rel="stylesheet" href="'
            f'{escape_html(url_for("static", filename="css/style.css"), quote=True)}" />',
            '<link rel="stylesheet" href="'
            f'{escape_html(url_for("static", filename="css/theme.css"), quote=True)}" />',
        ]
    )
    head_parts = [
        '<meta charset="utf-8" />',
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />',
        '<meta name="color-scheme" content="light dark" />',
        '<meta property="og:type" content="website" />',
        f'<meta property="og:title" content="{escape_html(page_title, quote=True)}" />',
    ]
    if site_subtitle:
        head_parts.append(
            f'<meta property="og:description" content="{escape_html(site_subtitle, quote=True)}" />'
        )
    if og_url:
        head_parts.append(
            f'<meta property="og:url" content="{escape_html(og_url, quote=True)}" />'
        )
    if og_image_url:
        head_parts.append(
            f'<meta property="og:image" content="{escape_html(og_image_url, quote=True)}" />'
        )
        head_parts.append('<meta name="twitter:card" content="summary_large_image" />')
        head_parts.append(
            f'<meta name="twitter:image" content="{escape_html(og_image_url, quote=True)}" />'
        )
    head_parts.append('<link rel="preconnect" href="https://fonts.googleapis.com" />')
    head_parts.append('<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />')
    head_parts.append(
        '<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;500;600;700'
        '&amp;family=Crimson+Text:ital@0;1&amp;display=swap" rel="stylesheet" />'
    )
    head_parts.append(base_css)
    head_parts.append(
        f'<link rel="icon" href="{escape_html(favicon_url, quote=True)}" '
        f'type="{escape_html(favicon_type, quote=True)}" />'
    )
    head_parts.append(
        '<link rel="stylesheet" href="'
        f'{escape_html(url_for("custom_style"), quote=True)}" />'
    )
    stream_head = "\n".join(head_parts)

    # --- {{STREAM_PLAYER}} -----------------------------------------------
    # 1:1 der Player-Block aus index.html. #offline muss Kind von #player
    # bleiben, sonst liegt das Overlay nicht ueber dem Video.
    player_parts = ['<div class="player-wrapper" id="player">']
    if not audio_only:
        player_parts.append('  <div class="video-container">')
        player_parts.append(
            '    <video id="video" controls autoplay muted playsinline class="video-player"></video>'
        )
        player_parts.append("  </div>")
    if has_audio:
        player_parts.append('  <audio id="audio" playsinline preload="none"></audio>')
    player_parts.extend(
        [
            '  <div id="offline" class="offline-overlay hidden">',
            '    <div class="offline-box">',
            '      <svg class="offline-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor">',
            '        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" '
            'd="M12 8v4m0 4v.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />',
            "      </svg>",
            '      <h2 id="offline-title">Stream offline</h2>',
            '      <p id="offline-sub"></p>',
            "    </div>",
            "  </div>",
        ]
    )
    if has_audio:
        eq_bars = "".join("<span></span>" for _ in range(20))
        player_parts.extend(
            [
                '  <div id="audio-controls" class="audio-controls hidden" aria-live="polite">',
                '    <button type="button" id="audio-toggle" class="audio-btn" aria-label="Audio pausieren">',
                '      <span class="audio-orbit audio-orbit--outer" aria-hidden="true"></span>',
                '      <span class="audio-toggle-content">',
                '        <svg viewBox="0 0 24 24" aria-hidden="true" class="audio-toggle-icon">',
                '          <path d="M6 5h4v14H6zm8 0h4v14h-4z"/>',
                "        </svg>",
                '        <span class="audio-label">Audio starten</span>',
                "      </span>",
                "    </button>",
                '    <div class="audio-visualizer">',
                f'      <div class="audio-eq" aria-hidden="true">{eq_bars}</div>',
                "    </div>",
                "  </div>",
            ]
        )
    # Der Unmute-Button muss der erste <button> in #unmute sein
    # (app.js bindet per querySelector("button")).
    player_parts.extend(
        [
            '  <div id="unmute" class="unmute-overlay hidden">',
            '    <button type="button" class="unmute-btn" aria-label="Ton aktivieren">',
            '      <svg viewBox="0 0 24 24" fill="currentColor">',
            '        <path d="M4 9v6h4l5 4V5L8 9H4zm11.5 3a4.5 4.5 0 0 0-2.25-3.9v7.8A4.5 4.5 0 0 0 15.5 12zm0-7a9.5 9.5 0 0 1 0 14v-2a7.5 7.5 0 0 0 0-10V5z"/>',
            "      </svg>",
            "      <span>Ton aktivieren</span>",
            "    </button>",
            "  </div>",
            "</div>",
        ]
    )
    stream_player = "\n".join(player_parts)

    # --- {{STREAM_STATUS}} -----------------------------------------------
    # Muss ausserhalb von #player stehen: bei Mehrfach-Tabs ersetzt app.js den
    # kompletten #player-Teilbaum und wuerde Status/Zaehler mitreissen.
    status_parts = [
        '<div class="player-controls">',
        '  <div class="control-left">',
        '    <div id="status" class="status-badge status-offline">● Offline</div>',
        '    <span class="viewer-count">',
        '      <span id="clients">👥 0 Online</span>',
        "    </span>",
        f'    <span id="node-name" class="node-name-tag">'
        f'{escape_html(str(context.get("local_satellite_name") or ""))}</span>',
        "  </div>",
        '  <div class="control-right">',
    ]
    if show_audio_toggle:
        # Reihenfolge input -> .toggle-box -> .toggle-label ist Pflicht,
        # style.css selektiert ueber Geschwister-Kombinatoren.
        status_parts.extend(
            [
                '    <label class="control-toggle">',
                '      <input type="checkbox" id="audio-only" />',
                '      <span class="toggle-box"></span>',
                '      <span class="toggle-label">nur Audio</span>',
                "    </label>",
            ]
        )
    status_parts.extend(
        [
            "  </div>",
            "</div>",
            '<div id="debug-panel" class="debug-panel hidden" aria-live="polite"></div>',
        ]
    )
    stream_status = "\n".join(status_parts)

    # --- {{STREAM_SCHEDULE}} ---------------------------------------------
    stream_schedule = ""
    if context.get("show_schedule"):
        stream_schedule = "\n".join(
            [
                '<div id="schedule-card" class="info-card card-secondary hidden">',
                '  <div class="card-header">',
                '    <h2 class="card-title">',
                '      <svg class="card-icon-inline" viewBox="0 0 24 24" fill="none" stroke="currentColor">',
                '        <rect x="3" y="4" width="18" height="18" rx="2" ry="2"></rect>',
                '        <line x1="16" y1="2" x2="16" y2="6"></line>',
                '        <line x1="8" y1="2" x2="8" y2="6"></line>',
                '        <line x1="3" y1="10" x2="21" y2="10"></line>',
                "      </svg>",
                "      Gottesdienste",
                "    </h2>",
                "  </div>",
                '  <div id="schedule" class="schedule-list"></div>',
                '  <p id="schedule-empty" class="schedule-empty" hidden>Derzeit keine Termine veröffentlicht.</p>',
                '  <p class="card-footnote">Änderungen vorbehalten</p>',
                "</div>",
            ]
        )

    # --- {{STREAM_SCRIPTS}} ----------------------------------------------
    # Reihenfolge ist Pflicht: hls.js klassisch, danach app.js und custom.js
    # jeweils mit defer, damit custom.js erst nach app.js laeuft.
    stream_scripts = "\n".join(
        [
            '<script src="https://cdn.jsdelivr.net/npm/hls.js@latest/dist/hls.min.js"></script>',
            '<script src="'
            f'{escape_html(url_for("static", filename="js/app.js"), quote=True)}" defer></script>',
            f'<script src="{escape_html(url_for("custom_script"), quote=True)}" defer></script>',
        ]
    )

    return {
        "HTML_ATTRS": html_attrs,
        "STREAM_BODY_ATTRS": body_attrs,
        "STREAM_HEAD": stream_head,
        "STREAM_PLAYER": stream_player,
        "STREAM_SCRIPTS": stream_scripts,
        "STREAM_STATUS": stream_status,
        "STREAM_SCHEDULE": stream_schedule,
        "BASE_CSS": base_css,
        "SITE_TITLE": escape_html(site_title),
        "SITE_SUBTITLE": escape_html(site_subtitle),
        "PAGE_TITLE": escape_html(page_title),
        "LOGO_URL": escape_html(logo_url, quote=True),
        "LOGO_ALT": escape_html(logo_alt, quote=True),
        "FOOTER_TEXT": escape_html(str(context.get("footer_text") or "")),
        "FOOTER_URL": escape_html(str(context.get("footer_url") or ""), quote=True),
        "FOOTER_TAGLINE": escape_html(str(context.get("footer_tagline") or "")),
    }


def render_custom_page(debug_enabled: bool, source: str | None = None):
    """Rendert die Custom-Startseite. Die Platzhalter werden LITERAL ersetzt --
    bewusst kein render_template_string(), damit aus dem Custom-HTML keine
    Template-Injection werden kann. 'source' erspart ein zweites Lesen, wenn
    der Aufrufer den Inhalt schon hat (siehe active_custom_html)."""
    if source is None:
        source = read_custom_asset_text("html")
    if not source.strip():
        # Eine leere custom.html darf nie als Seite ausgeliefert werden; der
        # Aufrufer faengt den ValueError und nimmt die Standardseite.
        raise ValueError("custom.html ist leer")
    placeholders = build_custom_placeholders(render_page_context(debug_enabled))
    # Ein einziger Durchlauf ueber die Quelle (siehe _CUSTOM_PLACEHOLDER_RE):
    # nacheinander ausgefuehrte Ersetzungen wuerden bereits eingesetzte Bloecke
    # erneut durchsuchen und damit anfragegesteuerten Inhalt -- z.B. die aus
    # X-Forwarded-Host abgeleitete og:url in {{STREAM_HEAD}} -- selbst wieder
    # als Platzhalter interpretieren. Das Lambda liefert den Ersatztext
    # woertlich; Backslashes und \1-Gruppenreferenzen darin bleiben so wirkungslos.
    source = _CUSTOM_PLACEHOLDER_RE.sub(
        lambda match: placeholders[match.group(1)], source
    )
    response = make_response(source)
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    return apply_viewer_cookie(response)


def require_custom_kind(kind: str) -> str:
    """Prueft <kind> gegen die Whitelist, bevor daraus ein Pfad wird."""
    if kind not in CUSTOM_ASSET_FILES:
        abort(404, "Unbekannter Dateityp.")
    return kind


def read_custom_upload_text() -> str:
    """Liest den Upload-Body als UTF-8-Text. Akzeptiert sowohl einen rohen
    Textbody als auch {"content": "..."} als JSON."""
    limit = CUSTOM_MAX_UPLOAD_BYTES
    if request.content_length is not None and request.content_length > limit:
        abort(413, f"Die Datei ist zu groß (Maximum {limit} Bytes).")
    raw = request.get_data(cache=False)
    if len(raw) > limit:
        abort(413, f"Die Datei ist zu groß (Maximum {limit} Bytes).")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        abort(400, "Die Datei muss UTF-8-kodiert sein.")
    if (request.mimetype or "").lower() == "application/json":
        try:
            payload = json.loads(text) if text.strip() else None
        except json.JSONDecodeError:
            abort(400, "Ungültiger JSON-Body.")
        if not isinstance(payload, dict) or "content" not in payload:
            abort(400, 'Es wird ein JSON-Objekt mit dem Feld "content" erwartet.')
        content = payload.get("content")
        if not isinstance(content, str):
            abort(400, 'Das Feld "content" muss Text sein.')
        text = content
        if len(text.encode("utf-8")) > limit:
            abort(413, f"Die Datei ist zu groß (Maximum {limit} Bytes).")
    return text


def list_custom_examples() -> list[dict[str, object]]:
    """Listet die mitgelieferten Beispieldateien (nicht rekursiv). Die Namen
    stammen aus dem Verzeichnis selbst und dienen als Whitelist."""
    entries: list[dict[str, object]] = []
    try:
        candidates = sorted(CUSTOM_EXAMPLES_DIR.iterdir())
    except FileNotFoundError:
        # Ohne mitgeliefertes Beispielverzeichnis gibt es schlicht nichts zu tun.
        return entries
    except OSError as exc:
        app.logger.warning("Unable to list custom examples %s: %s", CUSTOM_EXAMPLES_DIR, exc)
        return entries
    for path in candidates:
        if not path.is_file():
            continue
        if path.suffix.lower() not in CUSTOM_EXAMPLE_SUFFIXES:
            continue
        if not CUSTOM_EXAMPLE_NAME_RE.match(path.name):
            continue
        try:
            info = path.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": path.name,
                "size": info.st_size,
                "mtime": info.st_mtime,
                "url": url_for("custom_example_download", name=path.name),
            }
        )
    return entries


def custom_example_path(name: str) -> Path | None:
    """Loest einen Beispielnamen auf. Nur exakte Treffer aus der Verzeichnis-
    Whitelist sind erlaubt -- Path-Traversal ist damit ausgeschlossen."""
    allowed = {str(entry["name"]) for entry in list_custom_examples()}
    if name not in allowed:
        return None
    return CUSTOM_EXAMPLES_DIR / name


@app.get("/api/custom")
def custom_status():
    require_admin()
    return jsonify(custom_asset_status())


@app.get("/api/custom/<kind>")
def custom_load(kind):
    require_admin()
    require_custom_kind(kind)
    try:
        content = read_custom_asset_text(kind)
    except FileNotFoundError:
        abort(404, "Die Datei ist nicht hinterlegt.")
    except UnicodeDecodeError:
        abort(400, "Die Datei ist nicht UTF-8-kodiert.")
    except OSError as exc:
        abort(500, f"Datei konnte nicht gelesen werden: {exc}")
    # Bewusst als text/plain: der Inhalt landet im Editor und soll vom Browser
    # nie als HTML/JS dieser Origin ausgefuehrt werden.
    return Response(
        content,
        content_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.put("/api/custom/<kind>")
def custom_save(kind):
    require_admin()
    require_custom_kind(kind)
    text = read_custom_upload_text()
    # Ein leerer Body wuerde die Datei auf 0 Bytes kuerzen: die Datei waere dann
    # scheinbar hinterlegt, aber wirkungslos. Loeschen ist dafuer der richtige
    # Weg (DELETE), deshalb hier ein harter Fehler statt eines stillen Truncate.
    if not text.strip():
        abort(400, "Der Inhalt ist leer. Zum Entfernen bitte die Datei löschen.")
    write_custom_asset(kind, text)
    return jsonify(custom_asset_status())


@app.delete("/api/custom/<kind>")
def custom_delete(kind):
    require_admin()
    require_custom_kind(kind)
    removed = delete_custom_asset(kind)
    payload = custom_asset_status()
    payload["removed"] = removed
    return jsonify(payload)


@app.post("/api/custom/enabled")
def custom_set_enabled():
    require_admin()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or "enabled" not in payload:
        abort(400, 'Es wird ein JSON-Objekt mit dem Feld "enabled" erwartet.')
    value = payload.get("enabled")
    if isinstance(value, bool):
        enabled = value
    elif isinstance(value, int):
        enabled = bool(value)
    elif isinstance(value, str):
        enabled = parse_bool(value)
    else:
        abort(400, 'Das Feld "enabled" muss ein Wahrheitswert sein.')
    save_custom_config({"enabled": enabled})
    return jsonify(custom_asset_status())


@app.get("/api/custom/examples")
def custom_example_list():
    require_admin()
    return jsonify({"examples": list_custom_examples()})


@app.get("/api/custom/examples.zip")
def custom_examples_zip():
    require_admin()
    entries = list_custom_examples()
    if not entries:
        abort(404, "Es sind keine Beispieldateien vorhanden.")
    buffer = io.BytesIO()
    try:
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for entry in entries:
                name = str(entry["name"])
                archive.writestr(name, (CUSTOM_EXAMPLES_DIR / name).read_bytes())
    except OSError as exc:
        abort(500, f"Beispieldateien konnten nicht gelesen werden: {exc}")
    return Response(
        buffer.getvalue(),
        mimetype="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="custom-examples.zip"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/custom/examples/<name>")
def custom_example_download(name):
    require_admin()
    path = custom_example_path(name)
    if path is None:
        abort(404, "Unbekannte Beispieldatei.")
    try:
        data = path.read_bytes()
    except OSError as exc:
        abort(500, f"Beispieldatei konnte nicht gelesen werden: {exc}")
    return Response(
        data,
        # content_type statt mimetype: sonst haengt Werkzeug an text/* ein
        # zweites "; charset=utf-8" an.
        content_type=CUSTOM_EXAMPLE_MIMETYPES.get(
            path.suffix.lower(), "text/plain; charset=utf-8"
        ),
        headers={
            "Content-Disposition": f'attachment; filename="{path.name}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/admin/custom/preview")
def custom_preview():
    require_admin()
    # Die Vorschau ignoriert den Aktiv-Schalter, liefert sonst aber exakt
    # dieselbe Seite wie '/' (insbesondere ohne data-admin).
    try:
        return render_custom_page(False)
    except FileNotFoundError:
        abort(404, "Es ist keine custom.html hinterlegt.")
    except UnicodeDecodeError:
        abort(400, "custom.html ist nicht UTF-8-kodiert.")
    except ValueError:
        # UnicodeDecodeError ist selbst ein ValueError und wird oben schon
        # abgefangen -- hier bleibt der Fall "Datei ohne Inhalt".
        abort(400, "custom.html ist leer.")
    except OSError as exc:
        abort(500, f"custom.html konnte nicht gelesen werden: {exc}")


def custom_public_asset_response(kind: str, content_type: str):
    """Liefert custom.css/custom.js oeffentlich aus. Fehlt die Datei, wird ein
    leerer Body mit 200 zurueckgegeben, damit die Seite keine 404-Fehler wirft.
    Bei aktivem Zugangsschutz gelten dieselben Regeln wie fuer '/': nginx sperrt
    den Direktabruf unter /data/custom/, also darf Flask dieselben Bytes hier
    nicht an Unbefugte durchreichen."""
    if access_control_enabled() and not (admin_authenticated() or has_valid_access_cookie()):
        abort(403, "Diese Übertragung ist privat.")
    try:
        body = read_custom_asset_text(kind)
    except (OSError, UnicodeDecodeError):
        body = ""
    # content_type statt mimetype: sonst haengt Werkzeug an text/* ein zweites
    # "; charset=utf-8" an.
    return Response(body, content_type=content_type, headers={"Cache-Control": "no-cache"})


@app.get("/custom/style.css")
def custom_style():
    return custom_public_asset_response("css", "text/css; charset=utf-8")


@app.get("/custom/script.js")
def custom_script():
    return custom_public_asset_response("js", "application/javascript; charset=utf-8")


def is_live() -> bool:
    hls_path = Path(HLS_DIR) / f"{STREAM_NAME}.m3u8"
    if not hls_path.exists():
        return False
    age = time.time() - hls_path.stat().st_mtime
    return age <= HLS_STALE_SECONDS


def is_audio_live() -> bool:
    if AUDIO_HLS_URL:
        return True
    if not AUDIO_STREAM_NAME:
        return False
    hls_path = Path(HLS_DIR) / f"{AUDIO_STREAM_NAME}.m3u8"
    if not hls_path.exists():
        return False
    age = time.time() - hls_path.stat().st_mtime
    return age <= HLS_STALE_SECONDS


def is_private_addr(addr: str) -> bool:
    if not addr:
        return False
    candidate = normalize_ip_address(addr)
    if not candidate:
        return False
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def shorten(value, max_len: int = 240):
    if value is None:
        return None
    text = str(value).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def normalize_ip_address(addr: str) -> str:
    candidate = str(addr or "").strip()
    if not candidate:
        return ""
    if candidate.startswith("["):
        end = candidate.find("]")
        if end != -1:
            candidate = candidate[1:end]
    try:
        return ipaddress.ip_address(candidate).compressed
    except ValueError:
        pass
    if candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0].strip()
    try:
        return ipaddress.ip_address(candidate).compressed
    except ValueError:
        return ""


def observed_request_ip() -> str:
    candidates = []
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        candidates.extend(part.strip() for part in forwarded.split(","))
    if request.remote_addr:
        candidates.append(request.remote_addr)
    normalized = [normalize_ip_address(candidate) for candidate in candidates]
    normalized = [candidate for candidate in normalized if candidate]
    for candidate in normalized:
        if not is_private_addr(candidate):
            return candidate
    return normalized[0] if normalized else ""


def shell_quote(value: str) -> str:
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def request_external_base_url() -> str:
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme).split(",", 1)[0].strip()
    host = request.headers.get("X-Forwarded-Host", request.host).split(",", 1)[0].strip()
    return f"{scheme or request.scheme}://{host or request.host}".rstrip("/")


def require_http_url(value: str, field_name: str, allow_path: bool) -> str:
    parsed = urlparse((value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        abort(400, f"Invalid {field_name}")
    if parsed.query or parsed.fragment:
        abort(400, f"Invalid {field_name}")
    path = parsed.path.rstrip("/")
    if not allow_path and path:
        abort(400, f"Invalid {field_name}")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


scaleway = ScalewayManager(
    config=ScalewayConfig.from_env(
        streaming_host=STREAMING_HOST,
        public_origin_url=PUBLIC_ORIGIN_URL,
        satellite_api_key=SATELLITE_API_KEY,
        satellite_bootstrap_token=SATELLITE_BOOTSTRAP_TOKEN,
        state_db_path=STATE_DB,
    ),
    connect_db=connect_db,
    init_db=init_db,
    shorten=shorten,
    normalize_ip_address=normalize_ip_address,
    request_external_base_url=request_external_base_url,
)


def normalize_satellite_public_url(value: str) -> str:
    normalized = try_normalize_satellite_public_url(value)
    if normalized:
        return normalized
    abort(400, "public_url must point to the satellite /hls base")


def try_normalize_satellite_public_url(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    if parsed.query or parsed.fragment:
        return ""
    path = parsed.path.rstrip("/")
    if path.endswith("/hls"):
        return f"{parsed.scheme}://{parsed.netloc}{path}"
    if path not in {"", "/"}:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}/hls"


def satellite_bootstrap_public_url_template() -> str:
    if SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE:
        return SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE
    if HLS_VIEWER_COOKIE_DOMAIN:
        return f"https://{{name}}.{HLS_VIEWER_COOKIE_DOMAIN}/hls"
    host = STREAMING_HOST.strip().strip(".")
    if not host:
        return ""
    parts = [part for part in host.split(".") if part]
    if len(parts) >= 3:
        zone = ".".join(parts[1:])
    elif len(parts) == 2:
        zone = host
    else:
        zone = ""
    return f"https://{{name}}.{zone}/hls" if zone else ""


def extract_satellite_node_number(name: str) -> int | None:
    prefix = SATELLITE_BOOTSTRAP_NAME_PREFIX
    if not prefix:
        return None
    match = re.fullmatch(rf"{re.escape(prefix)}(\d+)", str(name or "").strip())
    if not match:
        return None
    try:
        number = int(match.group(1))
    except ValueError:
        return None
    return number if number > 0 else None


def bootstrap_public_url_for_name(name: str, number: int | None = None) -> str:
    template = satellite_bootstrap_public_url_template()
    if not template:
        abort(
            400,
            "Missing public_url and SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE is not configured",
        )
    try:
        rendered = template.format(name=name, number=number or "")
    except (IndexError, KeyError, ValueError):
        abort(500, "Invalid SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE")
    public_url = try_normalize_satellite_public_url(rendered)
    if public_url:
        return public_url
    abort(500, "SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE did not render a valid satellite URL")


def node_record_public_host(record: dict[str, object]) -> str:
    parsed = urlparse(str(record.get("public_url", "") or "").strip())
    return parsed.hostname or ""


def normalize_node_record(record: object) -> dict[str, object] | None:
    if not isinstance(record, dict):
        return None
    name = shorten(record.get("name", ""), 120) or ""
    observed_ip = normalize_ip_address(str(record.get("observed_ip", "") or ""))
    public_url = try_normalize_satellite_public_url(str(record.get("public_url", "") or ""))
    if not name and not observed_ip and not public_url:
        return None
    number = record.get("number")
    try:
        parsed_number = int(number)
    except (TypeError, ValueError):
        parsed_number = extract_satellite_node_number(name)
    else:
        if parsed_number <= 0:
            parsed_number = extract_satellite_node_number(name)
    assigned_at_raw = record.get("assigned_at", time.time())
    updated_at_raw = record.get("updated_at", assigned_at_raw)
    try:
        assigned_at = float(assigned_at_raw)
    except (TypeError, ValueError):
        assigned_at = time.time()
    try:
        updated_at = float(updated_at_raw)
    except (TypeError, ValueError):
        updated_at = assigned_at
    return {
        "name": name,
        "number": parsed_number,
        "public_url": public_url,
        "host": node_record_public_host({"public_url": public_url}),
        "observed_ip": observed_ip,
        "assigned_at": assigned_at,
        "updated_at": max(updated_at, assigned_at),
    }


def read_node_records_unlocked() -> list[dict[str, object]]:
    if not SATELLITE_NODE_MAP_PATH.exists():
        return []
    try:
        raw = json.loads(SATELLITE_NODE_MAP_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        app.logger.warning("Unable to read satellite node map %s: %s", SATELLITE_NODE_MAP_PATH, exc)
        return []
    if isinstance(raw, dict):
        entries = raw.get("nodes", [])
    elif isinstance(raw, list):
        entries = raw
    else:
        entries = []
    normalized: list[dict[str, object]] = []
    for entry in entries:
        record = normalize_node_record(entry)
        if record is not None:
            normalized.append(record)
    return normalized


def write_node_records_unlocked(records: list[dict[str, object]]) -> None:
    SATELLITE_NODE_MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "nodes": records,
        "updated_at": time.time(),
    }
    tmp_path = SATELLITE_NODE_MAP_PATH.with_suffix(f"{SATELLITE_NODE_MAP_PATH.suffix}.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp_path.replace(SATELLITE_NODE_MAP_PATH)


def load_node_records() -> list[dict[str, object]]:
    with node_map_lock:
        return read_node_records_unlocked()


def node_name_for_ip(ip_addr: str) -> str:
    normalized_ip = normalize_ip_address(ip_addr)
    if not normalized_ip:
        return ""
    for record in load_node_records():
        observed_ip = normalize_ip_address(str(record.get("observed_ip", "") or ""))
        if observed_ip == normalized_ip:
            return str(record.get("name", "") or "").strip()
    return ""


def find_node_record(
    records: list[dict[str, object]],
    *,
    observed_ip: str = "",
    name: str = "",
    public_url: str = "",
) -> dict[str, object] | None:
    normalized_ip = normalize_ip_address(observed_ip)
    normalized_name = str(name or "").strip()
    normalized_url = try_normalize_satellite_public_url(public_url)
    normalized_host = urlparse(normalized_url).hostname or ""
    if normalized_ip:
        for record in records:
            if str(record.get("observed_ip", "") or "") == normalized_ip:
                return record
    for record in records:
        if normalized_name and str(record.get("name", "") or "").strip() == normalized_name:
            return record
    for record in records:
        if normalized_url and str(record.get("public_url", "") or "") == normalized_url:
            return record
    for record in records:
        if normalized_host and str(record.get("host", "") or "") == normalized_host:
            return record
    return None


def upsert_node_record(name: str, public_url: str, observed_ip: str) -> dict[str, object]:
    normalized_name = shorten(name, 120) or ""
    normalized_url = try_normalize_satellite_public_url(public_url)
    normalized_ip = normalize_ip_address(observed_ip)
    if not normalized_name and not normalized_url and not normalized_ip:
        return {}
    with node_map_lock:
        records = read_node_records_unlocked()
        existing = find_node_record(
            records,
            observed_ip=normalized_ip,
            name=normalized_name,
            public_url=normalized_url,
        )
        current = time.time()
        if existing is None:
            record = normalize_node_record(
                {
                    "name": normalized_name,
                    "public_url": normalized_url,
                    "observed_ip": normalized_ip,
                    "assigned_at": current,
                    "updated_at": current,
                }
            )
            if record is None:
                return {}
            records.append(record)
            write_node_records_unlocked(records)
            return dict(record)
        if normalized_name:
            existing["name"] = normalized_name
        if normalized_url:
            existing["public_url"] = normalized_url
            existing["host"] = node_record_public_host(existing)
        if normalized_ip:
            existing["observed_ip"] = normalized_ip
        if not existing.get("number"):
            existing["number"] = extract_satellite_node_number(str(existing.get("name", "") or ""))
        existing["updated_at"] = current
        write_node_records_unlocked(records)
        return dict(existing)


def assign_bootstrap_node(observed_ip: str) -> dict[str, object]:
    normalized_ip = normalize_ip_address(observed_ip)
    with node_map_lock:
        records = read_node_records_unlocked()
        current = time.time()
        highest = 0
        for record in records:
            number = record.get("number")
            if isinstance(number, int) and number > highest:
                highest = number
        existing = find_node_record(records, observed_ip=normalized_ip)
        if existing is not None:
            existing_number = existing.get("number")
            if not isinstance(existing_number, int) or existing_number <= 0:
                highest += 1
                existing_number = highest
                existing["number"] = existing_number
            existing_name = str(existing.get("name", "") or "").strip()
            if not existing_name:
                existing_name = f"{SATELLITE_BOOTSTRAP_NAME_PREFIX}{existing_number}"
                existing["name"] = existing_name
            existing_url = str(existing.get("public_url", "") or "").strip()
            if not existing_url:
                existing_url = bootstrap_public_url_for_name(existing_name, existing_number)
                existing["public_url"] = existing_url
                existing["host"] = node_record_public_host(existing)
            existing["updated_at"] = current
            write_node_records_unlocked(records)
            return dict(existing)
        next_number = highest + 1
        name = f"{SATELLITE_BOOTSTRAP_NAME_PREFIX}{next_number}"
        public_url = bootstrap_public_url_for_name(name, next_number)
        record = normalize_node_record(
            {
                "name": name,
                "number": next_number,
                "public_url": public_url,
                "observed_ip": normalized_ip,
                "assigned_at": current,
                "updated_at": current,
            }
        )
        if record is None:
            abort(500, "Unable to allocate satellite node")
        records.append(record)
        write_node_records_unlocked(records)
        return dict(record)


def bootstrap_satellite_identity(observed_ip: str) -> tuple[str, str]:
    normalized_ip = normalize_ip_address(observed_ip)
    if request.args.get("name", "").strip() or request.args.get("public_url", "").strip():
        abort(400, "Bootstrap identity is auto-assigned by the main server")
    assigned = assign_bootstrap_node(normalized_ip)
    return str(assigned.get("name", "") or ""), str(assigned.get("public_url", "") or "")


def expected_node_ip(name: str, url: str, observed_ip: str = "") -> str:
    record = find_node_record(
        load_node_records(),
        observed_ip=observed_ip,
        name=name,
        public_url=url,
    )
    if record is None:
        return ""
    return normalize_ip_address(str(record.get("observed_ip", "") or ""))


def bootstrap_upstream_target(origin_url: str) -> tuple[str, str]:
    parsed = urlparse((origin_url or "").strip())
    upstream_host = parsed.hostname or ""
    if not upstream_host:
        return origin_url, ""
    # Keep the origin hostname in the generated installer instead of pinning
    # whatever address the bootstrap server happens to resolve at render time.
    return origin_url, upstream_host


def satellite_health_url(value: str) -> str:
    parsed = urlparse((value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}/health"


def satellite_manifest_url(value: str) -> str:
    parsed = urlparse((value or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    base_path = parsed.path.rstrip("/")
    if base_path.endswith("/hls"):
        return f"{parsed.scheme}://{parsed.netloc}{base_path}/{STREAM_NAME}.m3u8"
    return f"{parsed.scheme}://{parsed.netloc}{base_path}/hls/{STREAM_NAME}.m3u8"


def http_probe_once(
    url: str,
    headers: dict[str, str] | None = None,
    connect_ip: str = "",
    method: str = "GET",
) -> dict[str, object]:
    parsed = urlparse(url)
    request_headers = {"User-Agent": "streaming-status/1.0"}
    if headers:
        request_headers.update({key: value for key, value in headers.items() if value})
    host = parsed.hostname or ""
    if host and "Host" not in request_headers:
        request_headers["Host"] = parsed.netloc
    target = normalize_ip_address(connect_ip)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    scheme = parsed.scheme.lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    connection = None
    try:
        if scheme == "https":
            if target:
                connection = FixedAddressHTTPSConnection(
                    host,
                    target,
                    port=port,
                    timeout=SATELLITE_PROBE_TIMEOUT_SECONDS,
                )
            else:
                connection = http.client.HTTPSConnection(
                    host,
                    port=port,
                    timeout=SATELLITE_PROBE_TIMEOUT_SECONDS,
                )
        elif scheme == "http":
            if target:
                connection = FixedAddressHTTPConnection(
                    host,
                    target,
                    port=port,
                    timeout=SATELLITE_PROBE_TIMEOUT_SECONDS,
                )
            else:
                connection = http.client.HTTPConnection(
                    host,
                    port=port,
                    timeout=SATELLITE_PROBE_TIMEOUT_SECONDS,
                )
        else:
            return {
                "status": 0,
                "headers": {},
                "body": "",
                "final_url": url,
                "error": "Unsupported scheme",
            }
        connection.request(method.upper(), path, headers=request_headers)
        response = connection.getresponse()
        body = response.read(256).decode("utf-8", errors="ignore")
        return {
            "status": int(getattr(response, "status", 200) or 200),
            "headers": dict(response.getheaders()),
            "body": body,
            "final_url": url,
            "error": "",
        }
    except (OSError, http.client.HTTPException, TimeoutError) as exc:
        return {
            "status": 0,
            "headers": {},
            "body": "",
            "final_url": url,
            "error": shorten(getattr(exc, "strerror", None) or str(exc), 120) or "",
        }
    except Exception as exc:  # pragma: no cover - defensive fallback
        return {
            "status": 0,
            "headers": {},
            "body": "",
            "final_url": url,
            "error": shorten(str(exc), 120) or "",
        }
    finally:
        if connection is not None:
            connection.close()


def probe_candidate_ips(url: str, observed_ip: str = "") -> list[str]:
    parsed = urlparse(str(url or "").strip())
    host = parsed.hostname or ""
    candidates: list[str] = []
    normalized_observed = normalize_ip_address(observed_ip)
    if normalized_observed and not is_private_addr(normalized_observed):
        candidates.append(normalized_observed)
    if not host:
        return candidates
    try:
        normalized_host = ipaddress.ip_address(host).compressed
    except ValueError:
        resolved = resolve_dns_addresses(host)
        for address in resolved.get("dns_addresses", []):
            normalized = normalize_ip_address(str(address))
            if normalized and normalized not in candidates:
                candidates.append(normalized)
    else:
        if normalized_host not in candidates:
            candidates.append(normalized_host)
    return candidates


def http_probe(
    url: str,
    headers: dict[str, str] | None = None,
    observed_ip: str = "",
    method: str = "GET",
) -> dict[str, object]:
    last_result: dict[str, object] | None = None
    for candidate in probe_candidate_ips(url, observed_ip):
        result = http_probe_once(url, headers, candidate, method)
        last_result = result
        if int(result.get("status", 0) or 0) > 0:
            return result
    if last_result is not None:
        return last_result
    return http_probe_once(url, headers, method=method)


def is_internal_viewer_id(viewer_id: str) -> bool:
    normalized = str(viewer_id or "").strip()
    return bool(normalized) and normalized.startswith(HLS_INTERNAL_VIEWER_PREFIX)


def public_probe_status_for_url(value: str, observed_ip: str = "", now: float | None = None) -> dict[str, object]:
    current = time.time() if now is None else now
    normalized_value = str(value or "").strip()
    cache_key = f"{normalized_value}|{normalize_ip_address(observed_ip)}"
    if not normalized_value:
        return {
            "public_ok": False,
            "health_ok": False,
            "health_label": "No URL",
            "health_status": 0,
            "health_url": "",
            "hls_ok": False,
            "hls_label": "No URL",
            "hls_status": 0,
            "hls_preflight_status": 0,
            "hls_url": "",
            "hls_allow_origin": "",
            "hls_allow_credentials": "",
        }

    with probe_cache_lock:
        cached = probe_cache.get(cache_key)
    if cached and current - cached[0] <= SATELLITE_PROBE_CACHE_SECONDS:
        return dict(cached[1])

    health_url = satellite_health_url(normalized_value)
    hls_url = satellite_manifest_url(normalized_value)
    origin_headers = {"Origin": PUBLIC_ORIGIN_URL} if PUBLIC_ORIGIN_URL else {}
    viewer_headers = dict(origin_headers)
    viewer_headers["Cookie"] = f"{HLS_VIEWER_COOKIE}={HLS_STATUS_PROBE_VIEWER_ID}"
    preflight_headers = dict(origin_headers)
    preflight_headers["Access-Control-Request-Method"] = "GET"
    preflight_headers["Access-Control-Request-Headers"] = "Range"

    health_probe = (
        http_probe(health_url, origin_headers, observed_ip)
        if health_url else
        {"status": 0, "body": "", "error": "Missing URL"}
    )
    hls_probe = (
        http_probe(hls_url, viewer_headers, observed_ip)
        if hls_url else
        {"status": 0, "body": "", "error": "Missing URL"}
    )
    preflight_probe = (
        http_probe(hls_url, preflight_headers, observed_ip, method="OPTIONS")
        if hls_url and PUBLIC_ORIGIN_URL else
        {"status": 0, "headers": {}}
    )

    health_body = str(health_probe.get("body", "") or "").strip().lower()
    health_status = int(health_probe.get("status", 0) or 0)
    health_ok = health_status == 200 and (not health_body or health_body.startswith("ok"))
    health_label = "200" if health_ok else (
        str(health_status) if health_status else shorten(str(health_probe.get("error", "") or "Fail"), 24)
    )

    hls_status = int(hls_probe.get("status", 0) or 0)
    hls_headers = {str(key).lower(): str(value) for key, value in dict(hls_probe.get("headers", {})).items()}
    hls_body = str(hls_probe.get("body", "") or "")
    content_type = hls_headers.get("content-type", "").lower()
    allow_origin = hls_headers.get("access-control-allow-origin", "")
    allow_credentials = hls_headers.get("access-control-allow-credentials", "")
    preflight_status = int(preflight_probe.get("status", 0) or 0)
    preflight_response_headers = {
        str(key).lower(): str(value)
        for key, value in dict(preflight_probe.get("headers", {})).items()
    }
    preflight_allow_origin = preflight_response_headers.get("access-control-allow-origin", "")
    preflight_allow_credentials = preflight_response_headers.get("access-control-allow-credentials", "")
    preflight_allow_methods = {
        value.strip().upper()
        for value in preflight_response_headers.get("access-control-allow-methods", "").split(",")
    }
    preflight_allow_headers = {
        value.strip().lower()
        for value in preflight_response_headers.get("access-control-allow-headers", "").split(",")
    }
    manifest_ok = hls_status == 200 and (
        "#EXTM3U" in hls_body or "application/vnd.apple.mpegurl" in content_type
    )
    cors_ok = True
    if PUBLIC_ORIGIN_URL:
        cors_ok = (
            allow_origin == PUBLIC_ORIGIN_URL
            and allow_credentials.lower() == "true"
            and preflight_status in {200, 204}
            and preflight_allow_origin == PUBLIC_ORIGIN_URL
            and preflight_allow_credentials.lower() == "true"
            and "GET" in preflight_allow_methods
            and "range" in preflight_allow_headers
        )
    hls_ok = manifest_ok and cors_ok
    if hls_ok:
        hls_label = "200"
    elif manifest_ok and not cors_ok:
        hls_label = "CORS"
    elif hls_status:
        hls_label = str(hls_status)
    else:
        hls_label = shorten(str(hls_probe.get("error", "") or "Fail"), 24)

    resolved = {
        "public_ok": health_ok and hls_ok,
        "health_ok": health_ok,
        "health_label": health_label,
        "health_status": health_status,
        "health_url": health_url,
        "hls_ok": hls_ok,
        "hls_label": hls_label,
        "hls_status": hls_status,
        "hls_preflight_status": preflight_status,
        "hls_url": hls_url,
        "hls_allow_origin": allow_origin,
        "hls_allow_credentials": allow_credentials,
    }
    with probe_cache_lock:
        probe_cache[cache_key] = (current, resolved)
    return dict(resolved)


def local_probe_status_for_url(value: str) -> dict[str, object]:
    return {
        "public_ok": True,
        "health_ok": True,
        "health_label": "Local",
        "health_status": 200,
        "health_url": satellite_health_url(value),
        "hls_ok": True,
        "hls_label": "Same-origin",
        "hls_status": 200,
        "hls_preflight_status": 200,
        "hls_url": satellite_manifest_url(value),
        "hls_allow_origin": "",
        "hls_allow_credentials": "",
    }


def bootstrap_file_text(name: str) -> str:
    path = SATELLITE_BOOTSTRAP_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        abort(500, f"Missing bootstrap asset: {name}")


def render_bootstrap_asset(name: str, replacements: dict[str, str]) -> str:
    text = bootstrap_file_text(name)
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text


def validate_satellite_bootstrap_token() -> None:
    configured = SATELLITE_BOOTSTRAP_TOKEN or SATELLITE_API_KEY
    if not configured:
        abort(403, "Satellite bootstrap not configured")
    token = request.args.get("token", "").strip()
    if not token:
        auth = request.headers.get("Authorization", "").strip()
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token or not secrets.compare_digest(token, configured):
        abort(403, "Invalid bootstrap token")


def render_satellite_bootstrap_script() -> str:
    validate_satellite_bootstrap_token()
    if not SATELLITE_API_KEY:
        abort(403, "Satellite API not configured")
    try:
        port = max(1, min(65535, int(request.args.get("port", "8080"))))
    except ValueError:
        abort(400, "Invalid port")
    try:
        capacity = max(1, int(request.args.get("capacity", "200")))
    except ValueError:
        abort(400, "Invalid capacity")
    install_dir = shorten(request.args.get("install_dir", SATELLITE_BOOTSTRAP_INSTALL_DIR), 240)
    observed_ip = observed_request_ip()
    default_origin_url = SATELLITE_BOOTSTRAP_ORIGIN_URL or request_external_base_url()
    origin_url = require_http_url(
        request.args.get("origin_url", "") or default_origin_url,
        "origin_url",
        allow_path=False,
    )
    name, public_url = bootstrap_satellite_identity(observed_ip)
    origin_upstream_url, origin_upstream_host = bootstrap_upstream_target(origin_url)
    nginx_template = bootstrap_file_text("nginx.host.conf.template")

    return render_bootstrap_asset(
        "bootstrap.sh.template",
        {
            "__INSTALL_DIR_QUOTED__": shell_quote(install_dir),
            "__SATELLITE_NAME_QUOTED__": shell_quote(name),
            "__SATELLITE_PUBLIC_URL_QUOTED__": shell_quote(public_url),
            "__SATELLITE_MAX_VIEWERS_QUOTED__": shell_quote(str(capacity)),
            "__MAIN_SERVER_URL_QUOTED__": shell_quote(origin_url),
            "__MAIN_SERVER_UPSTREAM_URL_QUOTED__": shell_quote(origin_upstream_url),
            "__MAIN_SERVER_UPSTREAM_HOST_QUOTED__": shell_quote(origin_upstream_host),
            "__SATELLITE_PORT_QUOTED__": shell_quote(str(port)),
            "__SATELLITE_API_KEY_QUOTED__": shell_quote(SATELLITE_API_KEY),
            "__AGENT_PY__": bootstrap_file_text("agent.py"),
            "__REQUIREMENTS_TXT__": bootstrap_file_text("requirements.txt"),
            "__NGINX_CONF_TEMPLATE__": nginx_template,
            "__CADDYFILE_TEMPLATE__": bootstrap_file_text("Caddyfile.template"),
        },
    )


def parse_hls_log_line(line: str) -> tuple[float, str, bool] | None:
    text = line.strip()
    if not text:
        return None
    parts = text.split("|", 4)
    if len(parts) != 5:
        return None
    ts_raw, viewer_cookie, _forwarded_for, _remote_addr, via_satellite = parts
    try:
        timestamp = float(ts_raw)
    except ValueError:
        return None
    viewer_id = str(viewer_cookie or "").strip()
    if not viewer_id or viewer_id == "-" or is_internal_viewer_id(viewer_id):
        return None
    return timestamp, viewer_id, via_satellite == "1"


def local_hls_viewer_count(now: float | None = None) -> int | None:
    if not HLS_ACCESS_LOG:
        return None
    log_path = Path(HLS_ACCESS_LOG)
    if not log_path.exists():
        return None
    current = time.time() if now is None else now
    cutoff = current - HLS_VIEWER_WINDOW
    unique_ips: set[str] = set()
    try:
        with log_path.open("rb") as handle:
            handle.seek(0, 2)
            file_size = handle.tell()
            offset = max(0, file_size - HLS_LOG_TAIL_BYTES)
            handle.seek(offset)
            data = handle.read().decode("utf-8", errors="ignore")
    except OSError:
        return None
    lines = data.splitlines()
    if offset > 0:
        lines = lines[1:]
    for line in lines:
        parsed = parse_hls_log_line(line)
        if not parsed:
            continue
        timestamp, viewer_id, via_satellite_proxy = parsed
        if timestamp < cutoff or via_satellite_proxy or not viewer_id:
            continue
        unique_ips.add(viewer_id)
    return len(unique_ips)


def local_nginx_connection_count() -> int | None:
    if not NGINX_STATUS_URL:
        return None
    try:
        with urlopen(NGINX_STATUS_URL, timeout=2) as response:
            payload = response.read().decode("utf-8", errors="ignore")
    except Exception:
        return None
    match = re.search(r"Active connections:\s*(\d+)", payload)
    if not match:
        return None
    return max(0, int(match.group(1)) - 1)


def local_stream_viewer_count(now: float | None = None) -> tuple[int, bool]:
    current = time.time() if now is None else now
    log_count = local_hls_viewer_count(current)
    if log_count is not None:
        return log_count, True
    connection_count = local_nginx_connection_count()
    if connection_count is not None:
        return connection_count, True
    return 0, False


def local_satellite_viewer_count(now: float | None = None) -> tuple[int, bool]:
    init_db()
    current = time.time() if now is None else now
    cutoff = current - SATELLITE_UNHEALTHY_SECONDS
    with connect_db() as conn:
        row = conn.execute(
            """
            SELECT viewer_count
            FROM satellites
            WHERE name = ? AND last_heartbeat >= ?
            ORDER BY last_heartbeat DESC, id DESC
            LIMIT 1
            """,
            (LOCAL_SATELLITE_NAME, cutoff),
        ).fetchone()
    if row is None:
        return 0, False
    return max(0, int(row["viewer_count"])), True


def effective_local_viewer_count(now: float | None = None) -> tuple[int, bool]:
    local_satellite_count, local_satellite_observed = local_satellite_viewer_count(now)
    if local_satellite_observed:
        return local_satellite_count, True
    return local_stream_viewer_count(now)


def healthy_satellite_viewer_count(
    now: float | None = None,
    exclude_name: str | None = None,
) -> int:
    init_db()
    current = time.time() if now is None else now
    cutoff = current - SATELLITE_UNHEALTHY_SECONDS
    with connect_db() as conn:
        if exclude_name:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(viewer_count), 0) AS count
                FROM satellites
                WHERE last_heartbeat >= ? AND name != ?
                """,
                (cutoff, exclude_name),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(viewer_count), 0) AS count
                FROM satellites
                WHERE last_heartbeat >= ?
                """,
                (cutoff,),
            ).fetchone()
    return int(row["count"]) if row else 0


def total_viewer_count(
    local_count: int | None = None,
    local_observed: bool | None = None,
) -> int:
    if local_observed is None:
        computed_local_count, computed_local_observed = effective_local_viewer_count()
        local_count = computed_local_count
        local_observed = computed_local_observed
    satellite_count = healthy_satellite_viewer_count(
        exclude_name=LOCAL_SATELLITE_NAME if local_observed else None
    )
    if local_observed:
        return max(0, int(local_count or 0)) + satellite_count
    return satellite_count


def build_state_snapshot(
    local_count: int | None = None,
    local_observed: bool | None = None,
) -> dict[str, int | bool]:
    if local_observed is None:
        computed_local_count, computed_local_observed = effective_local_viewer_count()
        local_count = computed_local_count
        local_observed = computed_local_observed
    local = max(0, int(local_count or 0)) if local_observed else 0
    cluster = total_viewer_count(local_count=local, local_observed=bool(local_observed))
    return {
        "live": is_live(),
        "audio_live": is_audio_live(),
        "count": cluster,
        "local_count": local,
    }


def current_state_snapshot() -> dict[str, int | bool]:
    with state_lock:
        return dict(state_snapshot)


def refresh_state_snapshot() -> None:
    snapshot = build_state_snapshot()
    with state_lock:
        state_snapshot.update(snapshot)


def state_refresher() -> None:
    while True:
        refresh_state_snapshot()
        time.sleep(STATE_CACHE_SECONDS)


def ensure_state_task() -> None:
    global state_task_started
    if state_task_started:
        return
    init_db()
    refresh_state_snapshot()
    with state_lock:
        if state_task_started:
            return
        state_task_started = True
    Thread(target=state_refresher, daemon=True).start()


def record_stats() -> None:
    init_db()
    while True:
        count = total_viewer_count()
        now = int(time.time())
        ts = (now // STATS_SAMPLE_SECONDS) * STATS_SAMPLE_SECONDS
        cutoff = ts - 60 * 60 * 24
        with connect_db() as conn:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO viewer_stats(ts, count) VALUES(?, ?)",
                    (ts, count),
                )
                conn.execute("DELETE FROM viewer_stats WHERE ts < ?", (cutoff,))
        time.sleep(STATS_SAMPLE_SECONDS)


def prune_stale_satellites() -> None:
    init_db()
    while True:
        cutoff = time.time() - SATELLITE_PRUNE_SECONDS
        with connect_db() as conn:
            with conn:
                conn.execute("DELETE FROM satellites WHERE last_heartbeat < ?", (cutoff,))
        time.sleep(15)


def ensure_maintenance_tasks() -> None:
    global maintenance_task_started
    if maintenance_task_started:
        return
    init_db()
    with state_lock:
        if maintenance_task_started:
            return
        maintenance_task_started = True
    Thread(target=record_stats, daemon=True).start()
    Thread(target=prune_stale_satellites, daemon=True).start()


@app.get("/status")
def status():
    ensure_state_task()
    ensure_maintenance_tasks()
    return jsonify(current_state_snapshot())


@app.get("/audio-status")
def audio_status():
    ensure_state_task()
    return jsonify({"live": current_state_snapshot()["audio_live"]})


@app.post("/auth")
def auth():
    call = request.values.get("call", "")
    stream_name = request.values.get("name", "")
    token = request.values.get("key")
    if not token:
        args = request.values.get("args", "")
        token = parse_qs(args).get("key", [None])[0]
    if not token:
        tcurl = request.values.get("tcurl", "")
        query = urlparse(tcurl).query
        token = parse_qs(query).get("key", [None])[0]
    if not token:
        qs = request.query_string.decode("utf-8", errors="ignore")
        token = parse_qs(qs).get("key", [None])[0]
    if not token:
        raw = request.get_data(as_text=True) or ""
        token = parse_qs(raw).get("key", [None])[0]

    if call == "connect":
        if not STREAM_KEY or token == STREAM_KEY:
            return "OK"
        addr = request.values.get("addr", "")
        if is_private_addr(addr):
            return "OK"
        abort(403)
    if call == "publish":
        if stream_name == STREAM_NAME and (not STREAM_KEY or token == STREAM_KEY):
            return "OK"
        abort(403)
    if not STREAM_KEY or token == STREAM_KEY:
        return "OK"
    abort(403)


@app.post("/client-log")
def client_log():
    return ("ok", 200)


@app.get("/stats")
def stats():
    require_admin()
    init_db()
    minutes = request.args.get("minutes", "60")
    bucket_minutes = request.args.get("bucket_minutes", "1")
    try:
        minutes_int = max(1, min(240, int(minutes)))
    except ValueError:
        minutes_int = 60
    try:
        bucket_minutes_int = max(1, min(60, int(bucket_minutes)))
    except ValueError:
        bucket_minutes_int = 1
    # Größere Buckets als der gewählte Zeitraum sind nicht sinnvoll.
    bucket_minutes_int = min(bucket_minutes_int, minutes_int)
    cutoff = int(time.time()) - minutes_int * 60
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT ts, count FROM viewer_stats WHERE ts >= ? ORDER BY ts ASC",
            (cutoff,),
        ).fetchall()
    bucket_seconds = bucket_minutes_int * 60
    aggregated_points: dict[int, tuple[int, int]] = {}
    for row in rows:
        ts = int(row["ts"])
        count = int(row["count"])
        bucket_ts = ts - (ts % bucket_seconds)
        sum_count, sample_count = aggregated_points.get(bucket_ts, (0, 0))
        aggregated_points[bucket_ts] = (sum_count + count, sample_count + 1)
    points = [
        {
            "ts": ts,
            "count": max(0, round(sum_count / sample_count)) if sample_count > 0 else 0,
        }
        for ts, (sum_count, sample_count) in sorted(aggregated_points.items())
    ]
    return jsonify(
        {
            "points": points,
            "minutes": minutes_int,
            "bucket_minutes": bucket_minutes_int,
        }
    )


def validate_satellite_api_key():
    if not SATELLITE_API_KEY:
        abort(403, "Satellite API not configured")
    data = request.get_json(silent=True) or {}
    key = data.get("api_key", "")
    if not isinstance(key, str) or not secrets.compare_digest(key, SATELLITE_API_KEY):
        abort(403, "Invalid API key")
    return data


def satellite_cert_cache_host(data: dict[str, object]) -> str:
    host = shorten(str(data.get("host", "") or "").strip().lower(), 253)
    if not host:
        public_url = str(data.get("url", "") or data.get("public_url", "") or "").strip()
        host = (urlparse(public_url).hostname or "").strip().lower()
    if not host:
        abort(400, "Missing certificate host")
    if len(host) > 253 or not re.fullmatch(r"[a-z0-9.-]+", host):
        abort(400, "Invalid certificate host")
    if host.startswith(".") or host.endswith(".") or ".." in host:
        abort(400, "Invalid certificate host")
    return host


def satellite_cert_cache_path(host: str) -> Path:
    return SATELLITE_CERT_CACHE_DIR / f"{host}.json"


def validate_cert_cache_relpath(value: object) -> str:
    relpath = str(value or "").strip()
    if not relpath or relpath.startswith("/") or "\\" in relpath:
        abort(400, "Invalid certificate file path")
    parts = Path(relpath).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        abort(400, "Invalid certificate file path")
    if len(relpath) > 500:
        abort(400, "Certificate file path too long")
    return relpath


def validate_cert_cache_files(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        abort(400, "Missing certificate files")
    files: dict[str, str] = {}
    total = 0
    for raw_path, raw_content in value.items():
        relpath = validate_cert_cache_relpath(raw_path)
        if not isinstance(raw_content, str) or not raw_content:
            abort(400, "Invalid certificate file content")
        try:
            decoded = base64.b64decode(raw_content.encode("ascii"), validate=True)
        except Exception:
            abort(400, "Invalid certificate file encoding")
        size = len(decoded)
        if size <= 0 or size > SATELLITE_CERT_CACHE_MAX_FILE_BYTES:
            abort(400, "Certificate file too large")
        total += size
        if total > SATELLITE_CERT_CACHE_MAX_TOTAL_BYTES:
            abort(400, "Certificate cache upload too large")
        files[relpath] = raw_content
    return files


def write_satellite_cert_cache(host: str, payload: dict[str, object]) -> None:
    SATELLITE_CERT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = satellite_cert_cache_path(host)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(target)


def read_satellite_cert_cache(host: str) -> dict[str, object] | None:
    path = satellite_cert_cache_path(host)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        app.logger.warning("Unable to read satellite certificate cache %s: %s", path, exc)
        return None
    if not isinstance(raw, dict) or raw.get("host") != host or not isinstance(raw.get("files"), dict):
        return None
    return raw


def satellite_score(row: sqlite3.Row) -> float:
    now = time.time()
    last_heartbeat = float(row["last_heartbeat"])
    if now - last_heartbeat > SATELLITE_UNHEALTHY_SECONDS:
        return -1
    capacity = int(row["capacity_max_viewers"])
    viewers = int(row["viewer_count"])
    cpu = float(row["cpu_percent"])
    cpu_factor = 1 - min(cpu, 100.0) / 100.0
    headroom = capacity - viewers
    if headroom > 0:
        # Normal case: weight by spare capacity (unchanged behaviour).
        return headroom * cpu_factor
    # At/over capacity: never hard-cap. Keep every healthy node eligible with a
    # small, strictly-positive overflow weight so viewers keep spreading across
    # the existing nodes instead of falling back to the main server. The weight
    # stays < 1 (so any node with real headroom is always preferred), favours the
    # relatively least-loaded node (more capacity per current viewer), and shrinks
    # as a node goes further over capacity, so overflow distributes evenly.
    return (capacity / (viewers + 1)) * cpu_factor


def select_weighted_satellite(
    scored_rows: list[tuple[float, dict[str, object]]],
) -> dict[str, object] | None:
    candidates = [(score, row) for score, row in scored_rows if score > 0]
    if not candidates:
        return None
    selection = random.uniform(0, sum(score for score, _row in candidates))
    cumulative = 0.0
    for score, row in candidates:
        cumulative += score
        if selection <= cumulative:
            return row
    return candidates[-1][1]


def is_local_satellite(row: sqlite3.Row) -> bool:
    return str(row["name"] or "").strip() == LOCAL_SATELLITE_NAME


def satellite_heartbeat_healthy(row: sqlite3.Row, now: float | None = None) -> bool:
    current = time.time() if now is None else now
    return current - float(row["last_heartbeat"]) <= SATELLITE_UNHEALTHY_SECONDS


def resolve_dns_addresses(host: str) -> dict[str, object]:
    if dns is not None and DNS_CHECK_NAMESERVERS:
        vote_counts: dict[str, int] = {}
        errors: list[str] = []
        for nameserver in DNS_CHECK_NAMESERVERS:
            resolver = dns.resolver.Resolver(configure=False)
            resolver.nameservers = [nameserver]
            resolver.timeout = DNS_CHECK_TIMEOUT_SECONDS
            resolver.lifetime = DNS_CHECK_TIMEOUT_SECONDS
            try:
                for record_type in ("A", "AAAA"):
                    try:
                        answers = resolver.resolve(host, record_type)
                    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
                        continue
                    seen_for_resolver: set[str] = set()
                    for answer in answers:
                        normalized = normalize_ip_address(getattr(answer, "address", str(answer)))
                        if normalized and normalized not in seen_for_resolver:
                            seen_for_resolver.add(normalized)
                    for normalized in seen_for_resolver:
                        vote_counts[normalized] = vote_counts.get(normalized, 0) + 1
            except dns.exception.DNSException as exc:
                errors.append(f"{nameserver}:{shorten(str(exc), 40)}")
                continue

        addresses = sorted(
            address
            for address, count in vote_counts.items()
            if count >= DNS_CHECK_QUORUM
        )
        if addresses:
            return {
                "dns_host": host,
                "dns_addresses": addresses,
                "dns_error": "",
                "dns_source": f"public:{','.join(DNS_CHECK_NAMESERVERS)} quorum={DNS_CHECK_QUORUM}",
            }

        if vote_counts:
            return {
                "dns_host": host,
                "dns_addresses": sorted(vote_counts),
                "dns_error": f"No quorum ({DNS_CHECK_QUORUM}/{len(DNS_CHECK_NAMESERVERS)})",
                "dns_source": f"public:{','.join(DNS_CHECK_NAMESERVERS)} quorum={DNS_CHECK_QUORUM}",
            }

        if errors:
            return {
                "dns_host": host,
                "dns_addresses": [],
                "dns_error": shorten("; ".join(errors), 80),
                "dns_source": f"public:{','.join(DNS_CHECK_NAMESERVERS)} quorum={DNS_CHECK_QUORUM}",
            }

        return {
            "dns_host": host,
            "dns_addresses": [],
            "dns_error": "",
            "dns_source": f"public:{','.join(DNS_CHECK_NAMESERVERS)} quorum={DNS_CHECK_QUORUM}",
        }

    try:
        results = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        addresses = sorted({normalize_ip_address(item[4][0]) for item in results if item[4]})
        return {
            "dns_host": host,
            "dns_addresses": [address for address in addresses if address],
            "dns_error": "",
            "dns_source": "system-resolver",
        }
    except OSError as exc:
        return {
            "dns_host": host,
            "dns_addresses": [],
            "dns_error": shorten(getattr(exc, "strerror", None) or str(exc), 80),
            "dns_source": "system-resolver",
        }


def dns_status_for_url(
    url: str,
    observed_ip: str = "",
    now: float | None = None,
    expected_ip: str = "",
) -> dict[str, object]:
    current = time.time() if now is None else now
    host = urlparse(str(url or "").strip()).hostname or ""
    normalized_observed_ip = normalize_ip_address(observed_ip)
    normalized_expected_ip = normalize_ip_address(expected_ip)
    comparison_ip = normalized_expected_ip or normalized_observed_ip
    comparison_public = bool(comparison_ip) and not is_private_addr(comparison_ip)
    comparison_source = "node-map" if normalized_expected_ip else "observed"
    if not host:
        return {
            "dns_ok": False,
            "dns_label": "Invalid URL",
            "dns_host": "",
            "dns_addresses": [],
            "dns_matches_observed": False,
            "observed_ip": normalized_observed_ip,
            "expected_ip": normalized_expected_ip,
            "dns_source": "",
        }
    try:
        normalized_host_ip = ipaddress.ip_address(host).compressed
    except ValueError:
        pass
    else:
        matches_observed = (not comparison_public) or normalized_host_ip == comparison_ip
        return {
            "dns_ok": matches_observed,
            "dns_label": (
                "Direct IP" if not comparison_public else ("Match" if matches_observed else "Mismatch")
            ),
            "dns_host": host,
            "dns_addresses": [normalized_host_ip],
            "dns_matches_observed": matches_observed,
            "observed_ip": normalized_observed_ip,
            "expected_ip": normalized_expected_ip,
            "dns_source": "direct-ip" if not comparison_public else f"direct-ip ({comparison_source})",
        }

    resolved: dict[str, object] | None = None
    with dns_cache_lock:
        cached = dns_cache.get(host)
        if cached and current - cached[0] <= DNS_CHECK_CACHE_SECONDS:
            resolved = dict(cached[1])

    if resolved is None:
        resolved = resolve_dns_addresses(host)
        with dns_cache_lock:
            dns_cache[host] = (current, resolved)

    addresses = list(resolved.get("dns_addresses", []))
    dns_error = str(resolved.get("dns_error", "") or "")
    dns_source = str(resolved.get("dns_source", "") or "")
    if dns_error:
        return {
            "dns_ok": False,
            "dns_label": dns_error,
            "dns_host": host,
            "dns_addresses": addresses,
            "dns_matches_observed": False,
            "observed_ip": normalized_observed_ip,
            "expected_ip": normalized_expected_ip,
            "dns_source": dns_source if not comparison_ip else f"{dns_source} ({comparison_source})",
        }
    if not addresses:
        return {
            "dns_ok": False,
            "dns_label": "No records",
            "dns_host": host,
            "dns_addresses": [],
            "dns_matches_observed": False,
            "observed_ip": normalized_observed_ip,
            "expected_ip": normalized_expected_ip,
            "dns_source": dns_source if not comparison_ip else f"{dns_source} ({comparison_source})",
        }

    matches_observed = (not comparison_public) or comparison_ip in addresses
    data = {
        "dns_ok": matches_observed,
        "dns_label": (
            "Resolved" if not comparison_public else ("Match" if matches_observed else "Mismatch")
        ),
        "dns_host": host,
        "dns_addresses": addresses,
        "dns_matches_observed": matches_observed,
        "observed_ip": normalized_observed_ip,
        "expected_ip": normalized_expected_ip,
        "dns_source": dns_source if not comparison_ip else f"{dns_source} ({comparison_source})",
    }
    return data


def satellite_info(row: sqlite3.Row, now: float | None = None) -> dict[str, str | int | float | bool]:
    current = time.time() if now is None else now
    last_heartbeat = float(row["last_heartbeat"])
    age = round(current - last_heartbeat, 1)
    heartbeat_healthy = satellite_heartbeat_healthy(row, current)
    local_satellite = is_local_satellite(row)
    expected_ip = expected_node_ip(
        str(row["name"] or ""),
        str(row["url"] or ""),
        str(row["observed_ip"] or ""),
    )
    info = {
        "id": row["id"],
        "name": row["name"],
        "url": row["url"],
        "observed_ip": normalize_ip_address(str(row["observed_ip"] or "")),
        "expected_ip": expected_ip,
        "viewer_count": int(row["viewer_count"]),
        "cpu_percent": float(row["cpu_percent"]),
        "bandwidth_mbps": float(row["bandwidth_mbps"]),
        "capacity_max_viewers": int(row["capacity_max_viewers"]),
        "last_heartbeat_age": age,
        "heartbeat_healthy": heartbeat_healthy,
        "local": local_satellite,
    }
    info.update(
        dns_status_for_url(
            str(row["url"] or ""),
            str(row["observed_ip"] or ""),
            current,
            expected_ip,
        )
    )
    if local_satellite:
        info.update(local_probe_status_for_url(str(row["url"] or "")))
        info["healthy"] = bool(info["heartbeat_healthy"]) and bool(info["dns_ok"])
    else:
        info.update(public_probe_status_for_url(str(row["url"] or ""), str(row["observed_ip"] or ""), current))
        info["healthy"] = bool(info["heartbeat_healthy"]) and bool(info["public_ok"])
    return info


def delete_replaced_satellite_rows(conn: sqlite3.Connection, name: str, url: str) -> int:
    cur = conn.execute(
        """
        DELETE FROM satellites
        WHERE url = ? OR (? != '' AND name = ?)
        """,
        (url, name, name),
    )
    return cur.rowcount


@app.post("/api/satellite/register")
def satellite_register():
    init_db()
    data = validate_satellite_api_key()
    name = shorten(data.get("name", ""), 120)
    url = shorten(data.get("url", ""), 500)
    observed_ip = observed_request_ip()
    if not url:
        abort(400, "Missing satellite url")
    sat_id = str(uuid.uuid4())
    now = time.time()
    upsert_node_record(name or "", url or "", observed_ip)
    with connect_db() as conn:
        with conn:
            replaced = delete_replaced_satellite_rows(conn, name or "", url)
            conn.execute(
                """
                INSERT INTO satellites(
                    id, name, url, observed_ip, cpu_percent, bandwidth_mbps,
                    viewer_count, capacity_max_viewers, last_heartbeat, registered_at
                ) VALUES(?, ?, ?, ?, 0, 0, 0, ?, ?, ?)
                """,
                (
                    sat_id,
                    name,
                    url,
                    observed_ip,
                    int(data.get("capacity_max_viewers", 100)),
                    now,
                    now,
                ),
            )
    if replaced:
        app.logger.info(
            "Satellite registration replaced %d stale row(s): name=%s url=%s",
            replaced,
            name or "-",
            url,
        )
    ensure_maintenance_tasks()
    app.logger.info(
        "Satellite registered: %s (%s) at %s observed_ip=%s",
        sat_id,
        name,
        url,
        observed_ip or "-",
    )
    return jsonify(
        {
            "id": sat_id,
            "heartbeat_interval": SATELLITE_HEARTBEAT_INTERVAL,
        }
    )


@app.post("/api/satellite/<sat_id>/heartbeat")
def satellite_heartbeat(sat_id):
    init_db()
    data = validate_satellite_api_key()
    updated_at = time.time()
    observed_ip = observed_request_ip()
    row = None
    with connect_db() as conn:
        with conn:
            cur = conn.execute(
                """
                UPDATE satellites
                SET observed_ip = ?, cpu_percent = ?, bandwidth_mbps = ?, viewer_count = ?,
                    capacity_max_viewers = ?, last_heartbeat = ?
                WHERE id = ?
                """,
                (
                    observed_ip,
                    min(100.0, max(0.0, float(data.get("cpu_percent", 0)))),
                    max(0.0, float(data.get("bandwidth_mbps", 0))),
                    max(0, int(data.get("viewer_count", 0))),
                    max(1, int(data.get("capacity_max_viewers", 100))),
                    updated_at,
                    sat_id,
                ),
            )
        if cur.rowcount == 0:
            abort(404, "Unknown satellite")
        row = conn.execute(
            "SELECT name, url FROM satellites WHERE id = ?",
            (sat_id,),
        ).fetchone()
    if row is not None:
        upsert_node_record(str(row["name"] or ""), str(row["url"] or ""), observed_ip)
    return jsonify({"ok": True, "stream_active": is_live()})


@app.delete("/api/satellite/<sat_id>")
def satellite_deregister(sat_id):
    init_db()
    validate_satellite_api_key()
    removed = 0
    with connect_db() as conn:
        with conn:
            cur = conn.execute("DELETE FROM satellites WHERE id = ?", (sat_id,))
            removed = cur.rowcount
    if removed:
        app.logger.info("Satellite deregistered: %s", sat_id)
    return jsonify({"ok": True})


@app.post("/api/satellite/cert-cache/upload")
def satellite_cert_cache_upload():
    data = validate_satellite_api_key()
    host = satellite_cert_cache_host(data)
    files = validate_cert_cache_files(data.get("files"))
    payload = {
        "host": host,
        "name": shorten(str(data.get("name", "") or ""), 120),
        "public_url": shorten(str(data.get("public_url", "") or data.get("url", "") or ""), 500),
        "fingerprint": shorten(str(data.get("fingerprint", "") or ""), 128),
        "uploaded_at": time.time(),
        "files": files,
    }
    write_satellite_cert_cache(host, payload)
    app.logger.info(
        "Satellite certificate cache uploaded: host=%s files=%d name=%s",
        host,
        len(files),
        payload["name"] or "-",
    )
    return jsonify({"ok": True, "host": host, "files": len(files)})


@app.post("/api/satellite/cert-cache/download")
def satellite_cert_cache_download():
    data = validate_satellite_api_key()
    host = satellite_cert_cache_host(data)
    payload = read_satellite_cert_cache(host)
    if payload is None:
        return jsonify({"ok": True, "found": False, "host": host, "files": {}})
    return jsonify(
        {
            "ok": True,
            "found": True,
            "host": host,
            "uploaded_at": payload.get("uploaded_at"),
            "fingerprint": payload.get("fingerprint", ""),
            "files": payload.get("files", {}),
        }
    )


@app.get("/api/satellite/assign")
def satellite_assign():
    init_db()
    now = time.time()
    exclude_url = (request.args.get("exclude") or "").rstrip("/")
    with connect_db() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM satellites").fetchall()]

    # Any real (non-local) satellite registered, regardless of health. The client uses
    # this to decide whether to wait for a node decision (nodes exist but may still be
    # booting) or go straight to main (no nodes configured).
    has_nodes = any(not is_local_satellite(row) for row in rows)

    candidate_rows = [row for row in rows if satellite_score(row) > 0]
    if exclude_url:
        alternates = [row for row in candidate_rows if str(row["url"] or "").rstrip("/") != exclude_url]
        if alternates:
            candidate_rows = alternates

    def local_candidate(row: dict[str, object]) -> tuple[float, dict[str, object] | None]:
        if not satellite_heartbeat_healthy(row, now):
            return -1.0, None
        dns_status = dns_status_for_url(
            str(row["url"] or ""),
            str(row["observed_ip"] or ""),
            now,
            expected_node_ip(
                str(row.get("name", "") or ""),
                str(row.get("url", "") or ""),
                str(row.get("observed_ip", "") or ""),
            ),
        )
        if not bool(dns_status["dns_ok"]):
            return -1.0, None
        return satellite_score(row), row

    def remote_candidate(row: dict[str, object]) -> tuple[float, dict[str, object] | None]:
        if not satellite_heartbeat_healthy(row, now):
            return -1.0, None
        probe_status = public_probe_status_for_url(str(row["url"] or ""), str(row["observed_ip"] or ""), now)
        if not bool(probe_status["public_ok"]):
            return -1.0, None
        return satellite_score(row), row

    best_local_row = None
    best_local_score = -1.0
    remote_rows = []
    for row in candidate_rows:
        if is_local_satellite(row):
            local_score, local_row = local_candidate(row)
            if local_row is not None and local_score > best_local_score:
                best_local_score = local_score
                best_local_row = local_row
        else:
            remote_rows.append(row)

    if remote_rows:
        max_workers = min(8, len(remote_rows)) or 1
        executor = ThreadPoolExecutor(max_workers=max_workers)
        healthy_remote_rows = []
        try:
            futures = [executor.submit(remote_candidate, row) for row in remote_rows]
            try:
                for future in as_completed(futures, timeout=SATELLITE_ASSIGN_TIMEOUT_SECONDS):
                    remote_score, remote_row = future.result()
                    if remote_row is not None and remote_score > 0:
                        healthy_remote_rows.append((remote_score, remote_row))
            except FuturesTimeoutError:
                pass
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        selected_remote_row = select_weighted_satellite(healthy_remote_rows)
        if selected_remote_row is not None:
            return jsonify({"satellite_url": selected_remote_row["url"], "has_nodes": has_nodes})

    if best_local_row is not None and best_local_score > 0:
        return jsonify({"satellite_url": best_local_row["url"], "has_nodes": has_nodes})
    return jsonify({"satellite_url": None, "has_nodes": has_nodes})


@app.get("/api/satellites")
def satellite_list():
    require_admin()
    init_db()
    now = time.time()
    with connect_db() as conn:
        rows = conn.execute("SELECT * FROM satellites ORDER BY name ASC, id ASC").fetchall()
    return jsonify({"satellites": [satellite_info(row, now) for row in rows]})


@app.get("/api/scaleway/servers")
def scaleway_server_list():
    require_admin()
    scaleway.validate_manage_token()
    payload = scaleway.list_payload()
    servers = payload.get("servers")
    if isinstance(servers, list):
        for server in servers:
            if not isinstance(server, dict):
                continue
            server["node_name"] = node_name_for_ip(str(server.get("public_ip", "") or ""))
    return jsonify(payload)


@app.post("/api/scaleway/servers")
def scaleway_server_create_route():
    require_admin()
    scaleway.validate_manage_token()
    try:
        payload = scaleway.create_payload()
    except ScalewayAPIError as exc:
        abort(exc.status_code, exc.message)
    return jsonify(payload), 201


@app.delete("/api/scaleway/servers/<server_id>")
def scaleway_server_delete_route(server_id: str):
    require_admin()
    scaleway.validate_manage_token()
    try:
        payload = scaleway.delete_payload(server_id)
    except ScalewayAPIError as exc:
        abort(exc.status_code, exc.message)
    return jsonify(payload)


_SCHEDULE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SCHEDULE_TIME_RE = re.compile(r"^\d{2}:\d{2}$")


def load_schedule_entries() -> list[dict]:
    try:
        with open(SCHEDULE_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError):
        abort(500, "Schedule file could not be read")
    return data if isinstance(data, list) else []


def validate_schedule_payload(entries) -> list[dict]:
    if not isinstance(entries, list):
        abort(400, "Expected a list of schedule entries")
    cleaned: list[dict] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            abort(400, f"Entry {index + 1} is not an object")
        date = str(entry.get("date", "")).strip()
        start = str(entry.get("startTime", "")).strip()
        end = str(entry.get("endTime", "")).strip()
        title = str(entry.get("title", "")).strip()
        if not _SCHEDULE_DATE_RE.match(date):
            abort(400, f"Entry {index + 1}: date must be YYYY-MM-DD")
        if not _SCHEDULE_TIME_RE.match(start) or not _SCHEDULE_TIME_RE.match(end):
            abort(400, f"Entry {index + 1}: times must be HH:MM")
        if not title:
            abort(400, f"Entry {index + 1}: title is required")
        cleaned.append(
            {"date": date, "startTime": start, "endTime": end, "title": title}
        )
    cleaned.sort(key=lambda item: (item["date"], item["startTime"]))
    return cleaned


@app.get("/api/schedule")
def schedule_get():
    require_admin()
    return jsonify({"entries": load_schedule_entries(), "name": SCHEDULE_NAME})


@app.post("/api/schedule")
def schedule_save():
    require_admin()
    payload = request.get_json(silent=True)
    if payload is None:
        abort(400, "Invalid JSON body")
    entries = payload.get("entries") if isinstance(payload, dict) else payload
    cleaned = validate_schedule_payload(entries)
    target = Path(SCHEDULE_FILE)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(cleaned, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp, target)
    except OSError as exc:
        abort(500, f"Schedule file could not be written: {exc}")
    return jsonify({"entries": cleaned})


@app.get("/api/satellite/bootstrap.sh")
def satellite_bootstrap_script():
    return Response(
        render_satellite_bootstrap_script(),
        mimetype="text/x-shellscript",
        headers={"Cache-Control": "no-store"},
    )


if __name__ == "__main__":
    init_db()
    ensure_state_task()
    ensure_maintenance_tasks()
    app.run(host="0.0.0.0", port=5000, debug=APP_DEBUG, use_reloader=False, threaded=True)
