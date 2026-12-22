"""Read-only DMV queries used by the collector (validated against AMLSQLBI)."""

REQUESTS_SQL = """
SET NOCOUNT ON;
SELECT r.session_id, r.request_id, r.status, r.command, r.cpu_time, r.total_elapsed_time,
       r.reads, r.writes, r.logical_reads, r.blocking_session_id, r.wait_type, r.wait_time,
       r.wait_resource, r.dop, r.granted_query_memory * 8 AS granted_memory_kb,
       r.percent_complete, r.estimated_completion_time, r.start_time, DB_NAME(r.database_id) AS db,
       s.login_name, s.host_name, s.program_name,
       SUBSTRING(t.text, (r.statement_start_offset/2)+1,
         ((CASE r.statement_end_offset WHEN -1 THEN DATALENGTH(t.text)
           ELSE r.statement_end_offset END - r.statement_start_offset)/2)+1) AS stmt,
       OBJECT_NAME(t.objectid, t.dbid) AS obj
FROM sys.dm_exec_requests r
JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t
WHERE s.is_user_process = 1 AND r.session_id <> @@SPID;
"""

# Sessions that block others but may have no active request (idle with open transaction)
BLOCKERS_SQL = """
SET NOCOUNT ON;
SELECT s.session_id, s.status, s.login_name, s.host_name, s.program_name,
       DB_NAME(s.database_id) AS db, s.open_transaction_count, s.last_request_start_time,
       s.last_request_end_time, LEFT(t.text, {max_chars}) AS last_stmt
FROM sys.dm_exec_sessions s
LEFT JOIN sys.dm_exec_connections c ON c.session_id = s.session_id
OUTER APPLY sys.dm_exec_sql_text(c.most_recent_sql_handle) t
WHERE s.session_id IN (SELECT DISTINCT blocking_session_id FROM sys.dm_exec_requests
                       WHERE blocking_session_id > 0);
"""

COUNTERS_SQL = """
SET NOCOUNT ON;
SELECT RTRIM(counter_name) AS counter_name, cntr_value
FROM sys.dm_os_performance_counters
WHERE (counter_name = 'Batch Requests/sec' AND object_name LIKE '%SQL Statistics%')
   OR (counter_name = 'User Connections' AND object_name LIKE '%General Statistics%')
   OR (counter_name = 'Processes blocked' AND object_name LIKE '%General Statistics%')
   OR (counter_name = 'Page life expectancy' AND object_name LIKE '%Buffer Manager%')
   OR (counter_name IN ('Total Server Memory (KB)', 'Target Server Memory (KB)', 'Memory Grants Pending')
       AND object_name LIKE '%Memory Manager%');
"""

CPU_SQL = """
SET NOCOUNT ON;
SELECT TOP 1 CAST(record AS xml).value('(//SystemIdle)[1]','int') AS idle,
             CAST(record AS xml).value('(//ProcessUtilization)[1]','int') AS sql_cpu
FROM sys.dm_os_ring_buffers
WHERE ring_buffer_type = N'RING_BUFFER_SCHEDULER_MONITOR' AND record LIKE '%<SystemHealth>%'
ORDER BY timestamp DESC;
"""

WAITS_SQL = """
SET NOCOUNT ON;
SELECT wait_type, wait_time_ms, signal_wait_time_ms, waiting_tasks_count
FROM sys.dm_os_wait_stats WHERE waiting_tasks_count > 0;
"""

JOBS_SQL = """
SET NOCOUNT ON;
SELECT CONVERT(varchar(34), CAST(j.job_id AS binary(16)), 1) AS job_hex, j.name,
       ja.start_execution_date AS start_time
FROM msdb.dbo.sysjobactivity ja
JOIN msdb.dbo.sysjobs j ON j.job_id = ja.job_id
WHERE ja.start_execution_date IS NOT NULL AND ja.stop_execution_date IS NULL
  AND ja.session_id = (SELECT MAX(session_id) FROM msdb.dbo.syssessions);
"""

