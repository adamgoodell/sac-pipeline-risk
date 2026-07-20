# Sacramento Pipeline Rupture Consequence Risk

🗺️ **[LIVE URL PENDING: not yet deployed]**

This project scores 527 segments of Sacramento's natural gas transmission pipeline corridor by rupture *consequence* risk. That means not just where the pipeline is, but where a rupture would do the most damage. It combines flood-zone crossings, historical incident proximity, population density, and distance to schools/hospitals into a single 0–100 score per 250-meter chunk. The result renders as an interactive map.

![Screenshot showing the pipeline risk choropleth through central Sacramento](images/headline.png)

---

## The question

Along Sacramento's gas pipeline network, where does elevated rupture likelihood overlap with the highest-consequence exposure: flood-prone crossings, dense population, a history of incidents, or proximity to schools and hospitals?

---

## The data

- **EIA Natural Gas Interstate & Intrastate Pipelines.** 63 segments, 124.8 km total, inside the Sacramento bbox. Source: [DOT feature server](https://geo.dot.gov/server/rest/services/Hosted/Natural_Gas_Pipelines_US_EIA/FeatureServer/0). License: public domain (US Government Work, per EIA's stated data policy and DOT's Public Access Plan). Attribution: "Source: U.S. Energy Information Administration."
- **FEMA National Flood Hazard Layer, flood hazard zones (layer 28).** 1,217 polygons (379 in a Special Flood Hazard Area). Source: [hazards.fema.gov ArcGIS REST](https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer). License: public domain (US Government Work). Caveat: NFHL is not authoritative for legal/regulatory flood determinations.
- **Census ACS5 B01003 (Total Population) + TIGER/Line block groups, 2024 vintage.** 591 block groups (560 Sacramento County, 31 Yolo County). Source: [api.census.gov](https://api.census.gov) + TIGER/Line. License: public domain. Attribution: "This product uses the Census Bureau Data API but is not endorsed or certified by the Census Bureau."
- **PHMSA Gas Transmission & Gathering Incidents (Form F 7100.2), 2010–present.** 91 California incidents, 3 inside the Sacramento bbox. Source: [PHMSA flagged-files page](https://www.phmsa.dot.gov/data-and-statistics/pipeline/pipeline-incident-flagged-files) (manual download; see "How to reproduce"). License: public domain, strongly supported by OMB Memorandum M-25-05 §5.a.v (no PHMSA-dataset-specific label found, but the federal open-data directive DOT states it complies with is unambiguous).
- **Identified sites: CDE public schools + CHHS licensed health facilities.** 248 sites: 202 public schools, 13 hospitals, 33 nursing/residential-care facilities. Source: [data.ca.gov](https://data.ca.gov) (CDE) and [data.chhs.ca.gov](https://data.chhs.ca.gov) (CHHS). License: CDE has no formal license stated on the dataset (treated as open by CA Open Data Policy convention, not an explicit grant). CHHS uses the CHHS Open Data Portal Terms of Use; a "no promoting commercial ventures" clause is genuinely gray for a public portfolio site, a judgment call rather than a resolved question. Attribution used for CHHS: "Source: California Department of Health Care Access and Information, via CHHS Open Data Portal (data.chhs.ca.gov)."
- **Overture Maps buildings.** 256,893 footprints (release `2026-06-17.0`). Source: Overture Maps Foundation, S3 `theme=buildings/type=building`. License: ODbL v1.0. Attribution: "© OpenStreetMap contributors."
- **Overture Maps Base, land_use.** 8,347 polygons across 56 distinct subtype/class pairs (release `2026-06-17.0`). Source: Overture Maps Foundation, S3 `theme=base/type=land_use`. License: ODbL v1.0. Attribution: "© OpenStreetMap contributors."

All data is reprojected to **EPSG:3310 (NAD83 / California Albers)**, an equal-area projection. That matters directly because population density (people/km²) is one of the scored factors.

Known coverage gaps, stated directly rather than smoothed over: CDE's private-school directory is CAPTCHA-blocked, so the 202-school count is a floor, not a ceiling. The ODbL license on the two Overture extracts applies to redistributing the raw database, not to this project's composite score or map output (a "Produced Work" under ODbL §4.6). That said, the raw parquet files themselves are not committed to this repo, only the scripts that regenerate them.

---

## Methodology

Seven datasets get extracted and reprojected to EPSG:3310, then the 63 EIA pipeline segments are cut into ~250-meter chunks (`shapely.ops.substring`, linear referencing) and each chunk is buffered 250m. That buffered-chunk polygon, not a Census tract or hex grid, is the unit every factor gets joined against. That choice matters: the real question here is "where along the pipeline is risk concentrated," not "which areas of Sacramento are risky." An areal unit like a block group would have averaged away a genuinely specific finding: a public school sitting roughly 20 meters from the pipeline centerline gets diluted into a whole block group's statistics, but at chunk-buffer resolution it stays visible as its own data point.

Everything from the pipeline-chunk buffer layer onward loads into PostGIS (mirroring the course template's own pattern rather than doing every join in GeoPandas), and every spatial join (flood-zone overlap, population density, building exposure, incident distance, identified-sites distance, dominant land use) runs as SQL from `notebooks/analysis.ipynb` via SQLAlchemy. The composite-score arithmetic, normalization, and weight tuning then happen in pandas on the resulting ~527-row table, which is small enough for the "run cell, look at the result, change one line" iteration SQL isn't built for.

Four factors are min-max normalized to 0–100 and combined into two composite schemes, tried side by side rather than picked in advance: **Scheme A**, a flat equal-weight mean of all four; and **Scheme B**, `sqrt(mean(flood, incident) × mean(population, sites))`, a geometric mean of a "likelihood" group (flood-zone crossing, historical incident proximity) and a "consequence" group (population density, identified-sites proximity). The two schemes diverge specifically on chunks that are high on one group and near-zero on the other: Scheme A's flat sum still gives those a moderate score; Scheme B pulls them toward the low value, since a rupture with elevated likelihood but no one nearby to affect isn't a genuine consequence risk. **Scheme B is the final, confirmed score**, chosen because the project's own stated goal is *consequence* risk specifically, not a generic hazard map. Scheme A is kept in the exported data for reference only.

One join needed a real design decision rather than a mechanical spatial-join: **zero of the 527 chunks have a PHMSA incident inside their own 250m buffer** (the nearest incident to any chunk is 306.7m away). That's not a bug: only 91 incidents exist statewide and 3 inside the whole bbox, so a raw within-buffer count is uniformly zero and has no discriminating power. The incident factor was switched to inverse nearest-distance (closer = higher score) instead, and the literal zero-result within-buffer join was kept in the notebook as a real, reportable finding rather than deleted once it stopped being useful.

The high-level shape:

1. **Extract.** Live queries against each source's own API: DuckDB against Overture's S3 Parquet for buildings/land_use, direct ArcGIS REST queries (EIA, FEMA, CDE, CHHS), the Census API, and one manually-downloaded PHMSA zip (the only source with no scriptable automated fetch; see "How to reproduce"). No ArcGIS Pro anywhere in the pipeline.
2. **Transform.** Segment and buffer the pipeline, load everything into PostGIS, join every factor to the chunk-buffer layer via SQL, then score and normalize in pandas.
3. **Visualize.** Export the scored chunks to GeoJSON, build vector tiles with `tippecanoe`, and serve a single static `.pmtiles` file to a MapLibre GL JS map, with no tile server in between.

Land use and building footprints are supporting data, not scored factors directly: dominant land-use category per chunk feeds consequence-severity framing (a residential/school area is worse to have a rupture in than an industrial one), and building count per chunk is a raw exposure count. Both stay in the exported data but outside the composite score itself.

---

## Findings

**The highest-risk 250m stretches of pipeline are the ones where a flood-zone crossing sits within a couple hundred meters of a school, not the segments that are simply close to the most people.**

- **68 of 527 chunks (13%) have a school, hospital, or nursing/residential-care facility literally inside their 250m buffer** (`nearest_site_m == 0`). This is consistent with an earlier, separate point-distance check that found one specific public school roughly 20 meters from the pipeline centerline. At buffer resolution that same school reads as "inside the buffer," not just "nearby."
- **Zero of 527 chunks have a historical PHMSA incident within their 250m buffer.** The nearest incident to any chunk is 306.7m away. A real negative result: only 91 CA incidents exist total (3 inside the bbox), so this isn't a bug, it's what a sparse point layer against a narrow buffer actually looks like. See Methodology for how the incident factor was adjusted to still be useful.
- **One EIA segment briefly transits a CAL FIRE Fire Hazard Severity Zone "Moderate" wildfire zone for about 442 meters,** roughly 0.35% of total pipeline length. This is why wildfire hazard was investigated and then *excluded* as a scored factor, not because it went unchecked: the Sacramento bbox is about 99% "NonWildland," and one segment with a 440m clip doesn't produce a usable risk gradient across 527 chunks.

**Highest-scoring chunks:**

| Rank | Chunk ID | Composite score (Scheme B) | Why |
|---|---|---|---|
| 1 | `21078_2` | 78.2 | 100% of buffer area in an SFHA flood zone; a school sits inside the buffer |
| 2 | `21065_0` | 77.9 | 100% SFHA overlap; school inside the buffer |
| 3 | `21078_1` | 77.5 | ~98% SFHA overlap; school inside the buffer |
| 4 | `21065_1` | 77.4 | 100% SFHA overlap; school inside the buffer |
| 5 | `21065_2` | 77.4 | 100% SFHA overlap; school inside the buffer |

Every one of the top 5 chunks combines a near-total flood-zone crossing with a school inside the buffer. Population density alone doesn't produce the highest scores anywhere in the dataset; it takes the flood/school combination to reach the top of the range.

---

## Tech stack

- **Data extraction.** DuckDB, queried against Overture's S3 Parquet directly (`theme=buildings`, `theme=base/land_use`) for a bbox-pushdown query that pulls 8,347–256,893 rows without downloading the full national dataset first. Every other source is a direct `requests`/ArcGIS-REST or Census-API call in plain Python, no ArcGIS Pro anywhere in the stack, deliberately, to keep the whole pipeline scriptable.
- **Spatial database.** PostGIS (Docker, `kartoza/postgis`), all 7 datasets loaded via `ogr2ogr`/GeoPandas `to_postgis`. Chosen over an all-GeoPandas pipeline (seriously considered, since every go/no-go check during planning used GeoPandas alone) specifically to mirror the course template's own required pattern and because PostGIS's GiST index made the single heaviest join (256,893 building footprints against 527 chunk buffers) run in about 124ms.
- **Analysis.** Jupyter (`notebooks/analysis.ipynb`), SQLAlchemy for the PostGIS joins, pandas for composite scoring and weight tuning. SQL handled the transform, Python handled the iterative part, not because that split is a hard rule but because that's literally where each tool was faster to work in here.
- **Visualization.** `tippecanoe` → PMTiles → MapLibre GL JS, static hosted. Chosen over a Postgres-backed vector tile server because the entire output is 527 small, pre-aggregated features (0.55MB as a single `.pmtiles` file). Running a tile server for that would mean paying an operational cost for a problem this small doesn't have.
- **Hosting.** GitHub Pages, static files only.

Total monthly cost: **$0**. Total servers running in production: **0**. (A local PostGIS Docker container was used to build the analysis, but nothing runs server-side once the map is deployed; the live site is a static HTML page and a single `.pmtiles` file. Reasonably confident this holds given the current stack; flagging rather than asserting outright since deployment itself hasn't happened yet.)

The stack optimizes for "fully scriptable and reproducible from source data to map," not for the tool an actual GIS role would use day to day. ArcGIS Pro was deliberately not used anywhere, even though that's plausibly the primary tool at the target job, in favor of keeping every step runnable from a script. The corridor-chunk unit of analysis (see Methodology) was chosen over a coarser areal unit (block group, hex grid) specifically to preserve point-level findings like the 20m-school distance, at the cost of a less "typical" GIS deliverable shape.

---

## How to reproduce

This needs more than three commands. Per the portfolio guidance, the honest move when that happens is to say so rather than force a false three-command claim. This project deliberately keeps one script per data source (see `scripts/`) for reproducibility-chain transparency (each source's fetch logic, caveats, and verification are independently readable), rather than collapsing everything into a single opaque build step.

Requires Python 3.9+, a running PostGIS 3.x instance, Node (for `npx http-server`), and `tippecanoe` if rebuilding the map tiles.

    git clone https://github.com/{your-username}/sac-pipeline-risk.git
    cd sac-pipeline-risk
    python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt

    # Manual step (the only one): download the PHMSA
    # Gas Transmission & Gathering incident zip from
    # https://www.phmsa.dot.gov/data-and-statistics/pipeline/pipeline-incident-flagged-files
    # and place it at data/external/incident_gas_transmission_gathering_jan2010_present.zip
    # (phmsa.dot.gov is domain-wide blocked to automated fetch, this can't be scripted)

    # Start a PostGIS 3.x instance, then create the project database:
    docker exec <container> createdb -U gis sac_pipeline_risk
    docker exec <container> psql -U gis -d sac_pipeline_risk -c "CREATE EXTENSION postgis;"

    # Phase 1: extract all 7 source datasets to data/raw/ (each independently
    # re-fetches live, verifies its own current release/vintage, and never
    # hardcodes a stale date)
    for f in scripts/0[1-7]_*.py; do python "$f"; done

    # Phase 2: segment the pipeline into 250m chunks, buffer them, and load
    # everything into PostGIS
    python scripts/08_segment_pipeline.py
    python scripts/09_load_postgis.py

    # Phase 3+4: run the analysis notebook end to end (joins, composite score,
    # GeoJSON export). The map renders each chunk's centerline, not its
    # buffer polygon (drawing the buffer directly overlapped visibly with
    # neighboring chunks), so this script rebuilds that centerline geometry
    # and rejoins the scores onto it before the tippecanoe build
    jupyter nbconvert --to notebook --execute notebooks/analysis.ipynb
    python scripts/10_build_pipeline_lines.py
    tippecanoe -o docs/pipeline_chunks_scored.pmtiles -l pipeline_chunks_scored \
      -Z8 -z14 --detect-shared-borders --coalesce-densest-as-needed \
      --simplification=2 --use-attribute-for-id=chunk_id -f \
      data/processed/pipeline_chunks_lines.geojson

    # Serve locally. python3 -m http.server does NOT support the HTTP Range
    # requests PMTiles needs and will silently fail to load tiles; use:
    npx http-server docs -p 8000 --cors

That's 10 real steps once the loop and the manual PHMSA download are each counted once, not counting `git clone`/`cd`. Nothing here is padding; each numbered phase produces its own independently-checkable output (row counts, CRS, a specific expected value) before the next phase starts.

---

## What I learned

DuckDB's spatial extension returns geometry from `fetch_df()` in its own internal binary encoding, not standard WKB, so Shapely's `wkb.loads()` fails on it with an opaque parse error. I hit this on two separate extraction scripts before it stopped being a surprise; the fix is wrapping the column in `ST_AsWKB(geometry)` inside the SQL itself. The more useful lesson was procedural, not technical: a `python3 -m http.server`-breaks-PMTiles gotcha I'd already documented in an earlier project's README got rediscovered the hard way here anyway, because writing something down and having it actually get read before repeating the mistake turned out to be two different things.

---

## What I'd do differently

The most substantial thing I'd revisit is the dataset itself: this project uses EIA's natural gas pipeline data, but OSFM's Pipeline Safety Division regulates *intrastate hazardous liquid* pipelines specifically, not natural gas (natural gas is CPUC's jurisdiction instead). I didn't invent around this gap; I checked the two datasets that would have actually closed it (NPMS, CalGEM CPMS) back at the start of the project and found both restricted with no public layer, which is why the natural gas data became the fallback. If I started over knowing that upfront, I'd budget time to look harder for a public hazardous-liquid source, or at minimum frame the project from day one as "methodology transfer to CPUC-regulated infrastructure" instead of arriving at that framing after the fact. Smaller things I'd also flag: the 202-school identified-sites count is a floor, not a ceiling, since CDE's private-school directory is CAPTCHA-blocked and never got scraped; and the CAL FIRE wildfire-zone investigation, while a real negative result worth keeping in the README, cost a full check's worth of time for a factor that ended up excluded. In hindsight a quicker directional check might have ruled it out just as confidently with less effort.

---

## Author

Adam Goodell.
Python developer building geospatial data pipelines with DuckDB, PostGIS, and spatial risk analysis.
[Github](https://github.com/adamgoodell) · [LinkedIn](https://www.linkedin.com/in/adamgoodell9/) 

---

## License

MIT. See LICENSE for details.
