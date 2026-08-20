# Live Stream

Simple Flask frontend for a live HLS stream with polling-based viewer count, schedule, and a 1‑hour stats graph.

## Quick start

```bash
cp .env.example .env   # then edit SECRET_KEY, STREAMING_HOST, STREAM_KEY, …
docker compose up -d   # COMPOSE_PROFILES in .env selects main/satellite
```

## OBS Studio setup

### 1) Set OBS “Stream” settings

In OBS Studio:

1. **Settings → Stream**
2. **Service**: `Custom...`
3. **Server**: your RTMP ingest URL (example below)
4. **Stream Key**: your stream name (example below)

**Example**

Settings in OBS:

- **Server**: `rtmp://streaming.example.com/stream?key=YOUR_SECRET`
- **Stream Key**: `live`

The `stream` path is the fixed RTMP application name (defined in `nginx.conf`);
the stream key field is the `STREAM_NAME` (default `live`), and the `?key=` value
must match `STREAM_KEY` when one is set. If you publish to a non-default
`RTMP_PORT`, include it in the server URL, e.g.
`rtmp://streaming.example.com:1936/stream?key=YOUR_SECRET`.

### 2) Start streaming

Click **Start Streaming** in OBS. The page will show **Online** once HLS segments are produced.

## Environment variables

- `RTMP_PORT` (default: `1935`; each main profile on one machine needs a distinct port)
- `STREAMING_HOST` (default: `streaming.example.com`; used in Traefik labels)
- `SITE_TITLE` (default: `docker streaming`)
- `SITE_SUBTITLE` (optional: subtitle shown below the site title)
- `STREAM_NAME` (default: `live`)
- `STREAM_KEY` (default: empty; if set, must match the `key` in OBS)
- `HLS_DIR` (default: `/var/www/hls`)
- `HLS_STALE_SECONDS` (default: `15`)
- `ADMIN_TOKEN` (default: empty; required to access the `/admin` page; when unset the page is unavailable)
- `STATE_DB` (default: `/app/state.db`)
- `STATS_SAMPLE_SECONDS` (default: `60`)
- `AUDIO_STREAM_NAME` (optional: name of an audio-only stream; enables the "Nur Audio" toggle)
- `AUDIO_HLS_URL` (optional: full URL to an audio-only HLS playlist; overrides `AUDIO_STREAM_NAME`)
- `AUDIO_INPUT_URL` (optional: input URL for audio-only ffmpeg; defaults to the shared live HLS playlist file)
- `ACCESS_TOKENS` (default: empty; comma-separated static access tokens. Empty means no access control and unchanged behavior — see "Zugang per Link")

## Theme

The site uses a single theme defined in `flask/static/css/theme.css`. To change
the look, edit the CSS variables in the `:root` block there (a few alternative
palettes are included, commented out, to copy from). There is no theme setting in
`.env` and no per-host selection.

## Zugang per Link

Für besondere Veranstaltungen (etwa eine Hochzeit) lässt sich die öffentliche
Startseite so schützen, dass sie nur über einen geheimen Link erreichbar ist.
Wer den Link hat, kommt hinein; alle anderen sehen eine Sperrseite.

**Der Schutz ist im Auslieferungszustand aus.** Ohne Konfiguration verhält sich
jede Seite byte-gleich wie vorher – ein `git pull` ändert an bestehenden
Instanzen nichts. Aktiv wird er erst, wenn er im Admin eingeschaltet wird oder
`ACCESS_TOKENS` in der `.env` gesetzt ist.

### Link erzeugen und widerrufen

Auf der `/admin`-Seite im Abschnitt "Zugang per Link":

1. Zugangsschutz einschalten.
2. Einen Token mit Bezeichnung (z. B. "Einladung Trauung") und optionalem
   Ablaufdatum anlegen. Die Oberfläche zeigt dazu die fertige Einladungs-URL in
   der Form `https://streaming.example.com/access/<token>`.
