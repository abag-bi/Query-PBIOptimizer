# Query Optimizer & Analyzer

Monitor in tempo reale di AMLSQLBI: carico (CPU, batch/s, PLE, connessioni), richieste e job SQL Agent in
esecuzione, wait stats, **catene di blocchi** e anomalie. I blocchi vengono salvati e possono essere analizzati
da Claude (in tempo reale o dopo) tramite un server MCP che usa il **tuo** account Windows.

## Installazione (da v9.1)
Scarica **QOA-Setup-<versione>.exe** dalla Release di GitHub e fai doppio clic: scegli la cartella, rispondi alle domande (server,
password, telefono, Power BI) e QOA parte. Da prompt: `QOA.exe help` elenca i comandi (`password`, `settings`, `doctor`, `service install`,
`multi`, `cert`...). Gli aggiornamenti li propone QOA da solo. I vecchi `.bat`, `.ps1`, `install.py`, `launch_all.py`, `open_browser.py`,
`set_password.py` non esistono più: le sezioni storiche qui sotto che li citano valgono per le versioni precedenti.
Da sorgente (sviluppo): `python -m venv .venv`, `pip install -r requirements.txt`, `python qoa_exe.py run --demo`; per l'exe `python build_exe.py --installer`.

## v9.9: perché è lento, e se QOA sta bene

- **Corretto**: con un job in corso la pagina Incidenti non si caricava («relTag is not defined», dalla 9.7).
- **«Perché il server è lento adesso?»**: in Stato di salute, sul telefono e per Claude (`explain_load_now`). Dice quanto è carico rispetto al solito, chi blocca chi, chi usa più CPU e cosa fare. La quota di CPU è calcolata tra le sessioni viste nei campioni.
- **Salute di QOA** (Server e manutenzione): ultimi 7 giorni di raccolta, interruzioni con il motivo, controlli periodici, spazio, avvisi inviati. «Riapri la connessione» riparte senza riavviare; «Scarica la diagnostica» crea uno zip senza password, token e indirizzi dei webhook. Per Claude: `get_monitor_health`.
- **Grafici**: dove mancano i dati la linea si interrompe e compare «nessun dato».
- **La dashboard non ferma più la raccolta**: le letture usano connessioni separate; «Costi per app» è circa tre volte più veloce.
- **Aggiornamento dall'icona**: una notifica e la voce «Installa QOA…» aprono la finestra con la barra. Si vede dall'aggiornamento successivo alla 9.9.
- **Release**: a ogni build tutte le pagine vengono aperte in un browser (`tests/pages/check_pages.py`); se una dà errore la Release non esce.

## v9.8: finestra di aggiornamento con avanzamento

- La finestra «Nuova versione» mostra le novità in un elenco leggibile, la data di uscita e se il Setup è già stato scaricato.
- Dopo «Installa ora» c'è una barra: percentuale vera, MB, velocità e tempo rimasto per il download; per l'installazione, mentre QOA è chiuso, una percentuale **stimata** («circa») sulla durata dell'ultimo aggiornamento di quel PC.
- Alla fine dice se è andata bene o se è stata rimessa la versione precedente, con il pulsante «Riprova». La finestra usata durante un aggiornamento è quella della versione di partenza: si vede quindi dall'aggiornamento successivo alla 9.8.

## v9.7: le schede sotto i grafici del Tempo reale si leggono

- **Adesso, Nel periodo, Problemi e storico** rifatte. Ogni argomento ha il suo riquadro con un titolo in chiaro; quelli senza niente da mostrare spariscono e diventano una riga sola («Nessun blocco. Nessuna query in corso.»).
- **Adesso**: i blocchi in corso stanno in cima e dicono chi ferma chi e da quanto. Le query hanno meno colonne e spiegano a parole cosa stanno aspettando. Durata abituale e fine prevista dei job sono nella stessa tabella. I job falliti sono raggruppati, con la data in chiaro (oggi, ieri).
- **Nel periodo**: per ogni query, attesa e utente una barra con la sua quota; ogni attesa ha la spiegazione accanto; «Job nel tempo» ha l'asse degli orari e segna i job falliti. Un clic su una query apre il testo completo.
- **Problemi e storico**: gli avvisi uguali diventano una riga con il numero di volte, i più gravi per primi, e quelli già visti si nascondono. La manutenzione mette in evidenza i database senza un backup recente.
- L'aggiornamento automatico non chiude più i dettagli aperti e non sposta lo scorrimento mentre leggi.

## v9.6: niente console, Power BI più leggibile

- **Nessuna finestra di console.** `QOA.exe` ora è un programma a finestre. Prima era un programma da console che chiedeva di nasconderla, e Windows Terminal (predefinito in Windows 11) ignora quella richiesta: restava aperta una finestra vuota. I comandi interattivi (`QOA.exe settings`, `password`, `doctor`...) aprono una finestra propria.
- **Power BI, 7 voci invece di 11**: Oggi, Dataset, Orari, Errori, Report e modello (solo se configurato), Job collegati, Impostazioni.
- **Oggi** elenca i dataset da sistemare con causa, cosa fare, fino a quando sono buoni i dati e il pulsante per riprovare.
- **Dataset**: meno colonne, filtri con i conteggi, ultimi 10 esiti a colpo d'occhio. La scheda del dataset è divisa in Riepilogo, Tabelle e job, Storico.
- **Finestre rifatte.** Il dettaglio di una query del Tempo reale dice subito se è ferma, per colpa di chi e chi sta bloccando; i numeri si aggiornano da soli. Stesso modello per blocchi, job, incidenti, periodo, chiusura di una sessione, note e silenzi.
- **Impostazioni** di Power BI divise per argomento: si vedono solo i campi che servono, le opzioni avanzate sono chiuse.

## v9.5: meno rumore, più risposte
- **Come faccio a…**: il punto interrogativo in alto (o Ctrl+K, o Strumenti sul telefono) apre una guida con i passi per attivare
  e gestire ogni funzione. Dice se è già accesa e il pulsante porta al campo giusto, evidenziato.
- **Mentre QOA era spento**: al riavvio un solo riepilogo di job, query lente e refresh Power BI di quel periodo, anche sul telefono.
  Per le query serve Query Store; i blocchi di quel periodo non si possono ricostruire. Durata minima nelle Soglie degli avvisi.
- **Meno falsi allarmi**: dopo due incidenti uguali segnati «falso allarme» QOA propone di silenziare solo quel caso per 30 giorni
  o, dove ha senso, di alzare la soglia. Non cambia nulla da solo.
- **La modifica è servita?**: «Segna una modifica» su un job, una procedura o un dataset confronta i 14 giorni prima con quelli dopo e avvisa
  alla fine della misura.
- **Tre cose da fare questa settimana**: in Stato di salute, in ordine di tempo risparmiato.
- **Release provate su Windows**: a ogni build, test, installazione, aggiornamento dalla versione precedente e ripristino girano su
  Windows (`tests/windows/check_setup.py`); se qualcosa non va la Release non esce.
- **Corretto**: su un profilo Windows nuovo QOA poteva chiudersi pochi secondi dopo l'avvio; ora il monitor continua anche se l'icona ha un
  problema, e `data/tray.log` ne registra il motivo; se la nuova QOA.exe era rovinata il ripristino automatico si fermava a metà; le conferme sopra le Impostazioni restavano
  nascoste dietro la finestra.

## v9.3: impostazioni più semplici, avvio senza console
- **Impostazioni rifatte**: menu in cinque sezioni (Monitoraggio, Notifiche, Accesso, Integrazioni, Sistema) più una pagina
  **Stato** che mostra in un colpo d'occhio server, canali degli avvisi attivi, accesso e integrazioni. Ogni pagina ha una
  riga di spiegazione, le opzioni tecniche stanno chiuse in «Opzioni avanzate» e i campi compaiono solo quando servono
  (per esempio i dati del bot Slack solo se scegli il bot). Le scelte hanno nomi leggibili («Solo critici» invece di
  `critical`), i tipi di evento di Slack e di Claude si scelgono con le caselle.
- **Prova in ogni pagina**: Server SQL, Slack, Teams, Email e Notifiche push hanno il loro pulsante di prova, che salva
  prima le modifiche della pagina. Teams ed email si provano separatamente.
- Notifiche divise per canale (Slack, Teams, Email, Push, Report). Password e utenti in una sola pagina; l'app telefono
  è dentro «Rete, HTTPS e telefono». Tolti l'aggiornamento manuale da zip (ora si aggiorna col Setup), il rimando a
  `manage.py` e il campo «Altre istanze» (lo gestisce la scheda Server). La pagina Aggiornamenti mostra versione,
  ultima disponibile e «Controlla ora».
- Il report settimanale funziona anche senza quello giornaliero (parte alle 08:00).
- **Niente console**: QOA.exe nasconde la finestra nera appena parte e, se ne ha una, riparte senza. I comandi da
  riga di comando (`QOA.exe settings`, `doctor`, `password`...) la mostrano come prima.
- **Una sola scheda del browser**: dopo un aggiornamento o un riavvio QOA non apre una nuova scheda se quella già aperta
  si ricollega da sola; dopo l'aggiornamento automatico non apre mai il browser.
- **Corretto**: il riquadro «Aggiornamento» della vecchia pagina Servizio e info usciva dalla finestra.