JOB_NAMES_SQL = """
SET NOCOUNT ON;
SELECT CONVERT(varchar(34), CAST(job_id AS binary(16)), 1) AS job_hex, name FROM msdb.dbo.sysjobs;
"""

# --- On-demand detail queries (used by API / MCP) ---
SESSION_DETAIL_SQL = """
SET NOCOUNT ON;
SELECT s.session_id, s.status, s.login_name, s.host_name, s.program_name, s.open_transaction_count,
       s.cpu_time, s.reads, s.writes, s.last_request_start_time, DB_NAME(s.database_id) AS db
FROM sys.dm_exec_sessions s WHERE s.session_id = {sid};

SELECT TOP 200 resource_type, DB_NAME(resource_database_id) AS db, resource_description,
       request_mode, request_status, request_type
FROM sys.dm_tran_locks WHERE request_session_id = {sid} ORDER BY request_status DESC;

SELECT event_info FROM sys.dm_exec_input_buffer({sid}, NULL);

SELECT r.status, r.command, r.wait_type, r.wait_time, r.wait_resource, r.blocking_session_id,
       r.total_elapsed_time, r.cpu_time, r.logical_reads, r.dop
FROM sys.dm_exec_requests r WHERE r.session_id = {sid};
"""

QUERY_PLAN_SQL = """
SET NOCOUNT ON;
SELECT CAST(qp.query_plan AS nvarchar(max)) AS query_plan
FROM sys.dm_exec_requests r
CROSS APPLY sys.dm_exec_query_plan(r.plan_handle) qp
WHERE r.session_id = {sid};
"""

TOP_QUERIES_SQL = """
SET NOCOUNT ON;
SELECT TOP ({n}) qs.execution_count,
       qs.total_worker_time/1000 AS total_cpu_ms,
       qs.total_worker_time/NULLIF(qs.execution_count,0)/1000 AS avg_cpu_ms,
       qs.total_elapsed_time/NULLIF(qs.execution_count,0)/1000 AS avg_elapsed_ms,
       qs.total_logical_reads/NULLIF(qs.execution_count,0) AS avg_logical_reads,
       qs.last_execution_time, DB_NAME(st.dbid) AS db, OBJECT_NAME(st.objectid, st.dbid) AS obj,
       SUBSTRING(st.text, (qs.statement_start_offset/2)+1,
         ((CASE qs.statement_end_offset WHEN -1 THEN DATALENGTH(st.text)
           ELSE qs.statement_end_offset END - qs.statement_start_offset)/2)+1) AS stmt
FROM sys.dm_exec_query_stats qs CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
ORDER BY {order} DESC;
"""

JOB_HISTORY_SQL = """
SET NOCOUNT ON;
SELECT TOP ({n}) j.name, h.step_id, h.step_name, h.run_status,
       msdb.dbo.agent_datetime(h.run_date, h.run_time) AS run_start,
       h.run_duration, LEFT(h.message, 1000) AS message
FROM msdb.dbo.sysjobhistory h JOIN msdb.dbo.sysjobs j ON j.job_id = h.job_id
WHERE (j.name = N'{job}' OR N'{job}' = N'') AND h.step_id > 0
ORDER BY h.instance_id DESC;
"""


# ================= slow collectors =================
JOB_HISTORY_STATS_SQL = """
SET NOCOUNT ON;
SELECT j.name, h.run_status, msdb.dbo.agent_datetime(h.run_date, h.run_time) AS run_start,
       (h.run_duration/10000*3600 + (h.run_duration/100%100)*60 + h.run_duration%100) AS dur_s
FROM msdb.dbo.sysjobhistory h JOIN msdb.dbo.sysjobs j ON j.job_id = h.job_id
WHERE h.step_id = 0 AND h.run_date >= CONVERT(int, CONVERT(char(8), DATEADD(day, -{days}, GETDATE()), 112));
"""

DEADLOCK_COUNT_SQL = """
SET NOCOUNT ON;
SELECT SUM(cntr_value) AS n FROM sys.dm_os_performance_counters
WHERE counter_name = 'Number of Deadlocks/sec' AND instance_name = '_Total' AND object_name LIKE '%:Locks';
"""

