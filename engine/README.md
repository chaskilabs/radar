# Motor de datos de empleo (v0, local)

Junta ofertas publicas de los ATS de las empresas, las normaliza y clasifica quien puede postular (pais o region), guardando la cita exacta de la oferta que lo justifica.

Fuentes: Ashby, Greenhouse, Lever, Workable, Workday, Personio, Teamtailor, Recruitee, JazzHR, JOIN, Pinpoint, Solides (Brasil), BambooHR, HiringRoom (Argentina) y Oracle HCM Candidate Experience (`oracle_ce`, Interbank). BambooHR y HiringRoom son `link_only`. Dover solo como censo (ver abajo). SmartRecruiters no se usa: su API tiene `Disallow: /` para bots genericos.

- Python 3, solo libreria estandar (`urllib`, `json`, `sqlite3`, `html.parser`, `xml.etree`). Pensado para portarlo despues a un Cloudflare Worker.
- Memoria baja: un board a la vez por hilo (un hilo por ATS en `--due`), una transaccion por board, Lever paginado de a 100, Workday de a 20, sitemaps leidos en streaming (64 KB por bloque; el feed 0 de JazzHR pesa 19 MB y nunca se carga entero).
- Cortesia: maximo 1 request por segundo por host, User-Agent `JobRadarResearch/0.1` sin datos personales, respeta robots.txt (con comodines `*` y `$`, y `Crawl-delay`) en cada corrida.
- El texto de las ofertas es dato no confiable: solo se le aplican regex fijas y se copian citas. Nunca se ejecuta ni se sigue nada de lo que diga. Los XML se parsean sin DTD: un feed con `<!DOCTYPE` o `<!ENTITY` se rechaza.

## Archivos

| Archivo | Que hace |
|---|---|
| `sources/workable_feed.py` | Feed XML global de Workable (`www.workable.com/boards/workable.xml`): todas las ofertas publicadas por clientes de Workable. Se lee en streaming (gzip + `iterparse`, un `<job>` a la vez), como mucho una vez por hora |
| `sources/ashby.py`, `greenhouse.py`, `lever.py`, `workable.py` | `fetch(slug)` devuelve las ofertas crudas, `normalize(raw, slug)` devuelve un Job, `probe(slug, client)` confirma si el board existe |
| `sources/workday.py` | `POST /wday/cxs/{tenant}/{site}/jobs` (20 por pagina) + detalle por oferta. slug `tenant.wdN/site` |
| `sources/personio.py` | Feed XML `https://{slug}.jobs.personio.de/xml` |
| `sources/teamtailor.py` | RSS `https://{slug}.teamtailor.com/jobs.rss` |
| `sources/recruitee.py` | `https://{slug}.recruitee.com/api/offers/` |
| `sources/jazzhr.py` | Empresas desde el sitemap publico de JazzHR; listado `{slug}.applytojob.com/apply` + JSON-LD de cada oferta |
| `sources/join.py` | Empresas desde `join.com/companies/sitemap.xml`; datos embebidos en la pagina de la empresa y de cada oferta |
| `sources/dover.py` | Censo desde el sitemap de Dover (empresas y cantidad de ofertas). No guarda ofertas |
| `sources/pinpoint.py` | `https://{slug}.pinpointhq.com/postings.json` (documentado por Pinpoint): todo el board en un request, con descripcion, `workplace_type` y compensacion |
| `sources/oracle_ce.py` | Oracle HCM Candidate Experience: el JSON que llama el propio sitio (`recruitingCEJobRequisitions`, paginas de 25) + detalle por oferta (`recruitingCEJobRequisitionDetails`) solo para ofertas nuevas o con campos de lista cambiados (cache en `site_pages`, tope `--oracle-details` por corrida). Board `oracle_ce:{host}/{site}`, nombre con `--board ... --name`. 2 s entre requests, solo hosts `*.oraclecloud.com`. Evidencia de terminos en `policy.py` |
| `sources/solides.py` | Solides (Brasil): `apigw.solides.com.br/jobs/v3/companies/{slug}/vacancies?take=25&page=N` (lo que lee la pagina de empleo de la empresa); oferta publica en `{slug}.vagas.solides.com.br/vaga/{id}` |
| `sources/bamboohr.py` | `https://{slug}.bamboohr.com/careers/list` + `/careers/{id}/detail` (hasta 60 detalles por board, siempre los primeros). `link_only` |
| `sources/hiringroom.py` | HiringRoom (Argentina): HTML de `{slug}.hiringroom.com/jobs` (20 por pagina; las siguientes con el mismo POST que hace la pagina) + detalle para la descripcion (solo para clasificar). `link_only` |
| `agency_report.py` | Reporte (no excluye nada): boards con lenguaje de agencia ("our client is", "for one of our clients", "nuestro cliente", "nosso cliente", "on behalf of a client") o titulos repetidos. Solo lectura |
| `sources/sitemap.py`, `jsonld.py` | Lector de sitemaps en streaming y lector de `JobPosting` schema.org |
| `sources/common.py` | Arma el Job comun, llama al clasificador; `Batch` (lista con `complete`) y `safe_xml` |
| `classify.py` | Elegibilidad por reglas: strings de ubicacion + titulo + descripcion; `eligible_for(job, pais)` para consultas |
| `geo.py` | Diccionario de paises (ISO-2), regiones, estados de EE.UU., provincias de Canada y ciudades |
| `policy.py` | `SOURCE_POLICY`: por fuente, modo de distribucion (`full` o `link_only`), etiqueta, atribucion, rate limit, precision de fecha y `ai_train` |
| `net.py` | Cliente HTTP con rate limit por host, robots.txt, `Content-Signal` y reintentos |
| `db.py` | Esquema SQLite (`jobs`, `job_sources`, `companies`, `crawl_runs`, `feeds`, vista `jobs_v`), upsert con dedupe y migracion, barrido de ofertas viejas, exclusiones; `python db.py slim` |
| `companies.py` | Descubre empresas desde la lista de YC y adivina el slug (Ashby, Greenhouse, Lever, Personio, Teamtailor, Recruitee); semillas de Workday |
| `crawl.py` | CLI: descubrir, bajar boards, upsert, cerrar ofertas que ya no estan. `--due`: corrida programada en paralelo (un hilo por host de ATS) por niveles; reglas de cierre; registro en `crawl_runs` |
| `discover.py` | Descubrimiento a escala: lee el indice de URLs de Common Crawl (archivos crudos en data.commoncrawl.org), saca el slug de cada board de Greenhouse, Lever, Ashby, Workable, Recruitee, Teamtailor, Personio y Workday, lo guarda en `discovery_candidates` y lo confirma con un GET por board (y lo baja si existe) |
| `reclassify.py` | Reclasifica sin red las filas ya guardadas (ubicacion, titulo, descripcion) y repara mojibake; `--dry-run` solo reporta. Copia la base a `data/jobs.pre-reclassify-<hora>.db` antes de escribir |
| `display_names.py` | Nombre visible de la empresa: marca de cada tenant de Workday (`WORKDAY_NAMES`, verificada), nombre real si existe (YC, board, JSON-LD), y si no el slug legible ("acme-labs" a "Acme Labs"). Lo usa `build_job` en cada bajada |
| `names.py` | Corrige `company_name` (y la parte empresa de `dedupe_key`) de las ofertas ya guardadas; idempotente. `--fetch-names N` lee antes el nombre de boards Ashby/Lever sin nombre. Copia la base a `data/jobs.pre-names-<hora>.db` antes de escribir |
| `stats.py` | Conteos por fuente, modalidad, alcance, paises, regiones, precision de fecha, frescura, fallas y `needs_review` |