3. Diese URL verteilen – per Einladung, Messenger oder QR-Code.
4. Zum Sperren eines einzelnen Links den zugehörigen Token widerrufen. Ein
   abgelaufener oder widerrufener Token schaltet niemanden mehr frei.

Beim Aufruf des Links setzt die App ein signiertes Cookie und leitet sofort auf
`/` um. Der Token bleibt dadurch nicht in der Adresszeile stehen und gelangt
nicht über Referer, Screenshots oder den Browser-Verlauf nach außen. Das Cookie
gilt 30 Tage, wird aber bei jedem Seitenaufruf gegen den Token geprüft: Nach
Widerruf oder Ablauf ist der Zugang sofort wieder gesperrt.

Alternativ (oder zusätzlich) nimmt `ACCESS_TOKENS` in der `.env` eine
kommaseparierte Liste statischer Token auf, siehe `.env.example`. Ist die
Variable nicht leer, ist der Schutz aktiv. Diese Token gelten immer und lassen
sich nur durch Ändern der `.env` widerrufen, nicht über die Oberfläche.

Im Admin angelegte Token liegen in der SQLite-Datenbank (`STATE_DB`) und
bewusst **nicht** in `data/` – dieses Verzeichnis liefert nginx öffentlich unter
`/data/` aus.

Auch der Schalter aus dem Admin liegt in dieser Datenbank. Geht `state.db`
verloren – etwa weil das Volume neu angelegt oder die Datei gelöscht wird –,
läuft die bereits gestartete Instanz zwar mit dem zuletzt bekannten Stand
weiter, ein Neustart fällt aber auf "aus" zurück: Die Startseite wäre dann
wieder öffentlich, ohne dass jemand etwas umgestellt hätte. Für
Veranstaltungen, bei denen ein Leck nicht hinnehmbar ist, deshalb
`ACCESS_TOKENS` in der `.env` setzen – dieser Weg fasst die Datenbank nie an
und ist davon nicht betroffen.

### Was gesperrt wird und was nicht

- Gesperrt ist `/`, also die Startseite – die Standardseite ebenso wie eine
  eigene Seite aus `data/custom/`. Ohne gültiges Zugangs-Cookie antwortet die
  App mit HTTP 403 und der Sperrseite.
- Gesperrt ist außerdem der Direktabruf `/data/custom/…` in `nginx.conf`. Die
  eigene Startseite wird über `/` ausgeliefert und unterliegt dort dem
  Zugangsschutz; ohne diese Regel ließe sich `custom.html` trotz gesperrter
  Startseite als Quelldatei herunterladen. Der Rest von `/data/` (etwa
  `schedule-default.json`) bleibt wie bisher öffentlich.
- `/admin` bleibt immer erreichbar. Die Admin-Seite hat mit `ADMIN_TOKEN` ihre
  eigene Authentifizierung, und man muss sich auch dann noch einloggen können,
  wenn man sich beim Zugangsschutz selbst ausgesperrt hat. Eine angemeldete
  Admin-Sitzung umgeht den Zugangsschutz immer. Ist `ADMIN_TOKEN` allerdings
  leer und der Zugangsschutz an, kommt man weder auf `/` noch in den Admin –
  dann hilft nur `ACCESS_TOKENS` in der `.env`.
- Die Satelliten-Endpunkte (`/api/satellite/*`) und Scaleway (`/api/scaleway/*`)
  bleiben unberührt; sie haben eigene Schlüssel.
- `/status` und `/audio-status` bleiben absichtlich offen. Sie verraten nur, ob
  gerade gesendet wird, und die Zuschauerzahlen – keine Inhalte. Vor allem aber
  hängen Satelliten und Monitoring daran: Ein Satellit fragt den Status des
  Hauptservers ab, ohne je ein Zugangs-Cookie zu besitzen. Würde man diese
  beiden Endpunkte sperren, fiele die Satellitenverteilung aus und die
  Überwachung wäre blind.

### Grenzen des Schutzes

Ehrlich gesagt: Der Schutz hält ungebetene Gäste fern, nicht entschlossene
Angreifer.

