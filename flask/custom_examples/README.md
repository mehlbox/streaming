# Eigenes Design für die Startseite

Diese Beispiele sind die Vorlage für eine komplett selbst gestaltete Startseite
des Streams. Du baust nur das Layout — **Player, Ton, Ausfallsicherung,
Zuschauerzählung und Programm setzt der Server ein**.

Enthalten sind vier Dateien:

| Datei | Wird hochgeladen als | Zweck |
| --- | --- | --- |
| `example.html` | `custom.html` | Die Seite selbst. Enthält die Platzhalter. |
| `example.css` | `custom.css` | Deine Stile. Wird als `/custom/style.css` ausgeliefert. |
| `example.js` | `custom.js` | Deine Design-Helfer. Wird als `/custom/script.js` ausgeliefert. |
| `README.md` | — | Diese Anleitung. Bleibt auf deinem Rechner. |

Nur `custom.html` ist Pflicht. CSS und JS sind optional.

---

## 1. Ablauf in fünf Schritten

1. **Beispiele laden.**
   Admin-Bereich → Abschnitt *Eigenes Design* → *Beispieldateien herunterladen*.
   Am schnellsten mit **Alle als ZIP**; einzelne Dateien gehen auch.

2. **Anpassen.**
   `example.html` umbauen, Farben in `example.css` drehen, Helfer in
   `example.js` an- oder abschalten. Die Kommentare in den Dateien sagen an
   jeder Stelle, was geändert werden darf und was nicht.

3. **Hochladen.**
   Admin-Bereich → *Eigenes Design*. Je Dateityp gibt es ein Feld: entweder eine
   Datei auswählen oder den Text direkt in das Textfeld einfügen, dann
   **Speichern**. Beim Speichern prüft der Server die Pflicht-Platzhalter und
   zeigt Warnungen an — er blockiert aber nichts.

4. **Vorschau.**
   Der Knopf **Vorschau** öffnet `/admin/custom/preview`. Die Vorschau zeigt die
   Seite genau so, wie Besucher sie sehen würden — **auch wenn der Schalter noch
   aus ist**. Hier prüfen: Startet das Video? Erscheint der Status-Badge?
   Sieht es auf dem Handy gut aus?

5. **Aktivieren.**
   Schalter *Eigenes Design aktiv* einschalten. Ab sofort bekommen alle Besucher
   von `/` die eigene Seite.

> **Der Admin-Bereich bleibt immer erreichbar.**
> `/admin` rendert nie die eigene Seite. Und wenn `custom.html` fehlt, leer,
> kaputt oder nicht lesbar ist, liefert `/` still die Standardseite aus. Du
> kannst dich also nicht aussperren.

---

## 2. Wie die Platzhalter funktionieren

Der Server **rendert die Datei nicht** — er ersetzt nur Textmarken durch fertige
HTML-Blöcke (einfache Textersetzung, kein Template-System). Das hat drei Folgen,
die man kennen muss:

* Schleifen, Bedingungen oder Ausdrücke gibt es nicht. `{% if %}` bleibt als
  Text stehen.
* **Auch in HTML-Kommentaren wird ersetzt.** Wer `{{STREAM_PLAYER}}` zur
  Erklärung in einen Kommentar schreibt, bekommt dort einen kompletten
  Player-Block. In `example.html` stehen die Namen deshalb überall ohne
  geschweifte Klammern.
* **Platzhalter wirken nur in `custom.html`.** In `custom.css` und `custom.js`
  bleiben sie unverändert stehen und machen dort den Code kaputt.
* **Ersetzt wird jede Fundstelle, nicht nur die erste.** Die drei
  Pflicht-Platzhalter gehören deshalb genau **einmal** in die Datei — sonst gibt
  es doppelte Element-IDs bzw. doppelt geladene Skripte (siehe Abschnitt 4).

### Platzhalter-Tabelle