DEADLOCKS_SQL = """
SET NOCOUNT ON;
SELECT TOP 20 CONVERT(varchar(40), xed.value('@timestamp','datetime2'), 126) AS ts,
       CAST(xed.query('.') AS nvarchar(max)) AS xml_text
FROM (SELECT CAST(st.target_data AS xml) td FROM sys.dm_xe_session_targets st
      JOIN sys.dm_xe_sessions s ON s.address = st.event_session_address
      WHERE s.name = 'system_health' AND st.target_name = 'ring_buffer') t
CROSS APPLY td.nodes('RingBufferTarget/event[@name="xml_deadlock_report"]') q(xed)
ORDER BY 1 DESC;
"""

TEMPDB_SQL = """
SET NOCOUNT ON;
SELECT TOP 10 session_id,
  SUM(user_objects_alloc_page_count - user_objects_dealloc_page_count
    + internal_objects_alloc_page_count - internal_objects_dealloc_page_count)*8/1024 AS tempdb_mb
FROM sys.dm_db_task_space_usage GROUP BY session_id HAVING SUM(user_objects_alloc_page_count
  - user_objects_dealloc_page_count + internal_objects_alloc_page_count - internal_objects_dealloc_page_count) > 0
ORDER BY 2 DESC;
"""

VERSION_STORE_SQL = "SET NOCOUNT ON; SELECT SUM(version_store_reserved_page_count)*8/1024 AS version_store_mb FROM tempdb.sys.dm_db_file_space_usage;"

LOG_PCT_SQL = """
SET NOCOUNT ON;
SELECT RTRIM(instance_name) AS db, cntr_value AS pct_log_used FROM sys.dm_os_performance_counters
WHERE counter_name = 'Percent Log Used' AND instance_name NOT IN ('_Total','mssqlsystemresource');
"""

LOG_REUSE_SQL = "SET NOCOUNT ON; SELECT name AS db, log_reuse_wait_desc AS wait FROM sys.databases WHERE log_reuse_wait_desc <> 'NOTHING';"

OPEN_TX_SQL = """
SET NOCOUNT ON;
SELECT TOP 10 st.session_id, s.login_name, s.program_name, s.status, DB_NAME(s.database_id) AS db,
       CONVERT(varchar(30), at.transaction_begin_time, 126) AS begin_time,
       DATEDIFF(SECOND, at.transaction_begin_time, GETDATE()) AS age_s
FROM sys.dm_tran_session_transactions st
JOIN sys.dm_tran_active_transactions at ON at.transaction_id = st.transaction_id
JOIN sys.dm_exec_sessions s ON s.session_id = st.session_id
WHERE s.is_user_process = 1 ORDER BY at.transaction_begin_time;
"""

MEM_GRANTS_SQL = """
SET NOCOUNT ON;
SELECT session_id, requested_memory_kb, wait_time_ms, dop FROM sys.dm_exec_query_memory_grants WHERE grant_time IS NULL;
"""

IO_SQL = """
SET NOCOUNT ON;
SELECT DB_NAME(database_id) AS db, SUM(num_of_reads) AS reads, SUM(io_stall_read_ms) AS stall_r,
       SUM(num_of_writes) AS writes, SUM(io_stall_write_ms) AS stall_w,
       SUM(num_of_bytes_read) AS bytes_r, SUM(num_of_bytes_written) AS bytes_w
FROM sys.dm_io_virtual_file_stats(NULL, NULL) GROUP BY database_id;
"""

IO_FILE_SQL = """
SET NOCOUNT ON;
SELECT DB_NAME(vfs.database_id) AS db, mf.name AS file_name, mf.type_desc AS ftype, LEFT(mf.physical_name, 3) AS drive,
       vfs.num_of_reads AS reads, vfs.io_stall_read_ms AS stall_r, vfs.num_of_writes AS writes, vfs.io_stall_write_ms AS stall_w,
       vfs.num_of_bytes_read AS bytes_r, vfs.num_of_bytes_written AS bytes_w
FROM sys.dm_io_virtual_file_stats(NULL, NULL) vfs
JOIN sys.master_files mf ON mf.database_id = vfs.database_id AND mf.file_id = vfs.file_id;
"""

