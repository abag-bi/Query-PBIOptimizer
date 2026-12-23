"""Single description of every user-facing setting, shared by the dashboard settings window and manage.py.

Field keys
  type      bool | int | float | str | choice | list (comma/newline separated) | json | secret
  restart   True: needs a restart of the monitor to apply
  help      one short sentence under the label
  options   [[value, label], ...]: shown as a menu (int/str/choice) or as tick boxes (list); the saved value stays the same
  adv       True: shown under «Opzioni avanzate» (closed by default)
  sec       title of the block the field belongs to (consecutive fields with the same sec share one heading)
  when      {key: value | "*"}: shown only if that setting has that value ("*" = not empty / on)
  hidden    True: not shown in the dashboard (still settable with QOA.exe set)

Group keys: id, title, menu (section of the left menu), desc (one line at the top of the page).
v9.3: menu rifatto (sezioni Monitoraggio, Notifiche, Accesso, Integrazioni, Sistema), testi più brevi, opzioni tecniche in «avanzate»."""
from __future__ import annotations

SECRETS = ("pbi_client_secret", "update_token", "auth_password", "auth_password_hash", "auth_token", "smtp_password", "slack_webhook_url", "slack_bot_token", "history_sql_password")

SEV = [["info", "Tutti, anche gli informativi"], ["warning", "Avvisi e critici"], ["critical", "Solo critici"]]
SEV_QUIET = [["warning", "Avvisi e critici"], ["critical", "Solo critici"]]
ROLE = [["viewer", "Solo lettura"], ["operator", "Operatore"], ["admin", "Amministratore"]]
KINDS = [["blocking", "Blocchi"], ["deadlock", "Deadlock"], ["long_running", "Query lunghe"], ["open_transaction", "Transazioni aperte"],
         ["spike", "Picchi di carico"], ["baseline_deviation", "Fuori dal normale"], ["memory_pressure", "Pressione memoria"],
         ["memory_grant", "Attesa memoria"], ["tempdb", "tempdb"], ["log_space", "Log pieno"], ["io_latency", "Latenza disco"],
         ["plan_regression", "Piano peggiorato"], ["job_failed", "Job falliti"], ["job_slow", "Job lenti"], ["job_regression", "Job che peggiorano"],
         ["job_forecast", "Job che sforeranno la scadenza"], ["ssis_failures", "SSIS falliti"], ["ssis_slow", "SSIS lenti"], ["ssas_long", "SSAS lenti"],
         ["pbi_refresh_failed", "Power BI: refresh falliti"], ["pbi_refresh_long", "Power BI: refresh lunghi"], ["pbi_sla", "Power BI: dati in ritardo"],
         ["pbi_gateway", "Power BI: gateway"], ["pbi_auth", "Power BI: accesso scaduto"], ["pbi_orchestration", "Power BI: orchestrazione"], ["maintenance", "Manutenzione (backup, statistiche)"],
         ["collector_down", "Monitor senza dati"]]
HOURS = [[-1, "Spento"]] + [[h, f"alle {h:02d}:00"] for h in range(24)]
DAYS = [[-1, "Spento"], [0, "lunedì"], [1, "martedì"], [2, "mercoledì"], [3, "giovedì"], [4, "venerdì"], [5, "sabato"], [6, "domenica"]]

