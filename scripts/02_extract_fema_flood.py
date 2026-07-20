"""Fetch FEMA NFHL flood hazard zone polygons for the Sacramento bbox,
clip, reproject, and save as GeoPackage.

Source: https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28
(NOT the /gis/nfhl/rest/... path, which 404s)
See spec/data_sources.md (factor 2) and spec/suggested_queries.sql (section 3)
for full source context.

Full-payload single requests intermittently return HTTP 500 on more than
~750-1000 complex polygons, so this paginates in chunks of 250 from the
start and recursively halves-and-retries any chunk that still 500s.
Returned geometries are whole unclipped multiparts, not envelope-clipped,
so they're clipped to the bbox locally after fetching.
"""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import requests

BASE_URL = (
    "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query"
)

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax)
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers
SOURCE_CRS = "EPSG:4269"  # NAD83, native CRS of NFHL data

CHUNK_SIZE = 250
REQUIRED_FIELDS = ("SFHA_TF", "FLD_ZONE")

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "fema_flood_zones.gpkg"
CACHE_PATH = Path.home() / "fema_sacramento_check" / "flood_hazard_zones_sacramento.gpkg"


def fetch_chunk(bbox: tuple[float, float, float, float], offset: int, count: int) -> list[dict]:
    """Fetch one page of features. On HTTP 500, halve the chunk and retry
    recursively rather than failing outright."""
    xmin, ymin, xmax, ymax = bbox
    params = {
        "geometry": f"{xmin},{ymin},{xmax},{ymax}",
        "geometryType": "esriGeometryEnvelope",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "*",
        "f": "geojson",
        "resultOffset": offset,
        "resultRecordCount": count,
    }
    response = requests.get(BASE_URL, params=params, timeout=120)

    if response.status_code == 500 and count > 1:
        half = count // 2
        first = fetch_chunk(bbox, offset, half)
        second = fetch_chunk(bbox, offset + half, count - half)
        return first + second

    response.raise_for_status()
    payload = response.json()
    if "error" in payload:
        raise RuntimeError(f"FEMA NFHL server returned an error: {payload['error']}")
    return payload.get("features", [])


def fetch_all(bbox: tuple[float, float, float, float]) -> list[dict]:
    features: list[dict] = []
    offset = 0
    while True:
        page = fetch_chunk(bbox, offset, CHUNK_SIZE)
        features.extend(page)
        if len(page) < CHUNK_SIZE:
            break
        offset += CHUNK_SIZE
    return features


def load_from_cache() -> gpd.GeoDataFrame | None:
    if not CACHE_PATH.exists():
        return None

    try:
        gdf = gpd.read_file(CACHE_PATH)
    except Exception:
        return None

    if len(gdf) == 0:
        return None
    if gdf.crs is None:
        return None
    if not all(field in gdf.columns for field in REQUIRED_FIELDS):
        return None
    if gdf["SFHA_TF"].dropna().empty or gdf["FLD_ZONE"].dropna().empty:
        return None

    return gdf


def main() -> None:
    cached = load_from_cache()

    if cached is not None:
        print(f"Using verified cache: {CACHE_PATH}")
        gdf = cached  # CRS comes from the GPKG file itself, already verified non-null
        used_cache = True
    else:
        print("Cache missing or failed verification — fetching live from FEMA NFHL")
        features = fetch_all(BBOX)
        gdf = gpd.GeoDataFrame.from_features(features, crs=SOURCE_CRS)
        used_cache = False

    # Returned/cached geometries are whole unclipped multiparts — clip to bbox locally.
    xmin, ymin, xmax, ymax = BBOX
    bbox_geom = gpd.GeoSeries.from_wkt(
        [f"POLYGON(({xmin} {ymin}, {xmax} {ymin}, {xmax} {ymax}, {xmin} {ymax}, {xmin} {ymin}))"],
        crs="EPSG:4326",
    ).to_crs(gdf.crs)
    gdf = gpd.clip(gdf, bbox_geom)

    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(OUTPUT_PATH, driver="GPKG")

    print(f"Source: {'cache' if used_cache else 'live fetch'}")
    print(f"Fetched {len(gdf)} flood hazard zone polygons")
    if "SFHA_TF" in gdf.columns:
        print(gdf["SFHA_TF"].value_counts().to_string())
    print(f"CRS: {gdf.crs}")
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
