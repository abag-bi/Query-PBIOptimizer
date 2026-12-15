"""
SQL Server Auto-Discovery (portata dal PBI Manager in QOA v8: i database vengono analizzati in parallelo).

Interroga i system catalog per trovare automaticamente:
1. Quali stored procedure referenziano quali tabelle (sys.sql_expression_dependencies)
2. Quali SQL Agent job eseguono quali stored procedure (parsing di sysjobsteps.command)
3. Quali view leggono da quali tabelle base (sys.sql_expression_dependencies su sys.views)

Il risultato è una mappa combinata: tabella/vista → procedura → job,
pronta per essere importata nei mappings dell'orchestratore.

Le view non hanno un job proprio (sono un semplice pass-through): quando
una view dipende da una tabella base che è a sua volta popolata da una
stored procedure/job, il mapping combinato include anche una riga per la
view stessa (schema.nome_view → stessa procedura/job della tabella base).
Questo permette di collegare correttamente dataset Power BI il cui modello
legge direttamente da una view SQL, invece che dalla tabella fisica.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

# Classi di SQLSTATE che indicano un problema di connessione TRANSITORIO
# (link di rete caduto, timeout, connessione rifiutata momentaneamente) —
# tipicamente un blip di rete/VPN durante la scansione di molti database in
# sequenza, non un errore permanente (permessi, sintassi, ecc.). Vale la
# pena ritentare automaticamente invece di arrendersi subito su quel
# database. "08xxx" è la classe standard ODBC "Connection Exception";
# HYT00 è il timeout generico del driver.
_TRANSIENT_SQLSTATE_PREFIXES = ("08", "HYT00")

# Regex per EXEC/EXECUTE [schema].[proc] o EXEC proc nel T-SQL dei job steps
_EXEC_RE = re.compile(
    r"\bEXEC(?:UTE)?\s+(?:\[?(\w+)\]?\.)?\[?(\w+)\]?",
    re.IGNORECASE,
)

# Regex per il target di "SELECT ... INTO db.schema.table" / "INSERT INTO
# [db].[schema].[table]" nel testo di una stored procedure — vedi
# SQLDiscovery._discover_proc_tables_via_text_in_db per il motivo per cui
# serve, in aggiunta a sys.sql_expression_dependencies.
_INTO_RE = re.compile(
    r"\bINTO\s+(\[?\w+\]?)(?:\s*\.\s*(\[?\w+\]?))?(?:\s*\.\s*(\[?\w+\]?))?",
    re.IGNORECASE,
)
_LINE_COMMENT_RE = re.compile(r"--[^\r\n]*")
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)


@dataclass
class ProcTableDep:
    """Una stored procedure referenzia una tabella/vista."""
    database_name: str    # database di appartenenza della procedura
    proc_schema: str
    proc_name: str
    table_schema: str
    table_name: str

    @property
    def proc_fqn(self) -> str:
        return f"{self.proc_schema}.{self.proc_name}"

    @property
    def table_fqn(self) -> str:
        return f"{self.table_schema}.{self.table_name}"

    @property
    def proc_full(self) -> str:
        """Fully-qualified: database.schema.proc"""
        return f"[{self.database_name}].{self.proc_schema}.{self.proc_name}"


@dataclass
class ViewTableDep:
    """Una view referenzia una tabella (o un'altra view) base."""
    database_name: str    # database di appartenenza della view
    view_schema: str
    view_name: str
    table_schema: str
    table_name: str

    @property
    def view_fqn(self) -> str:
        return f"{self.view_schema}.{self.view_name}"

    @property
    def table_fqn(self) -> str:
        return f"{self.table_schema}.{self.table_name}"


@dataclass
class JobProcDep:
    """Un SQL Agent job step chiama una stored procedure."""
    job_name: str
    job_enabled: bool
    step_id: int
    step_name: str
    proc_schema: str
    proc_name: str

    @property
    def proc_fqn(self) -> str:
        return f"{self.proc_schema}.{self.proc_name}"


@dataclass
class CombinedMapping:
    """Tripla tabella/vista → procedura → job, pronta per l'importazione."""
    database_name: str    # database della procedura/tabella
    table_schema: str
    table_name: str
    proc_schema: str
    proc_name: str
    job_name: str  # stringa vuota se il job non è stato trovato
    source_kind: str = "TABLE"  # "TABLE" oppure "VIEW"

    @property
    def table_fqn(self) -> str:
        return f"{self.table_schema}.{self.table_name}"

    @property
    def proc_fqn(self) -> str:
        return f"{self.proc_schema}.{self.proc_name}"

    @property
    def job_type(self) -> str:
        """
        Tipo da usare per l'import in table_job_mapping:
        AGENT_JOB se è stato trovato un job SQL Agent, STORED_PROC se esiste
        solo la procedura (nessun job la chiama), VIEW se non c'è né job né
        procedura — vista pass-through senza refresh proprio da monitorare.
        """
        if self.job_name:
            return "AGENT_JOB"
        if self.proc_name:
            return "STORED_PROC"
        return "VIEW"


@dataclass
class DiscoveryResult:
    proc_table_deps: list[ProcTableDep] = field(default_factory=list)
    job_proc_deps: list[JobProcDep] = field(default_factory=list)
    view_table_deps: list[ViewTableDep] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def combined_mappings(self) -> list[CombinedMapping]:
        """
        Ritorna la lista combinata tabella/vista → procedura → job.
        Se per una procedura non esiste un job, job_name è "".

        Oltre alle tabelle fisiche popolate direttamente da una procedura,
        include anche le view che leggono (anche transitivamente, view su
        view) da una di queste tabelle: la view eredita procedura/job della
        tabella base, così un dataset PBI che legge dalla view viene comunque
        collegato correttamente al job che aggiorna i dati sottostanti.
        """
        # proc_fqn → [job_name]
        proc_to_jobs: dict[str, list[str]] = {}
        for dep in self.job_proc_deps:
            proc_to_jobs.setdefault(dep.proc_fqn, [])
            if dep.job_name not in proc_to_jobs[dep.proc_fqn]:
                proc_to_jobs[dep.proc_fqn].append(dep.job_name)

        # table_fqn (lower) → [ProcTableDep] — per risolvere le view sulle
        # tabelle base che una procedura popola.
        table_to_procs: dict[str, list[ProcTableDep]] = {}
        for pt in self.proc_table_deps:
            table_to_procs.setdefault(pt.table_fqn.lower(), []).append(pt)

        # view_fqn (lower) → tabella base referenziata direttamente.
        view_to_table: dict[str, ViewTableDep] = {
            vd.view_fqn.lower(): vd for vd in self.view_table_deps
        }

        def _resolve_base_table(fqn_lower: str, _seen: set | None = None) -> str:
            """Segue la catena view→view→...→tabella base, fino a 5 livelli."""
            _seen = _seen or set()
            if fqn_lower in _seen or len(_seen) > 5:
                return fqn_lower
            _seen.add(fqn_lower)
            vd = view_to_table.get(fqn_lower)
            if vd is None:
                return fqn_lower
            return _resolve_base_table(vd.table_fqn.lower(), _seen)

        result: list[CombinedMapping] = []
        seen: set[tuple] = set()

        for pt in self.proc_table_deps:
            jobs = proc_to_jobs.get(pt.proc_fqn, [""])
            for job in jobs:
                key = (pt.database_name, pt.table_fqn, pt.proc_fqn, job, "TABLE")
                if key in seen:
                    continue
                seen.add(key)
                result.append(CombinedMapping(
                    database_name=pt.database_name,
                    table_schema=pt.table_schema,
                    table_name=pt.table_name,
                    proc_schema=pt.proc_schema,
                    proc_name=pt.proc_name,
                    job_name=job,
                    source_kind="TABLE",
                ))

        # ── Estendi alle view che dipendono (anche transitivamente) da una
        #    tabella base già collegata a procedura/job ──────────────────────
        views_with_job: set[str] = set()
        for vd in self.view_table_deps:
            base_fqn_lower = _resolve_base_table(vd.view_fqn.lower())
            procs = table_to_procs.get(base_fqn_lower, [])
            for pt in procs:
                jobs = proc_to_jobs.get(pt.proc_fqn, [""])
                for job in jobs:
                    key = (vd.database_name, vd.view_fqn, pt.proc_fqn, job, "VIEW")
                    if key in seen:
                        continue
                    seen.add(key)
                    views_with_job.add(vd.view_fqn.lower())
                    result.append(CombinedMapping(
                        database_name=vd.database_name,
                        table_schema=vd.view_schema,
                        table_name=vd.view_name,
                        proc_schema=pt.proc_schema,
                        proc_name=pt.proc_name,
                        job_name=job,
                        source_kind="VIEW",
                    ))

        # ── View "pass-through": nessuna procedura/job trovata sulla
        #    tabella base. Non vengono scartate: sono comunque un mapping
        #    valido (vista senza refresh proprio da monitorare), altrimenti
        #    l'utente non potrebbe mai vederle né importarle da Discovery.
        seen_views: set[str] = set()
        for vd in self.view_table_deps:
            key_v = vd.view_fqn.lower()
            if key_v in views_with_job or key_v in seen_views:
                continue
            seen_views.add(key_v)
            key = (vd.database_name, vd.view_fqn, "", "", "VIEW")
            if key in seen:
                continue
            seen.add(key)
            result.append(CombinedMapping(
                database_name=vd.database_name,
                table_schema=vd.view_schema,
                table_name=vd.view_name,
                proc_schema="",
                proc_name="",
                job_name="",
                source_kind="VIEW",
            ))

        # Ordina per tabella/vista, poi procedura
        result.sort(key=lambda m: (m.table_fqn, m.proc_fqn, m.job_name))
        return result


class SQLDiscovery:
    """
    Scopre automaticamente le relazioni tabella↔procedura↔job
    interrogando i system catalog di SQL Server.

    Supporta più database: per ogni database selezionato esegue
    le query locali (sys.procedures, sys.sql_expression_dependencies)
    cambiando il contesto con USE [dbname].

    I job SQL Agent sono globali (msdb) e vengono correlati alle
    procedure trovate nei vari database tramite parsing del comando T-SQL.

    Richiede:
    - SELECT su sys.procedures, sys.sql_expression_dependencies, sys.objects
    - SELECT su msdb.dbo.sysjobs, msdb.dbo.sysjobsteps
      (permesso SQLAgentReaderRole o VIEW SERVER STATE)
    """

    # Query locale (eseguita dopo USE [dbname]) ─────────────────────────────
    _PROC_TABLE_SQL = """
SELECT
    SCHEMA_NAME(p.schema_id)                        AS proc_schema,
    p.name                                           AS proc_name,
    ISNULL(d.referenced_schema_name, 'dbo')          AS table_schema,
    d.referenced_entity_name                         AS table_name
FROM sys.procedures p
JOIN sys.sql_expression_dependencies d
    ON  d.referencing_id  = p.object_id
    AND d.referenced_class = 1
JOIN sys.objects o
    ON  o.object_id = OBJECT_ID(
            QUOTENAME(ISNULL(d.referenced_schema_name, 'dbo'))
            + '.' + QUOTENAME(d.referenced_entity_name))
WHERE o.type IN ('U', 'V')
ORDER BY p.name, d.referenced_entity_name;
"""

    # Query locale (eseguita dopo USE [dbname]) — view → tabella/view base ──
    _VIEW_TABLE_SQL = """
SELECT
    SCHEMA_NAME(v.schema_id)                         AS view_schema,
    v.name                                            AS view_name,
    ISNULL(d.referenced_schema_name, 'dbo')          AS table_schema,
    d.referenced_entity_name                         AS table_name
FROM sys.views v
JOIN sys.sql_expression_dependencies d
    ON  d.referencing_id  = v.object_id
    AND d.referenced_class = 1
JOIN sys.objects o
    ON  o.object_id = OBJECT_ID(
            QUOTENAME(ISNULL(d.referenced_schema_name, 'dbo'))
            + '.' + QUOTENAME(d.referenced_entity_name))
WHERE o.type IN ('U', 'V')
ORDER BY v.name, d.referenced_entity_name;
"""

    # Query locale (eseguita dopo USE [dbname]) — testo delle procedure, per
    # il fallback "SELECT/INSERT INTO" (vedi _discover_proc_tables_via_text_in_db).
    # sys.sql_expression_dependencies NON include il target di una
    # "SELECT ... INTO tabella": quella tabella viene CREATA dalla query,
    # non è un oggetto già esistente referenziato — quindi per le procedure
    # che ricreano una tabella da zero (pattern comune: DROP TABLE IF EXISTS
    # + SELECT ... INTO) serve leggere il testo della procedura e cercare la
    # clausola INTO direttamente.
    _PROC_DEFINITIONS_SQL = """
SELECT
    SCHEMA_NAME(p.schema_id) AS proc_schema,
    p.name                   AS proc_name,
    m.definition             AS definition
FROM sys.procedures p
JOIN sys.sql_modules m ON m.object_id = p.object_id
WHERE m.definition IS NOT NULL;
"""

    # Query msdb (globale, indipendente dal DB corrente) ────────────────────
    _JOB_STEPS_SQL = """
SELECT
    j.name                   AS job_name,
    CAST(j.enabled AS BIT)   AS job_enabled,
    js.step_id,
    js.step_name,
    js.command,
    js.database_name         AS step_database
FROM msdb.dbo.sysjobs     j
JOIN msdb.dbo.sysjobsteps js ON js.job_id = j.job_id
WHERE js.subsystem = 'TSQL'
ORDER BY j.name, js.step_id;
"""

    def __init__(self, sql_client):
        """sql_client: istanza di core.sql_client.SQLServerClient."""
        self._sql = sql_client

    # ── Public API ────────────────────────────────────────────────────────────

    def get_available_databases(self) -> list[str]:
        """Ritorna i database disponibili e accessibili sul server."""
        return self._sql.get_available_databases()

    def discover(self, databases: Optional[list[str]] = None, progress=None) -> DiscoveryResult:
        """
        Esegue la discovery su tutti i database specificati.

        Se `databases` è None o vuoto, usa il database configurato nel .env
        (comportamento precedente).

        Non solleva eccezioni: errori loggati nel campo `result.error`.
        """
        result = DiscoveryResult()
        errors = []

        # Determina i database da analizzare
        if not databases:
            databases = [self._sql.connection_string.split("DATABASE=")[-1].split(";")[0]
                         if "DATABASE=" in self._sql.connection_string.upper() else "master"]

        # ── Proc → Tabella, fallback testuale e View → Tabella: un worker per DB ──
        # (v8: in parallelo, prima era un database alla volta; ogni worker ha la sua connessione)
        all_proc_deps: list[ProcTableDep] = []
        seen_proc_table: set[tuple] = set()

        def _add_dep(dep: ProcTableDep) -> None:
            key = (
                dep.database_name.lower(), dep.proc_schema.lower(), dep.proc_name.lower(),
                dep.table_schema.lower(), dep.table_name.lower(),
            )
            if key in seen_proc_table:
                return
            seen_proc_table.add(key)
            all_proc_deps.append(dep)

        def _one_db(db: str):
            out = {"cat": [], "txt": [], "view": [], "err": []}
            for key, fn, label in (("cat", self._discover_proc_tables_in_db, "proc→tabella"),
                                   ("txt", self._discover_proc_tables_via_text_in_db, "proc→tabella (testo)"),
                                   ("view", self._discover_view_tables_in_db, "view→tabella")):
                try:
                    out[key] = fn(db)
                except Exception as exc:  # noqa: BLE001
                    msg = f"[{db}] {label}: {exc}"
                    logger.error("Discovery fallita — %s", msg)
                    out["err"].append(msg)
            return db, out

        from concurrent.futures import ThreadPoolExecutor
        workers = max(1, min(int(getattr(self, "parallel", 4) or 4), len(databases)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pbi-discovery") as pool:
            per_db = dict(pool.map(_one_db, databases))
        all_view_deps: list[ViewTableDep] = []
        for db in databases:          # ordine stabile = stesso risultato della versione sequenziale
            out = per_db[db]
            for dep in out["cat"]:
                _add_dep(dep)
            for dep in out["txt"]:
                _add_dep(dep)
            all_view_deps.extend(out["view"])
            errors.extend(out["err"])
            if progress:
                progress(db)
        result.proc_table_deps = all_proc_deps
        result.view_table_deps = all_view_deps

        # ── Job → Procedura (globale, su tutti i DB) ────────────────────────
        try:
            result.job_proc_deps = self._discover_job_procs(all_proc_deps)
            logger.info("Discovery job→proc: %d dipendenze.", len(result.job_proc_deps))
        except Exception as exc:
            msg = f"job→proc: {exc}"
            logger.error("Discovery fallita — %s", msg)
            errors.append(msg)

        if errors:
            result.error = "; ".join(errors)
        return result

    # ── Private helpers ───────────────────────────────────────────────────────

    # Numero massimo di tentativi per un errore di connessione transitorio
    # (1 tentativo iniziale + retry) e attesa fra un tentativo e l'altro.
    _MAX_TRANSIENT_ATTEMPTS = 3
    _RETRY_DELAY_SECONDS = 2

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        """
        True se l'eccezione pyodbc rappresenta un problema di connessione
        transitorio (rete/VPN caduta momentaneamente, timeout) e non un
        errore permanente (permessi mancanti, sintassi, oggetto inesistente).
        """
        sqlstate = ""
        if exc.args:
            sqlstate = str(exc.args[0])
        return any(sqlstate.startswith(p) for p in _TRANSIENT_SQLSTATE_PREFIXES)

    def _query_in_db(self, db_name: str, sql: str) -> list:
        """
        Apre una connessione dedicata, esegue "USE [db_name];" seguito dalla
        query data e ritorna tutte le righe (fetchall()).

        Se l'errore è un problema di connessione TRANSITORIO (SQLSTATE 08xxx
        o HYT00 — link di rete caduto, timeout), ritenta automaticamente fino
        a _MAX_TRANSIENT_ATTEMPTS volte con una breve pausa fra i tentativi,
        così un blip di rete momentaneo durante una scansione lunga di molti
        database non fa perdere il risultato di quel database. Errori non
        transitori (permessi, sintassi, ecc.) vengono sollevati subito, senza
        ritentare.
        """
        hook = getattr(self._sql, "query_in_db", None)
        if hook is not None:            # QOA: connessione fornita dal monitor (o dati demo)
            return hook(db_name, sql)
        import pyodbc

        last_exc: Exception | None = None
        for attempt in range(1, self._MAX_TRANSIENT_ATTEMPTS + 1):
            try:
                conn = pyodbc.connect(self._sql.connection_string, autocommit=False)
                try:
                    conn.execute(f"USE [{db_name}];")
                    cursor = conn.execute(sql)
                    return cursor.fetchall()
                finally:
                    conn.close()
            except pyodbc.Error as exc:
                last_exc = exc
                if not self._is_transient_error(exc) or attempt == self._MAX_TRANSIENT_ATTEMPTS:
                    raise
                logger.warning(
                    "Discovery [%s]: errore di connessione transitorio "
                    "(tentativo %d/%d), ritento tra %ds: %s",
                    db_name, attempt, self._MAX_TRANSIENT_ATTEMPTS,
                    self._RETRY_DELAY_SECONDS, exc,
                )
                time.sleep(self._RETRY_DELAY_SECONDS)
        # Non dovrebbe mai arrivare qui (l'ultimo tentativo solleva sempre),
        # ma per sicurezza rilancia l'ultima eccezione nota.
        if last_exc is not None:
            raise last_exc
        return []

    def _discover_proc_tables_in_db(self, db_name: str) -> list[ProcTableDep]:
        """
        Cambia il contesto al database specificato ed esegue la query locale.
        USE [dbname] + _PROC_TABLE_SQL.
        """
        rows = []
        for row in self._query_in_db(db_name, self._PROC_TABLE_SQL):
            rows.append(ProcTableDep(
                database_name=db_name,
                proc_schema=row[0] or "dbo",
                proc_name=row[1],
                table_schema=row[2] or "dbo",
                table_name=row[3],
            ))
        return rows

    def _discover_proc_tables_via_text_in_db(self, db_name: str) -> list[ProcTableDep]:
        """
        Fallback: scansiona il testo di ogni stored procedure del database
        cercando clausole "... INTO [db].[schema].[tabella]" (SELECT INTO o
        INSERT INTO), che sys.sql_expression_dependencies non traccia mai
        per il target di una SELECT INTO (l'oggetto viene creato dalla
        query, non referenziato come esistente).

        Se la clausola INTO specifica un nome a 3 parti (db.schema.tabella),
        il database del ProcTableDep risultante è quello del TARGET (che può
        essere diverso dal database dove vive la procedura stessa — scrittura
        cross-database, come nel caso concreto che ha fatto nascere questo
        fallback: una proc ovunque situata che scrive in
        [Amilon_Analisi].[dbo].[NomeTabella]). Questo è corretto: ciò che
        conta per il mapping è dove PBI legge la tabella, non dove gira la
        procedura.

        Ignora tabelle temporanee (#tmp) e variabili tabella (@tab): non
        sono oggetti persistenti che un dataset PBI potrebbe mai leggere.
        """
        rows: list[ProcTableDep] = []
        for row in self._query_in_db(db_name, self._PROC_DEFINITIONS_SQL):
            proc_schema = row[0] or "dbo"
            proc_name = row[1]
            definition = row[2] or ""
            for dep in self._parse_into_targets(definition):
                target_db, table_schema, table_name = dep
                rows.append(ProcTableDep(
                    database_name=target_db or db_name,
                    proc_schema=proc_schema,
                    proc_name=proc_name,
                    table_schema=table_schema,
                    table_name=table_name,
                ))
        return rows

    @staticmethod
    def _parse_into_targets(sql_text: str) -> list[tuple[str, str, str]]:
        """
        Estrae i target di "... INTO [db.]schema.tabella" dal testo T-SQL
        di una procedura. Ritorna tuple (database_name_o_vuoto, schema, tabella).
        Ignora tabelle temporanee (#) e variabili tabella (@).
        """
        text = _BLOCK_COMMENT_RE.sub(" ", sql_text)
        text = _LINE_COMMENT_RE.sub(" ", text)

        found: list[tuple[str, str, str]] = []
        seen: set[tuple] = set()
        for match in _INTO_RE.finditer(text):
            parts = [p.strip("[]") for p in match.groups() if p]
            if not parts:
                continue
            first = parts[0]
            if first.startswith("#") or first.startswith("@"):
                continue  # tabella temporanea o variabile tabella — ignora

            if len(parts) >= 3:
                target_db, schema, table = parts[0], parts[1], parts[2]
            elif len(parts) == 2:
                target_db, schema, table = "", parts[0], parts[1]
            else:
                target_db, schema, table = "", "dbo", parts[0]

            key = (target_db.lower(), schema.lower(), table.lower())
            if key in seen:
                continue
            seen.add(key)
            found.append((target_db, schema, table))
        return found

    def _discover_view_tables_in_db(self, db_name: str) -> list[ViewTableDep]:
        """
        Cambia il contesto al database specificato ed esegue la query locale.
        USE [dbname] + _VIEW_TABLE_SQL. Analogo a _discover_proc_tables_in_db
        ma per le view invece delle stored procedure.
        """
        rows = []
        for row in self._query_in_db(db_name, self._VIEW_TABLE_SQL):
            rows.append(ViewTableDep(
                database_name=db_name,
                view_schema=row[0] or "dbo",
                view_name=row[1],
                table_schema=row[2] or "dbo",
                table_name=row[3],
            ))
        return rows

    def _discover_job_procs(
        self,
        proc_deps: list[ProcTableDep],
    ) -> list[JobProcDep]:
        """
        Queries job steps, poi usa regex per trovare EXEC di stored procedure note.
        Considera anche il database del job step (colonna database_name in sysjobsteps).
        """
        # Set di procedure note: lower_name → (schema, database)
        known_procs: dict[str, tuple[str, str]] = {}
        for dep in proc_deps:
            known_procs[dep.proc_name.lower()] = (dep.proc_schema, dep.database_name)

        rows = []
        for row in self._query_in_db("msdb", self._JOB_STEPS_SQL):
            if True:
                job_name    = row[0]
                job_enabled = bool(row[1])
                step_id     = int(row[2])
                step_name   = row[3]
                command     = row[4] or ""
                step_db     = row[5] or ""  # database configurato sullo step

                for proc_schema, proc_name in self._parse_exec_calls(
                    command, known_procs
                ):
                    rows.append(JobProcDep(
                        job_name=job_name,
                        job_enabled=job_enabled,
                        step_id=step_id,
                        step_name=step_name,
                        proc_schema=proc_schema,
                        proc_name=proc_name,
                    ))
        return rows

    @staticmethod
    def _parse_exec_calls(
        sql_text: str,
        known_procs: dict[str, tuple[str, str]],
    ) -> list[tuple[str, str]]:
        """
        Estrae chiamate EXEC/EXECUTE dal testo T-SQL.
        Ritorna solo le procedure presenti in `known_procs`.
        """
        found: list[tuple[str, str]] = []
        for match in _EXEC_RE.finditer(sql_text):
            schema_part = match.group(1) or ""
            name_part   = match.group(2) or ""
            if not name_part:
                continue
            name_lower = name_part.lower()
            if name_lower in known_procs:
                default_schema, _ = known_procs[name_lower]
                schema = schema_part or default_schema
                pair = (schema, name_part)
                if pair not in found:
                    found.append(pair)
        return found
