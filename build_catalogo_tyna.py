"""
Genera catalogo_tyna.html: catálogo completo y navegable de tyna.com.ar
a partir del último CSV de output_tyna/ (generado por tyna_scraper.py).

Uso: python build_catalogo_tyna.py
"""
import glob
import json
import os
from datetime import datetime

import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "output_tyna")
OUT_HTML = os.path.join(BASE_DIR, "catalogo_tyna.html")
FALLBACK_IMG = "https://tyna.com.ar/archivos/sin_imagen.jpg"


def _f(val, default=0.0):
    try:
        if val is None or (isinstance(val, float) and pd.isna(val)):
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def main():
    files = sorted(glob.glob(os.path.join(OUTPUT_DIR, "tyna_*.csv")))
    if not files:
        raise SystemExit("No hay CSV de Tyna en output_tyna/. Ejecutar tyna_scraper.py primero.")
    csv_path = files[-1]
    print(f"Leyendo {csv_path}")

    df = pd.read_csv(csv_path, dtype={"ean": str}).fillna("")

    items = []
    brands = {}
    for _, r in df.iterrows():
        nombre = str(r.get("nombre") or "").strip()
        if not nombre:
            continue
        marca = str(r.get("marca") or "").strip() or "Sin marca"
        price = _f(r.get("precio_actual"))
        stock = _f(r.get("stock"))
        con_stock = int(r.get("disponible", 0) or 0) == 1 or stock > 0
        promo_price = _f(r.get("promo_price"))
        has_promo = int(_f(r.get("has_promo"), 0)) == 1
        promo_units = int(_f(r.get("promo_units"), 1)) or 1
        img = str(r.get("image_url") or "").strip()

        items.append([
            nombre,                      # 0
            marca,                       # 1
            round(price, 2),             # 2
            round(promo_price, 2) if promo_price > 0 else 0,  # 3
            has_promo,                   # 4
            promo_units,                 # 5
            con_stock,                   # 6
            str(r.get("uom") or ""),     # 7
            str(r.get("ean") or ""),     # 8
            img,                         # 9
            str(r.get("link") or ""),    # 10
            str(r.get("categoria") or ""),  # 11
        ])
        brands[marca] = brands.get(marca, 0) + 1

    data_json = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    brands_json = json.dumps(
        sorted(brands.items(), key=lambda kv: -kv[1])[:300], ensure_ascii=False
    )
    fecha = datetime.now().strftime("%Y-%m-%d %H:%M")
    con_stock_n = sum(1 for i in items if i[6])

    html = HTML_TEMPLATE.replace("__DATA__", data_json) \
                          .replace("__BRANDS__", brands_json) \
                          .replace("__FECHA__", fecha) \
                          .replace("__TOTAL__", f"{len(items):,}") \
                          .replace("__CON_STOCK__", f"{con_stock_n:,}") \
                          .replace("__SIN_STOCK__", f"{len(items)-con_stock_n:,}") \
                          .replace("__CSV__", os.path.basename(csv_path)) \
                          .replace("__FALLBACK__", FALLBACK_IMG)

    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    size_mb = os.path.getsize(OUT_HTML) / 1024 / 1024
    print(f"Generado {OUT_HTML} ({size_mb:.1f} MB, {len(items)} productos)")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Catálogo Tyna — tyna.com.ar</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Archivo:wght@500;700;800&family=IBM+Plex+Mono:wght@400;600&display=swap" rel="stylesheet">
