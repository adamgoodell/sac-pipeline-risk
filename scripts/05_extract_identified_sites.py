"""Fetch CDE public schools + CHHS licensed health facility locations for the
Sacramento bbox, geocode, and save as a single combined GeoParquet.

Schools: data.ca.gov "California Public Schools 2025-26" dataset (ArcGIS
FeatureServer behind gis.data.ca.gov) — the proven path per the original
go/no-go check; cde.ca.gov/ds/si/ds/pubschls.asp was not used. Filtered to
Status = 'Active'. Private schools are out of scope (CDE's private-school
directory is CAPTCHA-blocked) — this is a floor on school count, not a
ceiling.

Health facilities: CHHS "Licensed and Certified Health Care Facilities"
dataset (ArcGIS FeatureServer behind the CDPH-owned Hub site at
gis.data.chhs.ca.gov). Filtered to FAC_TYPE_CODE in the hospital set
(GACH, APH) or the nursing/residential-care set (SNF, ICFDDH, ICFDDN, CLHF).

Raw Overture theme=places is not used for either category — confirmed
unreliable (hospitals 10.5x inflated vs. CHHS, schools 2.2x inflated vs. CDE
with duplicates). See spec/data_sources.md ("Known data caveats") and
spec/suggested_queries.sql (section 3) for full source context.
"""

from pathlib import Path
from typing import Optional

import geopandas as gpd
import pandas as pd
import requests

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax)
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "identified_sites.parquet"

CACHE_DIR = Path.home() / "pp4_identified_sites_check"
CACHE_SCHOOLS = CACHE_DIR / "ca_public_schools_sacramento_bbox.csv"
CACHE_HEALTH = CACHE_DIR / "ca_health_facilities_sacramento_bbox.csv"

# data.ca.gov "California Public Schools 2025-26" (CDEGIS), ArcGIS
# FeatureServer backing gis.data.ca.gov/datasets/CDEGIS::california-public-schools-2025-26
SCHOOLS_URL = (
    "https://services3.arcgis.com/fdvHcZVgB2QSRNkL/arcgis/rest/services/"
    "SchoolSites2526/FeatureServer/0/query"
)

# CHHS "Licensed and Certified Health Care Facilities", ArcGIS FeatureServer
# resolved from the Hub web map at
# gis.data.chhs.ca.gov/maps/CDPHDATA::licensed-and-certified-health-care-facilities-1
HEALTH_URL = (
    "https://services5.arcgis.com/FlidZxdI0LGC9vAw/arcgis/rest/services/"
    "CDPH_LC_Facilities_Data/FeatureServer/0/query"
)

HOSPITAL_CODES = ("GACH", "APH")
NURSING_CODES = ("SNF", "ICFDDH", "ICFDDN", "CLHF")
HEALTH_CODES = HOSPITAL_CODES + NURSING_CODES


def query_feature_server(url: str, where: str, out_fields: str) -> list[dict]:
    xmin, ymin, xmax, ymax = BBOX
    params = {
        "where": where,
        "geometry": f"{xmin},{ymin},{xmax},{ymax}",
        "geometryType": "esriGeometryEnvelope",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": out_fields,
        "f": "json",
        "returnGeometry": "false",
    }
    response = requests.get(url, params=params, timeout=60)
    response.raise_for_status()
    payload = response.json()
    if "error" in payload:
        raise RuntimeError(f"FeatureServer returned an error: {payload['error']}")
    return [f["attributes"] for f in payload["features"]]


def fetch_schools_live() -> pd.DataFrame:
    records = query_feature_server(
        SCHOOLS_URL,
        where="Status='Active'",
        out_fields="SchoolName,CountyName,Status,Latitude,Longitude",
    )
    df = pd.DataFrame.from_records(records)
    return df.rename(
        columns={"SchoolName": "site_name", "Latitude": "Latitude", "Longitude": "Longitude"}
    )


def fetch_health_facilities_live() -> pd.DataFrame:
    where = "FAC_TYPE_CODE IN (" + ",".join(f"'{c}'" for c in HEALTH_CODES) + ")"
    records = query_feature_server(
        HEALTH_URL,
        where=where,
        out_fields="FACNAME,FAC_TYPE_CODE,LATITUDE,LONGITUDE",
    )
    df = pd.DataFrame.from_records(records)
    return df.rename(columns={"FACNAME": "site_name"})


def load_cached_schools() -> Optional[pd.DataFrame]:
    if not CACHE_SCHOOLS.exists():
        return None
    df = pd.read_csv(CACHE_SCHOOLS)
    required = {"School Name", "Status", "Latitude", "Longitude"}
    if not required.issubset(df.columns):
        return None
    df = df[df["Status"] == "Active"].copy()
    if df.empty or df["Latitude"].isna().all() or df["Longitude"].isna().all():
        return None
    return df.rename(columns={"School Name": "site_name"})[["site_name", "Latitude", "Longitude"]]


def load_cached_health() -> Optional[pd.DataFrame]:
    if not CACHE_HEALTH.exists():
        return None
    df = pd.read_csv(CACHE_HEALTH)
    required = {"FACNAME", "FAC_TYPE_CODE", "LATITUDE", "LONGITUDE"}
    if not required.issubset(df.columns):
        return None
    df = df[df["FAC_TYPE_CODE"].isin(HEALTH_CODES)].copy()
    if df.empty or df["LATITUDE"].isna().all() or df["LONGITUDE"].isna().all():
        return None
    return df.rename(columns={"FACNAME": "site_name"})[
        ["site_name", "FAC_TYPE_CODE", "LATITUDE", "LONGITUDE"]
    ]


def get_schools() -> tuple[pd.DataFrame, bool]:
    cached = load_cached_schools()
    if cached is not None:
        return cached, True
    df = fetch_schools_live()
    return df[["site_name", "Latitude", "Longitude"]], False


def get_health_facilities() -> tuple[pd.DataFrame, bool]:
    cached = load_cached_health()
    if cached is not None:
        return cached, True
    df = fetch_health_facilities_live()
    return df[["site_name", "FAC_TYPE_CODE", "LATITUDE", "LONGITUDE"]], False


def main() -> None:
    schools, schools_cached = get_schools()
    health, health_cached = get_health_facilities()

    schools = schools.rename(columns={"Latitude": "lat", "Longitude": "lon"})
    schools["site_type"] = "school"

    health = health.rename(columns={"LATITUDE": "lat", "LONGITUDE": "lon"})
    health["site_type"] = health["FAC_TYPE_CODE"].apply(
        lambda code: "hospital" if code in HOSPITAL_CODES else "nursing"
    )
    health = health.drop(columns=["FAC_TYPE_CODE"])

    combined = pd.concat(
        [schools[["site_name", "site_type", "lat", "lon"]],
         health[["site_name", "site_type", "lat", "lon"]]],
        ignore_index=True,
    )

    gdf = gpd.GeoDataFrame(
        combined,
        geometry=gpd.points_from_xy(combined["lon"], combined["lat"]),
        crs="EPSG:4326",
    )
    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(OUTPUT_PATH)

    print(f"Schools: {len(schools)} (source: {'cache' if schools_cached else 'live fetch'})")
    print(
        f"Health facilities: {len(health)} "
        f"(source: {'cache' if health_cached else 'live fetch'}) "
        f"[hospital={ (health['site_type'] == 'hospital').sum() }, "
        f"nursing={ (health['site_type'] == 'nursing').sum() }]"
    )
    print(f"Total identified sites: {len(gdf)}")
    print(f"CRS: {gdf.crs}")
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