GROUPS: list[dict] = [
    # ------------------------------------------------------------------ Monitoraggio
    {"id": "conn", "menu": "Monitoraggio", "title": "Server SQL", "desc": "Il server monitorato e ogni quanto viene letto. Accesso con il tuo account Windows.", "fields": [
        {"key": "server", "label": "Server", "type": "str", "restart": True, "help": "Nome o indirizzo dell'istanza, per esempio AMLSQLBI."},
        {"key": "poll_interval_sec", "label": "Lettura ogni (secondi)", "type": "int", "min": 2, "max": 60},
        {"key": "retention_days", "label": "Giorni di dati dettagliati", "type": "int", "min": 1, "max": 90, "help": "Oltre questo limite resta solo lo storico a lungo termine."},
        {"key": "encrypt", "label": "Cifratura della connessione", "type": "choice", "choices": ["", "yes", "no", "optional"], "restart": True, "adv": True,
         "options": [["", "Predefinita del driver"], ["yes", "Sì"], ["no", "No"], ["optional", "Facoltativa"]], "help": "Se la connessione fallisce prova «No» o «Facoltativa»."},
        {"key": "trust_server_certificate", "label": "Fidati del certificato del server", "type": "bool", "restart": True, "adv": True},
        {"key": "driver", "label": "Driver ODBC", "type": "choice", "choices": ["ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server"], "restart": True, "adv": True},
        {"key": "connect_timeout_sec", "label": "Attesa massima per connettersi (s)", "type": "int", "min": 3, "max": 120, "restart": True, "adv": True},
        {"key": "query_timeout_sec", "label": "Attesa massima di una lettura (s)", "type": "int", "min": 10, "max": 600, "restart": True, "adv": True,
         "help": "Oltre questo tempo QOA abbandona la lettura e riapre la connessione."},
        {"key": "connect_retry_count", "label": "Tentativi di riconnessione", "type": "int", "min": 0, "max": 10, "restart": True, "adv": True},
    ]},
    {"id": "alerts", "menu": "Monitoraggio", "title": "Soglie degli avvisi", "desc": "Quando un blocco, una query o un job diventa un avviso. Valgono per tutti i canali.", "fields": [
        {"key": "blocking_warn_sec", "sec": "Blocchi e query", "label": "Blocco: avviso dopo (s)", "type": "int", "min": 5},
        {"key": "blocking_critical_sec", "sec": "Blocchi e query", "label": "Blocco: critico dopo (s)", "type": "int", "min": 10},
        {"key": "long_request_min", "sec": "Blocchi e query", "label": "Query lunga dopo (minuti)", "type": "int", "min": 1},
        {"key": "open_tx_warn_min", "sec": "Blocchi e query", "label": "Transazione aperta e ferma da (minuti)", "type": "int", "min": 1},
        {"key": "log_warn_pct", "sec": "Log delle transazioni", "label": "Log transazioni: avviso al (%)", "type": "int", "min": 10, "max": 100},
        {"key": "log_crit_pct", "sec": "Log delle transazioni", "label": "Log transazioni: critico al (%)", "type": "int", "min": 10, "max": 100},
        {"key": "dynamic_baselines", "sec": "Come arrivano gli avvisi", "label": "Confronta con il normale per giorno e ora", "type": "bool", "help": "Avvisa solo se una metrica è fuori dal solito per quel giorno e quell'ora. Servono almeno 3 giorni di dati."},
        {"key": "anomaly_cooldown_sec", "sec": "Come arrivano gli avvisi", "label": "Pausa tra due avvisi uguali (s)", "type": "int", "min": 30},
        {"key": "notify_escalate_min", "sec": "Come arrivano gli avvisi", "label": "Ripeti i critici non letti dopo (minuti, 0 = mai)", "type": "int", "min": 0},
        {"key": "offline_recap_min", "sec": "Come arrivano gli avvisi", "label": "Riepilogo se QOA è rimasto spento più di (minuti, 0 = mai)", "type": "int", "min": 0, "max": 10080,
         "help": "Alla riaccensione mostra job, query lente e refresh Power BI di quel periodo, anche sul telefono."},
        {"key": "blocking_record_sec", "label": "Blocco: registrato dopo (s)", "type": "int", "min": 1, "adv": True},
        {"key": "cpu_floor_pct", "label": "Picco CPU: soglia minima (%)", "type": "int", "min": 10, "max": 100, "adv": True},
        {"key": "batch_floor_per_sec", "label": "Picco batch/s: soglia minima", "type": "int", "min": 0, "adv": True},
        {"key": "spike_zscore", "label": "Sensibilità ai picchi (z-score)", "type": "float", "min": 1.5, "max": 10, "adv": True, "help": "Più alto = meno avvisi."},
        {"key": "baseline_sigma", "label": "Sensibilità al «fuori dal normale» (deviazioni)", "type": "float", "min": 2, "max": 10, "adv": True, "when": {"dynamic_baselines": True}},
        {"key": "baseline_sustain_samples", "label": "Letture consecutive fuori dal normale", "type": "int", "min": 1, "max": 120, "adv": True, "when": {"dynamic_baselines": True}},
        {"key": "ple_critical", "label": "PLE basso sotto (s)", "type": "int", "min": 10, "adv": True},
        {"key": "tempdb_warn_mb", "label": "tempdb per sessione: avviso (MB)", "type": "int", "min": 100, "adv": True},
        {"key": "io_write_warn_ms", "label": "Disco, scrittura lenta oltre (ms)", "type": "int", "min": 5, "adv": True},
        {"key": "io_read_warn_ms", "label": "Disco, lettura lenta oltre (ms)", "type": "int", "min": 5, "adv": True},
        {"key": "incident_window_min", "label": "Avvisi vicini diventano un incidente entro (minuti)", "type": "int", "min": 2, "max": 240, "adv": True},
        {"key": "maintenance_refresh_sec", "label": "Controlli di manutenzione ogni (s, 0 = spenti)", "type": "int", "min": 0, "adv": True},
    ]},
    {"id": "jobs", "menu": "Monitoraggio", "title": "Job SQL Agent", "desc": "Storico dei job, avvisi quando peggiorano e previsione di fine.", "fields": [
        {"key": "job_alerts", "sec": "Avvisi", "label": "Avvisa quando un job peggiora", "type": "bool"},
        {"key": "job_alert_pct", "sec": "Avvisi", "label": "Peggioramento che fa scattare l'avviso (%)", "type": "int", "min": 10, "max": 500, "when": {"job_alerts": True}},
        {"key": "job_slow_factor", "sec": "Avvisi", "label": "Job lento: durata oltre × il solito", "type": "float", "min": 1.1, "max": 20, "help": "Rispetto al 90° percentile delle esecuzioni passate."},
        {"key": "forecast_enabled", "sec": "Previsione e scadenze", "label": "Prevedi quando finiranno i job in corso", "type": "bool"},
        {"key": "job_deadlines", "sec": "Previsione e scadenze", "label": "Scadenze dei job", "type": "json", "when": {"forecast_enabled": True}, "help": 'Avvisa se un job è previsto finire dopo l\'ora indicata. Es. {"Amilon_DW_Load":"06:30"}'},
        {"key": "job_analysis_days", "sec": "Storico", "label": "Periodo dell'analisi job (giorni)", "type": "int", "min": 1, "max": 365},
        {"key": "job_history_keep_days", "sec": "Storico", "label": "Conserva lo storico dei job per (giorni)", "type": "int", "min": 7, "max": 1825, "help": "Resta qui anche dopo che msdb lo cancella."},
        {"key": "job_history_refresh_sec", "label": "Copia lo storico job ogni (s)", "type": "int", "min": 15, "max": 3600, "adv": True},
        {"key": "job_history_backfill_days", "label": "Prima copia: giorni all'indietro", "type": "int", "min": 1, "max": 1825, "adv": True},
        {"key": "job_definitions_refresh_sec", "label": "Rileggi passi e pianificazioni ogni (s)", "type": "int", "min": 300, "adv": True},
        {"key": "jobs_refresh_sec", "label": "Ricalcola le durate tipiche ogni (s)", "type": "int", "min": 60, "adv": True},
        {"key": "job_history_days", "label": "Giorni usati per le durate tipiche", "type": "int", "min": 7, "max": 365, "adv": True},
        {"key": "querystore_refresh_sec", "label": "Piani peggiorati (Query Store) ogni (s, 0 = spento)", "type": "int", "min": 0, "adv": True},
        {"key": "ssis_refresh_sec", "label": "Lettura SSISDB ogni (s, 0 = spenta)", "type": "int", "min": 0, "adv": True},
    ]},
    {"id": "history", "menu": "Monitoraggio", "title": "Storico a lungo termine", "desc": "Dove vengono conservati i dati oltre i giorni dettagliati.", "fields": [
        {"key": "history_backend", "label": "Dove tenerlo", "type": "choice", "choices": ["file", "sqlserver", "off"],
         "options": [["file", "In un file su questo PC"], ["sqlserver", "In un database SQL Server"], ["off", "Spento"]],
         "help": "Per passare dall'uno all'altro usa «Migra» qui sotto: i dati vengono copiati e controllati prima di cambiare."},
        {"key": "history_retention_days", "label": "Giorni da conservare (0 = per sempre)", "type": "int", "min": 0, "when": {"history_backend": ["file", "sqlserver"]}},
        {"key": "history_file", "label": "File", "type": "str", "when": {"history_backend": "file"}, "help": "Vuoto = data/history.sqlite."},
        {"key": "history_sql_server", "label": "Server", "type": "str", "when": {"history_backend": "sqlserver"}, "help": "Vuoto = lo stesso server monitorato."},
        {"key": "history_sql_database", "label": "Database", "type": "str", "when": {"history_backend": "sqlserver"}},
        {"key": "history_sql_auth", "label": "Accesso", "type": "choice", "choices": ["windows", "sql"], "options": [["windows", "Account Windows"], ["sql", "Utente SQL"]], "when": {"history_backend": "sqlserver"}},
        {"key": "history_sql_user", "label": "Utente SQL", "type": "str", "when": {"history_backend": "sqlserver", "history_sql_auth": "sql"}},
        {"key": "history_sql_password", "label": "Password SQL", "type": "secret", "when": {"history_backend": "sqlserver", "history_sql_auth": "sql"}},
        {"key": "history_sql_create_db", "label": "Crea il database se manca", "type": "bool", "when": {"history_backend": "sqlserver"}},
        {"key": "history_interval_min", "label": "Copia ogni (minuti)", "type": "int", "min": 1, "max": 1440, "adv": True},
        {"key": "deps_refresh_sec", "label": "Mappa dipendenze: aggiorna ogni (s)", "type": "int", "min": 600, "adv": True},
        {"key": "deps_cubes", "label": "Cubi e tabelle che li alimentano", "type": "json", "adv": True, "help": 'Per la mappa dipendenze. Es. {"Amilon_Vendite":["Amilon_DW_v4_0.dbo.FactVoucher"]}'},
    ]},
    # ------------------------------------------------------------------ Notifiche
    {"id": "slack", "menu": "Notifiche", "title": "Slack", "desc": "Avvisi in un canale Slack, con filtri e ore silenziose.", "fields": [
        {"key": "slack_enabled", "label": "Invia gli avvisi a Slack", "type": "bool"},
        {"key": "slack_mode", "sec": "Collegamento", "label": "Collegamento", "type": "choice", "choices": ["webhook", "bot"], "when": {"slack_enabled": True},
         "options": [["webhook", "Webhook (app o flusso di Workflow Builder)"], ["bot", "Bot con token xoxb-"]]},
        {"key": "slack_webhook_url", "sec": "Collegamento", "label": "URL del webhook", "type": "secret", "when": {"slack_enabled": True, "slack_mode": "webhook"},
         "help": "hooks.slack.com/services/… di un'app, oppure hooks.slack.com/triggers/… di un flusso di Workflow Builder con le variabili text e link (non serve creare un'app)."},
        {"key": "slack_bot_token", "sec": "Collegamento", "label": "Token del bot", "type": "secret", "when": {"slack_enabled": True, "slack_mode": "bot"}, "help": "xoxb-…, con lo scope chat:write. Invita il bot nel canale con /invite."},
        {"key": "slack_channel", "sec": "Collegamento", "label": "Canale", "type": "str", "when": {"slack_enabled": True, "slack_mode": "bot"}, "help": "Es. #qoa-avvisi oppure l'ID del canale."},
        {"key": "slack_min_severity", "sec": "Cosa inviare", "label": "Quali avvisi", "type": "choice", "choices": ["info", "warning", "critical"], "options": SEV, "when": {"slack_enabled": True},
         "help": "Le query lunghe sono informative: per riceverle scegli «Tutti»."},
        {"key": "slack_kinds", "sec": "Cosa inviare", "label": "Solo questi tipi", "type": "list", "options": KINDS, "when": {"slack_enabled": True}, "help": "Nessuna spunta = tutti i tipi."},
        {"key": "slack_mention", "sec": "Cosa inviare", "label": "Menziona nei critici", "type": "str", "placeholder": "<!here>", "when": {"slack_enabled": True}, "help": "Es. <!here> oppure <@U012345>. Vuoto = nessuna menzione."},
        {"key": "slack_quiet_from", "sec": "Ore silenziose", "label": "Ore silenziose: dalle", "type": "str", "placeholder": "22:00", "when": {"slack_enabled": True}},
        {"key": "slack_quiet_to", "sec": "Ore silenziose", "label": "Ore silenziose: alle", "type": "str", "placeholder": "07:00", "when": {"slack_enabled": True}},
        {"key": "slack_quiet_min_severity", "sec": "Ore silenziose", "label": "Nelle ore silenziose invia", "type": "choice", "choices": ["warning", "critical"], "options": SEV_QUIET, "when": {"slack_enabled": True, "slack_quiet_from": "*"},
         "help": "Il resto arriva in un unico riepilogo a fine fascia."},
        {"key": "slack_group_incidents", "label": "Raggruppa gli avvisi dello stesso incidente", "type": "bool", "adv": True, "when": {"slack_enabled": True}, "help": "Bot: stesso thread. Webhook: un aggiornamento con il conteggio."},
        {"key": "slack_group_window_min", "label": "Raggruppa per (minuti)", "type": "int", "min": 1, "max": 240, "adv": True, "when": {"slack_enabled": True, "slack_mode": "webhook", "slack_group_incidents": True}},
    ]},
    {"id": "teams", "menu": "Notifiche", "title": "Microsoft Teams", "desc": "Avvisi in un canale Teams con un flusso «Invia webhook avvisi a un canale».", "fields": [
        {"key": "notify_webhook_url", "label": "URL del webhook", "type": "str", "help": "In Teams: canale → Flussi di lavoro → «Invia webhook avvisi a un canale». Vuoto = Teams spento."},
        {"key": "notify_min_severity", "label": "Quali avvisi", "type": "choice", "choices": ["info", "warning", "critical"], "options": SEV, "when": {"notify_webhook_url": "*"}},
        {"key": "notify_format", "label": "Formato", "type": "choice", "choices": ["teams", "text"], "options": [["teams", "Scheda Teams"], ["text", "Testo semplice (altri servizi)"]], "adv": True, "when": {"notify_webhook_url": "*"}},
    ]},
    {"id": "email", "menu": "Notifiche", "title": "Email", "desc": "Avvisi via email (anche all'indirizzo email di un canale Slack o Teams).", "fields": [
        {"key": "mail_to", "sec": "Destinatari", "label": "Destinatari", "type": "list", "help": "Uno per riga. Vuoto = email spenta."},
        {"key": "mail_min_severity", "sec": "Destinatari", "label": "Quali avvisi", "type": "choice", "choices": ["info", "warning", "critical"], "options": SEV},
        {"key": "smtp_host", "sec": "Server di posta", "label": "Server SMTP", "type": "str", "placeholder": "smtp.office365.com"},
        {"key": "smtp_port", "sec": "Server di posta", "label": "Porta", "type": "int", "min": 1, "max": 65535},
        {"key": "smtp_security", "sec": "Server di posta", "label": "Sicurezza", "type": "choice", "choices": ["starttls", "ssl", "none"], "options": [["starttls", "STARTTLS (porta 587)"], ["ssl", "SSL (porta 465)"], ["none", "Nessuna"]]},
        {"key": "smtp_user", "sec": "Server di posta", "label": "Utente", "type": "str"},
        {"key": "smtp_password", "sec": "Server di posta", "label": "Password", "type": "secret"},
        {"key": "mail_from", "sec": "Server di posta", "label": "Mittente", "type": "str", "help": "Vuoto = l'utente SMTP."},
    ]},
    {"id": "push", "menu": "Notifiche", "title": "Notifiche push", "desc": "Notifiche del browser e dell'app sul telefono.", "fields": [
        {"key": "push_enabled", "label": "Notifiche push attive", "type": "bool", "help": "Ogni browser si iscrive dal menu in alto a destra, «Attiva notifiche». Il telefono dalla sua scheda Altro."},
        {"key": "push_min_severity", "label": "Quali avvisi", "type": "choice", "choices": ["info", "warning", "critical"], "options": SEV, "when": {"push_enabled": True}},
        {"key": "push_contact", "label": "Contatto per il servizio push (mailto:)", "type": "str", "adv": True, "when": {"push_enabled": True}},
    ]},
    {"id": "reports", "menu": "Notifiche", "title": "Report programmati", "desc": "Riepilogo delle ultime 24 ore o della settimana, via email (e Slack se attivo).", "fields": [
        {"key": "report_daily_hour", "label": "Report giornaliero", "type": "int", "min": -1, "max": 23, "options": HOURS},
        {"key": "report_weekly_day", "label": "Report settimanale", "type": "int", "min": -1, "max": 6, "options": DAYS, "help": "Parte all'ora del report giornaliero (o alle 08:00 se è spento)."},
        {"key": "slack_reports", "label": "Invia i report anche a Slack", "type": "bool"},
    ]},
    # ------------------------------------------------------------------ Accesso
    {"id": "web", "menu": "Accesso", "title": "Rete, HTTPS e telefono", "desc": "Chi può aprire la dashboard e come raggiungerla dal telefono.", "fields": [
        {"key": "host", "sec": "Accesso", "label": "Raggiungibile da", "type": "str", "restart": True, "help": "127.0.0.1 = solo questo PC. 0.0.0.0 = anche dagli altri PC e dal telefono (serve una password)."},
        {"key": "port", "sec": "Accesso", "label": "Porta", "type": "int", "min": 1, "max": 65535, "restart": True},
        {"key": "public_url", "sec": "Accesso", "label": "Indirizzo da usare nei link degli avvisi", "type": "str", "placeholder": "https://amlsqlbi:8765", "help": "Compare come «Apri dashboard» in Slack, Teams ed email."},
        {"key": "ssl_certfile", "sec": "HTTPS (serve per il telefono)", "label": "HTTPS: certificato (.pem/.crt)", "type": "str", "restart": True, "help": "Serve per l'app telefono. Lo crea QOA.exe cert. Vuoto = HTTP."},
        {"key": "ssl_keyfile", "sec": "HTTPS (serve per il telefono)", "label": "HTTPS: chiave privata (.pem/.key)", "type": "str", "restart": True, "when": {"ssl_certfile": "*"}},
        {"key": "ssl_http_port", "label": "HTTPS: porta di appoggio HTTP", "type": "int", "min": -1, "max": 65535, "restart": True, "adv": True, "when": {"ssl_certfile": "*"},
         "help": "Porta il telefono da http:// a https:// e gli dà il certificato. -1 = porta + 10, 0 = spenta."},
        {"key": "auth_session_hours", "label": "Resta collegato per (ore)", "type": "int", "min": 1, "max": 720, "adv": True},
        {"key": "auth_mobile_session_days", "label": "Telefono: resta collegato per (giorni)", "type": "int", "min": 1, "max": 180, "adv": True},
        {"key": "auth_token", "label": "Token per script (Bearer)", "type": "secret", "adv": True, "help": "Facoltativo: per chiamare le API da uno script."},
        {"key": "auth_token_role", "label": "Ruolo del token per script", "type": "choice", "choices": ["viewer", "operator", "admin"], "options": ROLE, "adv": True},
        {"key": "peers", "label": "Altre istanze", "type": "json", "hidden": True},
    ]},
    {"id": "users", "menu": "Accesso", "title": "Active Directory", "desc": "Accesso con l'account di dominio e ruoli presi dai gruppi AD.", "fields": [
        {"key": "auth_ldap_server", "label": "Server Active Directory", "type": "str", "placeholder": "ldaps://dc01.dominio.local", "help": "Vuoto = accesso di dominio spento."},
        {"key": "auth_ldap_domain", "label": "Dominio", "type": "str", "when": {"auth_ldap_server": "*"}, "help": "Nome NetBIOS (ECRMITALIA) o DNS (ecrmitalia.local)."},
        {"key": "auth_ldap_groups", "label": "Gruppi AD → ruoli", "type": "json", "when": {"auth_ldap_server": "*"}, "help": 'Vale il ruolo più alto. Es. {"admin":["QOA-Admins"],"operator":["DBA"],"viewer":["BI"]}'},
        {"key": "auth_ldap_default_role", "label": "Utenti di dominio senza gruppo", "type": "choice", "choices": ["", "viewer", "operator"], "when": {"auth_ldap_server": "*"},
         "options": [["", "Accesso negato"], ["viewer", "Solo lettura"], ["operator", "Operatore"]]},
        {"key": "auth_ldap_base_dn", "label": "Base DN", "type": "str", "adv": True, "when": {"auth_ldap_server": "*"}, "help": "Vuoto = ricavato dal dominio."},
        {"key": "auth_trusted_header", "label": "Accesso Windows tramite proxy (header)", "type": "str", "adv": True, "help": "Es. X-Remote-User, per IIS con autenticazione Windows davanti alla dashboard."},
        {"key": "auth_trusted_proxies", "label": "Proxy attendibili", "type": "list", "adv": True, "when": {"auth_trusted_header": "*"}, "help": "Uno per riga."},
        {"key": "auth_trusted_default_role", "label": "Ruolo predefinito per l'accesso Windows", "type": "choice", "choices": ["viewer", "operator", "admin"], "options": ROLE, "adv": True, "when": {"auth_trusted_header": "*"}},
    ]},
    {"id": "kill", "menu": "Accesso", "title": "Azioni consentite", "desc": "Cosa si può fare dalla dashboard. Ogni azione chiede conferma e finisce nel registro.", "fields": [
        {"key": "allow_actions", "label": "Azioni guidate", "type": "bool", "help": "Aggiorna statistiche, sposta l'orario di un job. Mai automatiche."},
        {"key": "allow_kill", "label": "Chiudi una sessione (KILL)", "type": "bool"},
        {"key": "kill_max_log_mb", "label": "Rifiuta il KILL oltre (MB di log scritto)", "type": "int", "min": 1, "when": {"allow_kill": True}, "help": "Un rollback lungo può durare più della query."},
        {"key": "protected_jobs", "label": "Job protetti", "type": "list", "when": {"allow_kill": True}, "help": "Uno per riga: le loro sessioni non si possono chiudere."},
        {"key": "protected_programs", "label": "Programmi protetti", "type": "list", "when": {"allow_kill": True}, "help": "Uno per riga."},
        {"key": "kill_token_ttl_sec", "label": "La conferma vale per (s)", "type": "int", "min": 10, "max": 900, "adv": True, "when": {"allow_kill": True}},
    ]},
    # ------------------------------------------------------------------ Integrazioni
    {"id": "claude", "menu": "Integrazioni", "title": "Claude", "desc": "Analisi dei blocchi e dei job con Claude, con il tuo account.", "fields": [
        {"key": "claude_backend", "label": "Come chiamare Claude", "type": "choice", "choices": ["auto", "cli", "api", "off"],
         "options": [["auto", "Automatico"], ["cli", "Claude Code (claude.exe)"], ["api", "API (ANTHROPIC_API_KEY)"], ["off", "Spento"]], "help": "Automatico = Claude Code se installato, altrimenti la chiave API."},
        {"key": "auto_analyze", "sec": "Analisi automatica", "label": "Analizza da solo i casi lenti", "type": "bool", "help": "Spento = Claude parte solo quando premi «Analizza»."},
        {"key": "auto_analyze_kinds", "sec": "Analisi automatica", "label": "Tipi da analizzare", "type": "list", "options": KINDS[:15], "when": {"auto_analyze": True}},
        {"key": "auto_analyze_min_severity", "sec": "Analisi automatica", "label": "Quali avvisi", "type": "choice", "choices": ["info", "warning", "critical"], "options": SEV, "when": {"auto_analyze": True}},
        {"key": "auto_analyze_jobs", "sec": "Analisi automatica", "label": "Anche i job che peggiorano o falliscono", "type": "bool", "when": {"auto_analyze": True}},
        {"key": "auto_analyze_max_per_hour", "sec": "Analisi automatica", "label": "Massimo analisi all'ora", "type": "int", "min": 1, "max": 60, "when": {"auto_analyze": True}},
        {"key": "claude_cli_path", "label": "Percorso di claude.exe", "type": "str", "adv": True, "help": "Solo se non è nel PATH."},
        {"key": "claude_model", "label": "Modello (con l'API)", "type": "str", "adv": True},
        {"key": "claude_timeout_sec", "label": "Durata massima di un'analisi (s)", "type": "int", "min": 30, "adv": True},
        {"key": "claude_max_turns", "label": "Passi massimi", "type": "int", "min": 1, "max": 50, "adv": True},
        {"key": "mcp_start_timeout_sec", "label": "Attesa avvio del server dati MCP (s)", "type": "int", "min": 10, "max": 600, "adv": True},
    ]},
    {"id": "pbi", "menu": "Integrazioni", "title": "Power BI", "desc": "Refresh dei dataset, Report Server e orchestrazione con i job.", "fields": [
        {"key": "pbi_enabled", "label": "Sezione Power BI attiva", "type": "bool"},
        {"key": "pbi_auth_mode", "sec": "Accesso a Power BI", "label": "Accesso", "type": "choice", "choices": ["delegated", "service_principal"], "when": {"pbi_enabled": True},
         "options": [["delegated", "Il mio account Microsoft"], ["service_principal", "App Entra ID con secret"]], "help": "Con il tuo account accedi dalla pagina Power BI con un codice."},
        {"key": "pbi_client_id", "sec": "Accesso a Power BI", "label": "Client ID dell'app Entra ID", "type": "str", "when": {"pbi_enabled": True}},
        {"key": "pbi_tenant_id", "sec": "Accesso a Power BI", "label": "Tenant ID", "type": "str", "when": {"pbi_enabled": True}, "help": "Obbligatorio con l'app; con il tuo account può restare vuoto."},
        {"key": "pbi_client_secret", "sec": "Accesso a Power BI", "label": "Client secret", "type": "secret", "when": {"pbi_enabled": True, "pbi_auth_mode": "service_principal"}},
        {"key": "pbi_alert_failures", "sec": "Avvisi e orchestrazione", "label": "Avvisa sui refresh falliti", "type": "bool", "when": {"pbi_enabled": True}},
        {"key": "pbi_long_refresh_min", "sec": "Avvisi e orchestrazione", "label": "Refresh lungo oltre (minuti, 0 = automatico)", "type": "int", "min": 0, "when": {"pbi_enabled": True}},
        {"key": "pbi_auto_orchestrate", "sec": "Avvisi e orchestrazione", "label": "Orchestrazione automatica", "type": "bool", "when": {"pbi_enabled": True}, "help": "Se un dataset non è aggiornato rilancia i job in errore e poi il refresh."},
        {"key": "pbi_rs_enabled", "sec": "Report Server", "label": "Report Server", "type": "bool", "when": {"pbi_enabled": True}},
        {"key": "pbi_rs_server", "sec": "Report Server", "label": "Report Server: istanza SQL del catalogo", "type": "str", "when": {"pbi_enabled": True, "pbi_rs_enabled": True}, "help": "Vuoto = lo stesso server monitorato."},
        {"key": "pbi_rs_database", "sec": "Report Server", "label": "Report Server: database del catalogo", "type": "str", "when": {"pbi_enabled": True, "pbi_rs_enabled": True}},
        {"key": "pbi_slow_report_sec", "sec": "Report Server", "label": "Report lento oltre (s)", "type": "int", "min": 1, "when": {"pbi_enabled": True, "pbi_rs_enabled": True}},
        {"key": "pbi_include_ssas", "label": "Mostra il modello SSAS nella sezione Power BI", "type": "bool", "adv": True, "when": {"pbi_enabled": True}},
        {"key": "pbi_poll_min", "label": "Controlla i refresh ogni (minuti)", "type": "int", "min": 1, "max": 1440, "adv": True, "when": {"pbi_enabled": True}},
        {"key": "pbi_parallel", "label": "Chiamate in parallelo", "type": "int", "min": 1, "max": 16, "adv": True, "when": {"pbi_enabled": True}},
        {"key": "pbi_retention_days", "label": "Giorni di storico", "type": "int", "min": 7, "max": 730, "adv": True, "when": {"pbi_enabled": True}},
        {"key": "pbi_job_timeout_sec", "label": "Attesa massima di un job (s)", "type": "int", "min": 60, "adv": True, "when": {"pbi_enabled": True}},
        {"key": "pbi_refresh_timeout_sec", "label": "Attesa massima di un refresh (s)", "type": "int", "min": 60, "adv": True, "when": {"pbi_enabled": True}},
    ]},
    {"id": "ssas", "menu": "Integrazioni", "title": "SSAS", "desc": "Comandi e processing in corso su Analysis Services (facoltativo).", "fields": [
        {"key": "ssas_servers", "label": "Server SSAS", "type": "json", "help": 'Vuoto = spento. Es. [{"name":"SSAS","connection":"Provider=MSOLAP;Data Source=AMLSQLBI;"}]'},
        {"key": "ssas_long_min", "label": "Comando lungo dopo (minuti)", "type": "int", "min": 1},
        {"key": "ssas_refresh_sec", "label": "Lettura ogni (s)", "type": "int", "min": 10, "adv": True},
        {"key": "ssas_adomd_path", "label": "Cartella ADOMD.NET", "type": "str", "adv": True},
    ]},
    # ------------------------------------------------------------------ Sistema
    {"id": "upd", "menu": "Sistema", "title": "Aggiornamenti", "desc": "QOA controlla da solo le nuove versioni e si aggiorna quando glielo dici.", "fields": [
        {"key": "update_check", "label": "Cerca nuove versioni", "type": "bool", "help": "Quando ne esce una compare un avviso: installa ora, più tardi o salta."},
        {"key": "update_token", "label": "Token GitHub (sola lettura)", "type": "secret", "when": {"update_check": True}, "help": "Serve solo se il repository è privato (permesso Contents: Read-only)."},
        {"key": "update_push", "label": "Notifica push quando esce una versione", "type": "bool", "when": {"update_check": True}},
        {"key": "update_interval_hours", "label": "Controlla ogni (ore)", "type": "int", "min": 1, "max": 168, "adv": True, "when": {"update_check": True}},
        {"key": "update_repo", "label": "Repository GitHub", "type": "str", "adv": True, "when": {"update_check": True}},
    ]},
    {"id": "adv", "menu": "Sistema", "title": "Avanzate", "desc": "Regolazioni tecniche: di solito non serve cambiarle.", "fields": [
        {"key": "maintenance_databases", "label": "Database da controllare (vuoto = tutti)", "type": "list"},
        {"key": "benign_waits", "label": "Attese da ignorare", "type": "list", "help": "Una per riga."},
        {"key": "max_stmt_chars", "label": "Lunghezza massima del testo delle query", "type": "int", "min": 200},
        {"key": "spike_window", "label": "Letture per calcolare i picchi", "type": "int", "min": 20, "restart": True},
        {"key": "slow_interval_sec", "label": "Lettura delle risorse ogni (s)", "type": "int", "min": 10},
    ]},
]

# pages of the dashboard menu that are not lists of settings (rendered by the dashboard itself)
PAGES = {"home": "Stato", "access": "Password e utenti"}
MENU = [["", ["home"]], ["Monitoraggio", ["conn", "alerts", "jobs", "history"]], ["Notifiche", ["slack", "teams", "email", "push", "reports"]],
        ["Accesso", ["access", "web", "users", "kill"]], ["Integrazioni", ["claude", "pbi", "ssas"]], ["Sistema", ["upd", "adv"]]]

FIELDS = {f["key"]: {**f, "group": g["id"]} for g in GROUPS for f in g["fields"]}
