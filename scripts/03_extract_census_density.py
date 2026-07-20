"""Fetch Census block-group population density for the Sacramento bbox,
reproject, and save as GeoParquet.

Combines ACS5 B01003 (Total Population) from api.census.gov with matching-
vintage TIGER/Line block-group geometries, joined on GEOID, to compute
pop_density_sqkm = population / (ALAND sq meters / 1,000,000).

See spec/data_sources.md (factor 3) and spec/suggested_queries.sql (section 3)
for full source context.
"""

from __future__ import annotations

import io
import os
import tempfile
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import requests
from shapely.geometry import box

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax) -- crosses into Yolo County
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)
STATE_FIPS = "06"
COUNTY_FIPS = ("067", "113")  # Sacramento, Yolo

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers
CANDIDATE_ACS_YEARS = (2025, 2024)  # newest first; fall back if not yet published

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "census_block_groups.parquet"
CACHE_PATH = (
    Path.home()
    / "census_density_sacramento_check"
    / "sacramento_bbox_blockgroups_pop_density_2024.parquet"
)


def load_verified_cache(path: Path) -> gpd.GeoDataFrame | None:
    """Return the cached GeoDataFrame if it passes basic sanity checks, else None."""
    if not path.exists():
        return None
    try:
        gdf = gpd.read_parquet(path)
    except Exception:
        return None

    if len(gdf) == 0:
        return None
    if gdf.crs is None:
        return None
    if "pop_density_sqkm" not in gdf.columns or "population" not in gdf.columns:
        return None
    if (gdf["population"].isna() | (gdf["population"] <= 0)).any():
        return None

    return gdf


def fetch_acs_population(year: int, api_key: str) -> pd.DataFrame:
    """Fetch B01003 total population by block group for both target counties."""
    frames = []
    for county in COUNTY_FIPS:
        url = f"https://api.census.gov/data/{year}/acs/acs5"
        params = {
            "get": "B01003_001E",
            "for": "block group:*",
            "in": f"state:{STATE_FIPS}+county:{county}",
            "key": api_key,
        }
        response = requests.get(url, params=params, timeout=60)
        if response.status_code != 200:
            raise RuntimeError(
                f"ACS5 {year} request failed for county {county}: "
                f"HTTP {response.status_code}"
            )
        # A missing/invalid key returns HTTP 200 with an HTML "Missing Key" body,
        # not an error status -- the body must be checked, not just the status code.
        try:
            rows = response.json()
        except ValueError:
            raise RuntimeError(
                f"ACS5 {year} request for county {county} did not return JSON "
                f"(likely a bad API key or an unpublished vintage). "
                f"Body starts with: {response.text[:200]!r}"
            )

        header, *data = rows
        frame = pd.DataFrame(data, columns=header)
        frames.append(frame)

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.rename(columns={"B01003_001E": "population"})
    combined["population"] = pd.to_numeric(combined["population"])
    combined["GEOID"] = (
        combined["state"] + combined["county"] + combined["tract"] + combined["block group"]
    )
    return combined[["GEOID", "population"]]


def find_latest_acs_year(api_key: str) -> int:
    """Try candidate ACS5 vintages newest-first, return the first that's published."""
    for year in CANDIDATE_ACS_YEARS:
        url = f"https://api.census.gov/data/{year}/acs/acs5"
        params = {
            "get": "B01003_001E",
            "for": "block group:*",
            "in": f"state:{STATE_FIPS}+county:{COUNTY_FIPS[0]}",
            "key": api_key,
        }
        response = requests.get(url, params=params, timeout=60)
        if response.status_code == 200:
            try:
                response.json()
            except ValueError:
                continue
            return year
    raise RuntimeError(
        f"None of the candidate ACS5 vintages {CANDIDATE_ACS_YEARS} are available."
    )


def fetch_tiger_block_groups(year: int) -> gpd.GeoDataFrame:
    """Download the statewide CA TIGER/Line block-group ZIP and filter to target counties."""
    url = f"https://www2.census.gov/geo/tiger/TIGER{year}/BG/tl_{year}_06_bg.zip"
    response = requests.get(url, timeout=180)
    response.raise_for_status()

    with tempfile.TemporaryDirectory() as tmp_dir:
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            zf.extractall(tmp_dir)
        shp_path = next(Path(tmp_dir).glob("*.shp"))
        gdf = gpd.read_file(shp_path)

    gdf = gdf[gdf["STATEFP"] == STATE_FIPS]
    gdf = gdf[gdf["COUNTYFP"].isin(COUNTY_FIPS)]
    return gdf[["GEOID", "STATEFP", "COUNTYFP", "TRACTCE", "BLKGRPCE", "ALAND", "AWATER", "geometry"]]


def build_block_groups(year: int, api_key: str) -> gpd.GeoDataFrame:
    population = fetch_acs_population(year, api_key)
    geometries = fetch_tiger_block_groups(year)

    gdf = geometries.merge(population, on="GEOID", how="inner")
    gdf["aland_sqkm"] = gdf["ALAND"] / 1_000_000
    gdf["pop_density_sqkm"] = gdf["population"] / gdf["aland_sqkm"]

    bbox_poly = box(*BBOX)
    gdf = gdf[gdf.geometry.intersects(bbox_poly)].reset_index(drop=True)

    return gdf


def main() -> None:
    gdf = load_verified_cache(CACHE_PATH)
    source_note = f"reused verified cache at {CACHE_PATH}"

    if gdf is None:
        api_key = os.environ.get("CENSUS_API_KEY")
        if not api_key:
            raise RuntimeError(
                "CENSUS_API_KEY not set in the environment. "
                "It should be exported in ~/.zshrc -- run `source ~/.zshrc` "
                "or otherwise ensure it's exported before running this script."
            )
        year = find_latest_acs_year(api_key)
        gdf = build_block_groups(year, api_key)
        source_note = f"live-fetched ACS5/TIGER vintage {year}"

    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(OUTPUT_PATH)

    sac_count = (gdf["COUNTYFP"] == "067").sum()
    yolo_count = (gdf["COUNTYFP"] == "113").sum()

    print(f"Source: {source_note}")
    print(f"Block groups: {len(gdf)} (Sacramento: {sac_count}, Yolo: {yolo_count})")
    print(f"CRS: {gdf.crs}")
    print(
        f"pop_density_sqkm range: {gdf['pop_density_sqkm'].min():.1f} - "
        f"{gdf['pop_density_sqkm'].max():.1f}"
    )
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