| Platzhalter | Pflicht | Was der Server einsetzt | Wohin |
| --- | :---: | --- | --- |
| `{{STREAM_BODY_ATTRS}}` | **ja** | Alle `data-*`-Attribute, aus denen `app.js` seine Konfiguration liest (Stream-URLs, Status-Adressen, Node-Name, Debug, Programm-Quelle). | in das `<body>`-Tag |
| `{{STREAM_PLAYER}}` | **ja** | Kompletter Wiedergabe-Block: `#player`, `#video`, `#audio`, Offline-Overlay, Ton-Overlay, Ton-Bedienleiste. | irgendwo im Inhalt |
| `{{STREAM_SCRIPTS}}` | **ja** | `hls.js`, `app.js`, `custom.js` — in genau dieser Reihenfolge und mit den richtigen `defer`-Attributen. | ganz unten, vor `</body>` |
| `{{HTML_ATTRS}}` | nein | Dieselben Attribute, die auch die Standardseite ans `<html>`-Tag schreibt: `data-theme` (Name des Programms) und — nur wenn eine andere als die Standard-Palette eingestellt ist — `data-palette`. Ist nichts zu setzen, wird der Platzhalter durch **nichts** ersetzt. | in das `<html>`-Tag |
| `{{STREAM_HEAD}}` | nein | Meta-Tags, Open-Graph, Favicon, Schriften, `style.css` + `theme.css` **und** den Link auf deine `/custom/style.css`. | in `<head>` |
| `{{STREAM_STATUS}}` | nein | Leiste mit Status-Badge `#status`, Zuschauerzahl `#clients`, Servername `#node-name`, Umschalter `#audio-only`, Debug-Feld `#debug-panel`. | **außerhalb** von `{{STREAM_PLAYER}}` |
| `{{STREAM_SCHEDULE}}` | nein | Programmkarte `#schedule-card` mit Liste `#schedule`. Ohne konfiguriertes Programm wird der Platzhalter durch **nichts** ersetzt. | im Inhalt |
| `{{BASE_CSS}}` | nein | Nur die beiden `<link>`-Elemente auf `style.css` und `theme.css`. Alternative zu `{{STREAM_HEAD}}` für einen komplett selbst gebauten `<head>`. | in `<head>` |
| `{{PAGE_TITLE}}` | nein | Seitentitel als Text. **`{{STREAM_HEAD}}` enthält kein `<title>` — das setzt du selbst.** | in `<title>` |
| `{{SITE_TITLE}}` | nein | Name der Seite (Text). | Textinhalt |
| `{{SITE_SUBTITLE}}` | nein | Untertitel (Text). Kann leer sein. | Textinhalt |
| `{{LOGO_URL}}` | nein | Adresse des Logos (für Attribute maskiert). | `src="…"` |
| `{{LOGO_ALT}}` | nein | Alternativtext des Logos (für Attribute maskiert). | `alt="…"` |
| `{{FOOTER_TEXT}}` | nein | Beschriftung des Fußzeilen-Links (Text). | Textinhalt |
| `{{FOOTER_URL}}` | nein | Ziel des Fußzeilen-Links (für Attribute maskiert). | `href="…"` |
| `{{FOOTER_TAGLINE}}` | nein | Zusatzzeile in der Fußzeile (Text). | Textinhalt |

**Text oder Attribut?** `PAGE_TITLE`, `SITE_TITLE`, `SITE_SUBTITLE`,
`FOOTER_TEXT` und `FOOTER_TAGLINE` sind für **Textinhalt** gedacht.
`LOGO_URL`, `LOGO_ALT` und `FOOTER_URL` sind zusätzlich für **Attributwerte**
maskiert. Setze Textwerte nicht in Attribute — Anführungszeichen im Wert könnten
das HTML zerlegen.

**`{{STREAM_HEAD}}` oder `{{BASE_CSS}}` — nicht beides.** `{{STREAM_HEAD}}`
enthält `{{BASE_CSS}}` bereits. Wer beides einsetzt, lädt `style.css` doppelt.
Wer nur `{{BASE_CSS}}` nimmt, muss Meta-Tags, Favicon und den Link auf
`/custom/style.css` selbst schreiben.

---

## 3. Pflicht-IDs — was `app.js` sucht

