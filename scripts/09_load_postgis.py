"""Load the 6 already-extracted Phase 1 datasets (everything except the
pipeline-chunk buffer layer, built separately) into the `sac_pipeline_risk`
PostGIS database, one table per dataset.

See spec/analysis_outline.md (Phase 2) and spec/suggested_queries.sql
(section 5) for full context. The database and PostGIS extension are
assumed to already exist — this script only connects and loads, it does
not create the database.

Uses GeoPandas + SQLAlchemy (`GeoDataFrame.to_postgis`) rather than
shelling out to ogr2ogr, so the same Python process can both load and
verify (row count, CRS) each table without a second tool in the loop.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
from sqlalchemy import create_engine, text

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

DB_HOST = "localhost"
DB_PORT = 5432
DB_USER = "gis"
DB_PASSWORD = "gis"
DB_NAME = "sac_pipeline_risk"

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_RAW = REPO_ROOT / "data" / "raw"

# (source file, target table, expected row count)
DATASETS = [
    (DATA_RAW / "overture_buildings.parquet", "buildings", 256_893),
    (DATA_RAW / "fema_flood_zones.gpkg", "flood_zones", 1_217),
    (DATA_RAW / "census_block_groups.parquet", "block_groups", 591),
    (DATA_RAW / "overture_land_use.parquet", "land_use", 8_347),
    (DATA_RAW / "phmsa_incidents.parquet", "phmsa_incidents", 91),
    (DATA_RAW / "identified_sites.parquet", "identified_sites", 248),
]


def make_engine():
    url = f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    return create_engine(url)


def verify_connectivity(engine) -> None:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT PostGIS_Version();")).scalar()
        print(f"Connected to {DB_NAME} — PostGIS_Version: {version}")


def read_source(path: Path) -> gpd.GeoDataFrame:
    if path.suffix == ".parquet":
        gdf = gpd.read_parquet(path)
    else:
        gdf = gpd.read_file(path)
    return gdf


def load_table(engine, path: Path, table: str, expected_rows: int) -> None:
    print(f"\n--- {table} ({path.name}) ---")

    gdf = read_source(path)
    source_crs = gdf.crs.to_epsg() if gdf.crs else None
    print(f"Read {len(gdf)} rows, source CRS: EPSG:{source_crs}")
    if source_crs != 3310:
        raise RuntimeError(
            f"{path.name} is not EPSG:3310 (got EPSG:{source_crs}) — expected all "
            "6 source files to already be reprojected per Phase 1."
        )

    gdf.to_postgis(table, engine, if_exists="replace", index=False)

    with engine.connect() as conn:
        row_count = conn.execute(text(f'SELECT COUNT(*) FROM "{table}";')).scalar()
        srid = conn.execute(
            text(
                "SELECT Find_SRID('public', :table, 'geometry');"
            ),
            {"table": table},
        ).scalar()

    print(f"Loaded into PostGIS table '{table}': {row_count} rows, SRID {srid}")

    if row_count != expected_rows:
        print(
            f"MISMATCH: expected {expected_rows} rows for '{table}', got {row_count}"
        )
    if srid != 3310:
        print(f"MISMATCH: expected SRID 3310 for '{table}', got {srid}")


def main() -> None:
    engine = make_engine()
    verify_connectivity(engine)

    for path, table, expected_rows in DATASETS:
        load_table(engine, path, table, expected_rows)


if __name__ == "__main__":
    main()