## Uso

Todo se corre desde esta carpeta (`radar/engine`). La base por defecto es `data/jobs.db`. Se pueden correr varios `crawl.py` a la vez sobre la misma base si cada uno ataca hosts distintos (WAL + `busy_timeout`).

```
python -m pytest -q tests                             # tests sin red (fixtures en tests/fixtures)
python crawl.py --due --max-minutes 12                # corrida programada (la que corre el timer cada 15 min)
python crawl.py --feed workable                       # feed de Workable ahora (nunca dos veces en una hora)
python crawl.py --exclude lever:x --reason "agregador: ..."   # excluir un board con su evidencia
python db.py slim --db data/jobs.db                   # copia reducida en data/jobs.slim.db (el original no se toca)
python crawl.py --discover 150                        # 150 empresas YC nuevas en Ashby/Greenhouse/Lever
python crawl.py --discover 150 --ats personio,teamtailor,recruitee --europe-first
python crawl.py --workday-seeds 30 --details 15       # sitios Workday de companies.WORKDAY_SEEDS
python crawl.py --jazzhr 80 --jazzhr-feed 3 --details 10
python crawl.py --join 150 --details 5
python crawl.py --dover-census                        # solo cuenta empresas y ofertas de Dover
python crawl.py --recrawl --only ashby,greenhouse     # vuelve a bajar boards ya encontrados
python crawl.py --board workday:nvidia.wd5/NVIDIAExternalCareerSite --board recruitee:bunq
python discover.py harvest --ats greenhouse,lever,ashby --crawl CC-MAIN-2026-47   # candidatos desde Common Crawl
python discover.py probe --ats greenhouse,lever,ashby --limit 3000 --max-minutes 120
python discover.py status                             # candidatos por ATS y cuantos faltan probar
python discover.py harvest --ats pinpoint,bamboohr,hiringroom,solides             # ATS agregados el 2026-12-03
python discover.py probe --ats solides,hiringroom,pinpoint,bamboohr --limit 300 --max-minutes 15
python agency_report.py --min-jobs 10 --top 40          # posibles agencias para revisar a mano
python stats.py                                       # resumen de ofertas abiertas
python stats.py --all --top 20
```

Opciones utiles de `crawl.py`: `--due`, `--no-feed`, `--subdomain-workers N` (hilos por ATS de subdominios, 1 por defecto), `--verify N` (ofertas no vistas que se revisan una por una en un board parcial, 25 por defecto), `--db ruta`, `--remote-first`, `--europe-first`, `--workable-details N` (25 por defecto), `--details N` (detalles por board en Workday, JazzHR y JOIN, 15 por defecto; cada detalle es un request), `--max-minutes N` (no empieza boards nuevos pasado ese tiempo), `--join-skip N`.

## Como se encuentran las empresas

| Fuente | Descubrimiento |
|---|---|
| Ashby, Greenhouse, Lever, Workable | Lista de YC + adivinanza de slug |
| Personio, Teamtailor, Recruitee | Lista de YC (primero las de Europa con `--europe-first`) + adivinanza de slug. No tienen sitemap global de clientes |
| Workday | Lista de semillas en `companies.WORKDAY_SEEDS`, cada una confirmada con un probe. No hay sitemap global y el tenant (`wdN` + sitio) no se puede adivinar |
| JazzHR | Sitemap publico `app.jazz.co/feeds/google/xml/0..4` (declarado en el robots de cada host applytojob). Sin adivinanza |
| JOIN | Sitemap `join.com/companies/sitemap.xml`. Sin adivinanza |
| Dover | Sitemap `jobs.dover.com/feed/jobs_sitemap`. Solo censo |
| Pinpoint, BambooHR, HiringRoom, Solides | `discover.py` (Common Crawl, un subdominio por empresa). Candidatos el 2026-12-03: Pinpoint 371, BambooHR 3.529, HiringRoom 139, Solides 551 (crawls CC-MAIN-2026-47, 2026-30, 2026-08, 2025-47) |
| Todos los anteriores salvo JazzHR, JOIN y Dover | `discover.py`: indice de URLs de Common Crawl (ver abajo) |

### Common Crawl (`discover.py`)

