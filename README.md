# SEO Crawler

Web app interna per scansionare un sito come Screaming Frog e scaricare un report Excel con una riga per URL e i fogli dei problemi SEO.

## Funzioni

- Scoperta delle URL da link interni, `sitemap.xml` (anche sitemap index e `.gz`) e dalle sitemap dichiarate in `robots.txt`.
- Rispetto di `robots.txt` (disattivabile), limite di pagine e di profondità, richieste parallele e limite di richieste al secondo.
- User agent configurabile e rendering JavaScript opzionale con Chromium headless (Playwright).
- Avanzamento in tempo reale e pulsante **Ferma**: le pagine già scansionate vengono comunque analizzate ed esportate.
- Clienti con lo storico delle scansioni e il confronto tra due scansioni (a video e in Excel).
- Login con utenti e amministratori.

### Dati per ogni URL (foglio «Tutte le URL»)

URL, status code e stato, tipo di contenuto, indicizzabilità con il motivo, redirect (destinazione, destinazione finale, status finale, salti), tempo di risposta, peso, title (testo, lunghezza, quanti), meta description e lunghezza, meta robots, X-Robots-Tag, canonical (anche dall'header `Link`), hreflang, `html lang`, H1 (primo, secondo, quanti), H2 (primo, quanti), numero di parole, link interni ed esterni in uscita, inlink ricevuti, profondità di click, immagini (totali, senza alt, con alt vuoto), Open Graph (title, description, image, type), dati strutturati (tipi e formati JSON-LD, Microdata, RDFa), presenza in sitemap, orfana, bloccata da robots.txt, renderizzata con JS e come è stata scoperta.

### Fogli del file Excel

- **Riepilogo**: impostazioni, panoramica e conteggio di ogni problema, con link ai fogli.
- **Tutte le URL**: intestazioni bloccate e filtri attivi.
- **Fogli dei problemi**: title mancanti, duplicati e troppo lunghi; description mancanti, duplicate e troppo lunghe; H1 mancanti e multipli; errori 4xx e 5xx (con esempi di pagine che le linkano); catene e loop di redirect; pagine non indicizzabili; pagine orfane; non indicizzabili in sitemap; immagini senza alt.

Regole usate:
- I controlli su title, description e H1 riguardano le pagine HTML con status 200. I duplicati si contano solo tra le pagine indicizzabili.
- Una pagina **non è indicizzabile** se è bloccata da robots.txt, non risponde, risponde con uno status diverso da 200, ha `noindex` (meta o X-Robots-Tag) o ha un canonical verso un'altra URL.
- Una pagina **orfana** è presente in sitemap ma non si raggiunge seguendo i link interni dalla URL di partenza.
- La **profondità di click** è il numero minimo di clic dalla URL di partenza, calcolato sull'intero grafo dei link a fine scansione.
- Le soglie di lunghezza si impostano con `TITLE_MAX_LENGTH` (60) e `DESCRIPTION_MAX_LENGTH` (155).

## App per Windows (doppio clic)

L'eseguibile `SEO-Crawler.exe` viene costruito automaticamente da GitHub Actions (workflow «App Windows»). Lo trovi nella sezione **Artifacts** dell'ultima esecuzione riuscita.

- Doppio clic su `SEO-Crawler.exe`: si apre una finestra nera (il server) e il browser su `http://127.0.0.1:8765`. Per chiudere l'app chiudi quella finestra.
- Non serve il login: l'app è accessibile solo da quel computer.
- I dati restano in `%LOCALAPPDATA%\SEOCrawler`.
- Il rendering JavaScript usa Microsoft Edge, già presente su Windows (oppure Google Chrome).
- L'eseguibile non è firmato: al primo avvio Windows SmartScreen può mostrare «Windows ha protetto il PC». Scegli **Ulteriori informazioni** e poi **Esegui comunque**.

Build in locale su Windows: `pip install -r requirements.txt pyinstaller` e poi `pyinstaller desktop/seo-crawler.spec`.

## Avvio con Docker

```bash
cp .env.example .env        # imposta ADMIN_PASSWORD e SECRET_KEY
docker compose up -d --build
```

L'app è su `http://localhost:8000`. Entra con `ADMIN_USERNAME`/`ADMIN_PASSWORD`, poi crea gli altri utenti dalla pagina **Utenti**. I dati (database SQLite ed export) restano nel volume `crawler-data`.

In produzione mettila dietro un reverse proxy HTTPS e imposta `SECURE_COOKIES=true`. Imposta sempre `SECRET_KEY`: senza, a ogni riavvio si perdono le sessioni.

## Pubblicazione su un VPS (URL con HTTPS)

Servono un server Linux (Ubuntu 22.04/24.04 o Debian 12) con almeno 2 GB di RAM e un (sotto)dominio, ad esempio `crawler.agenzia.it`, con un record DNS di tipo A che punta all'IP del server. Le porte 80 e 443 devono essere aperte.

Dal server, come root:

```bash
curl -fsSL https://raw.githubusercontent.com/bfenterprise/crawling/claude/project-thread-4odg2y/deploy/install.sh | bash
```

Lo script installa Docker se manca e scarica il codice in `/opt/seo-crawler`. Poi chiede il dominio, l'utente e la password dell'admin, genera `SECRET_KEY` e avvia l'app con Caddy, che ottiene da solo il certificato HTTPS. Dopo circa un minuto l'app è su `https://<dominio>`.

- Aggiornare all'ultima versione: `/opt/seo-crawler/deploy/update.sh`
- Log: `cd /opt/seo-crawler && docker compose -f docker-compose.prod.yml logs -f crawler`
- Backup dei dati: il volume Docker `seo-crawler_crawler-data` (database ed export).

## Pubblicazione su un server con Plesk

Plesk occupa già le porte 80 e 443, quindi qui non si usa Caddy: Plesk gestisce dominio e certificato e inoltra le richieste al container.

1. In Plesk, **Estensioni** → installa **Docker**.
2. **Siti web e domini** → **Aggiungi dominio** → **Blank website** con il sottodominio (es. `crawler.agenzia.it`). Nel dominio, **SSL/TLS** → certificato gratuito **Let's Encrypt**, con il redirect da HTTP a HTTPS attivo.
3. Via SSH come root:
   ```bash
   git clone -b claude/project-thread-4odg2y https://github.com/bfenterprise/crawling.git /opt/seo-crawler
   cd /opt/seo-crawler && cp .env.example .env && nano .env   # ADMIN_PASSWORD, SECRET_KEY
   docker compose -f docker-compose.plesk.yml up -d --build
   ```
4. Nel dominio, **Docker Proxy Rules** → **Add rule**: URL `/`, container `seo-crawler`, porta `8000`.
   Se la voce non compare, vai in **Apache & nginx Settings** → **Additional nginx directives** e incolla:
   ```nginx
   location ~ ^/.* {
       proxy_pass http://127.0.0.1:8000;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_read_timeout 300s;
   }
   ```

Aggiornamento: `cd /opt/seo-crawler && git pull && docker compose -f docker-compose.plesk.yml up -d --build`.

### Variabili d'ambiente

| Variabile | Default | Descrizione |
|---|---|---|
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / – | Admin creato al primo avvio |
| `SECRET_KEY` | casuale | Firma dei cookie di sessione |
| `SECURE_COOKIES` | `false` | Cookie solo su HTTPS |
| `MAX_PAGES_LIMIT` | `50000` | Limite massimo di pagine per scansione |
| `MAX_CONCURRENT_CRAWLS` | `2` | Scansioni contemporanee (le altre restano in coda) |
| `ALLOW_PRIVATE_NETWORKS` | `false` | Consente di scansionare IP privati o locali (staging interni) |
| `DEFAULT_USER_AGENT` | AgencySEOCrawler | User agent proposto nel modulo |
| `TITLE_MAX_LENGTH` / `DESCRIPTION_MAX_LENGTH` | `60` / `155` | Soglie dei fogli «troppo lunghi» |
| `CHROMIUM_EXECUTABLE` | – | Percorso di un Chromium alternativo (sviluppo) |
| `DATA_DIR` | `./data` | Database ed export |

## Sviluppo

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
playwright install chromium          # solo per il rendering JS
ADMIN_PASSWORD=password-lunga ALLOW_PRIVATE_NETWORKS=true uvicorn app.main:app --reload
python -m pytest
```

I test avviano un piccolo sito finto in locale (`tests/site.py`) con redirect, loop, 404, 500, noindex, canonical, pagine orfane, sitemap gzip e robots.txt.

## Architettura

```
app/
  main.py            FastAPI: pagine, API di avanzamento, download
  manager.py         scansioni in background (coda, stop, salvataggio a blocchi)
  crawler/engine.py  crawler asincrono (httpx), coda BFS, robots, analisi del grafo dei link
  crawler/parser.py  estrazione dei dati SEO (lxml)
  crawler/discovery.py robots.txt (Protego) e sitemap
  crawler/renderer.py  rendering JS con Playwright
  reports.py         definizione dei problemi e riepilogo (query SQL)
  excel.py           export in streaming con openpyxl (write-only)
  compare.py         confronto tra due scansioni
  auth.py            utenti, password scrypt, sessione, CSRF
```

- Le scansioni girano come task asyncio nel processo web: avvia **un solo worker** uvicorn (come nel Dockerfile).
- Le pagine vengono salvate nel database a blocchi durante la scansione. A fine scansione si calcolano inlink, profondità, orfane e catene di redirect sul grafo tenuto in memoria in forma compatta.
- Se il server si riavvia durante una scansione, questa viene segnata come «Interrotta».
- Per sicurezza le richieste verso IP privati o locali sono bloccate (protezione SSRF), salvo `ALLOW_PRIVATE_NETWORKS=true`.