QSTATS_SQL = """
SET NOCOUNT ON;
SELECT TOP 100 CONVERT(varchar(100), qs.sql_handle, 1) AS h, qs.statement_start_offset AS so, qs.execution_count,
       qs.total_worker_time, qs.total_logical_reads, qs.total_elapsed_time,
       DB_NAME(st.dbid) AS db, OBJECT_NAME(st.objectid, st.dbid) AS obj,
       LEFT(SUBSTRING(st.text, (qs.statement_start_offset/2)+1, 600), 600) AS stmt
FROM sys.dm_exec_query_stats qs CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
ORDER BY qs.total_worker_time DESC;
"""

PROCSTATS_SQL = """
SET NOCOUNT ON;
SELECT TOP 300 DB_NAME(database_id) AS db, OBJECT_NAME(object_id, database_id) AS obj, SUM(execution_count) AS execs,
       SUM(total_elapsed_time) AS elapsed, SUM(total_worker_time) AS worker, SUM(total_logical_reads) AS reads
FROM sys.dm_exec_procedure_stats
WHERE database_id > 4 AND database_id < 32767 AND OBJECT_NAME(object_id, database_id) IS NOT NULL
GROUP BY database_id, object_id ORDER BY SUM(total_elapsed_time) DESC;
"""

KILL_PREVIEW_SQL = """
SET NOCOUNT ON;
SELECT s.session_id, s.login_name, s.host_name, s.program_name, s.status, s.is_user_process,
       CONVERT(varchar(30), s.login_time, 126) AS login_time, DB_NAME(s.database_id) AS db,
       r.command, r.percent_complete, r.total_elapsed_time, r.blocking_session_id,
       (SELECT COUNT(*) FROM sys.dm_exec_requests x WHERE x.blocking_session_id = s.session_id) AS blocking_count,
       ISNULL((SELECT SUM(d.database_transaction_log_bytes_used)/1048576 FROM sys.dm_tran_session_transactions t
               JOIN sys.dm_tran_database_transactions d ON d.transaction_id = t.transaction_id
               WHERE t.session_id = s.session_id), 0) AS log_mb,
       (SELECT MIN(a.transaction_begin_time) FROM sys.dm_tran_session_transactions t
        JOIN sys.dm_tran_active_transactions a ON a.transaction_id = t.transaction_id
        WHERE t.session_id = s.session_id) AS tx_begin
FROM sys.dm_exec_sessions s LEFT JOIN sys.dm_exec_requests r ON r.session_id = s.session_id
WHERE s.session_id = {sid};
"""


# ================= job analysis: incremental copy of msdb history + job definitions =================
# Incremental by instance_id (the clustered key of sysjobhistory): cheap even every minute. Steps and job outcomes
# (step_id = 0) are both copied; the monitor keeps them in SQLite after msdb purges its own history.
JOB_HISTORY_INCR_SQL = """
SET NOCOUNT ON;
SELECT TOP ({n}) h.instance_id, j.name AS job, h.step_id, h.step_name, h.run_status, h.run_date, h.run_time,
       h.run_duration, h.retries_attempted AS retries, h.sql_severity, LEFT(h.message, 1200) AS message
FROM msdb.dbo.sysjobhistory h JOIN msdb.dbo.sysjobs j ON j.job_id = h.job_id
WHERE h.instance_id > {last}
  AND h.run_date >= CONVERT(int, CONVERT(char(8), DATEADD(day, -{days}, GETDATE()), 112))
ORDER BY h.instance_id;
"""

JOB_HISTORY_COUNT_SQL = """
SET NOCOUNT ON;
SELECT COUNT(*) AS n, MIN(h.instance_id) AS a, MAX(h.instance_id) AS b FROM msdb.dbo.sysjobhistory h
WHERE h.run_date >= CONVERT(int, CONVERT(char(8), DATEADD(day, -{days}, GETDATE()), 112));
"""

