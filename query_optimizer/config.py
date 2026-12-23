"""Configuration loader. Values can be overridden in config.json (next to the package) or env vars."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

from .frozen import app_dir  # noqa: E402

ROOT = app_dir()


@dataclass
class Config:
    config_path = ""  # not a setting: where this config was loaded from (set by load_config), used by the settings window
    # --- SQL Server connection (Windows authentication, runs as the logged-on user) ---
    server: str = "AMLSQLBI"
    driver: str = "ODBC Driver 18 for SQL Server"
    trust_server_certificate: bool = True
    connect_timeout_sec: int = 10
    query_timeout_sec: int = 30            # v9.8.1: a read that does not answer is dropped and the connection reopened
    slow_query_timeout_sec: int = 600      # same, for the heavy reads of the slow cycle (job history, maintenance...)

    # --- Collector ---
    poll_interval_sec: int = 5
    retention_days: int = 7
    max_stmt_chars: int = 4000
    demo: bool = False  # simulated data source, no SQL Server needed

    # --- Storage / web ---
    db_path: str = str(ROOT / "data" / "monitor.sqlite")
    host: str = "127.0.0.1"
    port: int = 8765
    ssl_certfile: str = ""             # HTTPS: certificate (PEM). Needed for the phone app (push and install) from another device
    ssl_keyfile: str = ""              # HTTPS: private key (PEM) of ssl_certfile
    ssl_http_port: int = -1            # with HTTPS: plain-HTTP side door (redirects to HTTPS, serves /m/ca.crt). -1 = port + 10, 0 = off

    update_check: bool = True          # v8.6: controlla le Release GitHub e propone l'aggiornamento
    update_repo: str = "abag-bi/Query-PBIOptimizer"
    update_token: str = ""             # token GitHub di sola lettura (serve se il repository è privato)
    update_interval_hours: int = 6
    update_push: bool = True           # v9.2: notifica push (telefono e browser) quando esce una nuova versione, una volta per versione

    peers: list = field(default_factory=list)   # other instances shown as links in the header: [{"name": "..", "url": "http://host:8766"}]

    # --- Access control (required if host is not localhost) ---
    auth_password: str = ""            # plain text (simple) ...
    auth_password_hash: str = ""       # ... or a hash made with QOA.exe password (preferred)
    auth_token: str = ""               # bearer token for scripts
    auth_session_hours: int = 12
    auth_mobile_session_days: int = 30  # login from the phone app (/m/): longer session, so it does not ask every day
    auth_token_role: str = "admin"     # role of the script token
    auth_ldap_server: str = ""         # ldaps://dc.example.local : Active Directory login (needs the ldap3 package)
    auth_ldap_domain: str = ""         # NETBIOS name (ECRMITALIA) or DNS suffix (example.local)
    auth_ldap_base_dn: str = ""        # default derived from a DNS domain
    auth_ldap_groups: dict = field(default_factory=dict)   # {"admin": ["QOA-Admins"], "operator": [...], "viewer": [...]}
    auth_ldap_default_role: str = ""   # role for domain users in no mapped group ("" = deny)
    auth_trusted_header: str = ""      # e.g. X-Remote-User, set by IIS/Windows authentication in front of the dashboard
    auth_trusted_proxies: list = field(default_factory=lambda: ["127.0.0.1"])
    auth_trusted_default_role: str = "viewer"

    # --- Anomaly thresholds ---
    blocking_record_sec: int = 10      # chains waiting at least this long are persisted as events
    blocking_warn_sec: int = 30
    blocking_critical_sec: int = 120
    long_request_min: int = 60
    cpu_floor_pct: int = 60            # a spike must also exceed this value
    batch_floor_per_sec: int = 100     # batch/s spikes below this are ignored (a z-score on a quiet server is noise)
    spike_zscore: float = 3.0
    spike_window: int = 60             # samples used for the rolling baseline
    ple_critical: int = 300            # seconds
    anomaly_cooldown_sec: int = 300
    offline_recap_min: int = 30        # v9.5: after a pause this long (PC off, server unreachable) build one recap of what happened (0 = off)

    # --- Slow collectors (resources, jobs, deadlocks, query stats) ---
    slow_interval_sec: int = 60
    jobs_refresh_sec: int = 900
    deadlock_refresh_sec: int = 300
    qstats_refresh_sec: int = 300
    procstats_refresh_sec: int = 1800  # v9.5: cumulative times of the procedures, used to check fixes before/after (0 = off)
    job_history_days: int = 60
    job_slow_factor: float = 2.0       # running job is "slow" above factor * p90 of its history
    # --- Job analysis (copy of msdb job history kept by the monitor, steps included) ---
    job_history_refresh_sec: int = 60      # new rows of msdb.dbo.sysjobhistory are copied every N seconds
    job_history_backfill_days: int = 120   # how far back the first copy goes
    job_history_keep_days: int = 365       # kept in SQLite even after msdb purges its own history
    job_definitions_refresh_sec: int = 3600   # steps, commands and schedules of the jobs
    job_analysis_days: int = 30            # default period of the "Analisi job" view
    job_alerts: bool = True                # alert (info/warning) when a job gets clearly slower than its own history
    job_alert_pct: int = 25                # ... by at least this percentage (and 2 minutes)
    querystore_refresh_sec: int = 21600    # plan regressions from Query Store, only on databases where it is ON (0 = off)
    ssis_refresh_sec: int = 1800           # SSISDB catalog: package executions/errors, only if SSISDB exists (0 = off)
    auto_analyze_jobs: bool = False        # opt-in: when auto-analysis is ON, also analyse job regressions/failures as a job
    maintenance_refresh_sec: int = 21600   # backups / stale statistics / missing indexes (0 = off)
    maintenance_databases: list = field(default_factory=list)   # empty = all user databases (max 30)
    log_warn_pct: int = 85
    log_crit_pct: int = 95
    tempdb_warn_mb: int = 10240
    open_tx_warn_min: int = 30         # idle (sleeping) session with an open transaction
    io_write_warn_ms: int = 100
    io_read_warn_ms: int = 50

    # --- Notifications (Teams Workflows / generic webhook accepting {"text": ...}) ---
    notify_webhook_url: str = ""
    notify_min_severity: str = "critical"
    notify_format: str = "teams"       # teams (Adaptive Card, for Teams Workflows) | text (generic {"text": ...})
    public_url: str = ""               # e.g. http://myserver:8765 - adds an "open dashboard" link to alerts
    notify_escalate_min: int = 30      # critical alerts still unread after N minutes are sent again once (0 = off)
    # Slack (webhook or bot token). Secrets are write-only in the UI.
    slack_enabled: bool = False
    slack_mode: str = "webhook"        # webhook | bot
    slack_webhook_url: str = ""
    slack_bot_token: str = ""          # xoxb-...  (scope chat:write; invite the bot to the channel)
    slack_channel: str = ""            # bot mode: #name or channel id
    slack_min_severity: str = "critical"
    slack_kinds: list = field(default_factory=list)    # empty = every kind
    slack_quiet_from: str = ""         # "22:00"
    slack_quiet_to: str = ""           # "07:00"
    slack_quiet_min_severity: str = "critical"   # during quiet hours only this severity or higher is sent; the rest becomes a digest
    slack_group_incidents: bool = True
    slack_group_window_min: int = 15
    slack_mention: str = ""            # e.g. <!here> or <@U012345>, added to critical alerts
    slack_reports: bool = True         # also post the scheduled reports
    # Long-term history (v6.0): a second SQLite file or a dedicated SQL Server database, selectable and migratable
    history_backend: str = "file"      # "off" | "file" | "sqlserver"
    history_file: str = ""             # default: history.sqlite next to the working database
    history_sql_server: str = ""       # default: the monitored server
    history_sql_database: str = "qoa_history"
    history_sql_auth: str = "windows"  # "windows" | "sql"
    history_sql_user: str = ""
    history_sql_password: str = ""
    history_sql_create_db: bool = True
    history_interval_min: int = 10
    history_retention_days: int = 0    # 0 = keep forever
    index_refresh_sec: int = 43200     # unused/redundant index analysis
    deps_refresh_sec: int = 21600      # dependency map (jobs/procedures/tables) refresh
    deps_cubes: dict = field(default_factory=dict)   # {"Cube": ["Db.dbo.Table", ...]}: which tables feed a cube
    # Email alerts (SMTP). Leave smtp_host empty to disable.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: str = "starttls"    # starttls | ssl | none
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = ""
    mail_to: list = field(default_factory=list)
    mail_min_severity: str = "critical"
    # Scheduled reports (Markdown saved in data/reports and sent to Teams/email)
    report_daily_hour: int = -1        # hour (0-23) for the daily report of the last 24 h; -1 = off
    report_weekly_day: int = -1        # 0=Monday ... 6=Sunday, weekly report of the last 7 days at report_daily_hour; -1 = off

    # --- Browser push notifications (Web Push, VAPID keys are generated automatically in data/) ---
    push_enabled: bool = True
    push_min_severity: str = "critical"   # severity that triggers a push
    push_contact: str = "mailto:admin@example.com"   # VAPID contact, put a real address of yours

    # --- Claude analyzer: "Chiedi a Claude" button (on demand only, never automatic) ---
    claude_backend: str = "auto"       # auto | cli | api | off   (auto: claude CLI if found, else ANTHROPIC_API_KEY)
    claude_cli_path: str = ""          # full path of claude(.exe) if not in PATH
    claude_model: str = "claude-sonnet-5-5"   # used by the api backend (cli uses your Claude Code default)
    claude_timeout_sec: int = 420
    claude_max_turns: int = 12
    mcp_start_timeout_sec: int = 90        # how long the Claude CLI waits for the MCP server to start (default of the CLI: 30)
    # Optional AUTO-analysis of slow things. OFF by default; the dashboard toggle overrides this at runtime.
    auto_analyze: bool = False
    auto_analyze_kinds: list = field(default_factory=lambda: ["job_slow", "long_running", "blocking"])
    auto_analyze_min_severity: str = "warning"   # info | warning | critical (long_running is 'info': lower it to include it)
    auto_analyze_max_per_hour: int = 4

    # --- Controlled actions (KILL) - disabled by default ---
    allow_kill: bool = False
    allow_actions: bool = False        # guided actions beyond KILL (UPDATE STATISTICS, move a job start time): always with confirmation
    kill_max_log_mb: int = 2048        # refuse (unless force) when the session has written more log than this
    kill_token_ttl_sec: int = 120
    protected_jobs: list = field(default_factory=list)
    protected_programs: list = field(default_factory=list)

    # --- v5.4: dynamic baselines, incidents, forecast ---
    dynamic_baselines: bool = True     # alert only when a metric is outside what is normal for THIS weekday and hour
    baseline_sigma: float = 4.0
    baseline_sustain_samples: int = 6  # consecutive 5 s samples outside the normal range
    baseline_refresh_sec: int = 1800
    incident_window_min: int = 20      # alerts closer than this (and related) become one incident
    forecast_enabled: bool = True
    job_deadlines: dict = field(default_factory=dict)   # {"Job name": "06:30"}: warn if the running job is expected to end later

    # --- SSAS (optional): [{"name": "SSAS prod", "connection": "Provider=MSOLAP;Data Source=AMLSQLBI;"}] ---
    ssas_servers: list = field(default_factory=list)
    ssas_refresh_sec: int = 30
    ssas_long_min: int = 15            # a command running longer than this raises an alert
    ssas_adomd_path: str = ""          # folder with Microsoft.AnalysisServices.AdomdClient.dll if not in the GAC
    # ---- v8.0: sezione Power BI (ex PBI Manager / PBI Orchestrator) ----
    pbi_enabled: bool = True               # mostra la sezione Power BI e avvia il poller
    pbi_auth_mode: str = "delegated"       # "delegated" (account Microsoft, device code) | "service_principal"
    pbi_tenant_id: str = ""                # service principal; per "delegated" vuoto = "organizations"
    pbi_client_id: str = ""                # app Entra ID (public client per delegated, confidential per service principal)
    pbi_client_secret: str = ""            # solo service principal
    pbi_poll_min: int = 5                  # ogni quanti minuti leggere lo stato dei refresh dei dataset monitorati
    pbi_parallel: int = 8                  # chiamate Power BI in parallelo (i limiti del servizio sono ~200/ora per dataset)
    pbi_retention_days: int = 90           # storico refresh e log tenuti nel file locale
    pbi_alert_failures: bool = True        # refresh fallito -> avviso nel pannello notifiche (push/Teams/Slack se critico)
    pbi_long_refresh_min: int = 0          # 0 = "lungo" se oltre 2x il p90 storico (min 30 min); >0 soglia fissa
    pbi_auto_orchestrate: bool = False     # motore automatico del vecchio PBI Orchestrator: job in errore -> retry -> refresh
    pbi_job_timeout_sec: int = 7200        # attesa massima di un job SQL Agent durante l'orchestrazione
    pbi_refresh_timeout_sec: int = 3600    # attesa massima di un refresh Power BI durante l'orchestrazione
    pbi_rs_enabled: bool = False           # Power BI Report Server: legge il database del catalogo (sola lettura)
    pbi_rs_server: str = ""                # vuoto = stesso server SQL monitorato
    pbi_rs_database: str = "ReportServer"
    pbi_slow_report_sec: int = 30          # Report Server: visualizzazione lenta oltre questa durata
    pbi_include_ssas: bool = True          # mostra il modello tabulare SSAS (dati della scheda SSAS)

    # --- Ignored waits (benign background waits) ---
    benign_waits: list = field(default_factory=lambda: [
        "SOS_WORK_DISPATCHER", "DISPATCHER_QUEUE_SEMAPHORE", "LAZYWRITER_SLEEP",
        "SLEEP_TASK", "SLEEP_SYSTEMTASK", "SQLTRACE_BUFFER_FLUSH", "WAITFOR",
        "XE_TIMER_EVENT", "XE_DISPATCHER_WAIT", "REQUEST_FOR_DEADLOCK_SEARCH",
        "LOGMGR_QUEUE", "CHECKPOINT_QUEUE", "BROKER_TO_FLUSH", "BROKER_TASK_STOP",
        "BROKER_EVENTHANDLER", "BROKER_RECEIVE_WAITFOR", "BROKER_TRANSMITTER",
        "HADR_FILESTREAM_IOMGR_IOCOMPLETION", "DIRTY_PAGE_POLL", "SP_SERVER_DIAGNOSTICS_SLEEP",
        "QDS_PERSIST_TASK_MAIN_LOOP_SLEEP", "QDS_ASYNC_QUEUE", "FT_IFTS_SCHEDULER_IDLE_WAIT",
        "ONDEMAND_TASK_QUEUE", "PWAIT_ALL_COMPONENTS_INITIALIZED", "CLR_AUTO_EVENT",
        "CLR_MANUAL_EVENT", "WAIT_XTP_HOST_WAIT", "PREEMPTIVE_OS_FLUSHFILEBUFFERS",
        "PVS_PREALLOCATE", "HADR_CLUSAPI_CALL", "PARALLEL_REDO_WORKER_WAIT_WORK",
    ])

    encrypt: str = ""  # "", "yes", "no", "optional" (ODBC 18 default is yes)
    connect_retry_count: int = 0  # 0 = fail fast with the real error instead of silent driver retries

    @property
    def connection_string(self) -> str:
        tsc = "yes" if self.trust_server_certificate else "no"
        enc = f"Encrypt={self.encrypt};" if self.encrypt else ""
        return (
            f"DRIVER={{{self.driver}}};SERVER={self.server};Trusted_Connection=yes;"
            f"TrustServerCertificate={tsc};{enc}ConnectRetryCount={self.connect_retry_count};"
            f"ApplicationName=QueryOptimizerMonitor;"
        )


def load_config(path: str | None = None) -> Config:
    cfg = Config()
    p = Path(path or os.environ.get("QOA_CONFIG", ROOT / "config.json"))
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
        from .secretbox import decrypt_dict   # v8.7: segreti cifrati con DPAPI su Windows
        from .settings_schema import SECRETS
        data = decrypt_dict(data, SECRETS)
        names = {f.name for f in fields(Config)}
        for k, v in data.items():
            if k in names:
                setattr(cfg, k, v)
    cfg.config_path = str(p)
    if os.environ.get("QOA_DEMO") == "1":
        cfg.demo = True
    return cfg