- Common Crawl es un archivo publico y gratuito de la web; sus terminos permiten reusar los datos. Su indice de URLs lista cada pagina que capturo en los hosts de los ATS, y el slug del board esta en la URL (`boards.greenhouse.io/{slug}`, `jobs.lever.co/{slug}`, `{slug}.recruitee.com`, `{tenant}.wdN.myworkdayjobs.com/{locale}/{sitio}`).
- El servidor del indice (`index.commoncrawl.org`) responde 504 a estas consultas, asi que se leen los archivos crudos: `cluster.idx` (unos 100 MB, ordenado por clave SURT) se busca en forma binaria con lecturas `Range` de 64 KB, y de los `cdx-*.gz` solo se bajan los bloques (unos 250 KB comprimidos) que cruzan de un board a otro. Un bloque cuya primera clave y la del bloque siguiente son del mismo board no se baja. Una cosecha de Greenhouse + Lever + Ashby de un crawl son unas pocas decenas de requests.
- El robots de `index.commoncrawl.org` y `data.commoncrawl.org` dice `Disallow: /` con el comentario "this disallow is for crawlers. of course you are welcome to download our data via https". Por eso esos archivos se leen sin chequeo de robots, a 1 request por segundo. Todo request a un ATS sigue pasando por `net.Client` (robots, 1 por segundo por host).
- Los candidatos van a la tabla `discovery_candidates` (`ats`, `slug`, `origin`, `hits` = capturas vistas, se usa para ordenar). El resultado del probe va a `companies` como cualquier otro descubrimiento, y un slug que ya esta en `companies` (sin importar mayusculas) no se vuelve a probar. Los slugs se guardan en minuscula: Lever solo acepta minuscula y Ashby, Greenhouse y Workday aceptan cualquiera (verificado el 2026-12-03).
- Ashby y Lever: el GET del board es el probe, asi que un board encontrado no cuesta un request extra. Greenhouse: el probe trae el nombre del board (`board_name`) y despues se baja con `content=true`.
- `probe` corre un hilo por ATS (cada ATS es otro host, y cada hilo tiene su cliente y su conexion sqlite); nunca hay mas de un request por segundo al mismo host.
- Se descarto la lista de `github.com/Riley-Dorrington/job-board-aggregator` (`data/*_companies.json`, unos 28.000 slugs): el codigo es MIT pero los datos son CC BY-NC 4.0 (uso comercial pide permiso). Sale del mismo metodo (Common Crawl), que se puede repetir sin esa restriccion.

### Reanudar el descubrimiento

`probe` toma siempre los candidatos que faltan, de mayor a menor `hits`; se puede cortar y volver a correr sin repetir nada:

```
python discover.py status
python discover.py probe --ats greenhouse,lever,ashby --limit 5000 --max-minutes 120
python discover.py probe --ats workable,recruitee,teamtailor,personio --limit 2000 --max-minutes 60
python discover.py probe --ats workday --limit 500 --details 5 --max-minutes 60
python discover.py harvest --crawl CC-MAIN-2026-30 --ats greenhouse,lever,ashby   # crawls mas viejos suman slugs
```

## Esquema

### `jobs` (una fila por oferta, despues de dedupe)

`id` (`fuente:slug:job_id` de la primera fuente que la vio), `source`, `company_slug`, `company_name`, `title`, `department`, `employment_type`, `url`, `apply_url`, `posted_at`, `updated_at` (ISO UTC), `posted_precision` (exact, approx, unknown), `workplace` (remote, hybrid, onsite, unknown), `location_raw`, `description_text` (texto plano, maximo 4.000 caracteres guardados; el clasificador lee hasta 20.000), `salary_min`, `salary_max`, `salary_currency`, `salary_period` (year, month, hour; si no se sabe el periodo no se guarda el monto), `eligibility_scope` (global, countries, regions, unknown), `eligibility_countries` (JSON ISO-2), `eligibility_regions` (JSON: LATAM, EU, NA, EMEA, APAC, AMER, MENA, AFRICA), `timezones`, `evidence` (citas exactas separadas por ` || `), `needs_review`, `distribution`, `source_label`, `canonical_url`, `dedupe_key` (empresa normalizada, titulo normalizado, alcance), `first_seen`, `last_seen`, `is_open`.

### `job_sources` (una fila por fuente que lista la oferta)

`source_id` (`fuente:slug:job_id` como lo reporta esa fuente), `job_id` (la fila de `jobs` a la que pertenece), `source`, `company_slug`, `url`, `first_seen`, `last_seen`, `is_open`.

### `companies` (un board por fila)

Columnas de siempre (`ats`, `slug`, `status`, `checked_at`, `http_status`, `yc_slug`, `name`, `board_name`, `website`, `jobs_count`, `last_crawled_at`, `crawl_status`) y las del crawl por niveles:

- `status`: `found` (se baja), `not_found`, `blocked`, `error`, `census` (Dover), `feed` (empresa que solo llega por el feed de Workable), `gone` (desaparecio: 404 dos veces), `excluded` (agregador, nunca se baja). Un probe nuevo no puede sacar a un board de `excluded`.
- `status_reason`: por que esta `gone` o `excluded` (con la evidencia).
- `tier` (`hot`, `warm`, `quiet`), `next_due_at`, `first_crawled_at`, `last_new_at` (ultima bajada que trajo una oferta nueva), `last_ok_at`, `gone_first_at` (primer 404 de la racha actual).
- Indice `companies_due (status, next_due_at)`.
- `kind`: NULL = empleador, `recruiter` = publica ofertas de otras empresas (la web lo dice: "Publicada por una reclutadora"; no se excluye por eso). `config`: JSON por board para fuentes que necesitan mas que un slug (jsonld).

### `crawl_runs` (una fila por corrida, para el panel)

`started_at`, `finished_at`, `mode`, `boards_due`, `boards_crawled`, `boards_failed`, `jobs_seen`, `jobs_new`, `closed_missing`, `closed_verified`, `closed_gone`, `closed_stale`, `closed_excluded`, `boards_gone`, `feed_jobs`, `requests`, `duration_s`, `notes` (JSON con los mismos conteos por hilo/ATS).

### `feeds`

`name` (`workable`), `last_run_at`, `last_status` (`running`, `ok`, `partial`, `error N`), `jobs_seen`, `next_due_at`.

### Vista `jobs_v`

`jobs` + `hours_since_posted` (ahora menos `posted_at`, calculado al consultar), `found_after_hours` (`first_seen` menos `posted_at`), `new_since_first_crawl` (1 si la oferta aparecio despues de la primera bajada de su board), `n_sources` y `stale` (1 si `last_seen` tiene mas de 72 h).

### Para la web: que ofertas mostrar

Mostrar solo `is_open = 1 AND last_seen >= :corte`, con `:corte = db.visible_cutoff()` (ahora menos 72 h, en el mismo formato ISO `YYYY-MM-DDTHH:MM:SSZ`). Usa el indice `jobs_last_seen (last_seen)` (no crear un indice `(is_open, last_seen)`: SQLite lo elige para cualquier `is_open=1` y las busquedas por url o dedupe pasan a recorrer todas las ofertas abiertas). En `jobs_v` lo mismo es `is_open = 1 AND stale = 0` (sin indice: mejor el filtro directo sobre `jobs`). Nunca comparar contra `datetime('now')` de SQLite: usa espacio en vez de `T` y la comparacion de texto falla. "Verificada hace X h" = ahora menos `last_seen`.

