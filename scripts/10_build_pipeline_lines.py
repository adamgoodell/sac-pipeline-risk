"""Build the unbuffered per-chunk centerline geometry for the web map.

08_segment_pipeline.py computes each chunk's centerline (via
shapely.ops.substring) but only saves the buffered polygon, since the
buffered polygon is the unit of analysis for every spatial join. Rendering
that buffer polygon directly on the map caused a visual problem: at 250m
chunk length and a 250m buffer radius, neighboring chunks' buffers overlap
by roughly 50%, so MapLibre draws overlapping fills as visible seams that
read as overlapping blobs rather than a corridor.

This script re-derives the same centerline geometry (identical segmentation
logic and chunk_id scheme as 08_segment_pipeline.py, so chunk_id values
match exactly) and joins it against the already-scored buffer polygons by
chunk_id, producing a LineString-per-chunk GeoJSON for the map to render
instead. The buffer polygons remain the analysis unit; only the rendered
geometry changes.
"""

import math
from pathlib import Path

import geopandas as gpd
from shapely.ops import substring

CHUNK_LENGTH_M = 250

REPO_ROOT = Path(__file__).resolve().parents[1]
EIA_PATH = REPO_ROOT / "data" / "raw" / "eia_pipelines.parquet"
SCORED_PATH = REPO_ROOT / "data" / "processed" / "pipeline_chunks_scored.geojson"
OUTPUT_PATH = REPO_ROOT / "data" / "processed" / "pipeline_chunks_lines.geojson"


def segment_centerlines(pipelines: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    chunks = []
    for _, row in pipelines.iterrows():
        line = row.geometry
        length = line.length
        n_chunks = max(1, math.ceil(length / CHUNK_LENGTH_M))
        for i in range(n_chunks):
            start = i * CHUNK_LENGTH_M
            end = min(start + CHUNK_LENGTH_M, length)
            chunks.append(
                {
                    "chunk_id": f"{row['objectid']}_{i}",
                    "geometry": substring(line, start, end),
                }
            )
    return gpd.GeoDataFrame(chunks, crs=pipelines.crs)


def main() -> None:
    pipelines = gpd.read_parquet(EIA_PATH)
    centerlines = segment_centerlines(pipelines)
    print(f"Rebuilt {len(centerlines)} chunk centerlines")

    scored = gpd.read_file(SCORED_PATH)
    scored_attrs = scored.drop(columns="geometry")

    lines = centerlines.merge(scored_attrs, on="chunk_id", how="inner")
    assert len(lines) == len(scored), (
        f"chunk_id join dropped rows: {len(lines)} of {len(scored)} matched"
    )
    lines = gpd.GeoDataFrame(lines, geometry="geometry", crs=centerlines.crs)

    lines_wgs84 = lines.to_crs("EPSG:4326")
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines_wgs84.to_file(OUTPUT_PATH, driver="GeoJSON")
    print(f"Saved {len(lines_wgs84)} scored chunk centerlines to: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
