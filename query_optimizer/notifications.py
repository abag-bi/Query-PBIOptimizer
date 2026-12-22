"""Human-readable description of anomalies for the notification panel (static text, no AI involved)."""
from __future__ import annotations

SEV_ORDER = {"info": 0, "warning": 1, "critical": 2}

TITLES = {
    "blocking": "Blocco in corso", "long_running": "Richiesta molto lunga", "job_slow": "Job più lento del solito",
    "job_failed": "Job fallito", "deadlock": "Deadlock", "spike": "Picco anomalo", "memory_pressure": "Pressione sulla memoria",
    "log_space": "Log transazioni quasi pieno", "tempdb": "Uso elevato di tempdb", "open_transaction": "Transazione aperta da una sessione inattiva",
    "memory_grant": "Richieste in attesa di memoria", "io_latency": "Latenza I/O alta", "collector_down": "Monitor non raccoglie dati", "maintenance": "Manutenzione consigliata", "ssas_long": "SSAS: comando molto lungo", "pbi_refresh_failed": "Power BI: refresh fallito", "pbi_refresh_long": "Power BI: refresh molto lungo", "pbi_orchestration": "Power BI: orchestrazione", "pbi_sla": "Power BI: scadenza dataset", "pbi_gateway": "Power BI: gateway non online", "pbi_auth": "Power BI: accesso scaduto",
    "job_regression": "Job che peggiora", "plan_regression": "Piano di esecuzione peggiorato (Query Store)",
    "baseline_deviation": "Fuori dal normale per questo giorno e ora", "job_forecast": "Job in corso: rischio sforamento",
    "update": "Nuova versione di QOA", "offline": "Riepilogo dopo una pausa di QOA", "fix_result": "Verifica di una correzione conclusa",
}

HINTS = {
    "baseline_deviation": "Il valore è fuori dalla fascia abituale per questo giorno della settimana e questa ora: guarda cosa sta girando adesso e se coincide con un job o un deploy.",
    "job_forecast": "Il job in corso rischia di finire tardi o di sovrapporsi a un altro: apri l'incidente/le previsioni per i rimedi proposti (nessuna azione parte senza la tua conferma).",
    "blocking": "Apri la catena: la sessione in testa è la causa. Valuta se attendere la fine del job o riprogrammare chi è in coda.",
    "long_running": "Controlla se è un job atteso (storico) o una query fuori controllo: sessione, statement e wait.",
    "job_slow": "Confronta con la durata abituale: guarda wait, I/O e blocchi in corso mentre gira.",
    "job_failed": "Leggi il messaggio dell'ultimo step del job in sysjobhistory.",
    "deadlock": "Una delle due sessioni è stata annullata: verifica che il processo ripeta l'operazione e ordina gli accessi alle tabelle.",
    "spike": "Guarda le richieste attive in quel momento: chi consuma CPU/risorse e se coincide con un job.",
    "memory_pressure": "Cerca query con grandi scansioni o memory grant elevati; con PLE basso aumentano le letture fisiche.",
    "log_space": "Controlla log_reuse_wait: se è ACTIVE_TRANSACTION c'è una transazione lunga; se è LOG_BACKUP manca il backup del log.",
    "tempdb": "Identifica la sessione e il suo statement: spesso ordinamenti/hash su grandi volumi o tabelle temporanee.",
    "open_transaction": "Una sessione ferma con transazione aperta tiene lock e impedisce il riutilizzo del log.",
    "memory_grant": "Ci sono query in coda per la memoria: verifica quelle con grant molto grandi.",
    "collector_down": "Controlla la rete/VPN, il server e le credenziali; usa check_connection.py. Finché non riparte, la dashboard non è aggiornata.",
    "io_latency": "Controlla se è un singolo database/file e quali job scrivono in quel momento.",
    "pbi_refresh_failed": "Apri la sezione Power BI → dataset: controlla l'errore, lo stato dei job che caricano le sue tabelle e rilancia il refresh o la pipeline.",
    "pbi_refresh_long": "Il refresh dura molto più del solito: controlla carico su AMLSQLBI e gateway, e se i job che caricano le tabelle stanno ancora girando.",
    "pbi_sla": "Un dataset con scadenza non è aggiornato in tempo: apri la sezione Power BI → dataset, guarda lo stato dei job collegati e avvisa il referente indicato.",
    "pbi_auth": "Microsoft non rinnova più l'accesso di QOA a Power BI (sessione scaduta, cambio password o regola di accesso condizionale). Rifai «Accedi con Microsoft» dalla pagina Power BI; per non doverlo rifare passa all'account di servizio (service principal) nelle Impostazioni Power BI.",
    "pbi_gateway": "Il gateway dati non risulta online: i refresh che lo usano falliranno. Controlla il servizio del gateway sul server che lo ospita.",
    "pbi_orchestration": "La pipeline Power BI non è riuscita a rendere pronte le tabelle: vedi il log della sezione Power BI per il job e l'errore.",
    "ssas_long": "Probabile processing/refresh del modello o query DAX pesante: controlla il job che lo lancia e la sessione SSAS.",
    "job_regression": "Apri il job nell'Analisi job: passo che cresce, sovrapposizioni con altri job e risorse; «Analizza con Claude» per una diagnosi.",
    "plan_regression": "La stessa query ora usa un piano molto più lento: valuta di forzare il piano migliore in Query Store o aggiornare le statistiche.",
    "maintenance": "Controllo periodico (backup, statistiche, indici): vedi il pannello Manutenzione; non è un'emergenza.",
}


