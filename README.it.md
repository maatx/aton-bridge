# aton-bridge (italiano)

🇬🇧 [English version](README.md)

Leggi i dati del tuo sistema di accumulo **ATON** **in locale**, ogni 10 secondi, e portali in
**Home Assistant** tramite MQTT. L'app ufficiale ATON e il cloud continuano a funzionare come prima.

> **Prima leggi [DISCLAIMER.md](DISCLAIMER.md)** (riassunto in italiano [in fondo](#avvertenze-in-breve)).
> Progetto indipendente della comunità, non collegato ad ATON. Lo usi a tuo rischio.
> I valori derivano da un protocollo non documentato, osservato su un solo impianto
> (firmware `atn815 V204`, modulo di comunicazione ATN830): sul tuo potrebbero essere diversi.

Questa pagina contiene la **guida all'uso**. La parte tecnica (mappa dei campi, metodo di analisi,
valori non ancora decodificati, come contribuire) è solo nel [README inglese](README.md).
In caso di differenze fa fede la versione inglese.

---

## Indice

- [Cosa si ottiene](#cosa-si-ottiene)
- [Come funziona](#come-funziona)
- [Cosa serve](#cosa-serve)
- [Valori da compilare](#valori-da-compilare)
- [Installazione passo per passo](#installazione-passo-per-passo)
- [Tornare indietro](#tornare-indietro)
- [Problemi comuni](#problemi-comuni)
- [Sensori pubblicati](#sensori-pubblicati)
- [Supporto](#supporto)
- [Avvertenze in breve](#avvertenze-in-breve)

---

## Cosa si ottiene

- **41 entità** in Home Assistant, create in automatico (MQTT discovery): SOC (anche i valori BMS
  e inverter), tensione/corrente/potenza della batteria, consumo della casa, potenza di rete, potenza AC
  dell'inverter, potenza dei pannelli, tensione e corrente delle due stringhe, tensione e frequenza di
  rete, temperatura dell'inverter, contatori giornalieri, flussi di energia, un sensore "collegato"
  per i controlli di funzionamento.
- **Aggiornamento ogni 10 s**, direttamente dall'inverter.
- Un **registro grezzo di tutti i messaggi**, nei due sensi, conservato 90 giorni (configurabile):
  serve a decodificare nuovi campi.
- **L'app e il portale ATON continuano a funzionare**: ogni byte viene inoltrato senza modifiche al cloud ATON.
- Nessuna modifica all'inverter. Gira ovunque ci sia Python 3: Docker (amd64, arm64, armv7),
  container LXC su Proxmox, Raspberry Pi, NAS.

## Come funziona

L'inverter mantiene una connessione TCP **in uscita e non cifrata** verso un server ATON sulla porta
**55567**. Una regola **DNAT** sul router devia quella connessione verso aton-bridge, che la inoltra
al vero server e intanto legge una copia dei dati.

```
   prima:  inverter ─────────────────────────────────> cloud ATON ──> app ATON

   dopo:   inverter ──> router (DNAT) ──> aton-bridge ──> cloud ATON ──> app ATON
                                              │
                                              ├──> MQTT ──> Home Assistant
                                              └──> registro grezzo (90 giorni)
```

## Cosa serve

- Un sistema di accumulo ATON collegato alla tua rete (cavo o Wi-Fi).
- Un router che sappia fare **NAT di destinazione (DNAT)** con **condizione sull'IP di origine**:
  UniFi, OpenWrt, pfSense/OPNsense, MikroTik o qualsiasi router Linux.
  Molti router forniti dagli operatori **non** lo permettono.
- Una macchina sempre accesa su cui far girare il bridge: host Docker, NAS, container LXC, Raspberry Pi…
  Deve avere un **IP fisso**, meglio se in una **sottorete/VLAN diversa da quella dell'inverter**
  (vedi Passo 4).
- Un broker MQTT raggiungibile da Home Assistant (per esempio l'add-on Mosquitto).

## Valori da compilare

Il repository non contiene dati di rete reali: questi valori li inserisci **tu**.
Tienili riservati e non pubblicarli mai (il `.gitignore` esclude già `config/` e `data/`).

| Segnaposto | Cos'è | Dove va |
|---|---|---|
| `INVERTER_IP` | IP dell'inverter nella tua rete | `config.ini` → `[bridge] allowed_sources`; regola DNAT del router |
| `ATON_SERVER_IP` | IP del server ATON a cui si collega l'inverter (Passo 1) | `config.ini` → `[cloud] host`; regola DNAT del router |
| `BRIDGE_IP` | IP fisso della macchina su cui gira aton-bridge | regola DNAT e regola firewall del router |
| `MQTT_BROKER_IP` | IP o nome del broker MQTT | `config.ini` → `[mqtt] host` |
| `aton-bridge` / `CHANGE_ME` | Utente e password MQTT | `config.ini` → `[mqtt] username`, `password` |
| `TZ` | Il tuo fuso orario, per l'Italia `Europe/Rome` | `docker-compose.yml` (i contatori giornalieri si azzerano a mezzanotte locale) |
| `YOUR_SERIAL`, `YOUR_PHONE` | entity_id e servizio di notifica | `examples/home_assistant_watchdog.yaml` |

Finché `config.ini` contiene ancora i segnaposto di esempio, il bridge **si rifiuta di partire**.
I commenti dentro `config.example.ini` sono in inglese: i valori da cambiare sono segnati con `<-- FILL IN`.

---

## Installazione passo per passo

### Passo 1 - Trova l'inverter e il suo server ATON

1. Assegna all'inverter una **prenotazione DHCP** (IP fisso) sul router. Annotalo: è `INVERTER_IP`.
2. Trova il server con cui parla. L'inverter tiene aperta una sola connessione TCP di lunga durata
   verso la porta **55567**:
   - **Interfaccia del router**: guarda le connessioni attive o i flussi di traffico dell'inverter.
   - **Router basato su Linux, via SSH** (UniFi, OpenWrt…):
     ```bash
     grep "src=INVERTER_IP " /proc/net/nf_conntrack | grep "dport=55567"
     ```
     L'indirizzo `dst=` di quella riga è `ATON_SERVER_IP`.

   Sull'impianto usato per lo sviluppo il server era un indirizzo AWS a Francoforte. Il tuo potrebbe essere diverso.

### Passo 2 - Crea un utente MQTT

Crea un utente dedicato, per esempio `aton-bridge`. Con l'add-on Mosquitto di Home Assistant puoi
creare un utente di Home Assistant (solo accesso locale, non amministratore) oppure aggiungere un
login nella configurazione dell'add-on.

### Passo 3 - Installa e avvia il bridge

#### Opzione A - Docker / Docker Compose (qualsiasi architettura)

```bash
git clone <questo repository> aton-bridge
cd aton-bridge
mkdir -p config data
cp config.example.ini config/config.ini
nano config/config.ini          # compila ogni valore segnato "<-- FILL IN"
nano docker-compose.yml         # imposta TZ, per esempio Europe/Rome
docker compose up -d --build
docker logs -f aton-bridge
```

L'immagine si basa su `python:3.12-slim` (multi-architettura), quindi si costruisce anche sui NAS ARM.
`network_mode: host` serve perché il bridge veda il vero IP di origine dell'inverter.

#### Opzione B - Linux con systemd (Debian/Ubuntu, LXC su Proxmox, Raspberry Pi)

```bash
sudo apt install -y python3 python3-paho-mqtt
sudo useradd --system --home /var/lib/aton-bridge --shell /usr/sbin/nologin aton-bridge
sudo mkdir -p /opt/aton-bridge /etc/aton-bridge /var/lib/aton-bridge
sudo cp aton_bridge.py /opt/aton-bridge/
sudo cp config.example.ini /etc/aton-bridge/config.ini
sudo nano /etc/aton-bridge/config.ini   # compila i valori; imposta raw_dir = /var/lib/aton-bridge
sudo chown aton-bridge: /var/lib/aton-bridge
sudo chown root:aton-bridge /etc/aton-bridge/config.ini && sudo chmod 640 /etc/aton-bridge/config.ini
```

Crea il file `/etc/systemd/system/aton-bridge.service`:

```ini
[Unit]
Description=aton-bridge (local proxy ATON inverter -> cloud + MQTT)
After=network-online.target
Wants=network-online.target

[Service]
User=aton-bridge
ExecStart=/usr/bin/python3 /opt/aton-bridge/aton_bridge.py /etc/aton-bridge/config.ini
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now aton-bridge
journalctl -u aton-bridge -f
```

**Log atteso a questo punto:** `listening on 0.0.0.0:55567, forwarding to ...` e `MQTT connected`.
Dati dell'inverter non ancora: la deviazione non è attiva.

### Passo 4 - Devia l'inverter sul router

Crea una regola **DNAT**:

| Campo | Valore |
|---|---|
| Origine | **solo** `INVERTER_IP` |
| Destinazione | `ATON_SERVER_IP`, porta TCP 55567 |
| Traduci in | `BRIDGE_IP`, porta 55567 |

Tre cose sono importanti:

1. **Limita l'origine all'inverter.** Il bridge si collega allo stesso server e alla stessa porta:
   senza questa condizione la regola devierebbe il bridge su sé stesso.
2. **Metti il bridge in una sottorete diversa da quella dell'inverter**, oppure aggiungi anche uno SNAT
   (hairpin NAT). Altrimenti il bridge risponde all'inverter direttamente, scavalcando il router,
   e la connessione fallisce.
3. **Firewall:** se la VLAN dell'inverter è isolata, consenti `INVERTER_IP` → `BRIDGE_IP` solo su
   TCP 55567, con la regola posta sopra quella di blocco.

Esempi pronti per UniFi, iptables e OpenWrt: [examples/router_examples.md](examples/router_examples.md) (in inglese).

### Passo 5 - Forza una nuova connessione e verifica

Il DNAT vale solo per le connessioni **nuove**, e l'inverter tiene la sua aperta per ore. Chiudila:

- router basato su Linux, via SSH: `conntrack -D -s INVERTER_IP -d ATON_SERVER_IP`
- oppure ricollega/riavvia il modulo di rete dell'inverter, oppure riavvia il router.

L'inverter si ricollega da solo (osservato: da pochi secondi a circa 6 minuti). Poi controlla:

1. Log del bridge: `inverter connected from ('INVERTER_IP', ...)`.
2. Home Assistant → Impostazioni → Dispositivi e servizi → MQTT: dispositivo **"ATON &lt;seriale&gt; (local)"**, con valori che si aggiornano.
3. L'**app ATON** mostra ancora i dati in tempo reale.

### Passo 6 - (Consigliato) Cane da guardia

Importa [examples/home_assistant_watchdog.yaml](examples/home_assistant_watchdog.yaml) come
automazione: ti avvisa se il bridge non riceve dati per più di 3 minuti.

## Tornare indietro

Disattiva la regola DNAT e forza una nuova connessione (Passo 5): l'inverter torna a collegarsi
direttamente al cloud ATON. Se fermi il bridge **senza** disattivare la regola, l'inverter non
raggiunge più il cloud.

## Problemi comuni

| Sintomo | Causa probabile e soluzione |
|---|---|
| Il bridge esce con `configuration: ...` | In `config.ini` c'è ancora un segnaposto: compilalo. |
| `MQTT connection refused, code 5` | Utente o password MQTT sbagliati. |
| Nessun `inverter connected` dopo 10 minuti | La vecchia connessione diretta è ancora aperta (Passo 5); `ATON_SERVER_IP` sbagliato; regola DNAT sull'interfaccia sbagliata; firewall che blocca. |
| `connection refused from ... (not in allowed_sources)` | `allowed_sources` non corrisponde all'IP che vede il bridge. Con Docker usa `network_mode: host`. |
| L'inverter si collega al bridge ma la sessione cade subito | Bridge nella stessa sottorete dell'inverter senza SNAT (Passo 4, punto 2). |
| `ATON cloud unreachable` | La macchina del bridge non raggiunge `ATON_SERVER_IP:55567` (firewall in uscita, oppure un loop perché la regola DNAT non ha la condizione sull'origine). |
| In HA i valori si aggiornano meno spesso di ogni 10 s | Home Assistant registra un nuovo punto solo quando il valore cambia. "Inverter last frame" cambia ogni 10 s. |
| I dati arrivano solo ogni ~20 minuti | Vedi [Protocol notes](README.md#protocol-notes) (in inglese): la frequenza alta sembra richiesta dal cloud solo mentre qualcuno sta guardando l'app. |

---

## Sensori pubblicati

Tutti sotto il dispositivo **"ATON &lt;seriale&gt; (local)"**. I nomi delle entità sono in inglese
e iniziano dal componente (Battery, House, Grid, PV, String 1/2, Inverter, Flow): puoi rinominarli
in Home Assistant come preferisci.

| Gruppo | Entità |
|---|---|
| Batteria | Battery SOC, Battery SOC BMS, Battery SOC inverter, Battery SOC Ah, Battery voltage, Battery voltage (board), Battery current, Battery power (+charge / -discharge) |
| Casa | House load, House load (calculated), House current |
| Rete | Grid power (+import / -export), Grid power (calculated), Grid voltage, Grid frequency |
| Pannelli | PV power, String 1 voltage, String 1 current, String 2 voltage, String 2 current |
| Contatori giornalieri (dall'inverter) | PV energy today, Battery energy today, Grid imported energy today, PV max power today, Battery max power today, Grid max import power today, Battery Ah charged today, Battery Ah discharged today |
| Calcolati dal bridge | House consumption today (calculated), House self-sufficiency today (calculated); contano dal primo avvio del bridge nella giornata |
| Inverter | Inverter AC power, Inverter temperature, Inverter connected, Inverter last frame |
| Flussi | 7 indicatori: Flow grid to house, Flow solar to battery, Flow solar to grid, Flow battery to house, Flow solar to house, Flow grid to battery, Flow battery to grid |

Topic MQTT e significato dei campi: [README inglese](README.md#sensors-published).

---

## Supporto

aton-bridge è un progetto personale, condiviso così com'è nel caso possa servire ad altri.
Leggi questa sezione prima di aprire una segnalazione (issue).

- **Non è un'integrazione di Home Assistant.** Non si installa da HACS e non si configura
  dall'interfaccia. Richiede di modificare le regole NAT e firewall del router, di far girare un
  servizio su un proprio server e di leggere i log. Se queste cose non ti sono familiari, probabilmente
  questo progetto non fa per te: l'integrazione cloud
  [hass-atonstorage](https://github.com/wilds/hass-atonstorage) è la scelta più semplice.
- **Provato su un solo impianto.** Altri modelli di inverter, versioni di firmware, moduli di
  comunicazione o batterie possono usare una connessione o un formato dei messaggi diversi.
  Verificare la compatibilità, e adattare la decodifica se serve, spetta a ciascun utente: il metodo
  è descritto nel [README inglese](README.md#how-the-data-was-obtained).
- **Nessuna assistenza individuale.** Non posso aiutare nella configurazione di router e rete, Docker,
  MQTT o Home Assistant, né analizzare altri impianti o esaminare catture e log. Richieste di questo
  tipo potrebbero restare senza risposta.
- **Le segnalazioni (issue)** sono benvenute per errori nel codice, allegando il log del bridge
  pertinente senza dati personali.
- **Le pull request** sono benvenute, anche per il supporto ad altri modelli, purché provate e
  documentate.

---

## Avvertenze in breve

Riassunto non ufficiale di [DISCLAIMER.md](DISCLAIMER.md); fa fede il testo inglese.

- Progetto indipendente, **non collegato, approvato o supportato da ATON**. "ATON" è un marchio dei
  rispettivi titolari ed è citato solo per indicare la compatibilità.
- Scopo: permettere al proprietario di leggere i dati generati dal **proprio** impianto, sulla
  **propria** rete, per l'integrazione con la domotica, in linea con il diritto di accesso ai dati
  previsto dal Data Act europeo (Regolamento (UE) 2023/2854).
- Il repository contiene solo codice originale e la descrizione dei messaggi, ottenuta osservando il
  traffico di rete del dispositivo dell'autore. **Nessun** firmware, software, documentazione,
  credenziale o chiave di ATON; **nessun** dato di impianti altrui.
- Il bridge **non** modifica l'inverter né le sue impostazioni, **non** invia comandi, inoltra tutto
  il traffico **senza modifiche** al cloud ATON.
- Software fornito **"così com'è", senza garanzie** (vedi `LICENSE`). I valori possono essere
  **sbagliati, incompleti o cambiare** con un aggiornamento del firmware: non usarli per decisioni
  legate alla sicurezza.
- Se il bridge si ferma con la regola DNAT attiva, l'inverter non raggiunge il cloud ATON finché non
  riavvii il bridge o disattivi la regola.
- **Verifica il tuo contratto e le condizioni di servizio** dei prodotti ATON prima dell'uso.
- Niente di quanto scritto qui è una consulenza legale.
- `config.ini` e i registri grezzi contengono dati personali (indirizzi di rete, credenziali MQTT,
  numero di serie): **non pubblicarli mai**. Per condividere messaggi usa
  `tools/raw_to_csv.py --anonymize`.
