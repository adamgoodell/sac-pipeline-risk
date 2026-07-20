"""Extract Overture building footprints for the Sacramento bbox, reproject,
and save as GeoParquet.

Source: s3://overturemaps-us-west-2/release/<release>/theme=buildings/type=building
See spec/data_sources.md ("Supporting data", "Overture release") and
spec/suggested_queries.sql (section 1) for full source context.

Uses the four-condition (true containment) bbox filter, not a two-condition
BETWEEN filter — the latter is a corner-check, not an overlap-check, and
silently drops polygons whose bbox crosses the boundary.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd
import requests
import shapely.wkb

RELEASES_URL = "https://labs.overturemaps.org/data/releases.json"
# Documented fallback only, used solely if the live releases.json check
# itself fails — never trusted as the actual release to query.
FALLBACK_RELEASE = "2026-06-17.0"

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax)
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "overture_buildings.parquet"

CACHE_PATH = Path.home() / "overture_buildings_sacramento_check" / "sacramento_buildings.parquet"
# Practical validation bounds for the cache file, since it carries no field
# or filename indicating which Overture release it was queried against.
EXPECTED_ROW_COUNT = 256_893
ROW_COUNT_TOLERANCE = 0.15  # +/- 15%
EXPECTED_HEIGHT_RATE = 0.873
EXPECTED_NUM_FLOORS_RATE = 0.0037
RATE_TOLERANCE = 0.15  # +/- 15% relative, for height
NUM_FLOORS_ABS_TOLERANCE = 0.005  # +/- 0.5 percentage points, since the rate is tiny

QUERY_TEMPLATE = """
    SELECT
        id,
        names.primary AS name,
        class,
        subtype,
        height,
        num_floors,
        ST_AsWKB(geometry) AS geometry
    FROM read_parquet(
        's3://overturemaps-us-west-2/release/{release}/theme=buildings/type=building/*',
        hive_partitioning=true
    )
    WHERE bbox.xmin > {xmin} AND bbox.xmax < {xmax}
      AND bbox.ymin > {ymin} AND bbox.ymax < {ymax}
"""


def get_current_release() -> str:
    try:
        response = requests.get(RELEASES_URL, timeout=30)
        response.raise_for_status()
        release = response.json()["latest"]
        print(f"Current Overture release (from releases.json): {release}")
        return release
    except Exception as exc:
        print(f"WARNING: failed to fetch {RELEASES_URL} ({exc}); falling back to {FALLBACK_RELEASE}")
        return FALLBACK_RELEASE


def wkb_column_to_geoseries(wkb_col: pd.Series, crs: str) -> gpd.GeoSeries:
    geometries = [shapely.wkb.loads(bytes(g)) for g in wkb_col]
    return gpd.GeoSeries(geometries, crs=crs)


def df_to_gdf(df: pd.DataFrame, crs: str = "EPSG:4326") -> gpd.GeoDataFrame:
    gdf = gpd.GeoDataFrame(
        df.drop(columns=["geometry"]),
        geometry=wkb_column_to_geoseries(df["geometry"], crs),
        crs=crs,
    )
    return gdf


def load_and_validate_cache() -> gpd.GeoDataFrame | None:
    if not CACHE_PATH.exists():
        print(f"No cache file at {CACHE_PATH}; will query live.")
        return None

    con = duckdb.connect()
    df = con.execute(f"SELECT * FROM read_parquet('{CACHE_PATH}')").fetchdf()

    row_count = len(df)
    row_count_ok = (
        abs(row_count - EXPECTED_ROW_COUNT) / EXPECTED_ROW_COUNT <= ROW_COUNT_TOLERANCE
    )

    required_cols = {"height", "subtype", "class"}
    missing_cols = required_cols - set(df.columns)

    height_rate = df["height"].notna().mean() if "height" in df.columns else 0.0
    floors_rate = df["num_floors"].notna().mean() if "num_floors" in df.columns else 0.0
    height_ok = (
        abs(height_rate - EXPECTED_HEIGHT_RATE) / EXPECTED_HEIGHT_RATE <= RATE_TOLERANCE
    )
    floors_ok = abs(floors_rate - EXPECTED_NUM_FLOORS_RATE) <= NUM_FLOORS_ABS_TOLERANCE

    print(f"Cache check: {CACHE_PATH}")
    print(f"  row count: {row_count} (expected ~{EXPECTED_ROW_COUNT}, ok={row_count_ok})")
    print(f"  missing columns: {missing_cols or 'none'}")
    print(f"  height populated: {height_rate:.1%} (expected ~{EXPECTED_HEIGHT_RATE:.1%}, ok={height_ok})")
    print(f"  num_floors populated: {floors_rate:.2%} (expected ~{EXPECTED_NUM_FLOORS_RATE:.2%}, ok={floors_ok})")

    if missing_cols or not (row_count_ok and height_ok and floors_ok):
        print("Cache failed practical validation; querying live instead.")
        return None

    print(
        "Cache passed practical validation and will be used. NOTE: this file's "
        "exact Overture release provenance could not be confirmed — it carries "
        "no release field or filename marker."
    )
    return df_to_gdf(df, crs="EPSG:4326")


def query_live(release: str) -> gpd.GeoDataFrame:
    xmin, ymin, xmax, ymax = BBOX
    query = QUERY_TEMPLATE.format(release=release, xmin=xmin, xmax=xmax, ymin=ymin, ymax=ymax)

    con = duckdb.connect()
    con.execute("LOAD spatial;")
    con.execute("LOAD httpfs;")
    con.execute("SET s3_region='us-west-2';")

    print(f"Querying live Overture release {release} for the Sacramento bbox...")
    df = con.execute(query).fetchdf()
    return df_to_gdf(df, crs="EPSG:4326")


def main() -> None:
    release = get_current_release()

    gdf = load_and_validate_cache()
    used_cache = gdf is not None
    if gdf is None:
        gdf = query_live(release)

    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(OUTPUT_PATH)

    height_rate = gdf["height"].notna().mean()
    floors_rate = gdf["num_floors"].notna().mean()

    print(f"Source: {'cached file (provenance unconfirmed)' if used_cache else f'live query, release {release}'}")
    print(f"Rows: {len(gdf)}")
    print(f"CRS: {gdf.crs}")
    print(f"height populated: {height_rate:.1%}")
    print(f"num_floors populated: {floors_rate:.2%}")
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
