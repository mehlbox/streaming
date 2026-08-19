/* =============================================================================
   BEISPIEL-SKRIPT  (example.js  ->  wird als custom.js hochgeladen)
   =============================================================================

   WAS IST DAS?
   Dein eigenes JavaScript. Es wird oeffentlich unter /custom/script.js
   ausgeliefert und vom Server als LETZTES Skript eingebunden:

       1. hls.js    (Wiedergabe-Bibliothek)
       2. app.js    (die komplette Player-Logik)
       3. custom.js (diese Datei)

   Alle drei laufen erst, wenn die Seite fertig geparst ist. Wenn dieser Code
   startet, steht das gesamte HTML bereits - ein Warten auf DOMContentLoaded ist
   nicht noetig (schadet aber auch nicht).

   -----------------------------------------------------------------------------
   WAS HIER NICHT HINGEHOERT  -  UND WARUM
   -----------------------------------------------------------------------------
   Diese Datei ist fuer GESTALTUNG da, nicht fuer die Wiedergabe. Alles, was mit
   dem Stream selbst zu tun hat, macht app.js bereits - und zwar deutlich
   gruendlicher, als es auf den ersten Blick aussieht.

   NICHT SELBST BAUEN:
     * new Hls(...) oder hls.loadSource(...)
       -> app.js waehlt zwischen hls.js und der nativen Wiedergabe des Browsers,
          kennt Sonderfaelle (Firefox, iOS/Safari) und raeumt Instanzen auf.
     * video.play() / video.pause() / video.src = ...
       -> es gibt eine Autostart-Logik mit Zaehlwerk gegen Endlosschleifen, eine
          Stummschalt-Absicht pro Besucher und eine Live-Kante, auf die
          nachsynchronisiert wird. Ein eigener play()-Aufruf kaempft dagegen an.
     * eigenes Abfragen von /status zum Starten oder Stoppen der Wiedergabe
       -> app.js pollt bereits und kennt zusaetzlich den Zustand des Tonstreams.
     * das Ein- und Ausblenden von #offline, #unmute oder #audio-controls
       -> diese Overlays werden ueber die Klasse .hidden gesteuert. Wer sie von
          Hand anfasst, sieht bald "Ton aktivieren" ueber einem laufenden Video.
     * Umbauen oder Ersetzen des Teilbaums von #player
       -> app.js ersetzt diesen Bereich selbst, wenn der Stream in einem zweiten
          Tab uebernommen wird. Deine Aenderungen waeren dann weg.
     * Umschalten auf einen anderen Ausliefer-Server (Failover)
       -> passiert automatisch, inklusive Erkennung haengender Wiedergabe.

   STATT DESSEN: sich an die vorhandene Logik ANHAENGEN. Wie das geht, zeigen
   die Bausteine 4 bis 6 weiter unten.

   -----------------------------------------------------------------------------
   DIE WICHTIGSTE REGEL DIESER DATEI
   -----------------------------------------------------------------------------
   ALLES IN EINE IIFE PACKEN - also in die Klammerfunktion, die weiter unten
   beginnt. Grund: app.js ist ein klassisches Skript und legt auf oberster Ebene
   sehr viele Namen an (video, audio, statusEl, hls, clamp, sleep, isLive ...).
   Diese Namen teilen sich beide Skripte. Schreibst du hier auf oberster Ebene

       const video = document.getElementById("video");

   dann bricht dein GESAMTES Skript mit "Identifier 'video' has already been
   declared" ab - noch bevor die erste Zeile laeuft. Innerhalb der IIFE kann das
   nicht passieren, dort sind deine Namen privat.

   Aus dem gleichen Grund gilt: die Variablen aus app.js sind zwar technisch
   erreichbar, aber sie sind KEINE oeffentliche Schnittstelle. Sie koennen sich
   jederzeit aendern. Nutze die dokumentierten Wege unten.
   ========================================================================== */

