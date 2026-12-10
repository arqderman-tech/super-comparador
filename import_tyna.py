"""
Importador de precios de Tyna a la base de datos de SuperComparador.
Lee el archivo CSV generado por tyna_scraper.py, cruza por EAN con La Gallega,
detecta y normaliza diferencias de pack vs unitario, aplica la información de
promociones ("lleva N paga M" / descuentos) y carga los registros en
competitor_prices con supermarket = 'Tyna'.
"""
import os
import glob
import logging
import sqlite3
import pandas as pd
from typing import Optional

from import_carrefour import clean_ean, check_pack_mismatch

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("import_tyna")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "database.db")
OUTPUT_DIR = os.path.join(BASE_DIR, "output_tyna")
SUPERMARKET = "Tyna"


def _f(val, default=0.0):
    try:
        if val is None or (isinstance(val, float) and pd.isna(val)):
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _s(val):
    """String seguro para pandas: NaN/None/vacío -> '' (evita el literal 'nan')."""
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def import_latest_tyna(csv_path: Optional[str] = None) -> int:
    if not csv_path:
        csv_files = sorted(glob.glob(os.path.join(OUTPUT_DIR, "tyna_*.csv")))
        if not csv_files:
            log.error("No se encontró ningún archivo CSV en output_tyna/")
            return 0
        csv_path = csv_files[-1]

    log.info(f"Leyendo archivo Tyna: {csv_path}")
    if not os.path.exists(csv_path):
        log.error(f"El archivo no existe: {csv_path}")
        return 0

    df = pd.read_csv(csv_path, dtype={"ean": str})
    df = df[df["ean"].notna() & (df["ean"] != "")]
    df["clean_ean"] = df["ean"].apply(clean_ean)
    df = df[df["clean_ean"] != ""]
    df = df[df["precio_actual"].apply(_f) > 0]

    # Catálogo completo de Tyna (todos los UOM, con y sin stock) para la
    # tabla products: alimenta la pestaña de catálogo, categorías y exports.
    catalog_df = df.drop_duplicates(subset=["clean_ean"])
    log.info(f"Productos únicos en catálogo Tyna (todos los UOM): {len(catalog_df):,}")

    # FILTRO DE STOCK: solo productos con stock verificado (disponible = 1)
    if "disponible" in df.columns:
        sin_stock = int((df["disponible"].fillna(0).astype(float) <= 0).sum())
        df = df[df["disponible"].fillna(0).astype(float) > 0]
        log.info(f"Omitidos {sin_stock:,} productos sin stock en Tyna")

    # Deduplicar por EAN (la variante UNIDAD ya viene ordenada primero)
    tyna_by_ean = df.drop_duplicates(subset=["clean_ean"])
    log.info(f"Productos únicos con EAN y stock activo en Tyna: {len(tyna_by_ean):,}")

    # Cargar productos de La Gallega
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    c = conn.cursor()

    # Solo La Gallega: los productos nativos de Tyna también están en
    # products y matchearían contra sí mismos por EAN.
    c.execute("""
    SELECT id, ean, name, price_promo
    FROM products
    WHERE ean != '' AND ean IS NOT NULL AND supermarket = 'La Gallega'
    """)
    lg_map = {}
    for pid, ean_val, p_name, p_promo in c.fetchall():
        c_ean = clean_ean(ean_val)
        if c_ean:
            lg_map[c_ean] = {
                "id": pid,
                "name": p_name or "",
                "price_promo": float(p_promo or 0),
            }

    log.info(f"Productos con EAN en La Gallega: {len(lg_map):,}")

    # Histórico de precios de Tyna: precio efectivo por EAN para TODOS los
    # productos scrapeados (matcheen o no con La Gallega). Si hay descuento
    # directo sobre 1 unidad se registra el precio promo; si es "lleva N paga M"
    # se registra el precio de lista (el unitario efectivo va en promo_price).
    hist_prices = {}
    for _, row in tyna_by_ean.iterrows():
        ean_h = row["clean_ean"]
        list_p = _f(row.get("precio_actual"))
        if list_p <= 0:
            continue
        has_p = int(_f(row.get("has_promo"), 0))
        p_units = int(_f(row.get("promo_units"), 1)) or 1
        p_price = _f(row.get("promo_price"), 0)
        hist_prices[ean_h] = p_price if (has_p and p_units <= 1 and 0 < p_price < list_p) else list_p

    inserts = []
    tyna_cheaper = lg_cheaper = same_price = 0
    pack_adjusted_count = 0
    promo_count = 0
    anomaly_omitted_count = 0

    for _, row in tyna_by_ean.iterrows():
        ean = row["clean_ean"]
        if ean not in lg_map:
            continue

        lg_item = lg_map[ean]
        pid = lg_item["id"]
        lg_name = lg_item["name"]
        lg_price = lg_item["price_promo"]
        tyna_name = _s(row.get("nombre"))
        list_price = _f(row.get("precio_actual"))
        reg_price_csv = _f(row.get("precio_regular"), list_price)

        if list_price <= 0:
            continue

        # 1) Normalizar pack vs unitario sobre el precio de lista
        is_pack_adj, norm_price, pack_detail = check_pack_mismatch(
            lg_name, tyna_name, lg_price, list_price
        )
        if is_pack_adj:
            base_price = norm_price
            pack_adjusted_count += 1
        else:
            base_price = list_price

        # 2) Aplicar información de promoción de Tyna
        has_promo_csv = int(_f(row.get("has_promo"), 0))
        promo_units = int(_f(row.get("promo_units"), 1)) or 1
        promo_price_csv = _f(row.get("promo_price"), 0)
        promo_detail = _s(row.get("promo_detail"))

        if is_pack_adj:
            has_promo, promo_units_out, promo_price_out, promo_detail_out = 1, 1, None, pack_detail
        elif has_promo_csv and promo_units > 1 and promo_price_csv > 0:
            # Promo condicionada "lleva N paga M": se conserva el precio de
            # lista como precio principal y se informa el unitario efectivo.
            has_promo, promo_units_out = 1, promo_units
            promo_price_out = promo_price_csv
            promo_detail_out = promo_detail
            promo_count += 1
        elif has_promo_csv and promo_price_csv > 0 and promo_units <= 1:
            # Descuento directo sobre 1 unidad: el precio promo es el principal.
            has_promo, promo_units_out = 1, 1
            promo_price_out = None
            promo_detail_out = promo_detail
            base_price = promo_price_csv
            promo_count += 1
        elif has_promo_csv:
            has_promo, promo_units_out, promo_price_out, promo_detail_out = 1, 1, None, promo_detail
            promo_count += 1
        else:
            has_promo, promo_units_out, promo_price_out, promo_detail_out = 0, 1, None, ""

        final_price = base_price
        # Para productos matcheados, el histórico refleja el precio final
        # ya normalizado (pack ajustado o promo directa).
        hist_prices[ean] = final_price
        if lg_price > 0:
            diff_pct = round(((final_price - lg_price) / lg_price) * 100, 1)
        else:
            diff_pct = 0.0

        # Filtro de anomalías extremas no equiparables
        if diff_pct < -70 or diff_pct > 200:
            anomaly_omitted_count += 1
            continue

        if final_price < lg_price:
            tyna_cheaper += 1
        elif lg_price < final_price:
            lg_cheaper += 1
        else:
            same_price += 1

        inserts.append((
            pid, ean, SUPERMARKET, final_price, diff_pct,
            reg_price_csv or list_price, promo_price_out,
            has_promo, promo_units_out, promo_detail_out,
        ))

    log.info(f"Packs ajustados equitativamente: {pack_adjusted_count}")
    log.info(f"Productos con promoción informada: {promo_count:,}")
    if anomaly_omitted_count > 0:
        log.info(f"Omitidas {anomaly_omitted_count} anomalías extremas no equiparables (>200% o <-70%)")
    log.info(f"Total productos coincidentes válidos para insertar: {len(inserts):,}")

    c.execute(f"DELETE FROM competitor_prices WHERE supermarket = '{SUPERMARKET}'")
    deleted_old = c.rowcount
    if deleted_old > 0:
        log.info(f"Eliminados {deleted_old} registros previos de Tyna.")

    c.executemany("""
    INSERT INTO competitor_prices (
        product_id, ean, supermarket, price, difference_pct,
        regular_price, promo_price, has_promo, promo_units, promo_detail
    )
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, inserts)

    conn.commit()

    # Almacenar histórico de precios de Tyna (todos los EANs scrapeados)
    from datetime import datetime
    today_int = int(datetime.now().strftime("%Y%m%d"))
    c.execute("""
    CREATE TABLE IF NOT EXISTS price_history (
        ean TEXT,
        fecha INTEGER,
        precio REAL,
        supermarket_id INTEGER DEFAULT 0,
        PRIMARY KEY (ean, fecha, supermarket_id)
    )
    """)
    from db import SUPERMARKET_CODES
    tyna_code = SUPERMARKET_CODES.get(SUPERMARKET, 6)
    history_inserts = [(ean_h, today_int, price_h, tyna_code)
                       for ean_h, price_h in hist_prices.items() if price_h and price_h > 0]
    if history_inserts:
        c.executemany("""
        INSERT OR REPLACE INTO price_history (ean, fecha, precio, supermarket_id)
        VALUES (?, ?, ?, ?)
        """, history_inserts)
        conn.commit()
        log.info(f"Historico de Tyna guardado: {len(history_inserts):,} registros en price_history")

    # ---------------------------------------------------------------
    # 3) Catálogo nativo de Tyna en products (todos los UOM)
    # ---------------------------------------------------------------
    product_inserts = []
    for _, row in catalog_df.iterrows():
        clean_e = row["clean_ean"]
        list_price = _f(row.get("precio_actual"))
        if list_price <= 0:
            continue
        reg_price = _f(row.get("precio_regular"), list_price) or list_price

        has_p = int(_f(row.get("has_promo"), 0))
        p_units = int(_f(row.get("promo_units"), 1)) or 1
        p_price = _f(row.get("promo_price"), 0)
        promo_detail = _s(row.get("promo_detail"))

        # Descuento directo sobre 1 unidad: el precio promo es el principal.
        # "Lleva N paga M" u otra promo: se conserva el precio de lista.
        if has_p and p_units <= 1 and 0 < p_price < list_price:
            main_price, is_promo = p_price, 1
        elif has_p:
            main_price, is_promo = list_price, 1
        else:
            main_price, is_promo = list_price, 0

        discount_pct = round(((reg_price - main_price) / reg_price) * 100, 1) \
            if reg_price > main_price > 0 else 0.0
        main_price = round(main_price, 2)
        reg_price = round(reg_price, 2)

        uom_val = _s(row.get("uom")).upper()
        pid = _s(row.get("product_id"))
        if not pid:
            pid = f"tyna_{clean_e}_{uom_val or 'X'}"
        cat_full = _s(row.get("categoria"))
        category = cat_full.split(",")[0].strip() if cat_full else "Tyna"

        pack_qty_val = int(_f(row.get("pack_qty"), 1) or 1)
        if pack_qty_val < 1 or pack_qty_val > 500:
            pack_qty_val = 1
        pack_detail_val = promo_detail if is_promo else (
            f"{uom_val.title()} x{pack_qty_val}" if uom_val != "UNIDAD" and pack_qty_val > 1 else "")

        product_inserts.append((
            pid,
            clean_e,
            _s(row.get("nombre")),
            category or "Tyna",
            None,  # category_id
            _s(row.get("marca")),
            reg_price,
            main_price,
            is_promo,
            discount_pct,
            _s(row.get("image_url")),
            _s(row.get("link")),
            SUPERMARKET,
            p_units if is_promo else 1,
            pack_detail_val,
            1 if _f(row.get("disponible"), 0) > 0 else 0,
            uom_val,
            pack_qty_val,
        ))

    # Migración defensiva: las columnas uom/pack_qty las crea db.init_db(),
    # pero el scraper puede correr standalone sobre una base antigua.
    for ddl in (
        "ALTER TABLE products ADD COLUMN uom TEXT DEFAULT ''",
        "ALTER TABLE products ADD COLUMN pack_qty INTEGER DEFAULT 1",
    ):
        try:
            c.execute(ddl)
        except sqlite3.OperationalError:
            pass

    c.execute("DELETE FROM products WHERE supermarket = ?", (SUPERMARKET,))
    deleted_prods = c.rowcount
    if deleted_prods > 0:
        log.info(f"Eliminados {deleted_prods} productos previos de Tyna en products.")

    for i in range(0, len(product_inserts), 500):
        c.executemany("""
        INSERT INTO products (
            id, ean, name, category, category_id, brand,
            price_regular, price_promo, is_promo, discount_pct,
            image_url, url, supermarket, pack_units, pack_detail,
            is_available, uom, pack_qty, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        """, product_inserts[i:i + 500])
    conn.commit()
    log.info(f"Catálogo Tyna guardado en products: {len(product_inserts):,} productos")

    conn.close()

    if inserts:
        log.info("Importación completada con éxito:")
        log.info(f"  - Tyna más barato:      {tyna_cheaper:,} ({(tyna_cheaper/len(inserts)*100):.1f}%)")
        log.info(f"  - La Gallega más barato:{lg_cheaper:,} ({(lg_cheaper/len(inserts)*100):.1f}%)")
        log.info(f"  - Mismo precio:         {same_price:,} ({(same_price/len(inserts)*100):.1f}%)")
        log.info(f"  - Insertados en competitor_prices: {len(inserts):,}")

    return len(inserts)


if __name__ == "__main__":
    import_latest_tyna()