def describe(row: dict) -> dict:
    d = row.get("details") or {}
    k = row["kind"]
    extra = ""
    if k == "blocking":
        extra = f" Sessioni bloccate: {d.get('blocked_count', '?')}, attesa massima {d.get('max_wait_s', 0):.0f}s."
        if d.get("seen_before"):
            extra += f" Schema già visto {d['seen_before']} volte."
    elif k == "job_slow":
        extra = f" In corso da {d.get('elapsed_min', 0):.0f} min, di solito {d.get('median_min', 0):.0f} min."
    elif k == "log_space":
        extra = f" Database {d.get('db')}: {d.get('pct')}% usato" + (f", log_reuse_wait {d['log_reuse_wait']}" if d.get("log_reuse_wait") else "") + "."
    return {"title": TITLES.get(k, k), "what": row["message"] + (extra if extra and extra.strip() not in row["message"] else ""),
            "hint": HINTS.get(k, "")}


WAIT_TIPS = {
    "LCK_": "Attende un lock: guarda chi blocca (catena in Blocchi) e se il job in testa può essere spostato in un'altra fascia.",
    "PAGEIOLATCH": "Attende letture da disco: probabile scansione grande o indice mancante; controlla piano e I/O del database.",
    "WRITELOG": "Attende la scrittura del log: molte piccole transazioni o disco del log lento; raggruppa le operazioni in batch.",
    "ASYNC_NETWORK_IO": "Il client consuma i dati lentamente (es. Power BI/SSIS): non è il server, controlla l'applicazione che legge.",
    "CXPACKET": "Parallelismo: verifica MAXDOP / cost threshold e se mancano statistiche aggiornate.",
    "CXCONSUMER": "Parallelismo: verifica MAXDOP / cost threshold e se mancano statistiche aggiornate.",
    "RESOURCE_SEMAPHORE": "Attende memory grant: query con grant enorme o troppe query pesanti in parallelo.",
    "SOS_SCHEDULER_YIELD": "CPU satura: cerca le query con più CPU nello stesso intervallo.",
    "LATCH_": "Contesa su pagine in memoria (spesso tempdb): controlla creazione massiva di tabelle temporanee.",
}


def suggest(row: dict) -> list[str]:
    """Instant, rule-based suggestions (no AI call) for slow jobs/requests and the other anomaly kinds."""
    d = row.get("details") or {}
    k, out = row["kind"], []
    if k in ("job_slow", "long_running"):
        wt = (d.get("wait_type") or "")
        for pref, tip in WAIT_TIPS.items():
            if wt.startswith(pref):
                out.append(tip)
                break
        if k == "job_slow" and d.get("ratio_vs_median", 0) >= 3:
            out.append(f"Molto oltre il normale (x{d['ratio_vs_median']:.1f} la mediana): confronta con l'ultima esecuzione regolare.")
        if d.get("session_id"):
            out.append(f"Sessione {d['session_id']}: usa «Dettagli» per statement e piano; kill solo se confermi che non è atteso.")
    elif k == "io_latency" and d.get("verdict") == "burst":
        out.append("Le query non hanno atteso su I/O: di solito è il checkpoint che scrive a raffica, non serve intervenire.")
    elif k == "io_latency" and d.get("verdict") in ("real_log", "real_waits"):
        out.append("Latenza confermata: sposta il log su disco veloce o riduci le scritture a piccoli commit; verifica anche lo storage.")
    elif k == "memory_pressure" and d.get("suspects"):
        s0 = d["suspects"][0]
        out.append(f"Sospetto principale: sessione {s0.get('session_id')} ({s0.get('job') or s0.get('obj') or s0.get('login')}) ha letto {s0.get('gb_read') or 0:.1f} GB.")
    elif k == "job_regression":
        out.append(f"Ultime esecuzioni {d.get('recent_s', 0) / 60:.0f} min contro {d.get('base_s', 0) / 60:.0f} min di solito: guarda il passo che cresce nel dettaglio del job.")
    elif k == "plan_regression" and d.get("top"):
        t = d["top"][0]
        out.append(f"Query {t['query_id']} in {t['db']}: piano {t['slow_plan']} lento, piano {t['best_plan']} veloce. Query Store permette di forzare il migliore (sp_query_store_force_plan), dopo verifica.")
    elif k == "blocking" and d.get("head_session"):
        out.append(f"La causa è la sessione {d['head_session']}: valuta se attendere o terminarla (kill con conferma).")
    elif k == "log_space":
        out.append("Se il log è pieno per ACTIVE_TRANSACTION cerca la transazione più vecchia; se LOG_BACKUP verifica il job di backup.")
    return out[:3]