(function () {
  "use strict";

  /* ===========================================================================
     0. STELLSCHRAUBEN  -  HIER DREHEN
     ---------------------------------------------------------------------------
     Kleine Werte, die man beim Anpassen am ehesten aendern will. Weiter unten
     wird nur noch auf sie verwiesen.
     ======================================================================== */
  const CONFIG = {
    // Wie weit muss ein Element ins Bild gescrollt sein, bevor es einblendet?
    revealThreshold: 0.15,
    // Soll zusaetzlich zum Beobachten des Status-Badges /status abgefragt
    // werden? Normalerweise NICHT noetig - siehe Baustein 5.
    pollStatus: false,
    // Abstand der Statusabfrage in Millisekunden (nur wenn pollStatus true ist).
    pollIntervalMs: 15000,
    // Programm-Abschnitt ausblenden, wenn es keine Termine gibt?
    hideEmptySchedule: true
  };

  // Zwei Kurzformen, damit es weiter unten lesbar bleibt.
  const $ = (selector, root) => (root || document).querySelector(selector);
  const $$ = (selector, root) => Array.from((root || document).querySelectorAll(selector));


  /* ===========================================================================
     1. EINBLENDEN BEIM SCROLLEN
     ---------------------------------------------------------------------------
     Reine Gestaltung. Jedes Element mit der Klasse .cx-reveal bekommt beim
     Hereinscrollen zusaetzlich .cx-visible; das Aussehen steht in example.css.

     WICHTIG - warum die Markierung .cx-reveal-ready?
     Die Startunsichtbarkeit im CSS haengt an dieser Markierung. Faellt dieses
     Skript aus (Fehler, blockiertes JavaScript, alter Browser), wird sie nie
     gesetzt - und die Inhalte sind ganz normal sichtbar. Inhalte, die ohne
     JavaScript unsichtbar bleiben, sind ein echter Fehler, kein Effekt.

     UND: gib .cx-reveal nur an SCHMUCK, nie an funktionale Bereiche. Der Player
     und die Statusleiste tragen die Klasse in example.html bewusst nicht - was
     der Besucher zum Zuschauen braucht, darf nicht davon abhaengen, dass ein
     Effekt sauber durchlaeuft.

     AENDERN: ja, gern. ENTFERNEN: ja, dann auch Abschnitt 9 in example.css.
     ======================================================================== */
  function setupScrollReveal() {
    const targets = $$(".cx-reveal");
    if (!targets.length) return;

    // Kein IntersectionObserver (sehr alte Browser)? Dann bleibt alles sichtbar.
    if (!("IntersectionObserver" in window)) return;

    // Respektiert die Systemeinstellung "Bewegung reduzieren".
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced) return;

    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add("cx-visible");
        observer.unobserve(entry.target);   // einmal reicht
      });
    }, { threshold: CONFIG.revealThreshold });

    // Reihenfolge mit Absicht: erst muss der Beobachter stehen, danach darf das
    // CSS die Elemente unsichtbar starten lassen. Andersherum bliebe der Inhalt
    // dauerhaft unsichtbar, falls die Zeile davor einen Fehler wirft.
    document.documentElement.classList.add("cx-reveal-ready");
    targets.forEach((el) => observer.observe(el));
  }


  /* ===========================================================================
     2. UMSCHALTER HELL / DUNKEL
     ---------------------------------------------------------------------------
     Setzt data-cx-theme am <body> auf "dark" oder "light" und merkt sich die
     Wahl im Browser. Die Farben dazu stehen in example.css, Abschnitt 10.

     Ohne gespeicherte Wahl entscheidet die Systemeinstellung des Besuchers -
     dafuer wird gar kein JavaScript gebraucht, das macht das CSS allein.

     AENDERN: Symbole, Speicherort, Beschriftung. Wer keinen Umschalter will,
     loescht diese Funktion und den Knopf im HTML.
     ======================================================================== */
  function setupThemeToggle() {
    const button = $("[data-cx-theme-toggle]");
    if (!button) return;

    const icon = $("[data-cx-theme-icon]", button) || button;
    const storageKey = "cxTheme";

    const apply = (mode) => {
      if (mode === "dark" || mode === "light") {
        document.body.dataset.cxTheme = mode;
      } else {
        document.body.dataset.cxTheme = "auto";
      }
      icon.textContent = mode === "dark" ? "☾" : (mode === "light" ? "☀" : "◐");
      button.setAttribute("aria-pressed", mode === "dark" ? "true" : "false");
    };

    // localStorage kann im privaten Modus mancher Browser werfen - abfangen.
    let stored = null;
    try {
      stored = window.localStorage.getItem(storageKey);
    } catch (error) {
      stored = null;
    }
    apply(stored || "auto");

    button.addEventListener("click", () => {
      const systemDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
      const current = document.body.dataset.cxTheme || "auto";
      // auto -> Gegenteil der Systemeinstellung, danach hin und her.
      let next;
      if (current === "dark") next = "light";
      else if (current === "light") next = "dark";
      else next = systemDark ? "light" : "dark";

      apply(next);
      try {
        window.localStorage.setItem(storageKey, next);
      } catch (error) {
        /* Speichern nicht moeglich - die Wahl gilt dann nur fuer diesen Besuch. */
      }
    });
  }


  /* ===========================================================================
     3. JAHRESZAHL IM FUSSBEREICH
     ---------------------------------------------------------------------------
     Das kleinste sinnvolle Beispiel: ein Element im HTML markieren, hier
     befuellen. So bleibt das HTML frei von Werten, die veralten.
     ======================================================================== */
  function setupFooterYear() {
    $$("[data-cx-year]").forEach((el) => {
      el.textContent = String(new Date().getFullYear());
    });
  }


  /* ===========================================================================
     4. AN DIE ZENTRALE LOGIK ANHAENGEN  -  DER EMPFOHLENE WEG
     ---------------------------------------------------------------------------
     DAS IST DER WICHTIGSTE ABSCHNITT DIESER DATEI.

     Frage: "Wie erfahre ich, ob der Stream gerade live ist?"
     Falsche Antwort: selbst /status abfragen und einen eigenen Zustand pflegen.
     Richtige Antwort: dem zusehen, was app.js ohnehin schon tut.

     app.js schreibt den Zustand in den Status-Badge #status:
        live:    <div id="status" class="status-badge status-online">● Online</div>
        offline: <div id="status" class="status-badge status-offline">● Offline</div>

     Ein MutationObserver auf dessen Klassenliste erfaehrt das ohne eine einzige
     zusaetzliche Netzwerkanfrage und immer synchron zum Player.

     Diese Funktion tut damit zweierlei:
       a) sie setzt .cx-is-live am <body>  -> reines CSS kann darauf reagieren
       b) sie loest das Ereignis "cx:livechange" aus -> eigener Code kann darauf
          hoeren, ohne diese Funktion anzufassen:

            document.addEventListener("cx:livechange", (event) => {
              console.log("live?", event.detail.live);
            });

     NUR LESEN, NIE SCHREIBEN: den Inhalt von #status nicht selbst aendern -
     app.js ueberschreibt ihn beim naechsten Zustandswechsel ohnehin.
     ======================================================================== */
  function setupLiveWatcher() {
    const statusEl = $("#status");
    // Kein Status-Badge auf der Seite? Dann fehlt der Platzhalter fuer die
    // Statusleiste im HTML - hier gibt es dann schlicht nichts zu beobachten.
    if (!statusEl) return;

    let lastLive = null;

    const readLive = () => statusEl.classList.contains("status-online");

    const publish = () => {
      const live = readLive();
      if (live === lastLive) return;        // nur echte Wechsel melden
      lastLive = live;

      document.body.classList.toggle("cx-is-live", live);
      document.dispatchEvent(new CustomEvent("cx:livechange", {
        detail: { live: live }
      }));
    };

    // Sofort einmal auswerten (der Badge steht schon im HTML) ...
    publish();

    // ... und danach jede Aenderung der Klassenliste mitnehmen.
    const observer = new MutationObserver(publish);
    observer.observe(statusEl, { attributes: true, attributeFilter: ["class"] });
  }


  /* ===========================================================================
     4b. BEISPIEL: AUF DEN LIVE-WECHSEL REAGIEREN
     ---------------------------------------------------------------------------
     Genau so haengt man eigene Gestaltung an den Streamzustand. Hier wird nur
     die Ueberschrift im Hero ausgetauscht - ersetze das durch das, was deine
     Seite braucht (Banner einblenden, Farbe wechseln, Konfetti, was auch immer).
     ======================================================================== */
  function setupLiveHeadline() {
    const headline = $(".cx-hero-title");
    if (!headline) return;

    const offlineText = headline.textContent;
    document.addEventListener("cx:livechange", (event) => {
      headline.textContent = event.detail.live ? "Wir sind live" : offlineText;
    });
  }


  /* ===========================================================================
     4c. BEISPIEL: ZUSCHAUERZAHL MITLESEN
     ---------------------------------------------------------------------------
     Dieselbe Technik, anderes Element: app.js schreibt die aktuelle Zahl als
     Text nach #clients (Format "👥 12 Online"). Wer die reine Zahl braucht,
     beobachtet den Textinhalt statt der Klassen.

     Standardmaessig passiert hier nichts Sichtbares - der Baustein ist als
     Vorlage gedacht.
     ======================================================================== */
  function setupViewerWatcher() {
    const clientsEl = $("#clients");
    if (!clientsEl) return;

    const readCount = () => {
      const match = /(\d+)/.exec(clientsEl.textContent || "");
      return match ? Number(match[1]) : 0;
    };

    const observer = new MutationObserver(() => {
      const count = readCount();
      document.dispatchEvent(new CustomEvent("cx:viewers", { detail: { count: count } }));
      // Beispiel fuer eigene Gestaltung - einkommentieren und anpassen:
      // document.body.classList.toggle("cx-is-busy", count >= 50);
    });
    observer.observe(clientsEl, { childList: true, characterData: true, subtree: true });
  }


  /* ===========================================================================
     5. NOTFALL-WEG: /status SELBST ABFRAGEN
     ---------------------------------------------------------------------------
     Nur einsetzen, wenn du Angaben brauchst, die NICHT im Status-Badge stehen -
     etwa den Zustand des reinen Tonstreams oder die Zahl der Zuschauer ueber
     alle Server hinweg. Fuer "ist live?" ist Baustein 4 immer die bessere Wahl.

     Die Antwort von /status sieht so aus:
         { "live": true, "audio_live": false, "count": 12, "local_count": 5 }

     Die Adresse NICHT fest verdrahten: der Server haengt sie als
     data-status-url an den <body>, damit sie sich zentral aendern laesst.
     Genauso stehen dort unter anderem:
         data-audio-status-url, data-local-node-name, data-audio-only,
         data-debug, data-schedule-url

     Bitte sparsam abfragen. Jeder Besucher fragt zusaetzlich zu app.js an -
     bei einer gut besuchten Uebertragung summiert sich das.
     ======================================================================== */
  function setupStatusPolling() {
    if (!CONFIG.pollStatus) return;

    const url = document.body.dataset.statusUrl || "/status";

    const tick = () => {
      fetch(url, { cache: "no-store" })
        .then((response) => (response.ok ? response.json() : null))
        .then((data) => {
          if (!data) return;
          document.dispatchEvent(new CustomEvent("cx:status", { detail: data }));
          // Beispiel: nur den Tonstream beruecksichtigen
          // document.body.classList.toggle("cx-audio-live", !!data.audio_live);
        })
        .catch(() => {
          /* Netzfehler ignorieren - der naechste Durchlauf versucht es erneut. */
        });
    };

    tick();
    window.setInterval(tick, CONFIG.pollIntervalMs);
  }


  /* ===========================================================================
     6. PROGRAMM: LEEREN ABSCHNITT AUSBLENDEN
     ---------------------------------------------------------------------------
     Die Programmkarte startet mit der Klasse .hidden und wird von app.js
     sichtbar gemacht, sobald Termine geladen sind. Sind keine da, bleibt in
     deinem Layout sonst eine Ueberschrift ohne Inhalt stehen.

     Beobachtet wird also nur - das Ein- und Ausblenden der KARTE bleibt Sache
     von app.js. Hier wird ausschliesslich der selbst gebaute Rahmen drumherum
     versteckt.

     Mitversteckt werden die Navigationslinks auf diesen Abschnitt. Sonst bleibt
     im Kopfbereich ein toter Link stehen: ein Sprung auf einen versteckten
     Abschnitt bewegt die Seite nicht, der Klick sieht wie ein Fehler aus.
     ======================================================================== */
  function setupScheduleSection() {
    if (!CONFIG.hideEmptySchedule) return;

    const section = $("#cx-schedule-section");
    if (!section) return;

    // Alle Links, die auf diesen Abschnitt zeigen - egal wo sie stehen.
    const links = $$('a[href="#' + section.id + '"]');
    const setHidden = (hidden) => {
      section.hidden = hidden;
      links.forEach((link) => { link.hidden = hidden; });
    };

    const card = $("#schedule-card");

    // Gar keine Programmkarte? Dann ist das Programm nicht konfiguriert und der
    // Platzhalter wurde durch nichts ersetzt -> Abschnitt dauerhaft ausblenden.
    if (!card) {
      setHidden(true);
      return;
    }

    const sync = () => {
      setHidden(card.classList.contains("hidden"));
    };

    sync();
    const observer = new MutationObserver(sync);
    observer.observe(card, { attributes: true, attributeFilter: ["class"] });
  }


  /* ===========================================================================
     7. COUNTDOWN
     ---------------------------------------------------------------------------
     Klassischer Design-Helfer ohne jeden Bezug zum Player. Aktiv wird er, wenn
     im HTML ein Element mit dem Zeitpunkt steht, zum Beispiel:

         <p data-cx-countdown="2026-12-24T18:00:00+01:00">
           Noch <span data-cx-countdown-value></span> bis zum Start
         </p>

     Der Zeitpunkt gehoert in ISO-Schreibweise MIT Zeitzone - sonst rechnen
     Besucher in anderen Zeitzonen falsch.

     Ist die Zeit abgelaufen, wird der Text ersetzt und der Zaehler gestoppt.
     ======================================================================== */
  function setupCountdowns() {
    const nodes = $$("[data-cx-countdown]");
    if (!nodes.length) return;

    const format = (ms) => {
      const total = Math.max(0, Math.floor(ms / 1000));
      const days = Math.floor(total / 86400);
      const hours = Math.floor((total % 86400) / 3600);
      const minutes = Math.floor((total % 3600) / 60);
      const seconds = total % 60;
      const pad = (value) => String(value).padStart(2, "0");
      const clock = `${pad(hours)}:${pad(minutes)}:${pad(seconds)}`;
      if (days === 1) return `1 Tag ${clock}`;
      if (days > 1) return `${days} Tage ${clock}`;
      return clock;
    };

    nodes.forEach((node) => {
      const target = new Date(node.dataset.cxCountdown || "");
      if (Number.isNaN(target.getTime())) {
        // Ungueltiges Datum still uebergehen, statt eine Fehlermeldung anzuzeigen.
        return;
      }
      const output = $("[data-cx-countdown-value]", node) || node;

      // timer wird VOR tick() angelegt: der erste Aufruf passiert sofort und
      // darf den Zaehler bereits stoppen duerfen, wenn der Termin vorbei ist.
      let timer = null;

      const tick = () => {
        const remaining = target.getTime() - Date.now();
        if (remaining <= 0) {
          if (timer !== null) window.clearInterval(timer);
          node.textContent = "Es geht los.";
          return;
        }
        output.textContent = format(remaining);
      };

      tick();
      if (target.getTime() > Date.now()) timer = window.setInterval(tick, 1000);
    });
  }


  /* ===========================================================================
     8. START
     ---------------------------------------------------------------------------
     Jeder Baustein steht fuer sich und prueft selbst, ob er etwas zu tun hat.
     Nicht Gebrauchtes einfach auskommentieren oder loeschen.

     Der try/catch-Rahmen ist Absicht: ein Fehler in einem Design-Helfer soll
     niemals den Rest der Seite mitreissen. Die Wiedergabe selbst laeuft in
     app.js und ist davon ohnehin unabhaengig - eine kaputte custom.js kann den
     Stream also nicht anhalten.
     ======================================================================== */
  const bootstrap = [
    setupScrollReveal,
    setupThemeToggle,
    setupFooterYear,
    setupLiveWatcher,
    setupLiveHeadline,
    setupViewerWatcher,
    setupStatusPolling,
    setupScheduleSection,
    setupCountdowns
  ];

  bootstrap.forEach((fn) => {
    try {
      fn();
    } catch (error) {
      // In der Browser-Konsole sichtbar, fuer den Besucher unsichtbar.
      console.warn(`[custom.js] ${fn.name} fehlgeschlagen:`, error);
    }
  });

})();