nginx gibt die HLS-Segmente unter `/hls/` frei, sobald *irgendein*
Viewer-Cookie (`stream_viewer`) gesetzt ist – der Wert wird nicht geprüft. Die
Sperrseite setzt dieses Cookie bewusst nicht, ein Besucher ohne Zugangslink
bekommt also weder Player noch Segmente. Wer sich das Cookie aber selbst im
Browser setzt und die Pfade der Playlist kennt (etwa `/hls/live.m3u8`), kann
die Segmente direkt abrufen.

Gesperrt ist außerdem der Direktabruf der Custom-Startseite unter
`/data/custom/…` (nginx: `deny all`) – sonst wäre der Seiteninhalt trotz
aktiver Sperre lesbar. Die daraus erzeugten Dateien `/custom/style.css` und
`/custom/script.js` liefert Flask bei aktivem Schutz ebenfalls nur an
Freigeschaltete aus.

Ein dichter Schutz bräuchte eine echte Autorisierung pro Segment, zum Beispiel
signierte URLs oder `auth_request` in nginx. Das ist hier bewusst nicht
umgesetzt, weil die Satelliten die Segmente ohne Nutzerkontext weiterverteilen.

**Der Token steht in Logdateien.** Er wird im Pfad übertragen, und Zugriffslogs
sind die dauerhafteste Ablage überhaupt – anders als Browser-Verlauf oder
Referer lässt sich ein Log nicht durch die Weiterleitung entschärfen.
`nginx.conf` schaltet das Zugriffslog für `/access…` deshalb ab
(`access_log off;`), sodass der Einladungslink nicht mehr im nginx-Log landet.
Zwei Stellen bleiben:

- Das **gunicorn-Log** protokolliert den Pfad weiterhin, also
  `"GET /access/<token> HTTP/1.1"`. Es geht in die Docker-json-Logs des
  `web`-Containers und ist über `docker compose logs` lesbar.
- Die Notform `/?access=<token>` (ein Token direkt an die Startseite gehängt)
  läuft über `location /` und wird von nginx normal geloggt. Für verteilte
  Einladungen deshalb immer die `/access/<token>`-URL aus dem Admin benutzen.

Wer Logs länger aufbewahrt oder außer Haus gibt, sollte das einkalkulieren:
Ein Token aus dem Log schaltet frei, bis er widerrufen wird.

**Der Schalter greift nicht sofort in allen Prozessen.** gunicorn läuft mit
mehreren Workern, und jeder liest den Zustand nur alle `STATE_CACHE_SECONDS`
(Standard 10 Sekunden) neu aus der Datenbank. Nach dem Einschalten kann ein
anderer Worker also bis zu 10 Sekunden lang weiterhin die offene Startseite
ausliefern – samt Viewer-Cookie, das dann 30 Tage gilt. Den Schutz deshalb
**vor** der Veranstaltung einschalten, nicht in dem Moment, in dem es darauf
ankommt.

**Fällt die Datenbank aus, sperrt der Schutz auch gültige Gäste aus.** Ist
`state.db` nicht lesbar, hält die laufende Instanz zwar den zuletzt bekannten
Zustand „an“ – die Token selbst stehen aber ebenfalls in dieser Datenbank und
lassen sich dann nicht mehr prüfen. Ein Besucher mit gültigem Zugangs-Cookie
bekommt in diesem Fall die Sperrseite. Das behebt sich von selbst, sobald die
Datei wieder da ist; der Admin-Bereich bleibt die ganze Zeit erreichbar.

## Betrieb hinter Traefik (X-Forwarded-Proto)

Traefik terminiert TLS und spricht intern per `http` mit nginx. `$scheme` ist
in nginx deshalb immer `http`. Früher setzte `nginx.conf` den Header stur auf
`X-Forwarded-Proto $scheme` und überschrieb damit das korrekte `https` von
Traefik – `request_external_base_url()` in `app.py` baute daraus `http://…`,
sodass `og:url` und die Link-Vorschauen in Telegram oder WhatsApp auf die
falsche URL zeigten.