## v9.2.2: avvisi Slack anche senza creare un'app
- In **Impostazioni → Slack**, modalità webhook, si può incollare anche il link di un flusso di **Workflow Builder** che parte da
  un webhook (`https://hooks.slack.com/triggers/…`). Utile quando l'area di lavoro non permette di creare app Slack.
- Nel flusso crea due variabili di testo, `text` e `link`, e un passo «Invia un messaggio» al canale che le usa. QOA manda solo
  quelle due variabili (niente blocchi) e accetta la risposta `{"ok":true}` del flusso. Valgono le stesse regole: gravità, tipi
  di evento, ore silenziose e raggruppamento per incidente.

## v9.2.1: aggiornamento automatico che funziona, e più veloce
- **Corretto**: la nuova versione non partiva dopo l'aggiornamento automatico e QOA rimetteva la precedente. Il Setup veniva
  lanciato da dentro QOA.exe e passava alla nuova versione le variabili interne di PyInstaller, così la nuova versione cercava
  le librerie della vecchia. Ora Setup e nuova versione partono con un ambiente pulito.
- **Più veloce**: il guardiano chiude QOA da sé prima del Setup (prima Windows aspettava circa 30 secondi per chiuderlo),
  il Setup viene scaricato in anticipo appena esce una nuova versione (o riusato se è già scaricato), il controllo che la
  nuova versione risponda avviene ogni secondo. Se il Setup fallisce la versione precedente torna subito, senza attendere 3 minuti.
- `data\updates\update.log` scrive ogni passo con l'orario e la durata.

