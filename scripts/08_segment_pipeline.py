"""Segment EIA pipeline lines into buffered corridor chunks (the project's
unit of analysis) and load the result into PostGIS.

Reads data/raw/eia_pipelines.parquet, chops each line into regular chunks via
linear referencing (shapely.ops.substring), buffers each chunk, and loads the
result into the sac_pipeline_risk PostGIS database as table pipeline_chunks.

See spec/analysis_outline.md Phase 2 and spec/suggested_queries.sql §4 for
full context. CHUNK_LENGTH_M and BUFFER_M are starting defaults from
planning, not a final tuning decision — do not change them here.
"""

import math
import subprocess
from pathlib import Path

import geopandas as gpd
from shapely.ops import substring

CHUNK_LENGTH_M = 250
BUFFER_M = 250

TARGET_CRS = "EPSG:3310"  # NAD83 / California Albers

REPO_ROOT = Path(__file__).resolve().parents[1]
INPUT_PATH = REPO_ROOT / "data" / "raw" / "eia_pipelines.parquet"
OUTPUT_PATH = REPO_ROOT / "data" / "raw" / "pipeline_chunks.parquet"

PG_CONN = "PG:host=localhost user=gis password=gis dbname=sac_pipeline_risk"
PG_TABLE = "pipeline_chunks"


def segment_pipelines(pipelines: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    chunks = []
    for _, row in pipelines.iterrows():
        line = row.geometry
        length = line.length
        n_chunks = max(1, math.ceil(length / CHUNK_LENGTH_M))
        for i in range(n_chunks):
            start = i * CHUNK_LENGTH_M
            end = min(start + CHUNK_LENGTH_M, length)
            chunk_line = substring(line, start, end)
            chunks.append(
                {
                    "chunk_id": f"{row['objectid']}_{i}",
                    "geometry": chunk_line.buffer(BUFFER_M),
                    **row.drop("geometry").to_dict(),
                }
            )
    return gpd.GeoDataFrame(chunks, crs=pipelines.crs)


def load_to_postgis(path: Path) -> None:
    cmd = [
        "ogr2ogr",
        "-f",
        "PostgreSQL",
        PG_CONN,
        str(path),
        "-nln",
        PG_TABLE,
        "-t_srs",
        TARGET_CRS,
        "-overwrite",
    ]
    subprocess.run(cmd, check=True)


def main() -> None:
    pipelines = gpd.read_parquet(INPUT_PATH)
    assert pipelines.crs is not None and pipelines.crs.to_epsg() == 3310, (
        f"Expected EPSG:3310 on load, got {pipelines.crs}"
    )
    print(f"Loaded {len(pipelines)} source segments, CRS {pipelines.crs}")

    total_length_km = pipelines.geometry.length.sum() / 1000
    print(f"Total pipeline length: {total_length_km:.1f} km")

    chunks = segment_pipelines(pipelines)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    chunks.to_parquet(OUTPUT_PATH)
    print(f"Segmented into {len(chunks)} chunks")
    print(f"Saved to: {OUTPUT_PATH}")

    load_to_postgis(OUTPUT_PATH)
    print(f"Loaded into PostGIS table: {PG_TABLE}")


if __name__ == "__main__":
    main()