`app.js` läuft mit `defer` und bindet sich beim Laden **sofort** an feste IDs.
Diese Elemente stecken alle in `{{STREAM_PLAYER}}`, `{{STREAM_STATUS}}` und
`{{STREAM_SCHEDULE}}` — du musst sie also nie selbst schreiben. Wichtig ist nur:
**nicht umbenennen, nicht doppelt vergeben, nicht per JavaScript austauschen.**

| ID | Kommt aus | Aufgabe |
| --- | --- | --- |
| `player` | `STREAM_PLAYER` | Bezugsrahmen für alle Overlays. Braucht `position: relative`. |
| `video` | `STREAM_PLAYER` | Das Videoelement. |
| `audio` | `STREAM_PLAYER` | Das Audioelement (nur bei konfiguriertem Tonstream). |
| `offline` / `offline-title` / `offline-sub` | `STREAM_PLAYER` | Overlay „Stream offline" samt Texten. |
| `unmute` | `STREAM_PLAYER` | Overlay „Ton aktivieren". Der Knopf darin muss der erste `<button>` bleiben. |
| `audio-controls` / `audio-toggle` | `STREAM_PLAYER` | Bedienung im Nur-Ton-Modus. |
| `status` | `STREAM_STATUS` | Status-Badge. Wechselt zwischen `.status-online` und `.status-offline`. |
| `clients` | `STREAM_STATUS` | Zuschauerzahl. |
| `node-name` | `STREAM_STATUS` | Name des ausliefernden Servers. |
| `audio-only` | `STREAM_STATUS` | Umschalter „nur Audio" (nur wenn Video **und** Ton verfügbar sind). |
| `debug-panel` | `STREAM_STATUS` | Diagnoseausgabe im Debug-Modus. |
| `schedule-card` / `schedule` / `schedule-empty` | `STREAM_SCHEDULE` | Programmkarte, Terminliste, Leer-Hinweis. |

Zwei IDs sind **optional** und in keinem Block enthalten — wer sie will, schreibt
sie selbst ins HTML, `app.js` verkabelt sie dann automatisch:

| ID | Element | Wirkung |
| --- | --- | --- |
| `audio-volume` | `<input type="range" id="audio-volume" min="0" max="1" step="0.01">` | Lautstärkeregler, wird pro Besucher gespeichert. |
| `reload` | `<button type="button" id="reload">Neu laden</button>` | Erzwingt einen sauberen Neustart der Wiedergabe. |

**Die Klasse `.hidden` ist der Ein/Aus-Schalter.** `app.js` blendet die Overlays
darüber ein und aus. Sie kommt aus `style.css`; `example.css` wiederholt die
Regel am Ende als Sicherheitsnetz. Wer sie überschreibt, sieht dauerhaft alle
Overlays gleichzeitig.

**Und ein Attribut-Paar am `<html>`-Tag: `{{HTML_ATTRS}}`.** Es gehört als
`<html lang="de" {{HTML_ATTRS}}>` ganz nach oben und liefert zwei Attribute:

* `data-palette` — daran hängt `theme.css` die Farbpalette
  (`:root[data-palette="…"]`). Fehlt das Attribut, gilt überall die
  Standard-Palette: die eingestellte Farbgebung geht still verloren, und zwar
  auch in den fertigen Blöcken vom Server (Player, Statusleiste, Programm).
  Gesetzt wird es nur, wenn die Einstellung nicht auf `default` steht.
* `data-theme` — der Name des Programms. `app.js` leitet daraus die
  Programmdatei ab, falls `data-schedule-url` fehlt (das Attribut kommt aus
  `{{STREAM_BODY_ATTRS}}` und hat Vorrang).

Der Platzhalter ist optional; der Admin-Bereich warnt nicht, wenn er fehlt.

---

## 4. Was passiert, wenn ich etwas vergesse?