## Frescura

- `first_seen` se fija la primera vez que cualquier fuente muestra la oferta y no se mueve nunca. `last_seen` se actualiza en cada bajada.
- `posted_precision` dice cuanto creerle a `posted_at`: `exact` (timestamp del ATS: Ashby, Greenhouse, Lever, Workable, Personio, Teamtailor, Recruitee, JOIN), `approx` (solo dia, o relativo tipo "Posted 3 Days Ago": Workday, JazzHR), `unknown` (sin fecha: JazzHR sin detalle).
- "La encontramos X horas despues de publicada" = `found_after_hours` con `posted_precision='exact'` y `new_since_first_crawl=1`. Las ofertas que ya estaban en la primera bajada de un board no cuentan: ya existian cuando llegamos. Esta cifra solo tiene sentido despues de varias bajadas periodicas.

## Dedupe

- Cuando una oferta llega de una fuente nueva se busca una oferta abierta de OTRA fuente con la misma `canonical_url` o el mismo `dedupe_key`. Si existe, no se crea otra fila en `jobs`: se agrega una fila en `job_sources` con la url de esa fuente.
- Dentro de una misma fuente no se fusiona nada (un board puede tener dos vacantes con el mismo titulo).
- Una oferta se cierra solo cuando todas las fuentes que la listaban la dejaron de mostrar.
- Una base vieja se migra sola al abrirla: se agrega `posted_precision` y cada oferta recibe su fila en `job_sources`.

## Cierre de ofertas (nunca mostrar ofertas muertas)

Todas las horas se guardan como `YYYY-MM-DDTHH:MM:SSZ` y los cortes se calculan en Python en ese mismo formato.

| Regla | Umbral exacto | Donde |
|---|---|---|
| Falta en una bajada completa de su board | se cierra en esa corrida | `db.close_missing` |
| Board parcial (Workday con mas de 2000 ofertas, una pagina que fallo) | de la lista no se cierra nada; se revisan una por una hasta 25 ofertas no vistas (la mas vieja primero): 404/410 la cierra, abierta le renueva `last_seen`, cualquier otra respuesta no cambia nada. Solo Workday tiene `check_job` | `crawl.verify_unseen` |
| Board que desaparece | 404 o 410 en dos bajadas, la segunda 20 h o mas despues de la primera de la racha: se cierran todas sus ofertas y el board pasa a `status='gone'`. 429, 5xx, errores de red y robots nunca cuentan; tampoco cortan la racha. Solo una bajada exitosa la reinicia | `crawl.record_failure` |
| Sin verla | mas de 72 h: oculta (no se cierra) | `jobs_v.stale`, `db.visible_cutoff()` |
| Sin verla | mas de 14 dias: `is_open=0` (fuente y oferta), en el barrido al final de cada corrida | `db.sweep_stale` |
| Board excluido (agregador) | sus ofertas se cierran al conectar; nunca se vuelve a bajar | `policy.EXCLUDED_BOARDS`, `db.apply_exclusions` |

Una oferta que vuelve a aparecer se reabre (`is_open=1`). Una oferta vista por varias fuentes se cierra solo cuando todas la dejaron de listar.

Workday: el listado ahora se pide entero hasta el tope de 2000 de Workday (antes 400), asi que casi todos sus boards son completos. Los de mas de 2000 quedan parciales: verificacion uno por uno y, para el resto, la regla de 14 dias. No hay forma documentada de partir la busqueda en Workday sin adivinar facetas por tenant.

Bajada solo de listado (se acabo el presupuesto de detalles): si la oferta ya tenia descripcion, se conservan la descripcion y los campos que salen de ella (elegibilidad, salario, cita, `posted_at`); solo se renuevan `last_seen` y lo que trae el listado.

## Crawl por niveles (`--due`)

- El timer corre `crawl.py --due --max-minutes 12` cada 15 minutos. Cada corrida toma los boards `found` con `next_due_at` vencido, el mas atrasado primero (los que nunca se programaron, antes), y no empieza boards nuevos pasados los 12 minutos.
- Niveles (`crawl.tier_for`): `hot` cada 1 h si tuvo una oferta nueva en los ultimos 7 dias o lista mas de 100 ofertas; `quiet` cada 24 h si lo seguimos hace 30 dias o mas y no tuvo ofertas nuevas en 30 dias; `warm` cada 6 h el resto (y todo board sin historia). En la primera bajada de un board todas las ofertas son "nuevas", asi que esa no cuenta.
- Tras un error: 429, 5xx o red se reintenta en 1 h; robots en 24 h; el primer 404/410 en 20 h (para la segunda prueba de "desaparecio").
- Paralelo: un hilo por ATS de host unico (Ashby, Greenhouse, Lever, Workable, JOIN) y uno por ATS de subdominios (Personio, Teamtailor, Recruitee, JazzHR, Workday; `--subdomain-workers N` reparte por host). Cada hilo tiene su `net.Client` y su conexion SQLite (WAL, `busy_timeout` 60 s, transacciones cortas). Asi nunca hay mas de 1 request por segundo al mismo host (Workable 4 s), y robots se revisa en cada corrida.
- Ofertas sin cambios: se guarda un hash de cada oferta cruda (`job_sources.raw_hash`). Si en la bajada siguiente llega igual, solo se renueva `last_seen` (no se vuelve a normalizar ni clasificar). Esto baja mucho el CPU por corrida. Un cambio en el clasificador no reclasifica esas filas solo: para eso esta `reclassify.py`.
- Escritura: lotes de 200 ofertas por transaccion (el candado de escritura de SQLite dura poco) y hasta 3 reintentos si otro hilo lo tiene. Con transacciones de un board entero, un hilo con el candado quedaba sin GIL frente a los otros hilos ocupados en CPU y los demas pasaban el `busy_timeout` de 60 s ("database is locked").
- Cada corrida deja su fila en `crawl_runs`.

## Feed global de Workable

