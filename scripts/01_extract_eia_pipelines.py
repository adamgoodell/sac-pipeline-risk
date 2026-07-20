"""Fetch EIA Natural Gas Interstate & Intrastate Pipeline segments for the
Sacramento bbox from the DOT feature server, reproject, and save as GeoParquet.

Source: https://geo.dot.gov/server/rest/services/Hosted/Natural_Gas_Pipelines_US_EIA/FeatureServer/0
See spec/data_sources.md (factor 1) and spec/suggested_queries.sql (section 3)
for full source context.
"""

from pathlib import Path

import geopandas as gpd
import requests

BASE_URL = (
    "https://geo.dot.gov/server/rest/services/Hosted/"
    "Natural_Gas_Pipelines_US_EIA/FeatureServer/0/query"
)

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax)
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "eia_pipelines.parquet"


def fetch_pipelines(bbox: tuple[float, float, float, float]) -> dict:
    xmin, ymin, xmax, ymax = bbox
    params = {
        "geometry": f"{xmin},{ymin},{xmax},{ymax}",
        "geometryType": "esriGeometryEnvelope",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "*",
        "f": "geojson",
    }
    response = requests.get(BASE_URL, params=params, timeout=60)
    response.raise_for_status()
    payload = response.json()
    if "error" in payload:
        raise RuntimeError(f"DOT feature server returned an error: {payload['error']}")
    return payload


def main() -> None:
    geojson = fetch_pipelines(BBOX)

    gdf = gpd.GeoDataFrame.from_features(geojson["features"], crs="EPSG:4326")
    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(OUTPUT_PATH)

    print(f"Fetched {len(gdf)} pipeline segments")
    print(f"CRS: {gdf.crs}")
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
