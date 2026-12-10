"""
Scraper de Tyna (tyna.com.ar) para SuperComparador.

La tienda es una SPA (Quasar/Vue) cuyo backend público es
https://tyna.estudiorocha.ar/producto  (GET, paginado, sin auth).

Descarga el catálogo completo (~9.500 productos) y guarda un CSV en
output_tyna/. Al finalizar importa los precios a la base de datos
vía import_tyna.import_latest_tyna().
"""
import re
import time
import logging
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("tyna_scraper")

BASE_URL = "https://tyna.estudiorocha.ar"
PAGE_LIMIT = 500          # la API acepta limit alto; 500 funciona bien
MAX_PAGES = 200           # techo de seguridad (~100k productos)
OUTPUT_DIR = Path("output_tyna")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "es-AR,es;q=0.9",
    "Content-Type": "application/json",
}

# Preferencia de unidad de medida al deduplicar por EAN:
# la unidad de venta minorista es la más comparable con La Gallega.
UOM_PREFERENCE = {"UNIDAD": 0, "DISPLAY": 1, "BOLSA": 2, "CAJA": 3, "BULTO": 4}


def crear_sesion():
    session = requests.Session()
    retry = Retry(total=5, backoff_factor=2,
                  status_forcelist=[429, 500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def fetch_page(session, page):
    """Descarga una página del catálogo. Devuelve (items, has_next, error)."""
    try:
        r = session.get(f"{BASE_URL}/producto",
                        params={"page": page, "limit": PAGE_LIMIT, "store_shape": "true"},
                        headers=HEADERS, timeout=60)
        r.raise_for_status()
        d = r.json()
        return d.get("data") or [], bool(d.get("hasNextPage")), None
    except Exception as e:
        return [], False, str(e)


def _attr(product, codigo):
    for a in product.get("atributos") or []:
        if a.get("codigo") == codigo:
            return str(a.get("valor") or "").strip()
    return ""


def clean_barcode(product):
    ean = str(product.get("bar_code") or "").strip()
    if not ean:
        ean = _attr(product, "sap_bar_code")
    if ean.endswith(".0"):
        ean = ean[:-2]
    return ean


def compute_promo(product):
    """
    Analiza product['promocion'] y devuelve
    (promo_price, has_promo, promo_units, promo_detail).

    - tipo 'multiple' (lleva N paga M): promo_units=N y promo_price es el
      precio unitario efectivo. El precio de góndora (list) se conserva en
      precio_actual; la comparación la hace el importador.
    - tipo 'descuento': intenta calcular el precio promo desde el config;
      si no se puede, promo_price queda en None.
    """
    prom = product.get("promocion") or {}
    if not prom.get("activa"):
        return None, 0, 1, ""

    price = float(product.get("price") or 0)
    if price <= 0:
        return None, 1, 1, "Promoción activa (precio no disponible)"

    tipo = str(prom.get("tipo") or "").lower()
    cfg = prom.get("config") or {}

    if tipo == "multiple":
        try:
            lleva = float(cfg.get("lleva") or 0)
            paga = float(cfg.get("paga") or 0)
        except (TypeError, ValueError):
            lleva = paga = 0
        if lleva > 0 and 0 < paga < lleva:
            unit = round(price * paga / lleva, 2)
            n_lleva = int(lleva) if lleva == int(lleva) else lleva
            n_paga = int(paga) if paga == int(paga) else paga
            return (unit, 1, int(lleva) if lleva == int(lleva) else 1,
                    f"Promo múltiple en Tyna: lleva {n_lleva} paga {n_paga} "
                    f"(precio efectivo ${unit:,.2f} c/u)")
        return None, 1, 1, f"Promoción múltiple activa (config: {cfg})"

    if tipo == "descuento":
        pct = None
        for key in ("porcentaje", "percent", "porcentaje_descuento", "descuento_porcentaje"):
            v = cfg.get(key)
            if v is not None:
                try:
                    pct = float(v)
                    break
                except (TypeError, ValueError):
                    continue
        if pct is not None and 0 < pct < 100:
            promo_price = round(price * (1 - pct / 100), 2)
            return promo_price, 1, 1, f"Descuento directo en Tyna: {pct:g}% (precio promo ${promo_price:,.2f})"
        for key in ("monto", "valor", "precio", "precio_promo"):
            v = cfg.get(key)
            if v is not None:
                try:
                    promo_price = float(v)
                    if 0 < promo_price < price:
                        return promo_price, 1, 1, f"Precio promocional en Tyna: ${promo_price:,.2f}"
                except (TypeError, ValueError):
                    continue
        return None, 1, 1, f"Promoción por descuento activa (config: {cfg})"

    return None, 1, 1, f"Promoción activa tipo '{tipo or 'desconocido'}' en Tyna"


def extract_pack_qty(nombre, uom):
    """
    Unidades por pack de venta (bulto/display/zuncho/caja) parseadas del
    nombre del producto. Devuelve 1 cuando no se puede determinar con
    confianza (mejor no mostrar precio unitario que mostrarlo mal).

    Patrones observados en Tyna:
      BULTO/ZUNCHO: "6*2000 cc", "10*38 gr", "50*20 gr", "*2 unid"
      DISPLAY:      "15 15*40 gr", "12 1*80 gr", "1*50 un."
    """
    if not nombre:
        return 1
    u = (uom or "").upper()
    if u == "UNIDAD":
        return 1
    name = str(nombre)

    if u == "DISPLAY":
        # "15 15*40 gr" / "12 1*80 gr" / "7 1*15 gr": el primer número es la
        # cantidad de unidades del display.
        m = re.search(r"(?:^|\s)(\d+)\s+\d+\s*[*x×]", name)
        if m:
            n = int(m.group(1))
            if 1 < n <= 500:
                return n
        # "1*50 un." / "1*25 unid.": un display de N unidades sueltas.
        m = re.search(r"(?<![\d.])1\s*[*x×]\s*(\d+)\s*un", name, re.I)
        if m:
            n = int(m.group(1))
            if 1 < n <= 500:
                return n

    # "6*2000 cc", "10*38 gr", "50*20 gr": N*contenido -> N unidades.
    m = re.search(r"(?<![\d.])(\d+)\s*[*x×]\s*[\d.,]+\s*(?:gr|cc|kg|g|l|lt|lts|ml|un)\b", name, re.I)
    if m:
        n = int(m.group(1))
        if 1 < n <= 500:
            return n
    # "*2 unid" (sin N*contenido explícito)
    m = re.search(r"[*x×]\s*(\d+)\s*un", name, re.I)
    if m:
        n = int(m.group(1))
        if 1 < n <= 500:
            return n
    return 1


def producto_a_fila(p):
    """Convierte un producto de la API al esquema de columnas del CSV."""
    price = float(p.get("price") or 0)
    list_price = price
    # precios[0].monto es el precio de lista; price ya viene con descuentos
    # de cliente actuante (invitado = lista).
    precios = p.get("precios") or []
    if precios and precios[0].get("monto"):
        try:
            list_price = float(precios[0]["monto"])
        except (TypeError, ValueError):
            pass

    promo_price, has_promo, promo_units, promo_detail = compute_promo(p)

    stock = p.get("stock")
    try:
        stock = float(stock)
    except (TypeError, ValueError):
        stock = 0.0

    uom = str(p.get("sap_uom_code") or "").strip().upper()
    nombre = p.get("nombre") or p.get("name") or p.get("titulo") or ""
    slug = p.get("slug") or ""

    # categoryNames suele venir vacío; el grupo SAP es la categoría real.
    categoria = ", ".join(p.get("categoryNames") or [])
    if not categoria:
        categoria = _attr(p, "sap_items_group_name")
    link = f"https://www.tyna.com.ar/producto/{slug}" if slug else ""

    imagenes = (p.get("media") or {}).get("imagenes") or []
    image_url = ""
    if imagenes:
        first = imagenes[0]
        image_url = first if isinstance(first, str) else str(first.get("url") or first.get("src") or "")

    return {
        "fecha": datetime.now().strftime("%Y-%m-%d"),
        "product_id": p.get("_id") or p.get("id") or "",
        "image_url": image_url,
        "sku_id": p.get("codigo_erp") or p.get("codigo_producto") or "",
        "ean": clean_barcode(p),
        "nombre": nombre,
        "marca": p.get("marca") or p.get("brand") or "",
        "categoria": categoria,
        "uom": uom,
        "item_default": 1 if p.get("item_default") else 0,
        "precio_actual": list_price,
        "precio_regular": list_price,
        "promo_price": promo_price if promo_price else "",
        "has_promo": has_promo,
        "promo_units": promo_units,
        "promo_detail": promo_detail,
        "disponible": 1 if stock > 0 else 0,
        "stock": stock,
        "pack_qty": extract_pack_qty(nombre, uom),
        "link": link,
        "cat_principal": "Tyna",
    }


def uom_sort_key(row):
    """Ordena para que la variante UNIDAD quede primera por EAN."""
    return (UOM_PREFERENCE.get(row.get("uom", ""), 9),
            -int(row.get("item_default") or 0),
            row.get("sku_id") or "")


def fetch_all_pages():
    """Descarga todo el catálogo. Las páginas se piden en paralelo
    una vez conocido el total aproximado (hasNextPage)."""
    session = crear_sesion()

    # Página 1 para descubrir ritmo y hasNextPage
    items, has_next, err = fetch_page(session, 1)
    if err:
        log.error(f"Error en página 1: {err}")
        return []
    if not items:
        log.warning("La API devolvió 0 productos en página 1")
        return []

    all_items = list(items)
    page = 2
    log.info(f"Página 1: {len(items)} productos (hasNext={has_next})")

    # Las páginas siguientes en paralelo por tandas de 8
    while has_next and page <= MAX_PAGES:
        batch = list(range(page, page + 8))
        results = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futures = {ex.submit(fetch_page, session, p): p for p in batch}
            stop = False
            for fut in as_completed(futures):
                p = futures[fut]
                it, hn, e = fut.result()
                results[p] = (it, hn, e)
                if e:
                    log.warning(f"  Error página {p}: {e}")
                if not hn:
                    stop = True
        for p in sorted(results):
            it, hn, e = results[p]
            all_items.extend(it)
            has_next = hn
            log.info(f"  Página {p}: {len(it)} productos (total {len(all_items)})")
        page += 8
        if stop or not has_next:
            break
        time.sleep(0.3)

    return all_items


def main():
    OUTPUT_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_filename = OUTPUT_DIR / f"tyna_{timestamp}.csv"

    log.info("=" * 60)
    log.info("TYNA SCRAPER - catálogo completo tyna.com.ar")
    log.info("=" * 60)

    t0 = time.time()
    items = fetch_all_pages()
    if not items:
        log.error("No se descargó ningún producto")
        return

    rows = []
    skipped = 0
    for p in items:
        # Solo productos activos con precio válido y EAN
        if p.get("estado") is False:
            skipped += 1
            continue
        try:
            price = float(p.get("price") or 0)
        except (TypeError, ValueError):
            price = 0
        if price <= 0 or not clean_barcode(p):
            skipped += 1
            continue
        rows.append(producto_a_fila(p))

    # Ordenar para que la variante UNIDAD tenga prioridad al deduplicar por EAN
    rows.sort(key=uom_sort_key)

    df = pd.DataFrame(rows)
    df.to_csv(csv_filename, index=False, encoding="utf-8-sig")

    elapsed = round(time.time() - t0, 1)
    log.info(f"CSV guardado: {csv_filename} ({len(df)} productos, {skipped} omitidos, {elapsed}s)")

    # Importar a la base de datos
    try:
        from import_tyna import import_latest_tyna
        count = import_latest_tyna(str(csv_filename))
        log.info(f"Precios de Tyna sincronizados en DB: {count} productos")
    except Exception as e:
        log.error(f"Error al sincronizar con la base de datos: {e}", exc_info=True)


if __name__ == "__main__":
    main()
