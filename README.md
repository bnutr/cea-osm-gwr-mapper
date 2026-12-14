# Swiss GWR Mapper for CEA 4

Enrich an existing City Energy Analyst zone with public Swiss Building and Dwelling Register (GWR) data. The zone can come from OpenStreetMap or another source. This plugin keeps the footprints and CEA building names.

**Alpha · tested with City Energy Analyst 4.0.0-beta.9 and its CH database.** Preview is on by default. Applying changes creates a new sibling scenario from the source inputs. It does not copy simulation outputs or overwrite an existing scenario.

## Install

Use the Python environment that runs your local CEA backend. Install CEA separately. If you enabled the original mapper, remove its old plugin class from the `plugins` list in your user `cea.config` first. Both tools register the same command.

```shell
python -m pip install "git+https://github.com/bnutr/cea-osm-gwr-mapper.git@master"
cea-config add-plugins cea_gwr_mapper.GWRMapperPlugin
cea --help gwr-mapper
```

For development, clone this fork and substitute `python -m pip install -e .` for the first command. Restart CEA after registration. No edits to CEA or its GUI are necessary for registration.

## Preview a match

1. Open a local CEA 4 scenario with a georeferenced `zone.shp`, building attributes and a CH database.
2. Select **Swiss Building Data → GWR Mapper**. Choose a local GWR file or enter a download code. Keep **Preview only** enabled.
3. Check the report directory printed in the job log. Open `gwr_mapping.gpkg` in QGIS and inspect the review rows and proposed field changes.
4. To apply, set a unique scenario name and disable **Preview only**. Check all options each time, since CEA can remember the previous values. If no changes qualify, the plugin only writes reports.

Equivalent command for a local snapshot, replacing both paths with your own:

```shell
cea gwr-mapper --scenario "C:/CEA/project/baseline" --gwr-path "C:/GWR/data.sqlite" --preview-only true
```

## Data sources

Use the [BFS public GWR downloads](https://www.housing-stat.ch/de/data/supply/public.html). The plugin reads `data.sqlite`, a public ZIP containing `gebaeude_batiment_edificio.csv`, or the UTF-8 tab-separated building table itself. The SQLite reader opens the file read-only. CSV files are processed in chunks. All formats require named columns `EGID`, `GKODE`, `GKODN` and `GSTAT`.

For an online run, leave the local path empty and choose a BFS municipality number (e.g. `230` for Winterthur) or canton (e.g. `ZH`). One public ZIP is cached per day and code under the report root. A local file takes priority. For sites spanning municipal boundaries, use a covering canton or a local national snapshot. The online downloader has a simulated test. Keep a dated local snapshot for reproducibility.

## Mapping and safeguards

| Setting | Behaviour |
| --- | --- |
| Matching | Existing records only (`GSTAT = 1004`). Intersect LV95 building points with projected zone polygons. Only a unique interior point belonging to one footprint qualifies. Shared, boundary, missing and multi-EGID matches remain unchanged. |
| Construction year | Enabled by default. Use a valid `GBAUJ`. Keep the current `const_type` if compatible. Changing construction type requires one matching interval in the scenario database and explicit remapping. No median year or inferred renovation date. |
| Building use | Optional conservative `GKLAS` lookup. Keep mixed uses and unsupported classes. |
| Storeys and height | Optional. `GASTW` can include heated or residential lower storeys. Review before assuming it equals `floors_ag`. Height estimation uses 3 m per storey only if enabled. Void decks and estimated storey heights outside 2–6 m are flagged. |
| Allow remap | Off by default. If enabled, changes to use or construction type can replace custom envelope, HVAC, loads, comfort and schedules for affected buildings in the copy. CEA regenerates locked supply and refreshes its lock. Unlocked supply is retained unless a separate override is selected. |
| Heating and hot water | Optional. Overrides require an unlocked scenario, an existing supply row and a supported building-scale assembly in the scenario database. Unknown, shared, multiple or unsupported systems are flagged. A missing DHW heat pump assembly never becomes “no hot water”. |

The mapping rules in [mapping.py](cea_gwr_mapper/mapping.py) are modelling assumptions. A matching assembly code and description do not establish equipment performance or temperature compatibility. Check performance before simulation. This version targets the GWR 4.3 building table. It does not infer thermal networks, split polygons or read separate GWR 5 installation records.

## Reports

Each run writes to `outputs/data/gwr-mapper/<UTC timestamp>/` in the source scenario.

- `gwr_mapping.csv` and `gwr_mapping.gpkg` list candidate EGIDs, selected register fields and matching status. Footprints repeat for multiple candidates.
- `gwr_review.csv` lists unresolved matches. `gwr_warnings.csv` explains skipped attributes.
- `gwr_changes.csv` lists direct field edits. The subsequent CEA archetype calculations are separate.
- `gwr_metadata.json` records the source filename, export dates when available, options, counts, buildings to remap and the created scenario.

## Test

Run `python -m unittest discover -s tests -v` in the CEA environment. Tests use synthetic inputs and the installed CH database. They exercise registration, file formats, matching, supply validation, preview, locked and unlocked copies, and overwrite protection.

## Credits

Based on [Reynold Mok’s original mapper](https://github.com/reyery/cea-osm-gwr-mapper) for Architecture and Building Systems, ETH Zurich. The original history and [MIT licence](LICENSE) are retained.

Data attribution for derived work: Swiss Federal Statistical Office (BFS), [Federal Register of Buildings and Dwellings (GWR)](https://www.housing-stat.ch/de/data/supply/public.html). No register extracts are bundled.