- `https://www.workable.com/boards/workable.xml`: Workable lo documenta para bolsas de empleo con las que no tiene integracion (help.workable.com, articulo 4420464031767): hay que leer el archivo entero y filtrar de nuestro lado, maximo un request por hora, con `Accept-Encoding: gzip` (sin eso responde 403) y sin alterar las URLs de las ofertas. robots de www.workable.com lo permite (`Content-Signal: search=yes, ai-input=yes, ai-train=no`). Los terminos de www.workable.com/terms son para clientes y no hablan de esto.
- Primero se baja el archivo comprimido a un archivo temporal anonimo (de a 1 MB, la memoria no crece) y despues se parsea desde disco en streaming (gzip + `xml.etree.iterparse`, cada `<job>` se borra al usarlo), en lotes de 500 por transaccion. Parsear mientras se baja era demasiado lento: el 2026-12-03 el servidor corto la conexion a los 2 minutos (20.071 ofertas). Un `<!DOCTYPE`/`<!ENTITY>` se rechaza.
- Una descarga cortada o un XML roto guardan lo que llego pero no cierran nada (`feeds.last_status='partial'`).
- Las ofertas de boards que ya bajamos directo (`status` `found`, `gone` o `excluded`) se saltan: las maneja su board. El resto queda como `workable:{empresa-normalizada}:{shortcode}` y la empresa en `companies` con `status='feed'`.
- Cierre: solo si el archivo se leyo completo (hasta `</source>`) y trajo al menos la mitad de las ofertas de la corrida anterior; entonces se cierran las ofertas de empresas `feed` que no vinieron. Un archivo cortado no cierra nada.
- El intento queda en `feeds` antes de pedir, asi que ni un error ni `--feed workable` repiten el pedido dentro de la hora.

## Distribucion y uso de datos (politica por fuente)

- `full`: board propio de la empresa (todos los ATS de arriba). Se guarda y se puede mostrar titulo, ubicacion, salario y descripcion.
- `link_only`: bolsas de terceros con terminos restrictivos (Get on Board, Remotive, LinkedIn mas adelante). Solo titulo, empresa, `location_raw`, elegibilidad, cita corta (200 caracteres), url original y `source_label`. `description_text` queda vacio y el salario se descarta. Lo aplica `policy.apply_policy` en un solo lugar. Fetchers `link_only`: BambooHR y HiringRoom (la descripcion se lee solo para clasificar y no se guarda; como no se guarda, sus detalles van siempre a las mismas ofertas, para que la elegibilidad no cambie de una corrida a otra).
- Teamtailor, Lever y Workable mandan `Content-Signal: ... ai-train=no`: se indexa y se muestra, nunca se usa para entrenar modelos (`ai_train: "no"` en `SOURCE_POLICY`). No entrenamos modelos con texto de ofertas; el campo solo deja constancia.
- Descripciones: el clasificador lee el texto completo (hasta 20.000 caracteres) y despues se guarda solo hasta 4.000 (`sources/common.STORE_DESC_CAP`). La web muestra como mucho 600.

## Exclusiones (no son empleadores)

`policy.EXCLUDED_BOARDS` lista boards que republican ofertas de otros. Quedan `status='excluded'` con la evidencia en `status_reason`, no se bajan nunca y sus ofertas se cierran. Solo se agrega uno con evidencia.

| Board | Evidencia |
|---|---|
| `lever:jobgether` | 4.700 de 4.799 ofertas dicen "This position is listed on behalf of a partner company" |

| `workable:uptalent-io` | Marketplace de staffing: 272 de 661 ofertas con lenguaje de cliente/staffing ("Our client, a US-based engineering company ...") |
| `lever:bluelightconsulting` | Staff augmentation: 14 titulos publicados 1.036 veces (unas 74 copias de cada uno, una por ciudad/pais) |
| `recruitee:altiussearchgroup` | Firma de busqueda: 54 de 67 ("searching for an Account Executive for one of our clients") |
| `ashby:onhires` | Agencia: "We're hiring for our client, a fast-growing B2B growth agency ..." (24 de 40) |
| `ashby:pragmatike` | Agencia: "on behalf of" / "Our client is ..." (56 de 63) |
| `ashby:multiplymii` | Staffing remoto: "Our client is ..." con clientes distintos (43 de 46) |
| `lever:aogarciaagency` | 3.161 avisos casi iguales de venta de seguros desde casa (156 titulos, unas 21 copias de cada uno) |
| `recruitee:eworgmbh` | No son empleos: 500 llamados "Co-Founder (100 % remote)" de un programa de fundadores |
| `recruitee:tgs`, `recruitee:transperfect4` | Duplicados de `recruitee:transperfect` (las mismas 803 ofertas); se queda `transperfect` |

Revisado y NO excluido: `greenhouse:agency` (Meridial): contrata freelancers para proyectos de entrenamiento de IA que ejecuta para sus clientes; es el empleador del trabajo, no republica ofertas de otros. TransPerfect (`recruitee:transperfect`): empresa de traduccion real, "our clients" son sus clientes.

Para encontrar nuevas: `python agency_report.py` (solo lectura). Lista boards con mas del 25% de ofertas con frases fuertes de agencia ("our client is", "for one of our clients", "hiring for our client", "on behalf of a client", "nuestro cliente busca", "para un cliente", "nosso cliente") o con 3 o mas ofertas por titulo distinto. No cuenta "staffing", "headhunter" ni "Talent Partner": aparecen sobre todo en avisos legales del propio empleador ("no aceptamos CVs de agencias") y en el cargo del reclutador interno. Candidatos que salieron el 2026-12-03 (sin excluir, para revisar): `ashby:themuralgroup`, `ashby:lavendo`, `workable:avomind`, `workable:catilas-resources-limited`, `workable:apply2day`, `workable:total-resourcing-ltd`, `teamtailor:trevorfrances`, `recruitee:resourcefultalentgroup`, `recruitee:themortgagetalentnetwork`, `greenhouse:sustainabletalent`, `workable:cross-border-talents`, `workable:speakit`, `workable:rockstar`, `ashby:the-rec-hub`, `ashby:designworkstalent`, `ashby:latamcent`; y por titulos repetidos `workable:america-s-pharmacy-group-llc` (308 ofertas, 1 titulo), `greenhouse:n2publishingglassdoor` (242, 1), `jazzhr:proautomated` (114, 1), `workable:top-shelf-trivia` (258, 3).
- JOIN: no se guarda la persona de contacto de la oferta.

## Fuentes nuevas (2026-12-03): evidencia

