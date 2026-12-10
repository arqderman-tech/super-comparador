# Arquitectura — SuperComparador

Documento técnico del proyecto. Para instalación y uso ver [`README.md`](README.md).

## Qué es

Comparador de precios de supermercados argentinos. Releva catálogos y precios
todos los días de forma autónoma (GitHub Actions), los cruza por código EAN,
guarda histórico de precios y publica una SPA estática en GitHub Pages usable
desde el celular en góndola (escáner de código de barras incluido).

**7 cadenas relevadas:** La Gallega, COTO, Carrefour, Jumbo, La Reina,
La Anónima y Tyna.

---

## Arquitectura general

```mermaid
flowchart LR
    subgraph GitHub Actions - diario 05:17 ART
        A[Job Pi: La Anónima<br/>self-hosted + WARP] --> D
        B[Job Cloud: resto de scrapers<br/>+ exports + commit] --> D[database.db.part*]
        B --> E[static/data/*.json]
        B --> F[Deploy Pages]
    end
    G[Sitio estático<br/>GitHub Pages] --> H[Usuarios / góndola]
    I[server.py FastAPI<br/>opcional, local/Render] --> J[database.db]
```

Dos formas de consumir los datos:

- **GitHub Pages (producción):** `static/index.html` + `static/data/*.json`.
  Un *adaptador fetch* dentro del propio `index.html` intercepta las llamadas
  `/api/*` y las responde desde los JSON estáticos — la misma UI funciona sin
  backend.
- **Backend local (opcional):** `server.py` (FastAPI + SQLite) sirve la misma
  UI con datos vivos y permite disparar scrapers manualmente.

---

## Relevamiento de precios (scrapers)

Cada cadena tiene su scraper. Todos escriben en `database.db` (SQLite).

| Cadena | Script(s) | Método | Notas |
|---|---|---|---|
| La Gallega | `scraper.py` | API/páginas del sitio | Supermercado base del sistema |
| COTO | `scraper_coto.py` (+`coto_base.py`) | Scraping | `scraper_coto.bat` para corrida manual |
| Carrefour | `carrefour_scraper.py` + `import_carrefour.py` | Scrape + importador | Helpers de packs/promos compartidos (`check_pack_mismatch`, `clean_ean`) |
| Jumbo | `scraper_jumbo.py` | Scraping | |
| La Reina | `scraper_reina.py` | Scraping | |
| La Anónima | `scraper_laanonima.py` | Scraping en **Raspberry Pi** | Corre en runner self-hosted con Cloudflare WARP para rotar IP (CloudFront/WAF) |
| Tyna | `tyna_scraper.py` + `import_tyna.py` | API pública `tyna.estudiorocha.ar/producto` | Catálogo completo ~9.5k productos, incluye UOM (unidad/bulto/display/zuncho) y `pack_qty` |

### Histórico de precios

`update_history.py` descarga la serie histórica (~7 meses) de **GALLEBOT** y la
carga en `price_history`. Los scrapers también insertan el precio del día por
EAN (`INSERT OR REPLACE`, `supermarket_id` según cadena).

> ⚠️ **Bug conocido:** el índice único de `price_history` en la base de
> producción es `(ean, fecha)` **sin** `supermarket_id` → cuando dos cadenas
> comparten EAN, el `INSERT OR REPLACE` de una pisa el de la otra y aparecen
> errores `UNIQUE constraint failed` (no fatal). Pendiente: migrar el índice a
> `(ean, fecha, supermarket_id)`.

---

## Base de datos (`database.db`, SQLite)

Tablas principales (esquema en `db.py::init_db` y `init_db.py`):

| Tabla | Contenido |
|---|---|
| `products` | Catálogo por supermercado: `ean, name, brand, category, price_regular, price_promo, is_promo, discount_pct, image_url, url, supermarket, pack_units, pack_detail, is_available, uom, pack_qty` |
| `competitor_prices` | Precios cruzados por EAN entre cadenas (incluye campos de promo) |
| `price_history` | Serie diaria `ean, fecha (AAAAMMDD), precio, supermarket_id` |
| `scrape_logs` | Log de corridas de scraping |
| FTS | Índice full-text sobre `products` para el buscador |

`SUPERMARKET_CODES` (en `db.py`) mapea nombre → id usado en `price_history`:

```
La Gallega:0  Coto:1  Carrefour:2  La Reina:3
Jumbo:4  La Anónima:5  Tyna:6
```

**Particionado para GitHub:** `db_split.py` divide `database.db` en bloques
`database.db.part*` de <100 MB para que entren en el repo (el archivo completo
supera el límite de GitHub). `db_split.py ensure` los ensambla de vuelta.

---

## Backend — `server.py` (FastAPI)

