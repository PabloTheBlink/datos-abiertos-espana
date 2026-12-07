#!/usr/bin/env python3
"""Public validation and official-source verification for Datos Abiertos de España.

Uses only the Python standard library so anyone can verify the datasets locally:
    python3 scripts/validate.py
    python3 scripts/validate.py --check-sources
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MITECO_API = (
    "https://sedeaplicaciones.minetur.gob.es/ServiciosRESTCarburantes/"
    "PreciosCarburantes/EstacionesTerrestres/"
)
USER_AGENT = "DatosAbiertosEspana-Validator/1.0 (+https://github.com/PabloTheBlink/datos-abiertos-espana)"

SPECS = {
    "gasolineras": {
        "fields": [
            "station_id", "brand_title", "address", "postal_code",
            "municipio_name", "provincia_name", "latitude", "longitude",
            "horario", "price_gasoline_95_e5", "price_gasoline_98_e5",
            "price_diesel_a", "source_updated_at", "station_slug", "url",
        ],
        "pk": "station_id",
        "min_rows": 9000,
        "official_url_field": None,
        "official_prefix": None,
    },
    "subastas": {
        "fields": [
            "id", "organismo", "estado", "fecha_inicio", "fecha_conclusion",
            "tipo_bien_label", "descripcion_corta", "direccion", "provincia",
            "valor_subasta", "puja_minima", "deposito", "url_boe", "slug", "url",
        ],
        "pk": "id",
        "min_rows": 100,
        "official_url_field": "url_boe",
        "official_prefix": "https://subastas.boe.es/",
    },
    "subvenciones": {
        "fields": [
            "id", "numero_convocatoria", "descripcion", "fecha_recepcion",
            "organismo", "nivel1", "nivel2", "importe", "beneficiario",
            "finalidad", "fecha_inicio_solicitud", "fecha_fin_solicitud",
            "url_bdns", "slug", "url",
        ],
        "pk": "id",
        "min_rows": 100,
        "official_url_field": "url_bdns",
        "official_prefix": "https://www.infosubvenciones.es/",
    },
    "oposiciones": {
        "fields": [
            "identificador", "titulo", "fecha_publicacion", "departamento",
            "tipo_proceso", "acceso", "plazas", "cuerpo_escala", "grupo",
            "plazo_presentacion", "fecha_fin_estimada", "resumen", "url_html",
            "slug", "url",
        ],
        "pk": "identificador",
        "min_rows": 100,
        "official_url_field": "url_html",
        "official_prefix": "https://www.boe.es/",
    },
    "licitaciones": {
        "fields": [
            "expediente_id", "titulo", "organo_contratacion", "provincia",
            "presupuesto_sin_iva", "importe_total_con_iva", "fecha_limite",
            "hora_limite", "cpvs", "enlace_oficial", "slug", "url",
        ],
        "pk": "slug",
        "min_rows": 1000,
        "official_url_field": "enlace_oficial",
        "official_prefix": "https://contrataciondelestado.es/",
    },
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_dataset(slug: str, spec: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    folder = ROOT / slug
    json_path = folder / f"{slug}.json"
    csv_path = folder / f"{slug}.csv"

    if not json_path.exists():
        return {"slug": slug, "rows": 0}, [f"{slug}: missing {json_path.name}"]
    if not csv_path.exists():
        return {"slug": slug, "rows": 0}, [f"{slug}: missing {csv_path.name}"]

    rows = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or not rows:
        return {"slug": slug, "rows": 0}, [f"{slug}: JSON is empty or not a list"]

    raw_head = csv_path.read_bytes()[:3]
    if raw_head != b"\xef\xbb\xbf":
        errors.append(f"{slug}: CSV does not start with UTF-8 BOM")

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        csv_fields = list(reader.fieldnames or [])
        csv_count = sum(1 for _ in reader)

    expected_fields = spec["fields"]
    if csv_fields != expected_fields:
        errors.append(f"{slug}: CSV columns mismatch (got {csv_fields}, expected {expected_fields})")

    json_keys = list(rows[0].keys())
    if json_keys != expected_fields:
        errors.append(f"{slug}: JSON keys mismatch (got {json_keys}, expected {expected_fields})")

    if csv_count != len(rows):
        errors.append(f"{slug}: row count mismatch (CSV={csv_count}, JSON={len(rows)})")

    if len(rows) < spec["min_rows"]:
        errors.append(f"{slug}: row count {len(rows)} below minimum threshold {spec['min_rows']}")

    pk = spec["pk"]
    seen_pks = set()
    missing_pk = 0
    duplicate_pk = 0
    bad_official_urls = 0
    official_field = spec["official_url_field"]
    official_prefix = spec["official_prefix"]

    for row in rows:
        val = row.get(pk)
        if val is None or str(val).strip() == "":
            missing_pk += 1
        elif str(val) in seen_pks:
            duplicate_pk += 1
        else:
            seen_pks.add(str(val))

        if official_field and official_prefix:
            u = row.get(official_field)
            if u and not str(u).startswith(official_prefix):
                bad_official_urls += 1

    if missing_pk:
        errors.append(f"{slug}: {missing_pk} rows missing primary key '{pk}'")
    if duplicate_pk:
        errors.append(f"{slug}: {duplicate_pk} duplicate primary keys in '{pk}'")
    if bad_official_urls:
        errors.append(f"{slug}: {bad_official_urls} rows with unexpected '{official_field}' prefix")

    if slug == "gasolineras":
        valid_coords = 0
        bad_prices = 0
        for row in rows:
            lat = row.get("latitude")
            lon = row.get("longitude")
            if lat is not None and lon is not None:
                try:
                    flat, flon = float(lat), float(lon)
                    if 27.0 <= flat <= 44.5 and -19.0 <= flon <= 5.0:
                        valid_coords += 1
                except (TypeError, ValueError):
                    pass
            for pf in ("price_gasoline_95_e5", "price_gasoline_98_e5", "price_diesel_a"):
                p = row.get(pf)
                if p not in (None, ""):
                    try:
                        fp = float(p)
                        if not (0.4 <= fp <= 5.0):
                            bad_prices += 1
                    except (TypeError, ValueError):
                        bad_prices += 1
        ratio = valid_coords / len(rows)
        if ratio < 0.95:
            errors.append(f"gasolineras: only {ratio:.1%} valid Spanish WGS84 coordinates")
        if bad_prices > max(5, int(len(rows) * 0.005)):
            errors.append(f"gasolineras: {bad_prices} out-of-range fuel prices")

    meta = {
        "slug": slug,
        "rows": len(rows),
        "columns": len(expected_fields),
        "csv_sha256": sha256_file(csv_path)[:16],
        "json_sha256": sha256_file(json_path)[:16],
        "rows_data": rows,
    }
    return meta, errors


def check_miteco_live(rows: list[dict]) -> tuple[str, list[str]]:
    warnings: list[str] = []
    req = urllib.request.Request(MITECO_API, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return f"MITECO API unreachable ({exc})", []

    official_list = payload.get("ListaEESSPrecio") or []
    official_count = len(official_list)
    if official_count == 0:
        return "MITECO API returned 0 stations", []

    diff_pct = abs(len(rows) - official_count) / official_count
    official_ids = {str(item.get("IDEESS", "")).strip() for item in official_list}
    sample_ids = [str(r["station_id"]) for r in random.sample(rows, min(10, len(rows)))]
    matched = sum(1 for sid in sample_ids if sid in official_ids)

    note = f"live={official_count} vs repo={len(rows)} ({diff_pct:.1%} diff), sample IDs {matched}/{len(sample_ids)}"
    if diff_pct > 0.15:
        warnings.append(f"gasolineras: live MITECO count differs by {diff_pct:.1%} ({note})")
    if matched < 7:
        warnings.append(f"gasolineras: only {matched}/{len(sample_ids)} sampled station_ids found in live MITECO API")
    return note, warnings


def spot_check_urls(slug: str, rows: list[dict], field: str, sample_size: int = 3) -> str:
    candidates = [str(r[field]) for r in rows if r.get(field)]
    if not candidates:
        return "no URLs"
    sample = random.sample(candidates, min(sample_size, len(candidates)))
    ok = 0
    for url in sample:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status < 400:
                    ok += 1
                    continue
        except urllib.error.HTTPError as exc:
            if exc.code == 405:
                try:
                    req_get = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
                    with urllib.request.urlopen(req_get, timeout=15) as resp:
                        if resp.status < 400:
                            ok += 1
                            continue
                except Exception:
                    pass
        except Exception:
            pass
    return f"spot-check {ok}/{len(sample)} HTTP OK"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-sources", action="store_true", help="Cross-check live official APIs and sample record URLs")
    parser.add_argument("--summary-file", help="Write Markdown validation summary to this file (e.g. $GITHUB_STEP_SUMMARY)")
    args = parser.parse_args()

    all_errors: list[str] = []
    results: list[dict] = []

    for slug, spec in SPECS.items():
        meta, errs = validate_dataset(slug, spec)
        all_errors.extend(errs)
        source_note = "offline check"
        if args.check_sources and meta.get("rows_data"):
            if slug == "gasolineras":
                source_note, live_errs = check_miteco_live(meta["rows_data"])
                all_errors.extend(live_errs)
            elif spec["official_url_field"]:
                source_note = spot_check_urls(slug, meta["rows_data"], spec["official_url_field"])
        meta["source_check"] = source_note
        meta.pop("rows_data", None)
        results.append(meta)

    lines = [
        "## Dataset Validation Report",
        "",
        "| Dataset | Rows | Columns | CSV SHA-256 (16) | JSON SHA-256 (16) | Source Check |",
        "|---|---:|---:|---|---|---|",
    ]
    for r in results:
        lines.append(
            f"| `{r['slug']}` | {r['rows']:,} | {r.get('columns', 0)} | "
            f"`{r.get('csv_sha256', '-')}` | `{r.get('json_sha256', '-')}` | {r['source_check']} |"
        )

    if all_errors:
        lines.append("")
        lines.append("### Errors")
        for err in all_errors:
            lines.append(f"- {err}")
    else:
        lines.append("")
        lines.append("All schema, integrity, and checksum checks passed.")

    report = "\n".join(lines) + "\n"
    print(report)

    if args.summary_file:
        Path(args.summary_file).write_text(report, encoding="utf-8")

    return 1 if all_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
