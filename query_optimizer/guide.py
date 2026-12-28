"""v9.5: guida «Come faccio a…». Un solo elenco usato da dashboard, ricerca Ctrl+K, finestra Impostazioni e app telefono.

Voce: id, group, q (domanda), words (altre parole con cui la si cerca), steps, note, open (dove porta il pulsante):
  {"page": gruppo o pagina delle impostazioni, "key": impostazione da evidenziare} | {"tab": pagina della dashboard} | {"url": indirizzo}
  | {"act": push | bell | tele}.   state(cfg, db) dice se l'opzione è già attiva (True/False) o None se non ha un acceso/spento.
I test controllano che pagine e impostazioni citate esistano davvero."""
from __future__ import annotations

GROUPS = ["Ricevere gli avvisi", "Avere meno avvisi", "Telefono e accesso", "Job, query e correzioni", "Power BI", "Claude", "QOA"]


def _subs(cfg, db) -> bool:
    return bool(cfg.push_enabled and db.query("SELECT 1 FROM push_subscriptions LIMIT 1"))


def _phone(cfg, db) -> bool:
    return bool(cfg.push_enabled and db.query("SELECT 1 FROM push_subscriptions s JOIN push_prefs p ON p.endpoint=s.endpoint WHERE p.device='phone' LIMIT 1"))