| Fehler | Folge | Warnung im Admin? |
| --- | --- | --- |
| `{{STREAM_BODY_ATTRS}}` fehlt | `app.js` findet keine Stream-Adressen. Der Player startet nicht, der Status bleibt auf „Offline". | ja |
| `{{STREAM_PLAYER}}` fehlt | Es gibt kein Video und kein Overlay. Die Seite lädt, bleibt aber leer. | ja |
| `{{STREAM_SCRIPTS}}` fehlt | Es läuft überhaupt kein Skript. Statisches HTML ohne Funktion. | ja |
| Einer der drei Pflicht-Platzhalter steht **mehrfach** in der Datei | Der Server ersetzt **jede** Fundstelle, nicht nur die erste: ein zweites `{{STREAM_PLAYER}}` erzeugt den kompletten Wiedergabe-Block noch einmal (doppelte Element-IDs, `app.js` verkabelt nur den ersten), ein zweites `{{STREAM_SCRIPTS}}` lädt `hls.js`, `app.js` und `custom.js` doppelt. Also jeden der drei genau **einmal** setzen. | ja |
| `{{STREAM_HEAD}}` **und** `{{BASE_CSS}}` fehlen | Keine Basis-Stile: Overlays liegen sichtbar übereinander, das Video hat kein Seitenverhältnis, deine `custom.css` wird nicht geladen. | nein |
| `<title>` vergessen | Der Browser-Tab zeigt die URL. | nein |
| `{{STREAM_STATUS}}` **innerhalb** von `{{STREAM_PLAYER}}` | Sobald der Stream in einem zweiten Tab übernommen wird, ersetzt `app.js` den Player-Bereich — Status-Badge und Zuschauerzahl verschwinden mit. | nein |
| `data-admin` kommt irgendwo in `custom.html` vor | Steht das Attribut am `<body>`, startet der Player gar nicht: `app.js` hält die Seite dann für den Admin-Bereich. Die Warnung selbst ist ein einfacher **Substring-Test über die gesamte Datei** — sie schlägt also auch an, wenn der Name nur in einem HTML-Kommentar erwähnt wird. Deshalb schreibt `example.html` ihn nirgends am Stück aus. | ja |
| `custom.html` ist nicht UTF-8 | Upload wird mit einer deutschen Fehlermeldung abgelehnt. | Fehlermeldung |
| Datei größer als das Limit (Standard 512 KiB) | Upload wird abgelehnt. | Fehlermeldung |
| `custom.html` gelöscht, Schalter noch an | `/` liefert wieder die Standardseite aus. | ja |
| `custom.html` ist leer (0 Bytes oder nur Leerzeichen) | Zählt wie „nicht hinterlegt": `/` liefert die Standardseite aus, statt eine weiße Seite zu zeigen. Ein Upload mit leerem Inhalt wird ohnehin abgelehnt — zum Entfernen den Löschen-Knopf benutzen. | ja |
| Platzhalter in `custom.css` / `custom.js` benutzt | Bleibt als Text stehen und bricht die Datei. | nein |
| Eigener `const video = …` auf oberster Ebene in `custom.js` | Das **gesamte** eigene Skript bricht ab („Identifier already declared"), weil `app.js` denselben Namen belegt. Lösung: alles in die IIFE aus `example.js` packen. | nein |

Warnungen sind bewusst **keine** harten Fehler: Speichern klappt trotzdem. So
kannst du in mehreren Schritten arbeiten, ohne dass dir der Server dazwischenredet.

---

## 5. Grenzen und Regeln

* **Größe:** je Datei standardmäßig maximal 512 KiB (per `CUSTOM_MAX_UPLOAD_BYTES`
  einstellbar). Große Bilder gehören nicht in die HTML-Datei, sondern auf einen
  Webspace oder in die statischen Dateien.
* **Kodierung:** ausschließlich UTF-8-Text.
* **Kein Template-System:** siehe Abschnitt 2. Das ist Absicht — dadurch kann aus
  einer eigenen Seite keine Server-seitige Code-Ausführung werden.
* **Ablageort:** die Dateien liegen im Datenverzeichnis des Servers
  (Standard `/var/www/data/custom`) und überleben ein Neuaufsetzen des Containers.
* **JavaScript ist erlaubt.** Als Admin darfst du bewusst eigenes HTML und JS
  einsetzen. Sei dir bewusst, dass es bei **allen** Besuchern der Startseite
  läuft — binde nur Quellen ein, denen du vertraust.

---

## 6. Kleine Referenz für eigene Skripte

**Antwort von `/status`** (Adresse steht als `data-status-url` am `<body>`):

```json
{ "live": true, "audio_live": false, "count": 12, "local_count": 5 }
```

**Nützliche Attribute am `<body>`** (per `document.body.dataset` lesbar):

| Attribut | `dataset`-Name | Inhalt |
| --- | --- | --- |
| `data-status-url` | `statusUrl` | Adresse der Statusabfrage |
| `data-audio-status-url` | `audioStatusUrl` | Adresse der Ton-Statusabfrage |
| `data-audio-only` | `audioOnly` | `"1"`, wenn es nur einen Tonstream gibt |
| `data-local-node-name` | `localNodeName` | Name des ausliefernden Servers |
| `data-debug` | `debug` | `"1"`, wenn der Debug-Modus an ist |
| `data-schedule-url` | `scheduleUrl` | Quelle der Programmdaten |

**Empfohlener Weg, den Live-Zustand zu erfahren** — ohne eigene Abfragen, immer
synchron zum Player:

```js
const statusEl = document.getElementById("status");
new MutationObserver(() => {
  const live = statusEl.classList.contains("status-online");
  document.body.classList.toggle("cx-is-live", live);
}).observe(statusEl, { attributes: true, attributeFilter: ["class"] });
```

`example.js` enthält genau das — plus ein eigenes Ereignis `cx:livechange`, auf
das du hören kannst, ohne die Funktion anzufassen.

**Vom Player mitgelieferte CSS-Klassen** (nur stylen, nicht umbenennen):
`.player-wrapper`, `.video-container`, `.video-player`, `.offline-overlay`,
`.offline-box`, `.audio-controls`, `.audio-btn`, `.audio-eq`, `.unmute-overlay`,
`.unmute-btn`, `.player-controls`, `.status-badge`, `.status-online`,
`.status-offline`, `.viewer-count`, `.node-name-tag`, `.control-toggle`,
`.debug-panel`, `.schedule-list`, `.schedule-item`, `.schedule-item.is-today`,
`.schedule-item.is-live`, `.schedule-date`, `.schedule-title`, `.schedule-time`,
`.schedule-tag`, `.schedule-empty`, `.player-locked`, `.hidden`.

---

## 7. Prompt-Bausteine für KI-Assistenten

Lass dir die Seite ruhig von einem Sprachmodell bauen — aber gib ihm die Regeln
mit. Ohne sie baut jedes Modell zuverlässig einen eigenen `<video>`-Tag mit
`hls.js` daneben, und dann funktioniert nichts mehr.

### Baustein A — Grundregeln (immer mitgeben)

> Du baust eine HTML-Startseite für einen Livestream. Die Datei wird **nicht**
> von einem Template-System gerendert. Der Server ersetzt nur feste Textmarken
> per einfacher Textersetzung.
>
> Pflicht — genau einmal und wörtlich einsetzen:
> - `{{STREAM_BODY_ATTRS}}` in das `<body>`-Tag
> - `{{STREAM_PLAYER}}` im Inhalt
> - `{{STREAM_SCRIPTS}}` als letztes vor `</body>`
>
> Optional: `{{HTML_ATTRS}}` (in das `<html>`-Tag), `{{STREAM_HEAD}}` (in
> `<head>`), `{{BASE_CSS}}` (nur die beiden Stylesheet-Links, Alternative zu
> `{{STREAM_HEAD}}` bei komplett selbst gebautem `<head>`),
> `{{STREAM_STATUS}}` (außerhalb von `{{STREAM_PLAYER}}`),
> `{{STREAM_SCHEDULE}}`, `{{PAGE_TITLE}}`, `{{SITE_TITLE}}`,
> `{{SITE_SUBTITLE}}`, `{{LOGO_URL}}`, `{{LOGO_ALT}}`, `{{FOOTER_TEXT}}`,
> `{{FOOTER_URL}}`, `{{FOOTER_TAGLINE}}`.
>
> Verboten:
> - kein eigenes `<video>`, kein `hls.js`, kein `.play()`, kein `fetch` auf
>   `/status` zum Steuern der Wiedergabe
> - die IDs `player`, `video`, `audio`, `offline`, `unmute`, `audio-controls`,
>   `status`, `clients`, `schedule` nicht selbst vergeben oder umbenennen
> - `data-admin` nirgends verwenden, auch nicht in Kommentaren (der Server
>   sucht die Zeichenkette in der gesamten Datei)
> - die Klasse `.hidden` nicht überschreiben
> - keine Platzhalternamen in geschweiften Klammern in Kommentaren — sie werden
>   dort ebenfalls ersetzt
>
> `<title>` muss ich selbst setzen, `{{STREAM_HEAD}}` liefert keinen.

### Baustein B — Design beschreiben

> Gestalte die Seite als [z. B. „ruhige, helle Seite mit viel Weißraum und einer
> tiefblauen Akzentfarbe"]. Aufbau: Kopfzeile mit Logo und Titel, großer
> Player-Bereich, darunter die Statusleiste, dann drei Info-Karten, dann das
> Programm, dann eine schlichte Fußzeile. Responsiv bis 360 px Breite,
> dunkles Design über `prefers-color-scheme`.

### Baustein C — Änderungen an einer bestehenden Seite

> Hier ist meine bestehende `custom.html`. Ändere **nur** [gewünschte Änderung].
> Alle Platzhalter in doppelten geschweiften Klammern müssen unverändert und in
> der gleichen Anzahl erhalten bleiben. `{{STREAM_STATUS}}` darf nicht in
> `{{STREAM_PLAYER}}` hineinrutschen.

### Baustein D — CSS und JS

> Schreibe dazu passendes CSS für `custom.css`. Alle eigenen Klassen mit dem
> Präfix `cx-`. Farben, Abstände und Rundungen als CSS-Variablen `--cx-*` ganz
> oben zusammenfassen. Die Klassen aus dem Player-Block darfst du stylen, aber
> nicht umbenennen. Platzhalter funktionieren in CSS **nicht**.
>
> JavaScript für `custom.js`: nur Gestaltung, keine Player-Logik. Alles in eine
> IIFE packen, weil `app.js` bereits sehr viele globale Namen belegt und ein
> doppelter Name mein komplettes Skript abbricht. Den Live-Zustand über einen
> `MutationObserver` auf `#status` (Klasse `.status-online`) lesen, nicht über
> eigene Abfragen.

### Baustein E — Gegenprüfung vor dem Hochladen

> Prüfe die Datei gegen diese Liste und melde jeden Verstoß:
> 1. Kommen `{{STREAM_BODY_ATTRS}}`, `{{STREAM_PLAYER}}` und `{{STREAM_SCRIPTS}}`
>    je genau einmal vor?
> 2. Steht `{{STREAM_BODY_ATTRS}}` innerhalb des `<body>`-Tags?
> 3. Steht `{{STREAM_SCRIPTS}}` als letztes vor `</body>`?
> 4. Liegt `{{STREAM_STATUS}}` außerhalb von `{{STREAM_PLAYER}}`?
> 5. Gibt es ein `<title>`?
> 6. Gibt es genau eines von `{{STREAM_HEAD}}` oder `{{BASE_CSS}}`?
> 7. Kein eigenes `<video>`, kein `hls.js`, nirgends `data-admin` — auch nicht
>    in einem Kommentar?
> 8. Keine Platzhalternamen in geschweiften Klammern innerhalb von Kommentaren?

---

## 8. Zurück zum Standard

Drei Wege, alle gleich sicher:

* Schalter *Eigenes Design aktiv* ausschalten — die Dateien bleiben erhalten.
* `custom.html` im Admin-Bereich löschen — `/` fällt auf die Standardseite zurück.
* Nichts tun: Eine kaputte oder unlesbare `custom.html` führt automatisch zur
  Standardseite. Der Admin-Bereich unter `/admin` ist davon nie betroffen.