| Endpoint | Descripción |
|---|---|
| `GET /api/products` | Catálogo paginado por supermercado; filtros `query, category, promo, sort, page, limit, uom` (uom solo aplica a Tyna: `unit`/`bulk`) |
| `GET /api/products/{id}` | Detalle + competidores por EAN + historial |
| `GET /api/products/by-ean/{ean}` | Lookup directo por código de barras (escáner) |
| `GET /api/products/{id}/history` | Serie de precios del producto |
| `GET /api/history/audit` | Auditoría oferta real vs inflada |
| `GET /api/history/inflation` | Inflación por categoría/período |
| `GET /api/categories`, `/api/stats`, `/api/updates`, `/api/deals` | Metadatos y KPIs |
| `POST /api/basket/compare` | Comparación de canasta entre cadenas |
| `GET/POST /api/scraper/{cadena}/status|start|import` | Estado y disparo manual de scrapers |
| `GET /api/comparator/products` | Tabla comparativa multitienda (joins por EAN, filtro `competitor=`, sorts) |
| `GET /api/export/csv|json` | Exportaciones |

Lógica de datos en `db.py`: `search_products`, `get_top_deals`,
`compare_basket`, `get_product_history`, `get_supermarket_updates`.

---

## Frontend — `static/index.html`

SPA en Vanilla JS + TailwindCSS (CDN) + FontAwesome + Chart.js, un solo archivo.
Pestañas: **Catálogo, Comparador, Canasta, Historial/Variaciones, Escáner**.

Puntos clave:

- **Adaptador estático:** un `fetch` wrapper responde `/api/*` desde
  `static/data/*.json` cuando no hay backend (modo GitHub Pages).
- **Selector de supermercado** con logo por cadena (`SUPER_LOGOS`), contador de
  productos y pestañas.
- **Filtro Tyna unidad/bulto:** barra "Todos / Por unidad / Por bulto" visible
  solo con Tyna (`uom` ∈ UNIDAD/BULTO/DISPLAY/ZUNCHO/CAJA).
- **Precio por unidad en packs:** productos con `pack_qty > 1` muestran el total
  del bulto y debajo `c/u $X` (precio ÷ unidades del pack).
- **Escáner:** cámara con `html5-qrcode`, foto directa, linterna, beep/háptica.

---

## Datos estáticos — `static/data/` (generados por exports)

| Archivo | Contenido |
|---|---|
| `products_{slug}.json` | Catálogo completo por cadena (`la-gallega, coto, carrefour, jumbo, la-reina, la-anonima, tyna`) |
| `products.json` / `by_id` / shards EAN | Índices para lookups del adaptador |
| `categories.json`, `top_deals.json` | Metadatos del catálogo |
| `variaciones*.json` | Series para la vista Variaciones/Inflación |

`export_static_data.py` genera los productos/categorías/deals; `export_variaciones.py`
genera las series históricas.

---

## Automatización — `.github/workflows/`

### `daily-scraper.yml` — "SuperComparador Daily Scraper & Cloud Sync"

- **Cron:** `17 8 * * *` → 05:17 hora argentina. También `workflow_dispatch`.
- **Concurrencia:** grupo `pages`, sin cancelación (los runs se encolan).
- **Job 1 — La Anónima (Raspberry Pi, self-hosted):** instala deps, arma la DB
  (`db_split.py ensure`), conecta Cloudflare WARP y prueba IPs de salida hasta
  una no bloqueada por el WAF, corre `scraper_laanonima.py`, parte la DB y
  commitea. `continue-on-error: true` (si la Pi está apagada no frena nada).
  - Override opcional: variable de repo `LAANONIMA_PROXY` saltea la rotación.
- **Job 2 — Cloud (necesita al job 1):** ensambla DB → `update_history.py`
  (GALLEBOT) → scrapers La Gallega, Carrefour (+import), COTO, Jumbo, La Reina,
  **Tyna** → `export_static_data.py` + `export_variaciones.py` → commit de datos
  → deploy a GitHub Pages.

### `deploy-pages.yml`

- Se dispara en cada push que toque `static/**` y despliega `static/` a Pages.

---

## Desarrollo local

```powershell
pip install -r requirements.txt
python -X utf8 server.py        # o run_app.bat → http://localhost:8000
python tyna_scraper.py          # scrape manual Tyna (tyna_scraper.bat)
python scraper_coto.bat         # idem otras cadenas
```

Archivos de datos (`database.db*`, `output_*/`, `*.log`) están en `.gitignore`.

---

## Notas y pendientes conocidos

- **La Anónima:** bloqueada por CloudFront/WAF desde ~27/11/2025 (403 global,
  incluso desde IPs residenciales). El scraper aborta sin corromper datos; se
  reanuda solo cuando el sitio vuelva a responder.
- **`price_history`:** índice único sin `supermarket_id` (ver arriba).
- **Tyna:** `is_available=0` se filtra del catálogo en backend y adaptador;
  `pack_qty` se infiere del nombre del producto (`N*contenido`) y vale 1 cuando
  es ambiguo.