ITEMS: list[dict] = [
    # ---------------------------------------------------------------- Ricevere gli avvisi
    {"id": "slack", "group": GROUPS[0], "q": "Ricevere gli avvisi su Slack", "words": "canale webhook workflow builder messaggio notifica",
     "steps": ["In Slack apri Strumenti, poi Workflow Builder, e crea un flusso che parte «Da un webhook» con due variabili di testo: text e link.",
               "Aggiungi il passaggio «Invia un messaggio a un canale» e inserisci le due variabili nel messaggio. Pubblica il flusso e copia l'URL.",
               "In QOA apri Impostazioni, Slack: accendi l'interruttore, incolla l'URL e premi Salva.",
               "Premi «Invia un messaggio di prova»."],
     "note": "Non serve creare un'app Slack. Con «Solo critici» arrivano pochi avvisi: per ricevere anche gli altri cambia «Quali avvisi».",
     "open": {"page": "slack", "key": "slack_enabled"}, "state": lambda c, d: bool(c.slack_enabled and (c.slack_webhook_url or c.slack_bot_token))},
    {"id": "teams", "group": GROUPS[0], "q": "Ricevere gli avvisi su Teams", "words": "microsoft canale webhook flusso",
     "steps": ["Nel canale Teams apri «Flussi di lavoro» e scegli «Invia webhook avvisi a un canale». Copia l'URL che ti dà.",
               "In QOA apri Impostazioni, Microsoft Teams, incolla l'URL e premi Salva.", "Premi «Invia un messaggio di prova»."],
     "open": {"page": "teams", "key": "notify_webhook_url"}, "state": lambda c, d: bool(c.notify_webhook_url)},
    {"id": "email", "group": GROUPS[0], "q": "Ricevere gli avvisi via email", "words": "posta smtp office365 outlook mail",
     "steps": ["Apri Impostazioni, Email e scrivi i destinatari, uno per riga.", "Compila il server di posta. Per Office 365: smtp.office365.com, porta 587, STARTTLS.",
               "Salva e premi «Invia un'email di prova»."],
     "open": {"page": "email", "key": "mail_to"}, "state": lambda c, d: bool(c.smtp_host and c.mail_to)},
    {"id": "push-pc", "group": GROUPS[0], "q": "Ricevere le notifiche su questo PC", "words": "push browser windows campanello desktop",
     "steps": ["Apri il menu in alto a destra e premi «Attiva notifiche».", "Il browser chiede il permesso: premi Consenti.", "Per provare: campanello in alto, «Invia notifica di prova»."],
     "note": "Se nel menu «Attiva notifiche» non c'è, sono già attive oppure il browser le ha bloccate: in quel caso sbloccale dal lucchetto accanto all'indirizzo.",
     "open": {"act": "push"}, "state": _subs},
    {"id": "push-phone", "group": GROUPS[0], "q": "Ricevere le notifiche sul telefono", "words": "push cellulare iphone android app avvisi",
     "steps": ["Collega prima il telefono, vedi «Vedere QOA sul telefono»: serve l'indirizzo https.", "Sul telefono apri QOA, scheda Altro, e accendi «Ricevi notifiche».",
               "Nella stessa scheda scegli quali avvisi vuoi su quel telefono."],
     "note": "Su iPhone funzionano solo dopo «Aggiungi alla schermata Home». Con il PC spento non può arrivare nessuna notifica.", "open": {"url": "/m/setup"}, "state": _phone},
    {"id": "severity", "group": GROUPS[0], "q": "Scegliere quali avvisi mi arrivano", "words": "gravità critici attenzione tipi filtro soglia minima",
     "steps": ["Ogni canale ha la sua voce «Quali avvisi»: Slack, Teams, Email e Notifiche push.", "Su Slack puoi anche scegliere solo alcuni tipi, per esempio i job falliti.",
               "Sul telefono ogni dispositivo ha la sua scelta, nella scheda Altro."],
     "open": {"page": "push", "key": "push_min_severity"}},
    {"id": "report", "group": GROUPS[0], "q": "Ricevere un riepilogo ogni mattina", "words": "report giornaliero settimanale programmato",
     "steps": ["Apri Impostazioni, Report programmati e scegli l'ora del report giornaliero.", "Il report arriva via email, e anche su Slack se è attivo.", "Per leggerlo quando vuoi c'è la pagina Riepilogo e report."],
     "open": {"page": "reports", "key": "report_daily_hour"}, "state": lambda c, d: c.report_daily_hour >= 0 or c.report_weekly_day >= 0},
    # ---------------------------------------------------------------- Avere meno avvisi
    {"id": "silence", "group": GROUPS[1], "q": "Silenziare un avviso", "words": "zittire basta notifiche mute ignorare nascondere",
     "steps": ["Apri il campanello in alto.", "Sull'avviso premi «Silenzia» e scegli per quanto tempo.", "Vale solo per quel tipo di avviso e, quando c'è, per quel job o database."],
     "note": "Gli eventi restano registrati: smettono solo di avvisarti.", "open": {"act": "bell"}},
    {"id": "unsilence", "group": GROUPS[1], "q": "Riattivare un avviso silenziato", "words": "togliere silenzio ripristinare muto",
     "steps": ["Apri il campanello in alto e scorri in fondo, fino ad «Avvisi silenziati».", "Premi la ✕ accanto a quello da riattivare."], "open": {"act": "bell"}},
    {"id": "false-alarm", "group": GROUPS[1], "q": "Far capire a QOA che un avviso è un falso allarme", "words": "rumore sbagliato inutile ripetuto",
     "steps": ["Apri l'incidente e in «Registra come è andata» scegli «falso allarme», poi Salva.", "Dopo due falsi allarmi uguali QOA propone di silenziare quel caso o di alzare la soglia, nella pagina iniziale.",
               "Decidi tu: da solo non cambia niente."], "open": {"tab": "inc"}},
    {"id": "thresholds", "group": GROUPS[1], "q": "Cambiare quando scatta un avviso", "words": "soglia blocco secondi query lunga minuti log percentuale sensibilità",
     "steps": ["Apri Impostazioni, Soglie degli avvisi.", "Alza un valore per avere meno avvisi, abbassalo per averne di più.", "Salva: vale subito, senza riavviare."],
     "note": "Le soglie dei job sono in Impostazioni, Job SQL Agent.", "open": {"page": "alerts", "key": "blocking_warn_sec"}},
    {"id": "quiet", "group": GROUPS[1], "q": "Non ricevere messaggi di notte", "words": "ore silenziose orario notte slack",
     "steps": ["Con Slack attivo apri Impostazioni, Slack e compila «Ore silenziose: dalle» e «alle».", "In quella fascia arrivano solo i critici. Il resto arriva in un unico riepilogo alla fine."],
     "note": "Vale per Slack. Sul telefono usa la modalità «Non disturbare».", "open": {"page": "slack", "key": "slack_quiet_from"}, "state": lambda c, d: bool(c.slack_enabled and c.slack_quiet_from)},
    # ---------------------------------------------------------------- Telefono e accesso
    {"id": "phone", "group": GROUPS[2], "q": "Vedere QOA sul telefono", "words": "app mobile qr installare cellulare iphone android",
     "steps": ["Imposta una password e rendi QOA raggiungibile dalla rete: Impostazioni, Rete, HTTPS e telefono, «Raggiungibile da» = 0.0.0.0. Poi riavvia.",
               "Apri la guida con i QR: controlla lei cosa manca.", "Inquadra i codici con il telefono, collegato alla stessa rete o alla VPN."],
     "note": "Il telefono legge i dati da questo PC: con il PC spento mostra gli ultimi salvati. Alla riaccensione arriva il riepilogo di cosa è successo.",
     "open": {"url": "/m/setup"}, "state": lambda c, d: bool(c.ssl_certfile and c.host not in ("127.0.0.1", "localhost", "::1"))},
    {"id": "password", "group": GROUPS[2], "q": "Mettere una password o aggiungere un collega", "words": "utenti ruoli accesso login operatore sola lettura",
     "steps": ["Apri Impostazioni, Password e utenti.", "Imposta la password della dashboard, oppure aggiungi un utente e scegli il ruolo.", "Sola lettura guarda, Operatore gestisce avvisi e note, Amministratore cambia le impostazioni."],
     "open": {"page": "access"}, "state": lambda c, d: bool(c.auth_password or c.auth_password_hash or c.auth_ldap_server)},
    {"id": "network", "group": GROUPS[2], "q": "Aprire QOA da un altro PC", "words": "rete indirizzo collega 0.0.0.0 porta firewall",
     "steps": ["Imposta prima una password in Password e utenti.", "In Rete, HTTPS e telefono scrivi 0.0.0.0 in «Raggiungibile da» e salva.", "Riavvia QOA quando te lo chiede.",
               "Dall'altro PC apri l'indirizzo di questo PC con la porta, per esempio http://nome-pc:8765."],
     "note": "Se non si apre, il firewall di Windows blocca la porta.", "open": {"page": "web", "key": "host"}, "state": lambda c, d: c.host not in ("127.0.0.1", "localhost", "::1")},
    # ---------------------------------------------------------------- Job, query e correzioni
    {"id": "verify", "group": GROUPS[3], "q": "Sapere se una modifica ha funzionato", "words": "verifica correzione indice procedura prima dopo confronto migliorato",
     "steps": ["Apri Cambiamenti, Registro modifiche.", "Scrivi cosa hai cambiato, scegli il job o la procedura su cui vedere l'effetto e per quanti giorni misurare.", "Alla fine QOA ti dice se è migliorato, con i tempi prima e dopo."],
     "note": "Le procedure si misurano solo da quando è installata la 9.5: per loro serve qualche giorno di dati prima della modifica.", "open": {"tab": "deploy"}},
    {"id": "week", "group": GROUPS[3], "q": "Capire da dove iniziare a ottimizzare", "words": "priorità tre cose settimana proposte risparmio lento",
     "steps": ["Nella pagina iniziale guarda «Tre cose da fare questa settimana»: sono in ordine di minuti risparmiati.", "Apri una voce per vedere il perché e lo script proposto.",
               "Quando l'hai fatta premi «L'ho fatto»: QOA misura se è servita."], "open": {"tab": "home"}},
    {"id": "why-slow", "group": GROUPS[3], "q": "Capire perché il server è lento adesso", "words": "lento lentezza cpu alta blocco chi consuma adesso",
     "steps": ["Apri «Stato di salute»: sotto i numeri c'è «Perché il server è lento adesso?».", "Leggi la prima frase, poi chi pesa di più: un clic apre la sessione o il job.",
               "In basso c'è la cosa da fare. La stessa risposta è sul telefono, nella scheda Ora."],
     "note": "La percentuale di CPU è la quota tra le sessioni viste nei campioni: le query più brevi di pochi secondi non si vedono.",
     "open": {"tab": "home"}},
    {"id": "job-slow", "group": GROUPS[3], "q": "Capire perché un job è lento", "words": "analisi job durata passo rallentato",
     "steps": ["Apri Analisi job e clicca il job.", "Guarda quale passo cresce, con quali job si sovrappone e se è rimasto bloccato.", "Con «Analizza con Claude» hai una spiegazione scritta."], "open": {"tab": "ja"}},
    {"id": "deadline", "group": GROUPS[3], "q": "Essere avvisato se un job finirà tardi", "words": "scadenza previsione sforamento orario entro",
     "steps": ["Apri Impostazioni, Job SQL Agent.", "In «Scadenze dei job» scrivi il nome del job e l'ora, per esempio {\"Amilon_DW_Load\":\"06:30\"}.", "Salva: l'avviso parte mentre il job gira, se la fine prevista supera l'ora."],
     "open": {"page": "jobs", "key": "job_deadlines"}, "state": lambda c, d: bool(c.forecast_enabled and c.job_deadlines)},
    {"id": "offline", "group": GROUPS[3], "q": "Vedere cosa è successo a PC spento", "words": "offline riepilogo notte weekend riaccensione spento sospeso",
     "steps": ["Non devi fare niente: quando QOA riparte, nella pagina iniziale e sul telefono trovi «Mentre QOA era spento».", "Per cambiare dopo quanti minuti di pausa compare, apri Impostazioni, Soglie degli avvisi."],
     "note": "Le query lente si vedono solo sui database con Query Store acceso. I blocchi di quel periodo non si possono ricostruire.",
     "open": {"page": "alerts", "key": "offline_recap_min"}, "state": lambda c, d: c.offline_recap_min > 0},
    {"id": "kill", "group": GROUPS[3], "q": "Chiudere una sessione che blocca", "words": "kill terminare bloccante azioni guidate",
     "steps": ["Apri Impostazioni, Azioni consentite e accendi «Chiudi una sessione (KILL)».", "Apri il blocco e premi «Prepara kill»: vedi prima l'impatto e poi confermi."],
     "note": "Serve anche il permesso su SQL Server. Ogni azione finisce nel registro.", "open": {"page": "kill", "key": "allow_kill"}, "state": lambda c, d: bool(c.allow_kill)},
    # ---------------------------------------------------------------- Power BI
    {"id": "pbi-login", "group": GROUPS[4], "q": "Collegare Power BI", "words": "accesso microsoft tenant client id refresh dataset",
     "steps": ["Apri Impostazioni, Power BI e controlla il Client ID dell'app Entra ID.", "Vai nella sezione Power BI, voce Impostazioni, e premi «Accedi con Microsoft».", "Scegli i dataset da controllare nella pagina Dataset."],
     "open": {"url": "/pbi#set"}},
    {"id": "pbi-deadline", "group": GROUPS[4], "q": "Dare una scadenza a un dataset", "words": "sla entro ora referente ritardo aggiornato",
     "steps": ["Nella sezione Power BI apri il dataset.", "Nel riepilogo premi «Imposta una scadenza» e scrivi l'ora entro cui deve essere aggiornato."], "open": {"url": "/pbi#ds"}},
    # ---------------------------------------------------------------- Claude
    {"id": "claude", "group": GROUPS[5], "q": "Usare Claude per le analisi", "words": "intelligenza artificiale diagnosi chiave api claude code",
     "steps": ["Apri Impostazioni, Claude e lascia «Automatico»: usa Claude Code se è installato, altrimenti la chiave API.", "Poi premi «Analizza» su un blocco o su un job, oppure scrivi una domanda nel pannello Claude in alto."],
     "note": "Claude parte solo quando lo chiedi tu.", "open": {"page": "claude", "key": "claude_backend"}, "state": lambda c, d: c.claude_backend != "off"},
    # ---------------------------------------------------------------- QOA
    {"id": "server", "group": GROUPS[6], "q": "Cambiare o aggiungere un server SQL", "words": "istanza connessione più server monitorare",
     "steps": ["Per cambiare server: Impostazioni, Server SQL. Scrivi il nome, premi «Prova la connessione», salva e riavvia.", "Per controllarne più di uno: pagina Server e manutenzione, «Aggiungi server»."],
     "open": {"page": "conn", "key": "server"}},
    {"id": "stale", "group": GROUPS[6], "q": "I dati restano fermi", "words": "bloccato appeso non aggiorna raccolta connessione timeout",
     "steps": ["Apri Server e manutenzione, Salute di QOA: in alto c'è scritto se la raccolta è ferma e perché.",
               "QOA abbandona da solo una lettura che non risponde e riapre la connessione. Se vuoi farlo subito, premi «Riapri la connessione».",
               "Se il server è lento e le letture vengono interrotte troppo presto, alza «Attesa massima di una lettura» in Impostazioni, Server SQL.",
               "Se serve aiuto, premi «Scarica la diagnostica» e invia il file (serve il ruolo amministratore)."],
     "open": {"tab": "self"}},
    {"id": "selfcheck", "group": GROUPS[6], "q": "Capire se QOA sta funzionando", "words": "salute diagnostica buchi interruzioni dati mancanti spazio disco log",
     "steps": ["Apri Server e manutenzione, Salute di QOA.", "La striscia mostra gli ultimi 7 giorni: verde vuol dire che ci sono dati, grigio che mancano. Passa il mouse sul grigio per orari e motivo.",
               "Sotto trovi le letture dal server, i controlli periodici, lo spazio occupato e gli avvisi inviati."],
     "open": {"tab": "self"}},
    {"id": "update", "group": GROUPS[6], "q": "Aggiornare QOA", "words": "nuova versione installare aggiornamento release",
     "steps": ["Quando esce una versione compare un avviso: premi «Installa ora».", "Per controllare subito: Impostazioni, Aggiornamenti, «Controlla ora»."],
     "note": "Se la nuova versione non parte, QOA rimette da solo la precedente.", "open": {"page": "upd"}, "state": lambda c, d: bool(c.update_check)},
    {"id": "history", "group": GROUPS[6], "q": "Conservare i dati più a lungo", "words": "storico retention giorni archivio database",
     "steps": ["I dati al dettaglio restano per i giorni scelti in Impostazioni, Server SQL.", "Oltre quel limite vale lo storico a lungo termine: scegli se tenerlo in un file o in SQL Server."],
     "open": {"page": "history", "key": "history_backend"}, "state": lambda c, d: c.history_backend != "off"},
]


def items(cfg, db) -> list[dict]:
    out = []
    for i in ITEMS:
        st = i.get("state")
        try:
            on = st(cfg, db) if st else None
        except Exception:  # noqa: BLE001  (lo stato è solo un'indicazione)
            on = None
        out.append({**{k: v for k, v in i.items() if k != "state"}, "on": on})
    return out