JOB_DEFINITIONS_SQL = """
SET NOCOUNT ON;
SELECT j.name AS job, CAST(j.enabled AS int) AS enabled, c.name AS category, SUSER_SNAME(j.owner_sid) AS owner,
       LEFT(j.description, 300) AS description, s.step_id, s.step_name, s.subsystem, s.database_name,
       LEFT(s.command, 2000) AS command, s.on_success_action, s.on_fail_action, s.retry_attempts
FROM msdb.dbo.sysjobs j
LEFT JOIN msdb.dbo.sysjobsteps s ON s.job_id = j.job_id
LEFT JOIN msdb.dbo.syscategories c ON c.category_id = j.category_id
ORDER BY j.name, s.step_id;

SELECT j.name AS job, sc.name AS schedule, CAST(sc.enabled AS int) AS enabled, sc.freq_type, sc.freq_interval,
       sc.freq_subday_type, sc.freq_subday_interval, sc.freq_relative_interval, sc.active_start_time, sc.active_end_time,
       js.next_run_date, js.next_run_time
FROM msdb.dbo.sysjobs j
JOIN msdb.dbo.sysjobschedules js ON js.job_id = j.job_id
JOIN msdb.dbo.sysschedules sc ON sc.schedule_id = js.schedule_id;
"""

# Plans and cumulative stats of the procedures a job runs (on demand from the job detail, never in the loop)
JOB_PROC_STATS_SQL = """
SET NOCOUNT ON;
SELECT TOP 20 DB_NAME(ps.database_id) AS db, OBJECT_NAME(ps.object_id, ps.database_id) AS obj, ps.execution_count,
       ps.total_worker_time/1000 AS total_cpu_ms, ps.total_elapsed_time/1000 AS total_elapsed_ms,
       ps.total_logical_reads, ps.total_physical_reads, ps.total_logical_writes,
       ps.last_elapsed_time/1000 AS last_elapsed_ms, ps.max_elapsed_time/1000 AS max_elapsed_ms,
       CONVERT(varchar(19), ps.cached_time, 120) AS cached_time, CONVERT(varchar(19), ps.last_execution_time, 120) AS last_execution_time,
       CONVERT(varchar(130), ps.plan_handle, 1) AS plan_handle
FROM sys.dm_exec_procedure_stats ps
WHERE OBJECT_NAME(ps.object_id, ps.database_id) IN ({names})
ORDER BY ps.total_elapsed_time DESC;
"""

JOB_STMT_STATS_SQL = """
SET NOCOUNT ON;
SELECT TOP 15 DB_NAME(st.dbid) AS db, OBJECT_NAME(st.objectid, st.dbid) AS obj, qs.execution_count,
       qs.total_worker_time/1000 AS total_cpu_ms, qs.total_elapsed_time/1000 AS total_elapsed_ms,
       qs.total_logical_reads, qs.total_physical_reads, qs.total_spills,
       qs.last_elapsed_time/1000 AS last_elapsed_ms, qs.max_elapsed_time/1000 AS max_elapsed_ms,
       qs.min_elapsed_time/1000 AS min_elapsed_ms, qs.last_rows,
       CONVERT(varchar(130), qs.plan_handle, 1) AS plan_handle, qs.statement_start_offset AS so, qs.statement_end_offset AS eo,
       LEFT(SUBSTRING(st.text, (qs.statement_start_offset/2)+1,
         ((CASE qs.statement_end_offset WHEN -1 THEN DATALENGTH(st.text) ELSE qs.statement_end_offset END
           - qs.statement_start_offset)/2)+1), 1500) AS stmt
FROM sys.dm_exec_query_stats qs CROSS APPLY sys.dm_exec_sql_text(qs.sql_handle) st
WHERE OBJECT_NAME(st.objectid, st.dbid) IN ({names})
ORDER BY qs.total_elapsed_time DESC;
"""

STMT_PLAN_SQL = """
SET NOCOUNT ON;
SELECT CAST(query_plan AS nvarchar(max)) AS query_plan
FROM sys.dm_exec_text_query_plan({handle}, {so}, {eo});
"""
