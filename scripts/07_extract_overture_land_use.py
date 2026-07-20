"""Extract Overture land_use polygons for the Sacramento bbox via a live
DuckDB query, reproject, and save as GeoParquet.

Consequence-severity weighting input (factor 5 support) — see
spec/data_sources.md ("Overture land_use") and spec/suggested_queries.sql
(section 2) for full source context.

No durable cache exists for this dataset's original go/no-go check, so
unlike the buildings extraction this script always queries live rather than
checking a cached parquet first.
"""

import json
import urllib.request
from pathlib import Path

import duckdb
import geopandas as gpd

RELEASES_URL = "https://labs.overturemaps.org/data/releases.json"

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax)
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "overture_land_use.parquet"


def get_current_release() -> str:
    with urllib.request.urlopen(RELEASES_URL, timeout=30) as response:
        payload = json.load(response)
    return payload["latest"]


def fetch_land_use(release: str, bbox: tuple[float, float, float, float]) -> gpd.GeoDataFrame:
    xmin, ymin, xmax, ymax = bbox
    con = duckdb.connect()
    con.execute("LOAD spatial;")
    con.execute("LOAD httpfs;")
    con.execute("SET s3_region = 'us-west-2';")

    # Four-condition true-containment bbox filter — a two-condition BETWEEN
    # filter is a corner-check, not an overlap-check, and silently drops
    # polygons whose bbox crosses the boundary.
    query = f"""
        SELECT
            id,
            names.primary AS name,
            class,
            subtype,
            ST_AsWKB(geometry) AS geometry
        FROM read_parquet(
            's3://overturemaps-us-west-2/release/{release}/theme=base/type=land_use/*',
            hive_partitioning=true
        )
        WHERE bbox.xmin > {xmin} AND bbox.xmax < {xmax}
          AND bbox.ymin > {ymin} AND bbox.ymax < {ymax}
    """
    df = con.execute(query).fetch_df()
    con.close()

    geometry = gpd.GeoSeries.from_wkb(df["geometry"].apply(lambda g: bytes(g)))
    gdf = gpd.GeoDataFrame(df.drop(columns=["geometry"]), geometry=geometry, crs="EPSG:4326")
    return gdf


def main() -> None:
    release = get_current_release()

    gdf = fetch_land_use(release, BBOX)
    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(OUTPUT_PATH)

    pair_counts = gdf.groupby(["subtype", "class"]).size().sort_values(ascending=False)

    print(f"Overture release: {release}")
    print(f"Fetched {len(gdf)} land_use polygons")
    print(f"Distinct subtype/class pairs: {pair_counts.shape[0]}")
    print("Top 5 subtype/class pairs:")
    print(pair_counts.head(5))
    print(f"CRS: {gdf.crs}")
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
