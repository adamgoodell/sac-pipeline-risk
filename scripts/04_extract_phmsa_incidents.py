"""Load PHMSA Gas Transmission & Gathering incident data, filter to CA,
geocode, and save as GeoParquet.

This is a two-part pipeline, and only the second part is scriptable:

1. MANUAL, one-time: download the zip from PHMSA's flagged-files page
   (https://www.phmsa.dot.gov/data-and-statistics/pipeline/pipeline-incident-flagged-files,
   "Gas Transmission & Gathering," Form PHMSA F 7100.2) and place it at
   data/external/incident_gas_transmission_gathering_jan2010_present.zip.
   Not scriptable because phmsa.dot.gov is domain-wide 403-blocked from
   automated fetch (confirmed repeatedly against this project's sandbox
   network — every path 403s, including the homepage, not just this one).
   There is no working mirror either (checked primis.phmsa.dot.gov and
   DOT's Socrata catalog — the Socrata entry is just an href pointer back
   to the blocked page, not raw data).

2. SCRIPTED, this file: unzip, parse the .txt inside, verify it's genuinely
   the Transmission & Gathering form (not Distribution — a different PHMSA
   dataset), filter to CA, geocode, reproject, save. This part runs the
   same way every time, same as every other Phase 1 script.

See spec/data_sources.md ("PHMSA incident data" section) for the full
manual-vs-scripted breakdown and spec/suggested_queries.sql (section 3)
for the original source research.
"""

import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ZIP = (
    REPO_ROOT
    / "data"
    / "external"
    / "incident_gas_transmission_gathering_jan2010_present.zip"
)
SOURCE_TXT_NAME = "incident_gas_transmission_gathering_jan2010_present.txt"
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "phmsa_incidents.parquet"

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

# Sacramento bbox, WGS84 (xmin, ymin, xmax, ymax) — for sanity-check only,
# not used to filter the saved output.
BBOX = (-121.5601, 38.4377, -121.3627, 38.6855)
SAC_AREA_COUNTIES = {"SACRAMENTO", "YOLO", "PLACER", "SAN JOAQUIN"}


def load_source() -> pd.DataFrame:
    if not SOURCE_ZIP.exists():
        raise FileNotFoundError(
            f"PHMSA source zip not found at {SOURCE_ZIP}. "
            "This is the one manual step in the pipeline — download it from "
            "https://www.phmsa.dot.gov/data-and-statistics/pipeline/pipeline-incident-flagged-files "
            "(Gas Transmission & Gathering, Form PHMSA F 7100.2) and place it "
            f"at {SOURCE_ZIP}. phmsa.dot.gov is domain-wide 403-blocked from "
            "automated fetch, so there is no scripted fallback for this step."
        )
    with zipfile.ZipFile(SOURCE_ZIP) as zf:
        names = zf.namelist()
        if SOURCE_TXT_NAME not in names:
            raise FileNotFoundError(
                f"Expected {SOURCE_TXT_NAME!r} inside {SOURCE_ZIP}, found {names}. "
                "This zip may be the wrong PHMSA form (e.g. Distribution instead "
                "of Transmission & Gathering) — verify before proceeding."
            )
        with zf.open(SOURCE_TXT_NAME) as f:
            # Source is tab-delimited, CRLF line endings, extended-ASCII
            # (not UTF-8) — latin-1 decodes any byte without raising, which
            # is what we want here since the fields we actually use are
            # structured (dates, codes, coordinates), not free text where
            # exact character fidelity would matter.
            return pd.read_csv(f, sep="\t", encoding="latin-1", low_memory=False)


def verify_transmission_gathering_form(df: pd.DataFrame) -> None:
    # PIR_RADIUS and MOP_PSIG are absent from the Distribution form.
    # The "TRANSMISSION SYSTEM" value lives in PIPELINE_FUNCTION, not
    # SYSTEM_PART_INVOLVED (which holds equipment-location values like
    # "ONSHORE PIPELINE, INCLUDING VALVE SITES") — verified against the
    # actual source file's columns/values.
    required_cols = {"PIR_RADIUS", "MOP_PSIG", "PIPELINE_FUNCTION"}
    missing = required_cols - set(df.columns)
    if missing:
        raise ValueError(
            f"Source file is missing columns {missing} that are specific to the "
            "Transmission & Gathering form — this looks like the Distribution "
            "form instead, not Transmission & Gathering."
        )
    if not (df["PIPELINE_FUNCTION"] == "TRANSMISSION SYSTEM").any():
        raise ValueError(
            "No rows with PIPELINE_FUNCTION == 'TRANSMISSION SYSTEM' found — "
            "source file does not appear to be the Transmission & Gathering form."
        )


def sanitize_mixed_type_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce object columns with mixed types (e.g. int/str postal codes,
    a known quirk of this source file) to plain strings so pyarrow can
    infer a single type per column when writing to parquet."""
    df = df.copy()
    for col in df.select_dtypes(include="object").columns:
        types = set(type(v) for v in df[col].dropna())
        if len(types) > 1:
            df[col] = df[col].apply(lambda v: str(v) if pd.notna(v) else None)
    return df


def main() -> None:
    df = load_source()
    verify_transmission_gathering_form(df)

    # Incident location fields only — never OPERATOR_CITY_NAME /
    # OPERATOR_STATE_ABBREVIATION, which describe the operator's mailing
    # address, not the incident location.
    ca = df[df["ONSHORE_STATE_ABBREVIATION"] == "CA"].copy()
    ca = sanitize_mixed_type_columns(ca)

    # County names in the source are inconsistently cased/suffixed (e.g.
    # "SACRAMENTO" vs "Sacramento", "KERN" vs "KERN COUNTY") — normalize
    # before matching.
    county_match = (
        ca["ONSHORE_COUNTY_NAME"]
        .str.upper()
        .str.replace(r"\s*COUNTY\s*$", "", regex=True)
        .str.strip()
        .isin(SAC_AREA_COUNTIES)
    )
    xmin, ymin, xmax, ymax = BBOX
    bbox_match = (
        ca["LOCATION_LONGITUDE"].between(xmin, xmax)
        & ca["LOCATION_LATITUDE"].between(ymin, ymax)
    )

    gdf = gpd.GeoDataFrame(
        ca,
        geometry=gpd.points_from_xy(ca["LOCATION_LONGITUDE"], ca["LOCATION_LATITUDE"]),
        crs="EPSG:4326",
    )
    gdf = gdf.to_crs(TARGET_CRS)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_parquet(OUTPUT_PATH)

    print(f"Total CA incidents: {len(ca)}")
    print(f"Sacramento-area county match (ONSHORE_COUNTY_NAME): {county_match.sum()}")
    print(f"Sacramento-area bbox match (lat/lon): {bbox_match.sum()}")
    print(f"CRS: {gdf.crs}")
    print(f"Saved to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