<style>
:root{
  --paper:#FBF7EF; --card:#FFFFFF; --ink:#231F16; --muted:#8A8272;
  --line:#E8E1D2; --amber:#B45309; --amber-bg:#FEF3C7;
  --ok:#2E7D4F; --ok-bg:#DCFCE7; --off:#B91C1C; --off-bg:#FEE2E2;
  --chip:#F3EDDF;
  --disp:"Archivo",system-ui,sans-serif;
  --mono:"IBM Plex Mono",ui-monospace,monospace;
}
*{margin:0;padding:0;box-sizing:border-box}
body{background:var(--paper);color:var(--ink);font-family:var(--disp);font-size:15px}
.wrap{max-width:1280px;margin:0 auto;padding:0 20px 80px}
header{padding:44px 0 26px;border-bottom:2px solid var(--ink)}
.brand{margin-bottom:14px}
.logo{height:44px;width:auto;display:block}
.kicker{font-family:var(--mono);font-size:11px;letter-spacing:.14em;color:var(--muted);text-transform:uppercase}
h1{font-size:clamp(28px,4.5vw,46px);font-weight:800;letter-spacing:-.02em;line-height:1.05;margin:10px 0 6px}
h1 em{font-style:normal;color:var(--amber)}
.head-sub{color:var(--muted);max-width:64ch;line-height:1.5}
.stats{display:flex;gap:0;margin-top:24px;border:1px solid var(--ink);background:var(--card);flex-wrap:wrap}
.stat{flex:1;min-width:150px;padding:14px 18px;border-right:1px solid var(--line)}
.stat:last-child{border-right:none}
.stat .v{font-family:var(--mono);font-size:26px;font-weight:600;letter-spacing:-.02em}
.stat .v small{font-size:14px;color:var(--muted)}
.stat .k{font-size:11px;color:var(--muted);margin-top:2px;text-transform:uppercase;letter-spacing:.08em}
.stat.hot .v{color:var(--amber)} .stat.cool .v{color:var(--ok)}
.controls{display:flex;gap:10px;align-items:center;padding:18px 0;flex-wrap:wrap;position:sticky;top:0;background:var(--paper);z-index:20;border-bottom:1px solid var(--line)}
.search{flex:2;min-width:240px;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px;font:inherit;font-size:14px}
.search:focus{outline:2px solid var(--amber);outline-offset:1px}
select{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;font:inherit;font-size:13px;cursor:pointer}
.chips{display:flex;gap:6px;flex-wrap:wrap;flex:1 1 100%;padding:2px 0;max-height:110px;overflow-y:auto}
.chip{flex:0 0 auto;border:1px solid var(--line);background:var(--chip);border-radius:999px;padding:5px 11px;font-size:12px;cursor:pointer;user-select:none;white-space:nowrap}
.chip.off{opacity:.35;text-decoration:line-through}
.count{font-family:var(--mono);font-size:12px;color:var(--muted);width:100%}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:14px;padding-top:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;display:flex;flex-direction:column;gap:8px;transition:box-shadow .15s}
.card:hover{box-shadow:0 4px 14px rgba(35,31,22,.08)}
.imgbox{height:130px;display:flex;align-items:center;justify-content:center;background:#F8F5EC;border-radius:8px;overflow:hidden}
.imgbox img{max-height:120px;max-width:100%;object-fit:contain}
.nm{font-size:13px;font-weight:700;line-height:1.3;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:1;min-height:2.6em}
.meta{font-size:11px;color:var(--muted);display:flex;justify-content:space-between;gap:6px}
.price{font-family:var(--mono);font-size:17px;font-weight:600}
.price small{font-size:11px;color:var(--muted);font-weight:400}
.badges{display:flex;gap:5px;flex-wrap:wrap}
.b{font-size:10px;font-weight:700;padding:2px 7px;border-radius:999px;letter-spacing:.02em}
.b-stock{background:var(--ok-bg);color:var(--ok)}
.b-nostock{background:var(--off-bg);color:var(--off)}
.b-promo{background:var(--amber-bg);color:var(--amber)}
.b-uom{background:var(--chip);color:var(--muted)}
.ean{font-family:var(--mono);font-size:10px;color:var(--muted)}
a.link{font-size:11px;color:var(--amber);text-decoration:none;font-weight:600}
a.link:hover{text-decoration:underline}
.foot{margin-top:40px;padding-top:16px;border-top:1px solid var(--line);font-size:11px;color:var(--muted);font-family:var(--mono)}
</style>
</head>
<body>
<div class="wrap">
<header>
  <div class="brand"><span style="font-weight:800;font-size:30px;letter-spacing:-.02em;color:var(--ink)">tyna<span style="color:var(--amber)">.</span></span></div>
  <div class="kicker">SuperComparador · catálogo completo scrapeado de tyna.com.ar</div>
  <h1>Catálogo <em>Tyna</em></h1>
  <p class="head-sub">Todos los productos publicados en la tienda mayorista de Tyna (tyna.com.ar), con precio de lista, stock y promociones vigentes. Generado el __FECHA__ desde __CSV__.</p>
  <div class="stats">
    <div class="stat"><div class="v">__TOTAL__</div><div class="k">productos</div></div>
    <div class="stat cool"><div class="v">__CON_STOCK__</div><div class="k">con stock</div></div>
    <div class="stat hot"><div class="v">__SIN_STOCK__</div><div class="k">sin stock</div></div>
  </div>
</header>

<div class="controls">
  <input class="search" id="q" type="text" placeholder="Buscar por nombre, marca o EAN…" oninput="render()">
  <select id="sort" onchange="render()">
    <option value="name">Nombre A-Z</option>
    <option value="price_asc">Menor precio</option>
    <option value="price_desc">Mayor precio</option>
    <option value="stock">Con stock primero</option>
  </select>
  <select id="stockf" onchange="render()">
    <option value="all">Stock: todos</option>
    <option value="1">Solo con stock</option>
    <option value="0">Solo sin stock</option>
  </select>
  <div class="chips" id="chips"></div>
  <div class="count" id="count"></div>
</div>

<div class="grid" id="grid"></div>
<div class="foot">Fuente: API pública tyna.estudiorocha.ar/producto · Precios en ARS (lista mayorista) · Las imágenes se cargan desde tyna.com.ar</div>
</div>

<script>
const DATA = __DATA__;
const BRANDS = __BRANDS__;
const FALLBACK = "__FALLBACK__";
const fmt = n => "$" + n.toLocaleString("es-AR", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const activeBrands = new Set();
const chipsEl = document.getElementById("chips");
BRANDS.forEach(([b, n]) => {
  const c = document.createElement("span");
  c.className = "chip"; c.textContent = `${b} (${n})`;
  c.onclick = () => { activeBrands.has(b) ? activeBrands.delete(b) : activeBrands.add(b); c.classList.toggle("off"); render(); };
  chipsEl.appendChild(c);
});
let visible = [];
function esc(s){return (s||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/"/g,"&quot;")}
function render(){
  const q = document.getElementById("q").value.trim().toLowerCase();
  const sort = document.getElementById("sort").value;
  const sf = document.getElementById("stockf").value;
  visible = DATA.filter(it => {
    if (sf !== "all" && String(it[6]) !== sf) return false;
    if (activeBrands.size && !activeBrands.has(it[1])) return false;
    if (q && !(it[0].toLowerCase().includes(q) || it[1].toLowerCase().includes(q) || it[8].includes(q))) return false;
    return true;
  });
  if (sort === "price_asc") visible.sort((a,b)=>a[2]-b[2]);
  else if (sort === "price_desc") visible.sort((a,b)=>b[2]-a[2]);
  else if (sort === "stock") visible.sort((a,b)=>b[6]-a[6] || a[0].localeCompare(b[0],"es"));
  else visible.sort((a,b)=>a[0].localeCompare(b[0],"es"));
  document.getElementById("count").textContent = `${visible.length.toLocaleString()} de ${DATA.length.toLocaleString()} productos`;
  const grid = document.getElementById("grid");
  const slice = visible.slice(0, 600);
  grid.innerHTML = slice.map(it => {
    const [nm, marca, price, pprice, hp, pu, stock, uom, ean, img, link] = it;
    const badges = [
      stock ? '<span class="b b-stock">Con stock</span>' : '<span class="b b-nostock">Sin stock</span>',
      hp ? `<span class="b b-promo">${pu>1 ? `Promo x${pu}` : "Promo"}</span>` : "",
      uom ? `<span class="b b-uom">${esc(uom)}</span>` : "",
    ].join("");
    return `<div class="card">
      <div class="imgbox"><img loading="lazy" src="${esc(img)||FALLBACK}" onerror="this.src='${FALLBACK}'"></div>
      <div class="nm" title="${esc(nm)}">${esc(nm)}</div>
      <div class="meta"><span>${esc(marca)}</span><span class="ean">EAN ${esc(ean)}</span></div>
      <div class="price">${fmt(price)}${pprice?` <small>→ ${fmt(pprice)} c/u</small>`:""}</div>
      <div class="badges">${badges}</div>
      ${link?`<a class="link" href="${esc(link)}" target="_blank" rel="noopener">Ver en tyna.com.ar ↗</a>`:""}
    </div>`;
  }).join("") + (visible.length > 600 ? `<div style="grid-column:1/-1;text-align:center;color:var(--muted);font-size:12px;padding:20px">Mostrando 600 de ${visible.length.toLocaleString()} — afiná la búsqueda para ver el resto</div>` : "");
}
render();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