Cada fuente nueva cumple: datos publicos pensados para consumirse (JSON publico documentado o la pagina de empleo de la propia empresa), robots lo permite, los terminos no lo prohiben y no hay login. Revisado el 2026-12-03.

| Fuente | Datos | robots | Terminos | Modo |
|---|---|---|---|---|
| Pinpoint | `postings.json`, documentado: https://developers.pinpointhq.com/docs/jobs-json-endpoint ("can be fetched client side", sin key) | `{slug}.pinpointhq.com/robots.txt`: solo `Disallow: /mydata, /admin, /companies` | https://www.pinpointhq.com/legal : contrato con clientes, sin clausula sobre lectura automatizada | full |
| Solides | JSON que lee la pagina de empleo de la empresa (`apigw.solides.com.br/jobs/v3/...`) | `{slug}.vagas.solides.com.br/robots.txt` 404, `apigw.solides.com.br/robots.txt` 403 (sin restriccion, RFC 9309); `vagas.solides.com.br` permite `/` a `*` | https://solides.com.br/termos-de-uso/ : contrato con empresas cliente (3.3 prohibe al cliente copiar textos del software); nada para visitantes. Solides ofrece ademas un MCP de vagas para candidatos (https://solides.com.br/lp/mcp-solides-vagas/) | full |
| BambooHR | `/careers/list` y `/careers/{id}/detail` del tenant, los que usa su pagina de empleo | tenant: `User-Agent: * / Disallow:` (todo permitido) | https://www.bamboohr.com/legal/terms-of-service 4.2: prohibe a los CLIENTES copiar contenido del Servicio con robots. No somos clientes, pero por prudencia `link_only` | link_only |
| HiringRoom | HTML de `{slug}.hiringroom.com/jobs` y de cada vacante (sin JSON-LD) | tenant 404 (sin restriccion); `hiringroom.com`: `Allow: /`, solo `Disallow` de `/demo/api-next/` y `/home/api-next/` | https://hiringroom.com/hiringroom/terminos_y_condiciones : la "reproduccion y/o comercializacion no autorizada del Contenido" es ilegal. Por eso `link_only` (no guardamos el texto) | link_only |

Primera corrida local (2026-12-03, `discover.py probe` 10 min + HiringRoom paginado): Pinpoint 39 boards / 3.623 ofertas (46 elegibles para Peru), Solides 228 / 2.450 (9), BambooHR 83 / 1.137 (0), HiringRoom 71 / 1.128 (85). Quedan candidatos sin probar (BambooHR unos 3.400, Pinpoint unos 330, Solides unos 225): `python discover.py probe --ats bamboohr,pinpoint,solides --limit 4000`.

Evaluadas y NO implementadas:

| Fuente | Por que |
|---|---|
| Gupy (Brasil, la mas grande de LATAM) | Datos y robots si: `{slug}.gupy.io` trae todas las vacantes en `__NEXT_DATA__` y robots solo prohibe `/companies` y `/candidates`. Pero los terminos (https://www.gupy.io/termos-de-uso-recrutamento-e-selecao-candidatos, que aplican tambien a "Usuarios em geral") prohiben "agregar, copiar ou duplicar partes do Gupy ..., incluindo oportunidades de trabalho". Camino: pedir permiso o una integracion de distribucion de vacantes a Gupy |
| Breezy HR | `{slug}.breezy.hr/json` funciona y robots lo permite, pero los terminos (https://breezy.hr/terms, seccion 5) prohiben "access or search the Service by any means other than our publicly supported interfaces (for example, scraping)" y el `/json` no esta documentado |
| Rippling | `ats.rippling.com/api/v2/board/{slug}/jobs` funciona y robots solo prohibe `/internal/`. Terminos no verificados: https://app.rippling.com/legal/user no carga sin JavaScript. Pendiente de leer antes de implementar |
| Buk | robots `User-agent: * Disallow: /` (solo permite bots nombrados) |
| Factorial | robots `Disallow: /` en `api.factorialhr.com` y en los tenants `*.factorialhr.com` |
| iCIMS | 2.746 hosts en Common Crawl; robots permite `/jobs/*` y publica sitemap; cada oferta trae JSON-LD, pero cuesta un request por oferta. Terminos sin revisar. Candidato siguiente (GitHub usa iCIMS) |
| Jobvite, Comeet, Homerun | Volumen bajo en Common Crawl (Homerun 48 hosts) o sin revisar terminos; no se implementaron |

## Sitios de empleo propios con schema.org JobPosting (fuente `jsonld`, 2026-12-04)

`sources/jsonld_site.py` lee el sitio de empleo de una empresa (o reclutadora) que publica `JobPosting` en JSON-LD. Un board por host (`jsonld:niuro.io`); su configuracion va en `companies.config` y se agrega a mano, despues de leer el robots.txt del sitio:

```
python crawl.py --add-jsonld https://niuro.io/jobs/ --jobs-sitemap https://niuro.io/sitemap-jobs.xml --recruiter
```

- URLs de ofertas: del sitemap (o indice de sitemaps del mismo host); si no hay, de la pagina de listado (su `ItemList`, o sus enlaces bajo la ruta del listado), o las `JobPosting` incrustadas en el listado. `--job-pattern` (regex sobre la ruta) es opcional; sin el, se descarta la URL que es prefijo de otras (la pagina indice `/jobs/`).
- Cada pagina se baja una vez y su JobPosting queda en `site_pages`; se vuelve a bajar solo si es nueva, si cambio su `<lastmod>`, si fallo la ultima vez, o (sin lastmod) cada 72 h. Tope 200 paginas por corrida, nuevas primero. 2 s entre requests al sitio, robots en cada host, nuestro User-Agent.
- Cierre: el listado es completo, asi que una oferta que sale del sitemap se cierra al instante; tambien una pagina 404/410, una sin JobPosting o con `validThrough` vencido. Un sitemap vacio o un sitemap hijo que falla no cierra nada.
- Nunca se baja nada de Indeed, LinkedIn, Computrabajo, Bumeran, Get on Board, Gupy, Breezy, Buk ni Factorial (`BLOCKED_DOMAINS`), ni URLs de otro host que el del board.
- Mapeo: `title`, `description` (texto, 4.000 caracteres guardados, la web muestra 600), `datePosted` (exact; approx si es solo un dia), `validThrough`, `employmentType`, `hiringOrganization.name`, `jobLocation`, `jobLocationType` TELECOMMUTE = remoto, `applicantLocationRequirements` (nombres o codigos ISO; en un remoto son los paises que pueden postular y la direccion de oficina no se clasifica), `baseSalary`; `apply_url` = el enlace "Apply/Postular" de la pagina.

Niuro (niuro.io), primera corrida 2026-12-04: robots permite `*` salvo `/cdn-cgi/` (Content-Signal search=yes, ai-train=no, use=reference). 45 URLs en el sitemap, 11 con JobPosting (las 11 remotas para 18 paises de LATAM); las otras 34 paginas son ofertas reales sin datos estructurados (por ejemplo presenciales en Santa Clara) y no se guardan. Niuro recluta para terceros: `kind='recruiter'`.

Microdata (SAP SuccessFactors Career Site Builder): si una pagina no trae `JobPosting` en JSON-LD, `sources/microdata.py` lee `itemscope`/`itemtype`/`itemprop` (HTMLParser de la stdlib) y entrega el mismo dict, asi que `jsonld_site` sirve para los dos. Antamina (mastalento.antamina.com), primera corrida 2026-12-04: robots solo prohibe `/applybutton/`, `/talentcommunity/`, `/services/`, `/preapply/` y similares; `/sitemap.xml` lista las 6 ofertas, las 6 en Peru y en castellano. Se agrega con `--jobs-sitemap https://mastalento.antamina.com/sitemap.xml --job-pattern '^/job/'`.

URLs: `net.Client` envia toda URL codificada (`net.safe_url`: ruta y query en UTF-8 con %, host en IDNA, idempotente si ya venia codificada); las reglas de robots.txt se comparan con esa ruta codificada.

## Robots y fuentes saltadas

- SmartRecruiters: `api.smartrecruiters.com` tiene `User-agent: * Disallow: /`. No hay modulo.
- Dover: robots permite los sitemaps y las paginas de oferta, pero las paginas son un cascaron JavaScript sin datos (sin JSON-LD) y los datos viven en `/api/`, que robots prohibe (tambien `/.well-known/`). Solo se guarda el censo en `companies` (`status='census'`, `jobs_count`).
- JOIN: el sitemap `sitemap-jobs-index.xml` responde 403; se usa el de empresas.
- El parser de robots entiende comodines: antes `Disallow: /*/lp/` de join.com se leia como `Disallow: /`.

## Reglas de elegibilidad (resumen)

- "North America", "NAMER": US + CA (MX solo si el texto lo dice). No incluye LATAM.
- "Remote (US)", "Remote - USA", "US Only": solo US.
- "Americas", "AMER": se guarda region AMER con `needs_review=1`, nunca como LATAM ni como lista de paises. Solo si la descripcion nombra paises se guardan esos paises.
- "LATAM" sin paises: region LATAM. "LATAM (Brasil, Mexico)": esos paises.
- "must reside in X", "authorized to work in X", "debe residir en X": restringe a X.
- "worldwide", "anywhere in the world", "Remote, Global": global, pero en la descripcion solo cuenta si la frase habla del candidato o del puesto ("you can work from anywhere", "we hire anywhere", "open to candidates anywhere"). Si el sujeto es la empresa, sus clientes o negocios ("powering businesses all over the world", "start a business from anywhere") no cuenta.
- Ubicaciones de relleno (`N/A`, `na`, `LOCATION`, `TBD`, vacio) se ignoran; sin otra pista queda `unknown` y `needs_review`.
- "Remote" solo: se lee la descripcion; si no dice nada, `unknown` y `needs_review`.
- Titulo: una palabra del titulo describe el alcance del puesto, no quien puede postular. El titulo nunca hace una oferta global ni de region ("Global Portfolio Manager", "Sr. Director, Americas Partner Sales", "Sr Manager, LATAM Controller", "... - EMEA Remote" quedan sin alcance). Solo aporta un PAIS cuando un trozo del titulo es nada mas que un lugar: "(Remote, Peru)", "- Lima", ", UK", "Syracuse, NY". "Account Manager India" no cuenta. Si el titulo es la unica fuente, `needs_review=1`; lo confirma la descripcion o el pais del ATS. En remotas, un pais del titulo manda sobre la ciudad de la oficina (tambien con `needs_review`).
- Ashby: se usa `workplaceType`, nunca `isRemote` (falla en 68% de los casos).
- Workable: si todas las ubicaciones son `hidden`, el pais es solo un ancla; se usa el pais del titulo o la descripcion, y si no alcanza queda `needs_review`.
- Si el string de ubicacion y la descripcion no coinciden, se mantiene el string, se guardan ambas citas y se marca `needs_review`.
- Consultas: `classify.eligible_for(job, "PE")`, sobre los campos guardados (nunca relee `evidence`, que puede ser el titulo). Sin `needs_review`: global, el pais listado, o una region guardada que lo contiene (LATAM, EU, NA, EMEA, MENA, AFRICA, APAC; `geo.QUERY_REGION_MEMBERS`). Con `needs_review=1`: solo el pais listado o LATAM, EU, NA. AMER nunca alcanza. El filtro `pais` de `radar/web/queries.py` es la misma regla en SQL.
- Charset: el texto se decodifica con el charset de la respuesta (UTF-8 si no declara; un cuerpo UTF-8 valido rotulado latin-1 se lee como UTF-8) y el JSON siempre como UTF-8. `build_job` repara mojibake ("Ã©" a "é"), asi que una nueva bajada corrige la fila.

## Habilidades, cargos y seniority (`skillmatch.py`, `skills_pass.py`)

Sin IA: diccionario + reglas, deterministico y explicable. El mismo algoritmo se portara 1:1 al navegador (fase 2, el CV se lee en el cliente y nunca se sube), por eso todo son datos en tres JSON:

| Archivo | Que es |
|---|---|
| `skills/skills.json` | 624 habilidades (id, categoria, etiqueta es/en, id ESCO si existe, `broad`, `implies`), ~7.000 frases en en/es/pt/de/fr/nl con sus reglas y 230 patrones de parafrasis |
| `skills/titles.json` | ~80 familias de cargos con ~4.000 frases (incluye formas de ESCO) |
| `skills/rules.json` | grupos de contexto, palabras de seniority, patrones de anos de experiencia, encabezados de secciones, guardas |
| `skills/curated_*.txt` | fuente escrita a mano (una linea por habilidad: `id\|cat\|es\|en\|terminos\|pista ESCO`) |
| `skills/curated_para.txt` | patrones de parafrasis verbo + objeto (`id \| manag*/own ~3 key/strategic accounts`) |
| `skills/curated_meta.txt` | metadatos para el matching de la fase 2: `broad` (habilidad generica, pesa menos) e `implies` (postgresql -> sql, react -> javascript, pytorch -> machine_learning) |
| `skills/esco_labels.json`, `skills/fetch_esco.py` | etiquetas multilingues de ESCO usadas (API publica, sin cuenta) |
| `skills/build.py` | compila curated + ESCO a `skills.json` / `titles.json` con un hash de version |

Algoritmo (detalle exacto en el docstring de `skillmatch.py`): tokens del texto original (`node.js`, `c++`, `.net`, `r&d` quedan enteros; las elisiones `l'anglais` se cortan), plegado sin acentos, busqueda de la frase mas larga en un trie (con plural `-s`/`-es`), y reglas por termino: mayusculas exactas (`=Go`, `=R`, `=Swift`), vetos por palabra anterior/siguiente, y contexto (por ejemplo `Go` solo cerca de otro lenguaje o de palabras de programacion; `Excel` no en "excel at"; `English` solo cerca de "fluent", "nivel", "C1"). Capa de parafrasis (paso 5b): patrones precisos verbo + objeto en en/es/pt/de/fr ("manage/grow key accounts", "gerir a carteira de clientes", "build dashboards", "write SQL queries", "on-call rotation", "ship features in React"), con huecos de 0 a 3 tokens que nunca cruzan un punto, dos puntos ni salto de linea; cada patron se conservo solo si en los conjuntos de ajuste aporto mas aciertos que errores. `technical_support` ya no sale de cualquier "troubleshoot": pide "technical support / soporte tecnico" o "troubleshooting" cerca de palabras de soporte (grupo `techsupport`: support, tickets, helpdesk, Zendesk...). Guardas globales: nombres de equipos o empresas ("Product Management team", "equipo de reclutamiento", "... Solutions"), campos de estudio ("degree in Nursing", "... or a related field"). Secciones: requisitos / deseable / funciones / empresa-beneficios / formacion; lo que solo aparece en el bloque de la empresa o beneficios se descarta. Seniority por palabras del titulo (o por anos: 0-1 junior, 2-4 mid, 5+ senior) y `years_min` por frases "N+ years / N anos de experiencia".

    python skills/build.py                      # recompila los JSON despues de editar curated_*.txt o rules.json
    python skills_pass.py --db data/jobs.db     # incremental (huella de texto + version de taxonomia)
    python tests/skills_eval/eval_skills.py --split heldout [--adjudicated] [--errors]

Tabla `job_skills(job_id, skills, required, nice, titles, seniority, years_min, checked_at, text_fp)`. `crawl.py` corre `quality.run` y luego `skills_pass.run` al final de cada corrida, con la misma conexion y un tope `--post-minutes` (4 por defecto; `--no-post` los salta). Una corrida completa cortada por el tope sigue donde quedo (`skills_meta.all_cursor`). Velocidad: ~6 ms por oferta en local con la capa de parafrasis (~25 min para 263k ofertas la primera vez tras un cambio de taxonomia, repartidos en varias corridas por el tope; despues solo las nuevas o cambiadas).

Precision (evaluacion con etiquetas a mano, ver `tests/skills_eval/`; taxonomia v2 del 2026-12-03): el conjunto reservado nuevo `heldout2` (60 ofertas: 25 en, 15 es, 8 pt, 6 de, 6 fr, 11 familias, muestra con semilla fija, etiquetado a ciegas y evaluado una sola vez) da precision 0,80 y recall 0,73 crudos; 0,84 / 0,75 con adjudicacion ciega de los desacuerdos. Ingles 0,81 / 0,77, espanol 0,88 / 0,79, aleman 0,94 / 0,78, frances 0,78 / 0,76, portugues 0,88 / 0,61 (adjudicado). La taxonomia anterior en las mismas 60 ofertas: 0,82 / 0,69 crudos. La meta (0,90 / 0,75 en en y es) se cumple en recall pero no en precision: `tests/test_skills_eval.py` la marca como fallo esperado sobre `heldout2` y protege los niveles actuales de todos los conjuntos contra regresiones. El `heldout` anterior ya se habia mirado en informes y ahora es un conjunto de ajuste mas (con `dev3`, `dev4`, `dev5`, cada uno medido a ciegas antes de ajustar). Velocidad tras v2: ~6 ms por oferta.

Fuente y licencia: ESCO (European Skills, Competences, Qualifications and Occupations), Comision Europea, https://esco.ec.europa.eu, contenido de la UE bajo CC BY 4.0 (aviso https://esco.ec.europa.eu/en/copyright-notice-esco-skills-competences). Atribucion a mostrar en la web: "Este servicio usa la clasificacion ESCO de la Comision Europea." Cambios: subconjunto seleccionado, etiquetas filtradas y combinadas con terminos escritos a mano.

## Limites conocidos

- La adivinanza de slug puede dar con otra empresa que usa el mismo slug (se guarda `board_name` de Greenhouse para revisar).
- Workday: la API no documentada puede cambiar; el listado se topa en 2000; `posted_at` es solo el dia. Responde 429 aun a 1 request por segundo: en la corrida del 2026-12-02, 14 de 18 sitios quedaron parciales (nada se cerro). Sin detalle no hay descripcion y muchas ofertas no traen ubicacion ("2 Locations"), por eso su `needs_review` es alto. Un codigo ISO al inicio ("PH, Taguig") se usa como pais.
- Personio, Teamtailor y Recruitee por adivinanza de slug sobre YC: 6 boards en 212 empresas, y slugs genericos (`escape`, `picnic`, `joy`) pueden ser otra empresa. Un tenant inexistente de Personio responde robots `Disallow: /` y queda como `blocked`.
- JazzHR y JOIN: sin detalle (por el tope `--details`) no hay descripcion; la elegibilidad sale solo de la ubicacion.
- El salario en texto libre solo se toma si hay un rango con simbolo de moneda, palabras de contexto y periodo claro.
- Ciudades: solo una lista de ciudades comunes en tech. Extender `geo.py` segun lo que salga en `needs_review`.