`nginx.conf` löst das jetzt über eine `map`: Ein eingehender
`X-Forwarded-Proto` wird übernommen, und nur wenn gar keiner ankommt – also
ohne Reverse-Proxy davor – gilt weiterhin `$scheme`. Ein direkt erreichbarer
nginx verhält sich damit unverändert; es ist keine Anpassung an der `.env` oder
an Traefik nötig.

Übernommen wird der Wert allerdings nicht roh, sondern auf `http` bzw. `https`
normalisiert. Ohne Proxy davor kann den Header nämlich jeder Client selbst
setzen, und ein erfundenes `X-Forwarded-Proto: evil` landete sonst als
`evil://…` in `og:url`. Alles, was weder mit `http` noch mit `https` beginnt,
fällt deshalb auf `$scheme` zurück. Für echte Proxys ändert das nichts: Traefik
schickt `https`, verkettete Proxys eine Liste wie `https, http`, aus der der
erste Eintrag zählt.

## Multiple Compose instances

Use a separate folder for each site. Compose derives the project name from the
folder name, so containers, networks, volumes, local state, certificate caches,
and Traefik resources remain separate automatically. Use distinct folder base
names, such as `streaming` and `stream2`.

For example, keep the existing site in `/docker/streaming` and clone or copy the
repository into `/docker/stream2`. In `/docker/stream2/.env`, change at least:

```dotenv
STREAMING_HOST=stream2.example.com
RTMP_PORT=1936
SECRET_KEY=use-a-distinct-random-secret
STREAM_KEY=use-a-distinct-obs-stream-key
```

If the second site uses satellites, also set:

```dotenv
SATELLITE_BOOTSTRAP_ORIGIN_URL=https://stream2.example.com
SATELLITE_BOOTSTRAP_NAME_PREFIX=stream2-node
SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE=https://{name}.example.com/hls
SATELLITE_API_KEY=use-a-distinct-satellite-secret
SCW_SERVER_NAME_PREFIX=stream2-instance
```

Start each site from its own folder:

```bash
cd /docker/streaming
docker compose up -d

cd /docker/stream2
docker compose up -d
```

Publish OBS for the first site to port `1935` and the second site to port
`1936`, for example `rtmp://stream2.example.com:1936/stream?key=...`.

The external `traefik` network remains shared intentionally. Satellite-profile
instances must also use distinct `SATELLITE_PORT` values when they bind ports
on the same machine. Set a distinct `CADDY_CERTIFICATES_DIR` for each edge
instance when multiple edge agents run on the same machine.

## Audio-only stream (server-generated)

The docker compose setup includes an `audio` ffmpeg container that reads the shared live HLS playlist by default (or `AUDIO_INPUT_URL` if set) and writes an audio-only HLS playlist at `/hls/audio.m3u8` using AAC. The UI toggle is enabled by `AUDIO_STREAM_NAME=audio`.

If you prefer RTMP input or need a different source, set `AUDIO_INPUT_URL` to your desired URL.

## Satellite bootstrap

The main server can expose a one-shot installer script for fresh satellite hosts.

Set these on the main server:

- `SATELLITE_API_KEY` with the shared satellite secret
- `SATELLITE_BOOTSTRAP_TOKEN` with a separate download token for the installer endpoint
- `SATELLITE_BOOTSTRAP_ORIGIN_URL=https://streaming.example.com` if the main app is behind Traefik or another TLS terminator
- `SATELLITE_BOOTSTRAP_PUBLIC_URL_TEMPLATE=https://{name}.example.com/hls` so the main app can assign `node1`, `node2`, ...

Then a new server can join with a single command:

```bash
curl -fsSL "https://streaming.example.com/api/satellite/bootstrap.sh?token=BOOTSTRAP_TOKEN" | sh
```

For cloud-init based provisioning, see [satellite/cloud-init.example.yaml](satellite/cloud-init.example.yaml).

Notes:

- Docker is not required on the satellite VM. The installer sets up `nginx`, `caddy`, `python3`, a virtualenv, and a system service directly on the host.
- The bootstrap endpoint assigns the node name and `public_url` itself and reuses the same node number for known IPs via the persisted JSON node map.
- During bootstrap, the installer sizes `SATELLITE_MAX_VIEWERS` from the node's designed/booked uplink (`SATELLITE_DESIGNED_BANDWIDTH_MBPS`): it subtracts the safety margin (`SATELLITE_CAPACITY_MARGIN_PERCENT`, default `20`%) and divides by the assumed per-viewer bandwidth (`SATELLITE_VIEWER_MBPS`, default `3.5`). For Scaleway nodes the main app injects the designed uplink per server via cloud-init. If the designed uplink is unknown (`0`) or you set `SATELLITE_MAX_VIEWERS` explicitly before running the installer, that static value is used instead.
- `public_url` must use `https://`. The satellite obtains and renews its own certificate locally through Caddy. After Caddy creates the cert, the satellite agent uploads the Caddy certificate storage files back to the main server cache (`SATELLITE_CERT_CACHE_DIR`, default next to `STATE_DB`). In Docker Compose, `./satellite-certs` is mounted into the web container as `/satellite-certs`, and the satellite profile mounts the host Caddy cert directory into the agent container read-only. Future bootstraps restore that cache before starting Caddy, so a recreated node can reuse the certificate.
- If the main app is behind a reverse proxy, set `SATELLITE_BOOTSTRAP_ORIGIN_URL` so satellites pull HLS from the public HTTPS origin instead of an internal HTTP URL that may redirect.
- The installer writes its files to `/opt/streaming-satellite`, configures local nginx on loopback, configures Caddy for public HTTPS, and starts the agent automatically.
- You can still override installer-local defaults at execution time, for example `INSTALL_DIR=/srv/sat1 SATELLITE_PORT=8088 ... | sh`.

## Scaleway provisioning

The `/admin` page (gated by `ADMIN_TOKEN`) includes a Scaleway section that can create and delete managed Instances for satellite nodes.

Set these on the main server to enable it:

- `SCW_MANAGE_TOKEN` to enable the feature on the server side
- `SCW_SECRET_KEY` with your Scaleway API secret
- `SCW_DEFAULT_PROJECT_ID` for the target Scaleway project
- optionally `SCW_DEFAULT_ZONE`, `SCW_DEFAULT_COMMERCIAL_TYPE`, `SCW_DEFAULT_IMAGE`, `SCW_ROOT_VOLUME_TYPE`, `SCW_ROOT_VOLUME_SIZE_GB`, `SCW_SERVER_NAME_PREFIX`, and `SCW_SERVER_LIMIT`

Behavior:

- The backend caps the number of managed Scaleway servers at `SCW_SERVER_LIMIT` (default `100`, clamped to `1`–`100`).
- Created instances are named automatically as `instance1`, `instance2`, ...
- New Instances receive the current [satellite/cloud-init.example.yaml](satellite/cloud-init.example.yaml) as Scaleway `cloud-init` user-data, and the backend reads the `cloud-init` key back from the Scaleway API before reporting success.
- The created VM still uses the existing bootstrap flow, so the main server auto-assigns `node1`, `node2`, ... by IP and persists the mapping in the JSON node map.
- Root storage defaults to cheap local SSD (`l_ssd`) with `10 GB`, which matches the low-cost local-storage setup better than block storage.
- The UI does not expose image selection; it always creates nodes from `SCW_DEFAULT_IMAGE` (default `ubuntu_noble`, i.e. Ubuntu 24.04).
- This integration currently uses the Scaleway secret key for API requests; the access key is not required by the HTTP calls themselves.

## Notes

- The schedule is edited on the `/admin` page ("Programm" editor) and persisted as JSON at `/var/www/data/schedule-<SCHEDULE_NAME>.json` (default `schedule-default.json`), served from `/data/`. The viewer page fetches it and renders upcoming entries; the `/api/schedule` endpoints back the editor.
- The offline-overlay messages are still defined in `flask/static/js/app.js` (`updateOfflineMessage`).
- The stats graph reads `/stats?minutes=60` and draws a small canvas chart.