## v9.2: Tempo reale ridisegnato, menu a 12 voci
- **Tempo reale**: una sola barra con periodo (spostato dall'intestazione), confronto (nessuno, ieri, settimana scorsa, tipico) e livelli
  come chip. I 10 grafici restano tutti: si filtrano per gruppo (Carico, Memoria, Attese, Disco e log), mostrano il valore attuale e hanno
  un menu ⋯ (ingrandisci, fissa in alto, esporta CSV, nascondi). CPU e Sessioni bloccate sono fissati in alto, più grandi.
  «Opzioni grafici» apre un pannello con viste rapide, grafici mostrati e ordine (trascina o frecce), colonne, altezza e scorciatoie;
  «Salva come vista» mette la disposizione nel link. Le sezioni sotto i grafici sono in tre schede: Adesso, Nel periodo, Problemi e storico.
- **Menu da 23 a 12 voci**: le pagine simili sono schede della stessa voce (Riepilogo e report, Carico e orari, Cambiamenti,
  Blocchi con Playbook, Incidenti con Bacheca, Server e manutenzione). Viste salvate e le pagine accorpate si trovano anche con Ctrl K;
  l'Audit di Claude si apre dal pannello Claude.
- **Intestazione**: niente più Intervallo globale né la pillola duplicata «cose da guardare»; ricerca e Claude come pulsanti.
  Il pannello Claude si apre sopra la pagina senza spostarla. Tutte le pagine hanno titolo e descrizione nello stesso stile.
- **Stato di salute**: le voci uguali diventano una riga con «× N»; a destra i job in corso e quelli in arrivo nelle prossime 8 ore
  (`/api/upcoming`, orario da msdb o stimato dalla pianificazione).
- **Analisi job**: una riga per proposta con i dettagli a richiesta. Pagine vuote (Deploy, Viste, Audit, Heatmap) spiegano cosa fare.
- **Notifica push per le nuove versioni**: quando GitHub ha una Release più nuova, QOA manda una sola notifica per versione ai telefoni
  e ai browser iscritti alle notifiche, anche con la soglia «solo critici». Toccandola sul PC si apre la dashboard con l'avviso
  Installa / Più tardi / Salta; sul telefono si apre l'app. Niente notifica per una versione saltata o mentre l'avviso è rinviato.
  Si spegne in Impostazioni → Aggiornamenti («Notifica push quando esce una nuova versione») o, per un solo telefono,
  da «Non avvisarmi per» → «Nuova versione di QOA».

## v9.1.1: deadlock senza query pesanti
- Il ring buffer di system_health (CAST a xml + shred) costava minuti e milioni di letture a ogni controllo. Ora QOA legge prima il contatore cumulativo «Number of Deadlocks» e apre il buffer solo se è cambiato.

## v9.1: telefono senza installare, Strumenti, Setup con scelta cartella
- **Telefono senza installare nulla**: apri `https://<pc>:8765/m/` nel browser e lascia la scheda aperta (come la dashboard desktop).
  In «Altro» c'è «Tieni lo schermo acceso» (Wake Lock). Il registro resta sul telefono e si sincronizza da solo con il PC
  quando torna raggiungibile (al ritorno online, quando riapri la scheda, ogni aggiornamento). Installare è facoltativo.
- **Scheda Strumenti** nel telefono: salute, incidenti (risolvi o nascondi), blocchi recenti, job (dettaglio e analisi di Claude),
  previsioni, Power BI (refresh), riepilogo, SLO, server, silenzi, annotazioni, domanda a Claude. I grafici pesanti aprono la dashboard.
- **Setup**: chiede dove installare (proposto `%LOCALAPPDATA%\QOA`), controlla che la cartella sia scrivibile; agli aggiornamenti riusa la stessa.
- Repository ripulito da `.bat`, `.ps1` e script di installazione vecchi: tutto passa da `QOA.exe`.

## Architettura
```
SQL Server (DMV, sola lettura, Windows auth)
      │  ogni 5 s
 collector ──► SQLite (data/monitor.sqlite, retention 7 gg)
      │               ▲
 anomaly detection    │ legge storico
      │               │
 FastAPI + dashboard (http://127.0.0.1:8765)      MCP server (stdio) ◄── Claude Desktop
                                                    └─ query live su SQL Server (lock, input buffer, piani, top query, SQL diagnostico read-only)
```

## v9.0: più server, telefono a PC spento, primo avvio

- **Più server SQL**: scheda «Server» → «Server da monitorare»: aggiungi nome, server e porta. Con due o più server QOA (icona o `QOA.exe multi`) avvia un'istanza per ciascuno e la scheda li mostra tutti insieme.
- **App telefono a PC spento**: mostra gli ultimi dati salvati sul telefono con l'ora, il registro continua a funzionare e si sincronizza al ritorno; pulsante «Riprova».
- **Accesso Power BI scaduto**: avviso (anche push) una volta al giorno finché non si rifà il login, con il motivo di Microsoft.
- **Benvenuto al primo avvio** (se QOA non è stato configurato dal Setup): server, password, accesso dal telefono.
- Tutte le conferme e i messaggi della dashboard sono finestre dell'app (niente finestre native del browser).

## v8.7: installer completo e aggiornamenti sicuri

- Nella Release c'è solo **QOA-Setup-<versione>.exe**. Il Setup chiede server SQL, porta, password, accesso dal telefono (certificato HTTPS + regola firewall) e Power BI; installa il driver ODBC 18 se manca; avvio con l'icona, come servizio o a mano; in disinstallazione chiede se cancellare impostazioni e dati.
- **Aggiornamento automatico con ripristino**: se la nuova versione non parte entro 3 minuti QOA rimette quella precedente e lo segnala nella dashboard (log in `data\updates\setup.log`).
- **Segreti cifrati** in `config.json` con la protezione dati di Windows (password, token, client secret).
- Correzioni: log `monitor.out.log` con rotazione, messaggi di `doctor` per l'exe, `QOA.exe multi` al posto di `launch_all.py`, popup di aggiornamento non più doppio, scheda Server in HTTPS, test non più dipendenti dall'ora.

## Installer (da v8.5.7)

- **QOA-Setup-<versione>.exe**: installa per l'utente corrente in `%LOCALAPPDATA%\QOA` (senza amministratore), con collegamenti, avvio automatico opzionale e disinstallazione. `config.json` e `data\` non vengono mai toccati da aggiornamenti e disinstallazione. Per aggiornare basta rilanciare il Setup nuovo sopra quello vecchio.
- **Senza Python sul PC**: metti questa cartella in un repository GitHub privato; `.github/workflows/build.yml` compila QOA.exe e il Setup su Windows (Actions → Build QOA → Run workflow, oppure un tag `v8.5.7`) e li scarichi dagli artefatti o dalla Release.
- **A mano**: installa Inno Setup 6 e lancia `python build_exe.py --installer` (il Setup finisce in `dist\`).
- Il servizio Windows (avvio prima del login) resta `QOA.exe service install` da prompt come amministratore.

## v8.5: un solo QOA.exe

`QOA.exe` sostituisce i .bat e gli script di avvio. Doppio clic = icona nell'area di notifica (accanto all'orologio): avvia il monitor in background e apre la dashboard (https se c'è il certificato). Dal menu dell'icona: Apri dashboard, Installa sul telefono (QR), Avvia con Windows, Cartella dei dati e log, Esci.

**Come ottenerlo** (non si può compilare da Linux, lo crei sul tuo PC Windows, una volta per versione): estrai lo zip, apri un prompt nella cartella `qoa` e lancia `python build_exe.py`. Alla fine trovi `qoa\QOA.exe` (un solo file, circa 45 MB; la prima partenza è più lenta perché si decomprime). `config.json` e `data\` restano accanto all'exe.

Sottocomandi (da prompt): `QOA.exe password`, `settings` (menu), `show`, `set chiave=valore`, `wizard`, `doctor`, `check` (prova SQL Server), `cert [nomi] [--trust-this-pc]`, `service install|uninstall|status` (avvio all'accensione del PC come attività pianificata), `startup on|off` (tray al login), `run [--demo]`, `open`, `mcp`, `version`.

- La CLI di Claude usa `QOA.exe mcp` da sola, non serve più Python.
- Aggiornamenti: si sostituisce QOA.exe (l'aggiornamento da zip dentro la dashboard funziona solo da sorgente).
- Restano esterni: il driver ODBC per SQL Server e la CLI `claude`.
- `build_exe.py`, a compilazione riuscita e dopo aver verificato che `QOA.exe` risponde, elimina da solo i file di avvio non più utili (.bat, .ps1, launch_all.py, set_password.py, open_browser.py, install.py). Restano `query_optimizer/` e gli script usati per ricompilare. `--keep-legacy` non elimina nulla.
- Se l'antivirus segnala l'exe (capita con i file PyInstaller non firmati), aggiungi un'eccezione per `QOA.exe`.

## v8.4: nuovo aspetto (selettore, menu utente, Impostazioni)

- Selettore **SQL Server / Power BI** a due schede con stato dal vivo (Alt+1 / Alt+2), identico nelle due pagine.
- Intestazione ripulita: stato server, versione, tema, notifiche e logout sono nel menu utente.
- **Impostazioni**: navigazione a sinistra per gruppi, ricerca, righe a scheda, badge «modificata» e barra di salvataggio (Salva attivo solo se ci sono modifiche).

## v8.3.3: avvisi che si possono davvero silenziare

* **«Stato in breve»** (la pillola «2 cose da guardare» / «Serve attenzione»): ogni voce ha ora **Nascondi 4 h / 24 h / 7 giorni**. Una voce nascosta ricompare da sola se succede qualcosa di nuovo (un altro fallimento dello stesso job, un nuovo evento nell'incidente). Le voci coperte da un silenzio che hai creato non compaiono più. «Mostra di nuovo tutto» le ripristina. I job falliti nelle ultime 24 h sono ora una voce **per job** (prima un conteggio unico, che restava fisso 24 ore).
* **Incidenti**: nel dettaglio ci sono «Nascondi 24 h / 7 giorni» e «Silenzia <tipo> · <job o database>».
* **Silenzio immediato**: quando silenzi un avviso, anche quelli dello stesso tipo già arrivati e non letti vengono segnati come letti, così i contatori e i badge si abbassano subito (prima restavano accesi fino alla scadenza).

## v8.3.2: HTTPS senza sorprese

* Con il certificato attivo **tutto si apre in https**: `start_dashboard.bat`/`start_demo.bat` aprono `https://localhost:<porta>` appena il monitor risponde (`open_browser.py`), i messaggi all'avvio e `launch_all.py` indicano gli indirizzi https. `python make_cert.py --trust-this-pc` (Windows) rende il certificato attendibile anche per il browser del PC, così non compare più l'avviso.
* **Porta HTTP di appoggio** (`ssl_http_port`, predefinita porta + 10, cioè 8775; 0 = spenta): serve `/m/ca.crt` in HTTP semplice, perché il telefono non può fidarsi del certificato prima di averlo installato, e porta chi scrive `http://` all'indirizzo https. Non serve nient'altro in HTTP. Apri nel firewall anche questa porta. Una richiesta `http://` sulla porta HTTPS stessa (8765) non può essere reindirizzata: il browser mostra «ERR_EMPTY_RESPONSE».
* La pagina `/m/setup` usa l'indirizzo HTTP di appoggio per il QR del certificato.

## v8.3.1: installazione guidata con QR code

Dal PC di QOA apri **`https://localhost:<porta>/m/setup`** (o dal link «Installa sul telefono» nelle Impostazioni dell'app): controlla che sia tutto pronto (rete, password, HTTPS, certificato, notifiche, con il rimedio per ciò che manca) e mostra **due QR code** da inquadrare col telefono, il certificato (una volta sola) e l'app, con le istruzioni per Android e iPhone. L'indirizzo da codificare si sceglie tra quelli del PC. Richiede `pip install segno` (nel requirements); senza, la pagina mostra gli indirizzi da digitare.

## v8.3: il telefono lavora da solo e si sincronizza col desktop

* **App autonoma**: dopo la prima installazione si apre dall'icona anche con PC e dashboard spenti (la pagina è salvata sul telefono) e mostra il registro. Le notifiche arrivate **con l'app chiusa** vengono registrate lo stesso.
* **Registra evento** (Nota / Avviso / Critico) anche offline: resta sul telefono con l'etichetta «da inviare».
* **Sincronizzazione diretta col PC di QOA**, a due vie e senza duplicati: appena il PC è raggiungibile (all'apertura dell'app, ogni 15 s mentre è aperta, quando torna la rete, o con «Sincronizza») gli eventi registrati sul telefono vanno sulla **timeline** del desktop e nel pannello Notifiche → «📱 Registrato dal telefono», con ora vera dell'evento, nome del telefono e ora di sincronizzazione; le note scritte sul desktop arrivano sul telefono. Più telefoni vedono gli eventi l'uno dell'altro. Un evento si può tenere solo sul telefono disattivando «Mostra anche sul desktop».
* Limite: finché il PC di QOA è spento gli eventi non possono arrivare al desktop (aspettano sul telefono). Il monitor SQL, quando il PC è spento, non registra nulla: il telefono conserva solo ciò che ha ricevuto o registrato lui. Un viewer sincronizza ma non scrive sulla timeline condivisa.

## v8.2: app per telefono

Apri **`https://<server>:<porta>/m/`** dal telefono e installala sulla schermata Home: è un'app (PWA) servita dallo stesso QOA, niente store né programmi da installare.

* **Ora**: CPU, blocchi in corso (con la catena), job in esecuzione con barra rispetto alla durata abituale, richieste più lunghe, riepilogo Power BI, ultimi eventi. Si aggiorna ogni 15 s e trascinando in basso.
* **Eventi**: gli stessi avvisi della dashboard desktop (SQL Server e Power BI), filtri per gravità, da leggere, 24 h / 3 / 7 giorni. Nel dettaglio: cosa fare, suggerimenti, catena di blocco, **Chiedi a Claude** (con la tua utenza, come sul desktop), segna letto, silenzia 4 h / 24 h.
* **Registro sul telefono**: ogni evento visto o arrivato con una notifica resta salvato sul telefono (90 giorni, le note per sempre) e si consulta anche **senza rete**. Ricerca, filtri, **Esporta CSV** (o condividi). **Annota evento**: la nota resta sul telefono e va anche sulla timeline della dashboard desktop, con il tuo nome e «(telefono)».
* **Notifiche push** anche con l'app chiusa, con impostazioni **solo per questo telefono**: gravità minima (es. avvisi e critici sul telefono, solo critici sul desktop) e tipi di evento da non notificare. Toccando la notifica si apre l'evento nell'app. «Invia notifica di prova» arriva solo a quel telefono.
* Il login dal telefono riporta all'app e dura **30 giorni** (`auth_mobile_session_days`).

### Cosa serve
1. **Il telefono deve raggiungere il PC di QOA** (Wi-Fi aziendale o VPN): in Impostazioni → Accesso e rete imposta una password (o gli utenti) e indirizzo di ascolto `0.0.0.0`.
2. **HTTPS**: i telefoni permettono installazione e notifiche solo su HTTPS.
   * Certificato aziendale per il server: indicalo in Impostazioni → Accesso e rete → HTTPS (certificato e chiave PEM).
   * Altrimenti `python make_cert.py` (aggiungi i nomi/IP con cui il telefono raggiunge il PC, es. `python make_cert.py amlsqlbi.ecrmitalia.local`): crea un'autorità QOA e il certificato del server e aggiorna config.json. Sul telefono installa **una volta** `qoa-ca.crt` (scaricabile da `https://<server>:<porta>/m/ca.crt`):
     Android: Impostazioni → Sicurezza → Crittografia e credenziali → Installa un certificato → Certificato CA.
     iPhone: apri il file, Impostazioni → Profilo scaricato → Installa, poi Generali → Info → Impostazioni certificati attendibili → attiva «QOA local CA».
   * Riavvia QOA: il supervisore e `manage.py` controllano già l'istanza su HTTPS.
3. **iPhone**: notifiche solo dall'app aggiunta alla schermata Home (Safari → Condividi → Aggiungi alla schermata Home), iOS 16.4 o successivo.
4. Il PC di QOA deve poter uscire verso i servizi push di Google/Apple/Mozilla (fcm.googleapis.com, web.push.apple.com, updates.push.services.mozilla.com) come già per le notifiche desktop.

Il ruolo *viewer* può usare l'app e gestire le notifiche del proprio telefono; segna letto, Chiedi a Claude e silenzio richiedono *operator*.

## v8.1: Power BI più completo e più comodo

* **Conferme in stile app**: niente più popup del browser. Refresh, pipeline (con la scelta «avvia sempre» / «solo se le tabelle sono pronte»), avvio job, eliminazione mapping, sovrascrittura in Discovery e la domanda a Claude (con frasi suggerite) usano finestre della dashboard.
* **Mobile**: tabelle compatte, menu orizzontale, pannello a tutto schermo, finestre adattate; provato a 390 px senza scorrimento orizzontale.
* **Scadenze (SLA)** per dataset: «aggiornato entro le 07:30», solo feriali o tutti i giorni, referente e note. Stati: in tempo, atteso, a rischio (in base alla durata tipica), in ritardo, mancata. Avviso `pbi_sla` quando è a rischio o mancata (una volta al giorno), riga nella panoramica, scheda **Scadenze e orari**.
* **Fine prevista** dei refresh in corso, con barra di avanzamento rispetto alla durata tipica.
* **Errori per causa**: i refresh falliti raggruppati per messaggio (numeri, id e nomi tolti), con suggerimento (credenziali, gateway, timeout, memoria, limite della capacità condivisa, origine non raggiungibile, duplicati...) e «Chiedi a Claude» per gruppo.
* **Mappa oraria** giorno × ora: dove si affollano i refresh, ore più libere, fallimenti.
* **Cosa succedeva su SQL Server** durante un refresh: blocchi, job falliti, deadlock, incidenti, CPU massima; viene dato anche a Claude quando lo interroghi.
* **Catena di dipendenze** job → tabelle → dataset nel pannello del dataset; clic su un job: quali altri dataset dipendono da lui.
* **Azioni su più dataset**: selezione multipla con refresh, pipeline, silenzio avvisi, smetti di monitorare; **silenzio avvisi per dataset** (4 h, 24 h, 7 giorni) che usa i silenzi già esistenti del monitor.
* **Ricerca rapida** `Ctrl+K` (o `/`): sezioni, dataset, job e azioni.
* **Stato del gateway** (se l'account è amministratore del gateway) con avviso `pbi_gateway` se non è online.
* **Riepilogo mattutino**: riga Power BI (falliti e scadenze) nel brief; esportazione CSV dei dataset; strumento MCP `get_powerbi_errors`.
* Correzione: l'avviso «refresh molto lungo» non si ripete più a ogni controllo.

## v8.0: due strumenti, SQL Server e Power BI (PBI Monitor)

All'apertura (`http://127.0.0.1:8765/`) una **finestra iniziale** chiede in quale strumento entrare, con un riepilogo di entrambi.
«Ricorda la scelta» apre direttamente quello preferito; `/?scegli=1` o il pulsante ⇄ riportano alla scelta.
- **SQL Server** è la dashboard di sempre, ora su `/sql` (nessuna funzione tolta). I link vecchi e le notifiche (`/#notif=…`) ci arrivano da soli.
- **Power BI** (`/pbi`) è il vecchio *PBI Manager / PBI Orchestrator* (app desktop customtkinter) portato dentro il monitor, con la stessa grafica della v7.

**Funzioni riprese dal PBI Manager**
- Dataset monitorati con lo stato dell'ultimo refresh; «Carica da Power BI» e scelta dei dataset da monitorare (gli «Usage Metrics» restano esclusi).
- **Tabelle e job** di ogni dataset: database sorgente, tabelle del modello (Scanner API → INFO.PARTITIONS → probe, con confronto per nome simile), stato dell'ultimo run dei job SQL Agent; «Collega tutti al dataset».
- Azioni: refresh Power BI, avvio di un job, **pipeline** (job in errore → retry con backoff secondo la policy → refresh e attesa dell'esito).
- **Mapping** tabella → job / procedura / vista con retry policy, **Discovery SQL** (dipendenze, SELECT/INSERT INTO nel testo, viste su viste, EXEC nei job), **Log** con filtri ed export CSV.
- Login **delegated** (account Microsoft) o **service principal**. Dal servizio il login si fa con il *codice* (microsoft.com/devicelogin) da Impostazioni Power BI; il token resta in `data\pbi_msal_cache.json`.
- **Import** da `orchestrator.db` (Impostazioni Power BI → Importa dal PBI Manager): dataset, monitorati, tabelle collegate, mapping, retry policy, storico refresh e log. Dal `.env` legge solo `MONITORED_DATASETS`.

**Novità**
- Panoramica con KPI, «cosa richiede attenzione», esiti dei 15 giorni, mini timeline; **Timeline dei refresh** con refresh contemporanei e CPU di SQL Server sovrapposta; pannello del dataset con grafico delle durate, pianificazione, ultimo errore, log e **Chiedi a Claude**.
- **Avvisi** nel pannello notifiche del monitor (e push/Teams/Slack se critici): refresh fallito (critico al secondo di fila), refresh molto più lungo del solito (oltre 2× il p90 o soglia fissa).
- **Orchestrazione automatica** opzionale (spenta di default): il daemon del vecchio Orchestrator, dentro il monitor.
- **Power BI Report Server** (opzionale, `pbi_rs_enabled`): refresh pianificati dei .pbix e report lenti da ExecutionLog3 (tempo dati/elaborazione/rendering, utenti). Le query sul catalogo sono da verificare sul server reale.
- **Modello SSAS** nella stessa sezione (dati della scheda SSAS esistente).
- Due tool MCP per Claude: `get_powerbi_status`, `get_powerbi_dataset`.

**Prestazioni rispetto al PBI Manager**
- Lo stato dei refresh lo legge un solo poller in background, con `pbi_parallel` chiamate in parallelo e gestione dei limiti (429/Retry-After). Prima «Aggiorna tutti da PBI» faceva una chiamata alla volta.
- Le pagine non chiamano mai Power BI per disegnarsi: una sola risposta `/api/pbi/overview` con ETag (304 se nulla è cambiato), pausa quando la scheda non è visibile.
- Le sorgenti del modello (Scanner API, fino a 30 s per dataset) restano in cache 12 ore; lo stato dei job collegati arriva con una query per blocco di 500 job.
- La Discovery analizza i database in parallelo. Lo storico refresh è deduplicato (nel vecchio file 2.762 righe diventano 956).

**Dipendenze nuove:** `requests`, `msal` (in `requirements.txt`: rilancia `setup.bat` o `.venv\Scripts\pip install -r requirements.txt`).
**Permessi:** le azioni (refresh, avvio job, pipeline, mapping) richiedono il ruolo *operatore*; login Power BI e import il ruolo *amministratore*.

## v7.0: nuova interfaccia (fase 1)

Solo interfaccia, nessuna funzione della 6.x è stata tolta (Tempo reale con tutti i grafici, Analisi job, Incidenti, Dipendenze, Capacità e what-if, Piani e indici, Server, Impostazioni, Notifiche).
- **Menu laterale a gruppi** (Ora, Analisi, Incidenti, Sistema, Strumenti), pagina iniziale **Stato di salute**: semaforo, KPI, «cosa richiede attenzione», incidenti aperti, CPU delle ultime 8 ore.
- **Ricerca Ctrl+K**: schede, comandi, job e incidenti.
- **Sala controllo**: schermo intero con semaforo e KPI grandi, per il monitor in sala.
- Tema scuro, chiaro o automatico (già presente) resta nel pulsante in alto.
Prossime fasi: timeline Gantt con cursore nel passato, grafo animato dei blocchi, heatmap e baseline, flame graph dei piani, pannello Claude laterale, SLO, riepilogo mattutino, triage dei casi, playbook, calendario job, confronto, deploy, costi, backup, viste salvate, report, audit.

## Installazione (Windows)
Prerequisiti: Python 3.10+, ODBC Driver 18 for SQL Server, account con `VIEW SERVER STATE` e accesso a msdb (lettura).
1. `setup.bat` (crea venv, installa dipendenze, crea `config.json`)
2. `start_demo.bat` per provarlo con dati simulati, oppure `start_dashboard.bat` per il server reale.
3. Per Claude: copia `claude_desktop_config.snippet.json` nella config di Claude Desktop (sostituisci `C:\PERCORSO`)
   e riavvia Claude Desktop. Il collector deve essere in esecuzione (dashboard aperta) per avere lo storico.

## Novità v2
- **Baseline dei job**: durata mediana/p90 da `sysjobhistory` (60 gg); anomalia `job_slow` quando un job supera 2× il p90 (non più la soglia fissa di 60 min), `job_failed` sui nuovi fallimenti.
- **Risorse** (ogni 60 s): % log per database + `log_reuse_wait`, tempdb per sessione, version store, transazioni aperte da sessioni idle, memory grant in attesa, **latenza I/O per database**.
- **Deadlock** dal log `system_health` (richiede VIEW SERVER STATE), **top query nella finestra** (differenza tra snapshot di `dm_exec_query_stats` ogni 5 min).
- **Memoria degli incidenti**: ogni blocco ha una firma (head → vittime | wait); se si ripete l'anomalia dice «già visto N volte», e le diagnosi salvate da Claude (`save_analysis`) vengono riproposte.
- **Notifiche**: `notify_webhook_url` (Teams Workflows o qualsiasi webhook che accetti `{"text": ...}`), per severità ≥ `notify_min_severity`.
- **KILL con conferma** (disattivato di default): `request_kill_session` → anteprima di impatto/rollback + token → `confirm_kill_session` solo dopo il tuo OK. Rifiuta sessioni di sistema, la propria, quelle in `protected_jobs`/`protected_programs` e quelle con oltre `kill_max_log_mb` di log scritto (rollback lungo) salvo `force`. Tutto finisce nella tabella `audit`. Abilita con `"allow_kill": true`; l'account deve avere ALTER ANY CONNECTION.
- **Prompt MCP** pronti: `/diagnose_blocking <id>`, `/why_is_it_slow <job>`, `/health_check`, `/auto_diagnose`.
- **Avvio automatico**: `install_autostart.bat` crea un'attività di Windows che lancia il collector a ogni accesso (con il tuo utente). In alternativa `QOA_MCP_COLLECTOR=1` nella config MCP fa partire il collector dentro il server MCP (usa una sola delle due modalità).

## Claude su richiesta + notifiche (v3)

Il monitor **non chiama mai Claude da solo**: ogni analisi parte solo da un tuo click.

- **Pannello notifiche** (campanella in alto): per ogni evento mostra cosa è successo, un suggerimento e i pulsanti
  «🧠 Chiedi a Claude», «Dettagli blocco», «Copia prompt», «Letto». Filtro per severità.
- **Notifiche push web**: clic su «🔔 Attiva notifiche» (una volta per browser). Servono `pip install pywebpush`
  e `push_contact` (mailto:) in `config.json`. Arrivano solo gli eventi con severità >= `push_min_severity`
  (default `critical`); il clic sulla notifica apre il pannello sull'evento (`/#notif=ID`).
  Funziona su http://127.0.0.1 con il browser in esecuzione; senza sottoscrizione, a scheda aperta usa la notifica locale.
- **Backend di «Chiedi a Claude»** (`claude_backend`): `auto` usa la CLI `claude` se presente (login una volta con `claude`),
  altrimenti l'API Anthropic se esiste `ANTHROPIC_API_KEY` (`pip install anthropic`); `cli`, `api` o `off` per forzare.
  Claude usa solo tool in lettura; KILL e scritture sono bloccati nell'analisi dal pannello.
- Il risultato viene salvato (analisi, causa, risoluzione) e riproposto se lo stesso blocco si ripete.
- Per il MCP in Claude Desktop usa `claude_desktop_config.snippet.json` (forma con `-c`, `cwd` viene ignorato).

## Utente e KILL dalla dashboard

Le richieste attive mostrano utente e host. Il pulsante «⛔ kill» (anche nell'albero dei blocchi) è attivo solo con
`"allow_kill": true` in `config.json`. Flusso in due passi: anteprima (utente, programma, impatto, stima rollback) e
conferma esplicita. Restano i blocchi di sicurezza: sessioni di sistema/proprie, `protected_jobs`/`protected_programs`,
log scritto oltre `kill_max_log_mb` (serve «Forza comunque»), token a scadenza e uso singolo, tutto nell'audit.

## Grafici, replay, utenti, export (v4)

- **Grafici nel tempo** con bande rosse (blocchi) e linee tratteggiate (anomalie): CPU, batch/s, sessioni, PLE, memoria
  (totale/target/grant in attesa), wait nel tempo (top 5), disco (MB/s e latenza scrittura), % log, tempdb, transazione
  aperta più vecchia. Spunta «confronta con ieri» per sovrapporre «ieri» e il valore tipico dei giorni precedenti
  (servono dati di almeno 1 giorno; la memoria dei MB/s disco e dei contatori nuovi parte dal primo avvio di questa versione).
- **Zoom**: trascina su un grafico per ingrandire (tutti i grafici, il diagramma job e le serie si sincronizzano; con
  ◀ ▶ ti sposti, «− zoom out» allarga, doppio clic o «Reimposta» torna indietro). Su intervalli lunghi i grafici mostrano
  media e picco per fascia, ingrandendo tornano i campioni da 5 s. **Maiusc+trascina** (o «Analizza periodo visibile») analizza
  un periodo (richieste, blocchi, anomalie in quel tratto); **clic** per rivedere
  quell'istante (replay: richieste e albero dei blocchi com'erano), con slider e «Torna a live».
- **Richieste attive**: filtro testuale, ordinamento per colonna, CSV. **Job nel tempo**: diagramma con fascia gialla
  dove girano più job insieme. **Consumo per utente / applicazione / database** (CPU, letture, tempo attivo, attesa lock).
- **Avvisi**: pulsante 🔕 per silenziare un tipo (opz. solo se contiene un nome di job/db) per 1 h - 7 giorni; gli eventi
  restano registrati ma senza push/webhook. Lista e rimozione nel pannello notifiche.
- **Export**: report Markdown 24 h (pulsante in alto), incidente di blocco in Markdown (nel dettaglio evento), CSV richieste.
- **Monitor del monitor**: banner rosso se i dati sono fermi; dopo ~6 errori consecutivi parte un avviso critico
  «Monitor non raccoglie dati» (push/webhook) e uno informativo alla ripresa.

## Cosa rileva
| Tipo | Regola (configurabile in config.json) |
|---|---|
| blocking | catena con attesa ≥ 30 s (warning) / ≥ 120 s (critical); eventi salvati da 10 s |
| long_running | richiesta > 60 min (esclusi WAITFOR) |
| spike | CPU / batch/s / sessioni bloccate: z-score ≥ 3 sulla baseline mobile (60 campioni) e sopra soglia minima |
| memory_pressure | PLE sotto 300 s e calato di oltre metà vs mediana recente; oppure info (ogni 6 h) se la mediana è cronicamente bassa |
| job_slow / job_failed | job oltre 2× il proprio p90 storico / nuovo fallimento |
| log_space | log ≥ 85% (warning) / ≥ 95% (critical) per database |
| tempdb, open_transaction, memory_grant | sessione > 10 GB tempdb; sessione idle con transazione aperta > 30 min; grant in attesa > 30 s |
| io_latency | latenza media scrittura > 100 ms / lettura > 50 ms nell'ultimo intervallo |
| deadlock | nuovo deadlock nel system_health |

## Tool MCP per Claude
Monitor: `get_live_snapshot`, `list_blocking_events`, **`analyze_blocking_event`**, `find_similar_incidents`, `save_analysis`,
`list_undiagnosed`, `get_anomalies`, `get_anomaly`, `get_metrics_history`, `get_wait_stats`, `get_request_history`,
`get_job_baselines`, `get_deadlocks`, `get_resource_snapshot`, `get_io_history`, `get_top_queries_window`, `get_audit_log`.
Live: `get_session_detail`, `get_plan_summary`, `get_query_plan`, `get_top_queries`, `get_job_history`,
`run_diagnostic_query` (solo SELECT/WITH/EXEC), `request_kill_session` / `confirm_kill_session` (vedi sopra).

Nella dashboard ogni anomalia ha il pulsante **«copia prompt per Claude»**: incollalo in Claude e parte l'analisi.

## Impatto sul server
Le query usano `READ UNCOMMITTED`, `DEADLOCK_PRIORITY LOW`, `LOCK_TIMEOUT 3s`; una sola connessione, poll ogni 5 s.
Il testo degli statement è troncato a 4000 caratteri. Il guard di `run_diagnostic_query` è best-effort:
la vera protezione sono i permessi del tuo account.

## Test
`pytest tests` (dati simulati: catene di blocchi, anomalie, API, tool MCP).

## v4.3 - Claude che suggerisce soluzioni

* **Suggerimenti istantanei (sempre attivi, senza AI):** nel pannello notifiche, per job/richieste lente e blocchi compaiono righe 💡 basate sul tipo di wait e sullo storico del job.
* **Analisi automatica (opzionale, SPENTA di default):** la casella «🧠 Analisi automatica dei casi lenti» nel pannello notifiche (o `auto_analyze: true` in `config.json`) fa analizzare a Claude da solo job lenti, richieste lunghe e blocchi gravi. Limiti: `auto_analyze_kinds`, `auto_analyze_min_severity`, `auto_analyze_max_per_hour` (default 4), una sola analisi alla volta, mai due volte lo stesso caso. Con la casella spenta Claude parte solo dai tuoi bottoni. Ogni avvio automatico è nell'audit.
* **Azioni proposte:** la diagnosi di Claude può includere `suggested_actions` (kill di una sessione, SQL da copiare ed eseguire a mano, note operative) mostrate come pulsanti. Nulla viene eseguito da solo: il kill passa dalla finestra di conferma e richiede `allow_kill=true`; l'SQL si copia soltanto.

## v5 - operatività

**Avvio automatico (servizio)** - `install_autostart.bat` (PowerShell da amministratore) registra un'attività pianificata *all'avvio di Windows*, anche senza login, con il tuo utente (la password serve per l'accesso Windows a SQL Server). `supervisor.py` riavvia il monitor se si ferma o non risponde a `/api/health` e scrive `data/monitor.log` (con rotazione). Rimozione: `uninstall_autostart.bat`.

**Accesso protetto** - `python set_password.py` salva l'hash in `config.json`; la dashboard chiede la password (cookie di sessione 12 h, blocco dopo 5 tentativi errati/min). `auth_token` serve per script (`Authorization: Bearer ...`). Se `host` non è `127.0.0.1`, senza password il monitor **rifiuta di partire**.

**Avvisi fuori dal browser** - `notify_webhook_url` (Teams Workflows, formato `notify_format: "teams"`, con pulsante «Apri dashboard» se imposti `public_url`) ed email via `smtp_*` + `mail_to`. Un critico non letto dopo `notify_escalate_min` minuti viene ripetuto una volta. Prova: `POST /api/notify/test`. Report automatico: `report_daily_hour` (0-23) e `report_weekly_day` (0=lun) salvano un .md in `data/reports/` e lo inviano ai canali.

**Diagnosi migliori**
- Baseline *per fascia oraria*: un job viene confrontato con le sue esecuzioni nella stessa fascia (feriale/weekend, blocchi di 4 ore); i picchi di CPU/batch normali per quell'ora (dopo 3 giorni di dati) non sono più anomalie.
- Latenza di scrittura **verificata per file**: log lento o query che attendono davvero su I/O = avviso vero; solo file dati a raffiche senza attese = «probabile checkpoint», livello info. È un'euristica, non una prova.
- Calo di PLE: l'avviso indica le sessioni che hanno letto di più nei 10 minuti precedenti.
- Manutenzione (ogni 6 h, sola lettura): backup, log backup mancante in recovery FULL, statistiche obsolete, indici mancanti ad alto impatto. La frammentazione non viene controllata (pesante).

**Uso quotidiano** - «Problemi ricorrenti» (blocchi con stessa firma e job spesso lenti, con suggerimento), annotazioni 📌 sui grafici (manuali; i kill eseguiti si annotano da soli), SSAS opzionale, più server.

**SSAS (opzionale)** - imposta `ssas_servers: [{"name":"SSAS","connection":"Provider=MSOLAP;Data Source=AMLSQLBI;"}]`; servono `pip install pyadomd` e la libreria ADOMD.NET (`ssas_adomd_path` se non è nel GAC). Mostra comandi e sessioni e segnala comandi oltre `ssas_long_min`. Senza queste librerie la scheda lo dice. Non testato contro un SSAS reale.

**Più server** - copia `servers.example.json` in `servers.json` e lancia `python launch_all.py`: una istanza (porta e storico propri) per server, con link reciproci nell'intestazione. Non è una dashboard unica. Per il MCP di Claude Desktop usa `QOA_CONFIG` puntato al config dell'istanza (`data/instances/<nome>.json`).

## v5.1 - impostazioni unificate

* **⚙ Impostazioni** nella dashboard: tutte le impostazioni a gruppi (connessione, rete, soglie, Teams/email, Claude, kill, SSAS, avanzate), password, prova connessione/avvisi/push e riavvio. Le modifiche si applicano subito, tranne quelle marcate «riavvio».
* **`python manage.py`** (o `settings.bat`): un solo programma da riga di comando con lo stesso `config.json` e le stesse regole: `wizard` (prima configurazione), `show`, `set chiave=valore`, `password`, `check`, `doctor`, `service install|uninstall|status`, `start`. Senza argomenti mostra un menu.
* **Se dopo aver estratto lo zip vedi ancora la versione vecchia**: quasi sempre è ancora in esecuzione il vecchio monitor (attività pianificata o `pythonw.exe` della cartella precedente) sulla stessa porta. `python manage.py doctor` lo rileva; la versione in esecuzione è anche nel pill `v5.1` in alto (passa il mouse per vedere la cartella). Dopo averlo fermato, ricarica il browser con Ctrl+F5.

## v5.2 - Analisi job (scheda separata dal tempo reale)

La scheda **🗂 Analisi job** lavora sullo **storico** dei job, non sul tempo reale.

**Storico conservato dal monitor.** Ogni `job_history_refresh_sec` (60 s) copia in SQLite le nuove righe di `msdb.dbo.sysjobhistory` (esecuzioni e passi, in modo incrementale; la prima volta recupera `job_history_backfill_days`, 120 giorni) e ogni ora la definizione dei job (passi, comandi, procedure chiamate, pianificazioni, job avviati da altri job). Lo storico resta nel monitor per `job_history_keep_days` (365) anche dopo che msdb lo cancella. Per ogni esecuzione conclusa mentre il monitor girava si salvano anche CPU, letture, scritture, attese, tempo bloccato e blocchi causati, ricavati dai campioni ogni 5 s (per le esecuzioni precedenti all'installazione queste colonne restano vuote, il resto c'è).

**Cosa mostra**
1. **Cosa si può migliorare**: proposte ordinate per risparmio atteso (minuti a settimana): errori ricorrenti, rallentamenti dell'ultima settimana (con il passo responsabile), conflitti con altri job (con le ore più libere), durata instabile, job che bloccano o sono bloccati, attesa dominante (I/O, parallelismo, log, memoria), indici mancanti e statistiche obsolete sulle tabelle usate dal job (con SQL da eseguire a mano). Sono regole fisse, senza AI; se un job rallenta e inizia a sovrapporsi a un altro nella stessa settimana, il programma lo dice come «causa o effetto» e non lo attribuisce all'altro job.
2. **Classifica job**: esecuzioni, tempo totale, mediana e p95, andamento degli ultimi 7 giorni, fallimenti, esecuzioni anomale, quota in parallelo, CPU/letture/blocchi per esecuzione, attesa principale.
3. **Dettaglio job** (clic su una riga): grafico delle esecuzioni nel tempo con anomalie e fallimenti, passi (durata, quota, tendenza, ultimo errore) e grafico a barre per passo, sovrapposizioni con altri job e differenza di durata con e senza, risorse e attese, istruzioni viste, blocchi dati e subiti, pianificazione e catena di job, **Piani e statistiche (live)** (statistiche cumulative e riepilogo del piano delle procedure del job, lette dal server solo quando premi il pulsante).
4. **🧠 Analizza con Claude**: parte solo dal tuo clic (mai automatico, l'analisi automatica opzionale non copre i job). Claude usa gli strumenti MCP `get_job_analysis`, `get_job_plans`, `get_job_recommendations`, `get_job_ranking` in sola lettura; la diagnosi e le azioni proposte (SQL da copiare, note) si salvano nel dettaglio. Dal MCP in Claude Desktop c'è anche il prompt `/analyze_job <job>`.
5. **Carico per ora del giorno**: job in parallelo e CPU media per fascia, con le sei fasce più libere dove spostare un job.

Impostazioni nel gruppo **Analisi job** (⚙) e in `config.json`: `job_analysis_days`, `job_history_refresh_sec`, `job_history_keep_days`, `job_history_backfill_days`, `job_definitions_refresh_sec`.

Limiti: le proposte sono euristiche da verificare; i valori di CPU/letture per esecuzione sono stime dai campioni ogni 5 s (una procedura breve può sfuggire); «Piani e statistiche» mostra valori cumulativi dall'ultima compilazione del piano.

**v5.2.1** - I pannelli di dettaglio hanno un'intestazione fissa con «✕ Chiudi» sempre visibile; si chiudono anche con Esc o cliccando fuori. Nell'Analisi job: «← Indietro» quando passi da un job a un altro, link diretto `#analisi-job/<nome job>`, filtro «solo job con proposte», esportazione CSV della classifica, e i job in corso nella scheda Tempo reale aprono il loro dettaglio.

## v5.3 - altri miglioramenti sui job

* **Avvisi sui job che peggiorano** (`job_alerts`, `job_alert_pct`): quando la mediana delle ultime 3 esecuzioni supera di almeno il 25% (e 2 minuti) quella delle 20 precedenti parte un avviso «Job che peggiora» (push/Teams/email secondo le soglie), al massimo uno al giorno per job. Dal pannello notifiche «Chiedi a Claude» analizza il job.
* **Report giornaliero/settimanale**: nuova sezione «Job» con tempi, andamento, fallimenti e le proposte principali.
* **Analisi automatica dei job (opt-in)**: con l'analisi automatica accesa, `auto_analyze_jobs: true` (⚙ → Claude) analizza anche i job che peggiorano o falliscono, al massimo una volta al giorno per job e nei limiti orari. Spenta di default.
* **Query Store** (`querystore_refresh_sec`, ogni 6 h): sui soli database dove Query Store è attivo cerca query il cui piano attuale è almeno 3 volte più lento del migliore degli ultimi 14 giorni; le regressioni compaiono nelle proposte dei job che usano quella procedura e in un avviso. Dove non è attivo il dettaglio del job lo dice. Su AMLSQLBI risulta attivo solo su due database storici.
* **SSIS** (`ssis_refresh_sec`): i passi SSIS dei job mostrano i pacchetti; se esiste il catalogo SSISDB si leggono esecuzioni, componenti più lenti ed errori. Se SSISDB non esiste o non è leggibile la scheda lo dice e il resto funziona (su AMLSQLBI SSISDB non esiste).
* **🔮 E se lo spostassi?** nel dettaglio di un job: scegli un orario e vedi le sovrapposizioni con gli altri job negli ultimi giorni, oggi e dopo lo spostamento, con CPU media in quelle ore. È una stima dallo storico.

## v5.3.1 - Claude non riusciva a usare il server dati (CONNECT_TIMEOUT)

Quando il monitor gira come attività pianificata usa `pythonw.exe` (nessuna console). La CLI di Claude avviava il server MCP dei dati con lo **stesso** `pythonw.exe`, ma un server MCP comunica via stdin/stdout e con `pythonw` questi non esistono: la CLI aspettava 30 s e riportava `CONNECT_TIMEOUT`. Ora il server MCP parte sempre con `python.exe` (accanto a `pythonw.exe` in `.venv\Scripts`).
* **Controllo prima di ogni analisi**: il monitor avvia il server MCP come farebbe la CLI e verifica la risposta (handshake MCP). Se non risponde l'analisi **non parte** e in dashboard compare «Analisi non eseguita: il server MCP dei dati non è raggiungibile…» con causa probabile e stderr; non viene più salvata come diagnosi.
* Il pill «Claude» in alto diventa rosso («dati non raggiungibili») se l'ultimo controllo è fallito (primo controllo 25 s dopo l'avvio). `POST /api/analyzer/check` e `python manage.py doctor` (riga «Server MCP») lo rifanno al volo.
* Attesa di avvio del server MCP portata a 90 s (⚙ → Claude → «Attesa avvio server MCP»).

## v5.3.2 - pannello notifiche

Correzione di un errore (`NameError: name 'out' is not defined`) che faceva fallire `/api/notifications` a ogni richiesta e quindi non mostrava il pannello. Tre suggerimenti (latenza I/O e sospetto principale per la memoria) erano finiti nella funzione sbagliata. Ora sono al loro posto, il pannello non cade più se una notifica ha dati incompleti (la riga mostra un testo di ripiego) e ogni ramo è coperto da test.

## v5.3.3 - "Dati non aggiornati" all'avvio
- Il ciclo lento (copia storico job di 120 giorni, Query Store, SSIS, manutenzione) girava nello stesso thread del campionamento da 5 s: alla prima esecuzione poteva durare minuti e la dashboard mostrava "Dati non aggiornati". Ora gira in un thread separato con una **propria connessione** SQL, e la copia dello storico salva a blocchi da 2000 righe rilasciando il lock del database locale.
- All'avvio la dashboard mostra "⏳ Prima lettura dal server in corso…" (per i primi 3 minuti) invece dell'allarme rosso; l'allarme resta se c'è un errore reale.
- `python manage.py doctor` ora legge anche lo stato del collector: ultima lettura riuscita, ultimo errore, ciclo lento in corso, errori per sezione.

## v5.4 - baseline dinamica, incidenti, previsioni, azioni guidate
Nuova scheda **🚨 Incidenti**.
- **Baseline dinamica per giorno e ora.** Il monitor impara cosa è normale per ogni giorno della settimana e ora (CPU, batch/s, sessioni bloccate, richieste attive) e per ogni job (durata abituale in quel giorno e ora). Avvisa solo se il valore resta fuori dal normale (mediana + N deviazioni robuste, mai sotto il p95 osservato) per alcuni campioni di fila: l'ETL notturno non è più un picco, lo stesso carico di domenica pomeriggio sì. Serve almeno 3 giorni di dati; prima valgono le soglie classiche. Impostazioni → «Baseline, incidenti e previsioni».
- **Incidenti.** Gli avvisi correlati (stessa finestra di tempo, stesso job/sessione/database o carico di sistema) diventano un solo incidente con la **probabile causa radice** (l'evento iniziale a priorità più alta) e la catena causa → conseguenze.
- **Memoria degli incidenti.** Da ogni incidente puoi registrare esito, causa e azione. Quando ne arriva uno simile compare «già visto N volte, l'ultima volta: causa …, azione …».
- **Previsione dei job in corso.** Per ogni job in esecuzione: fine stimata (e al peggio), stato rispetto al normale, scadenza opzionale (`job_deadlines`, es. `{"Amilon_DW_Load":"06:30"}`), job che partono mentre è ancora in corso e rimedi proposti. Avviso `job_forecast` se si prevede lo sforamento.
- **Azioni guidate con conferma.** Kill di una sessione, `UPDATE STATISTICS`, spostamento dell'orario di un job giornaliero. Ogni azione: richiesta → anteprima dell'impatto atteso → **esecuzione solo dopo la tua conferma esplicita** → audit e segno sui grafici. Mai nulla in automatico. Kill resta dietro `allow_kill`; le altre dietro `allow_actions` (spento di default). Job e programmi protetti non si toccano; lo spostamento orario si può annullare con una nuova richiesta.

## v5.5 - grafici più leggibili e nuove viste
- **Cursore sincronizzato**: passando il mouse su un grafico compare la stessa linea verticale su tutti gli altri, con una barra in basso che riassume CPU, batch/s, sessioni bloccate, PLE e memoria in quell'istante e gli eventi vicini (incidenti, avvisi, note).
- **Tooltip più chiari**: tutte le serie di quel momento con unità di misura, ordinate per valore, e sotto l'elenco di incidenti, avvisi, note o azioni nello stesso punto.
- **Livelli sui grafici** attivabili uno a uno: fascia normale (baseline per giorno e ora, per CPU, batch/s e sessioni bloccate), incidenti (con numero), blocchi, avvisi, note/deploy e azioni eseguite dal monitor (⚙). Ctrl+clic su un incidente lo apre.
- **Confronto** con ieri, **settimana scorsa** e il giorno tipico.
- **Tema chiaro / scuro / automatico** (pulsante in alto o tasto T), ricordato dal browser.
- **Ingrandisci** un grafico a tutta larghezza (⤢), **tasti** + − ← → 0 per zoom e spostamento, **link alla vista** con l'intervallo incluso (🔗).
- **Stato in breve** in alto: 🟢/🟠/🔴 con l'elenco di cosa guardare (incidenti in corso, job a rischio, job falliti, incidenti da annotare).
- Scheda Incidenti: **problemi ricorrenti** (stesso schema che torna, con l'ora abituale e l'ultima azione) e **📋 Copia riepilogo** pronto per chat o email.
- Il **report** include incidenti (con causa, esito e azione) e azioni eseguite con conferma.

## v5.6 - storico delle esecuzioni di ogni job
Nell'Analisi job, aprendo un job compare la tabella **Storico esecuzioni**: una riga per run con inizio, fine, durata, esito (e retry), durata normale per quel giorno e ora con la differenza in %, chi l'ha avviato, CPU, letture, tempo bloccato, job in parallelo, step falliti e incidenti collegati (clic per aprirli). Clic su una riga: i passi di quella esecuzione con durata, esito e messaggio d'errore. Filtri «solo fallite» e «solo più lente del normale», esportazione CSV. Se mancano ancora le baseline per giorno/ora si usa la mediana del periodo.

## v5.6.1 - intestazione
Icone e testi dell'intestazione non vanno più a capo: etichette su una riga, i pulsanti Impostazioni/Report diventano icone sotto i 1500 px, le righe in eccesso vanno a capo come gruppi interi.

## v5.7 - lo storico dei job viene dal server, non da ciò che ha visto la dashboard
- **Controllo giornaliero con msdb**: il monitor conta le righe di storico che il server ha davvero (finestra «Prima copia: giorni all'indietro») e le confronta con la propria copia. Se mancano righe (monitor spento, installato dopo, copia interrotta) le rilegge dal server, senza duplicare e senza falsi avvisi di «nuovo run». Se la differenza resta uguale (righe non memorizzabili) non rilegge ogni giorno.
- **↻ Rileggi storico dal server** (Analisi job): rilegge tutta la finestra su richiesta, con i giorni a scelta (anche più dei 120 impostati).
- L'intestazione dell'Analisi job mostra se la copia è **allineata al server** (righe server / locali) o quante righe mancano.
- **Job nel tempo** (Tempo reale): le esecuzioni che la dashboard non ha visto compaiono dallo storico del server (barre tratteggiate «storico del server», segnate se fallite).
- Resta ciò che solo il monitor può sapere: CPU, letture, blocchi e attese per run sono campionati in diretta, quindi per le esecuzioni precedenti all'installazione il server non li conserva e si vedono solo durata, esito e passi.

## v5.8 - quando finisce? stima di job e query in corso
Nuova scheda «Fine stimata di job e query in corso» (Tempo reale), e le stesse stime nella previsione job della scheda Incidenti. Per ognuno: fine stimata con **intervallo** (dal 10° al 90° percentile), tempo rimanente, avanzamento e **affidabilità** (alta / media / bassa / nessuna) con spiegazione di come è stata calcolata.
- **Storico condizionato**: conta solo quanto durarono, in passato, le esecuzioni che erano già durate almeno quanto questa. Per i job si usano le esecuzioni dello stesso tipo di giorno e ora.
- **Job per passo**: se il passo corrente è noto, resto del passo + durata tipica dei passi successivi, confrontata con la stima dell'intera esecuzione.
- **Query**: `percent_complete` quando SQL Server lo riporta (backup, restore, rebuild/reorganize, DBCC, rollback); altrimenti lo storico della stessa procedura/statement dai campioni, confrontato con la quota di letture già fatte; in ultimo la durata media dalle statistiche dei piani.
- L'affidabilità scende se c'è poco storico o instabile, se i metodi non concordano, se il run è bloccato da un lock (l'intervallo si allarga) o dura già più di tutto ciò che è stato visto.
- API: `GET /api/eta`.

## v5.9 - notifiche Slack

Slack si affianca a Teams, email e push. Si configura da **Impostazioni → Slack** (nessun file da modificare).

**Due modi di collegarlo**
- **Webhook** (il più semplice): in Slack crea un *Incoming Webhook* per il canale scelto e incolla l'URL (`https://hooks.slack.com/services/...`). Non permette i thread: gli avvisi correlati dello stesso incidente vengono condensati in un aggiornamento ogni N minuti ("+N eventi correlati"); un'escalation di gravità passa sempre subito.
- **Bot token**: crea una Slack app con lo scope `chat:write`, copia il token `xoxb-...`, indica il canale (es. `#db-alert`) e invita il bot nel canale con `/invite @nomebot`. Con il bot ogni incidente ha **un solo thread**: gli aggiornamenti successivi sono risposte, e una risposta critica viene anche mostrata nel canale.

**Opzioni**: gravità minima, tipi di evento (vuoto = tutti), ore silenziose (es. 22:00–07:00: in quella fascia passano solo gli avvisi della gravità indicata, gli altri vengono trattenuti e inviati in **un unico riepilogo** alla fine), raggruppamento per incidente, menzione (`<!channel>`, `<@U123>`) solo sulle critiche, invio dei report programmati.

**Messaggi**: testo + blocchi con incidente, causa probabile, suggerimento e pulsante "Apri dashboard" (se `public_url` è impostato).

**Sicurezza**: URL del webhook e token sono segreti: non vengono mai restituiti in chiaro dall'API né mostrati nella pagina (si vede solo "impostato"), e vengono rimossi da log, cronologia ed errori. Il pulsante **💬 Invia prova a Slack** verifica le credenziali (nel modo bot anche `auth.test`) e spiega l'errore in italiano (es. bot non invitato nel canale). `GET /api/notify/slack/status` mostra stato e ultimi invii.

Nota: i test automatici usano un trasporto simulato; la prima verifica con il vero Slack è il pulsante di prova.

## v6.0 - diagnosi con Claude, dipendenze, what-if, storico a lungo termine

**1. Diagnosi con Claude da un incidente.** Nel dettaglio di un incidente c'è il pulsante *🤖 Diagnosi con Claude*: parte **solo quando lo premi** (mai in automatico). Claude legge i dati del monitor in sola lettura (catena degli eventi, casi simili, attese, piani, dipendenze, what-if), verifica la causa probabile delle regole e scrive analisi, causa e prossimi passi. Le azioni che suggerisce sono **solo proposte**: un kill passa da anteprima e conferma con audit, gli SQL vanno eseguiti a mano. Serve il backend Claude già configurato (CLI o API).

**3. Mappa delle dipendenze (scheda 🕸 Dipendenze).** Job → procedure/pacchetti SSIS → tabelle/viste → cubi. Per ogni oggetto: da cosa dipende e chi viene colpito se si ferma o è in ritardo (job e cubi coinvolti), più i job che lavorano sulle stesse tabelle. Fonti: definizioni dei passi dei job, `sys.sql_expression_dependencies` di ogni database (sola lettura, ogni 6 ore) e, per i cubi, la mappa manuale `deps_cubes` in Impostazioni → Storico. Dal server non si ricava se un oggetto legge o scrive: «usa» significa richiama/cita, tranne dove il testo del passo mostra INSERT/UPDATE/MERGE/DELETE.

**5. Capacità e what-if (scheda 🧮).** «E se spostassi questo job alle 03:30?»: sul giorno tipico dallo storico confronta prima/dopo sovrapposizioni su tabelle condivise, job in parallelo, scadenze (`job_deadlines`) e ordine produttore/consumatore. *Suggerisci l'orario migliore* classifica gli avvii ogni 30 minuti. Sono stime: nulla viene modificato; «Applica» usa l'azione guidata esistente (anteprima, conferma, audit). In più: tendenza delle durate (settimanale, proiezione a 90 giorni) e carico per ora del giorno.

**7a. Storico a lungo termine, due modi selezionabili (Impostazioni → Storico a lungo termine).**
- **file**: un secondo SQLite (`data/history.sqlite`), nessuna installazione;
- **sqlserver**: database dedicato (`qoa_history`, creato se il login può) su SQL Server, anche diverso da quello monitorato, con autenticazione Windows o SQL.
Si archiviano esecuzioni e passi dei job, anomalie, incidenti, blocchi, deadlock, audit, annotazioni e aggregati a 5 minuti delle metriche, con il nome del server su ogni riga. Il database di lavoro resta quello veloce con la retention breve. I pulsanti **Migra nel file / Migra in SQL Server** copiano tutto, confrontano le righe e solo se coincidono cambiano l'impostazione; il vecchio archivio non viene cancellato. *Ripristina* rimette nel database di lavoro i job mancanti (utile dopo una reinstallazione). Password SQL mai mostrata.

Nota: l'archivio su SQL Server è coperto da test con una connessione simulata (istruzioni e parametri), non provato su un server vero: la prima copia riuscita lo conferma (stato in Impostazioni).

Prossima tappa (6.0.x): analisi dei piani, utenti e ruoli, più server in una dashboard, installer unico con aggiornamenti e rollback.

## v6.0.1 - piani e indici, utenti e ruoli, più server, installer e aggiornamenti

**2. Piani e indici (scheda 🧬).** Per ogni query peggiorata (Query Store) il confronto leggibile tra il piano attuale e il migliore: scansioni complete in più, operatori diversi, parallelismo, avvisi (conversioni implicite, spill), concessione di memoria, indice mancante segnalato. In più, per database: **indici mai usati** e **indici ridondanti** (la chiave è la parte iniziale di un altro indice) con lo script `DROP INDEX` da rivedere e copiare, e gli indici mancanti ordinati per impatto. I contatori d'uso si azzerano al riavvio del server: sotto 7 giorni di uptime non si dà nessun verdetto di «mai usato». Tutto è solo suggerimento: il monitor non esegue nulla. Analisi ogni 12 ore (`index_refresh_sec`); disponibile anche a Claude (`get_plan_findings`).

**6. Utenti e ruoli.** Impostazioni → «👥 Utenti» e «Accesso: Windows/AD e ruoli». Ruoli: *solo lettura*, *operatore* (annota, chiede la diagnosi, propone azioni sempre con anteprima e conferma), *amministratore* (impostazioni, utenti, storico, aggiornamenti). Tre modi di entrare, combinabili:
- utenti locali (password con hash);
- **Active Directory**: login con utente e password di dominio (bind LDAP, pacchetto opzionale `pip install ldap3`); il ruolo arriva dai gruppi AD mappati in `auth_ldap_groups`, vale il più alto; senza gruppo mappato l'accesso è negato (o ruolo predefinito);
- **accesso Windows tramite proxy** (es. IIS con autenticazione Windows davanti alla dashboard) che passa un header come `X-Remote-User`: l'header è creduto solo se arriva dagli indirizzi in `auth_trusted_proxies`.
La password condivisa di prima continua a funzionare (amministratore) lasciando vuoto «Utente»; il token per script ha il ruolo `auth_token_role`. Ogni azione dell'audit porta il nome di chi l'ha fatta; «Chi ha fatto cosa» riassume gli ultimi 30 giorni (`/api/audit/actors`, `/api/audit?actor=`). Disattivare un utente o cambiargli ruolo ha effetto subito. L'accesso AD non è stato provato su un dominio vero (test con un controller simulato).

**4. Più server in una dashboard (scheda 🌐 Server).** Ogni server ha la sua istanza (vedi `servers.example.json`, `launch_all.py`); le istanze elencate in «Altre istanze» (`peers`, con `token` facoltativo se quella dashboard chiede accesso) compaiono insieme: stato, cose da guardare, incidenti aperti, versione, freschezza dei dati, link per aprire la dashboard completa. Il token non viene mai mostrato. Lo storico a lungo termine può essere condiviso: ogni riga porta il nome del server.

**7b. Installer unico e aggiornamenti con ritorno indietro.**
- `python install.py` (o `install.bat`): verifiche (Python, driver ODBC, porta), ambiente virtuale, dipendenze, `config.json`, prova di connessione, avvio automatico con `--service`; `--from-zip release.zip --dir C:\qoa` scompatta e installa; `--demo`; `--check` non modifica nulla. Non sovrascrive mai `config.json` né `data/`.
- **Aggiornare**: `python manage.py update qoa-vX.zip` oppure Impostazioni → Servizio e info → «Aggiornamento». Salva un backup della versione in uso (con la configurazione) in `backups/`, installa, verifica che la nuova importi, e **se non parte ripristina da sola la precedente**. Rifiuta zip non più recenti (salvo `--force`), non validi o con percorsi pericolosi. Configurazione e dati non vengono toccati; i file della vecchia versione non più presenti vengono rimossi. Poi riavvia il monitor.
- **Tornare indietro**: `python manage.py rollback [nome]` o il pulsante «Torna a questa versione»; `python manage.py backups` elenca i backup. `--with-db` aggiunge una copia del database di lavoro.

## v7.1: nuove schede (fasi successive)

Tutte le schede della 6.0.1 restano. Novità: Timeline Gantt con cursore nel passato, grafo blocchi animato, heatmap ora×giorno con baseline, flame graph dei piani (in "Piani e indici"), pannello Claude laterale (solo su richiesta), SLO, riepilogo mattutino, triage dei casi, playbook, calendario job, confronto periodi, deploy e modifiche, costi per applicazione, backup, viste salvate, report stampabile/PDF, audit delle richieste a Claude, layout mobile.
Nuovi endpoint `/api/v7/*` (file `v7api.py`), frontend in `static/v7.js` e `static/v7views.js`. Il monitor non chiama mai Claude da solo.
