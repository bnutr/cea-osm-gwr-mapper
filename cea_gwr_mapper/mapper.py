"""Swiss GWR Mapper for City Energy Analyst 4."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import tempfile

import geopandas as gpd
import pandas as pd
from cea.datamanagement.archetype_lock import read_lock, write_lock
from cea.datamanagement.archetypes_mapper import archetypes_mapper
from cea.datamanagement.databases_verification import verify_zone_attributes
from cea.inputlocator import InputLocator

from .mapping import match, propose
from .source import read_buildings, source_path


def _destination(source, name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", name):
        raise ValueError("Use a new scenario name containing letters, digits, hyphens or underscores.")
    target = source.parent / name
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Choose another name. Scenario already exists: {target}")
    return target


def _apply(source, target, zone, supply, changes, remap, locked):
    """Stage only the inputs and publish a complete scenario after validation."""
    with tempfile.TemporaryDirectory(prefix=".gwr-", dir=source.parent) as tmp:
        staged = Path(tmp) / target.name
        shutil.copytree(source / "inputs", staged / "inputs")
        loc = InputLocator(str(staged))
        fields = set(changes.field)
        if fields - {"supply_type_hs", "supply_type_dhw"}:
            zone.to_file(loc.get_zone_geometry(), index=False, encoding="UTF-8")
            check = gpd.read_file(loc.get_zone_geometry())
            verify_zone_attributes(check)
            if list(check.name) != list(zone.name):
                raise ValueError("Zone identifiers changed during export.")
        if remap:
            print(f"Regenerating CEA archetypes for {len(remap)} buildings")
            archetypes_mapper(
                locator=loc, list_buildings=remap,
                update_architecture_dbf=True, update_air_conditioning_systems_dbf=True,
                update_indoor_comfort_dbf=True, update_internal_loads_dbf=True,
                update_schedule_operation_cea=True, update_supply_systems_dbf=locked,
            )
            if locked:
                write_lock(loc, locked=True)
        if fields & {"supply_type_hs", "supply_type_dhw"}:
            if locked:
                raise RuntimeError("Cannot directly modify locked supply records.")
            supply.to_csv(loc.get_building_supply())
        if target.exists():
            raise FileExistsError(target)
        staged.rename(target)


def run(scenario, options):
    """Run from CEA or Python. Return the directory containing the audit files."""
    source = Path(scenario).resolve()
    target = None if options.preview_only else _destination(source, options.new_scenario)
    if options.estimate_height and not options.update_floors:
        raise ValueError("Enable update-floors before estimating heights.")
    loc = InputLocator(str(source))
    zone = gpd.read_file(source / "inputs" / "building-geometry" / "zone.shp")
    verify_zone_attributes(zone)
    if zone.empty or not zone.crs:
        raise ValueError("An existing georeferenced CEA 4 zone is required.")
    bounds = zone.to_crs(2056).total_bounds
    reports = source / "outputs" / "data" / "gwr-mapper"
    path = source_path(options.gwr_path, options.download_code, reports / "cache")
    print(f"Reading public GWR building data from {path.name}")
    records = read_buildings(path, bounds)
    pairs = match(zone, records)
    standards = pd.read_csv(loc.get_database_archetypes_construction_type())
    uses = set(pd.read_csv(loc.get_database_archetypes_use_type()).use_type)
    lock = Path(loc.get_archetype_lock_file())
    if lock.exists() and not isinstance(json.loads(lock.read_text(encoding="utf-8")).get("locked"), bool):
        raise ValueError("Invalid CEA archetype lock. Check the source scenario.")
    locked = read_lock(loc).locked
    supply = pd.DataFrame()
    assemblies = {}
    if not locked and (options.update_heating or options.update_hot_water):
        if Path(loc.get_building_supply()).is_file():
            supply = pd.read_csv(loc.get_building_supply(), dtype=str, keep_default_na=False)
            supply = supply.set_index("name")
            if not supply.index.is_unique:
                raise ValueError("Duplicate CEA building names in supply.csv.")
        if options.update_heating:
            assemblies["HEATING"] = pd.read_csv(loc.get_database_assemblies_supply_heating())
        if options.update_hot_water:
            assemblies["HOTWATER"] = pd.read_csv(loc.get_database_assemblies_supply_hot_water())

    proposed, supply, changes, notes, remap = propose(
        zone, pairs, standards, uses, supply, assemblies, locked, options
    )
    verify_zone_attributes(proposed)
    now = datetime.now(timezone.utc)
    report = reports / now.strftime("%Y%m%dT%H%M%S%fZ")
    report.mkdir(parents=True, exist_ok=False)
    table = pairs.drop(columns="geometry")
    table.to_csv(report / "gwr_mapping.csv", index=False)
    table[table.status != "matched"].to_csv(report / "gwr_review.csv", index=False)
    changes.to_csv(report / "gwr_changes.csv", index=False)
    notes.to_csv(report / "gwr_warnings.csv", index=False)
    pairs.to_file(report / "gwr_mapping.gpkg", layer="matches", driver="GPKG", index=False)
    matched = pairs.loc[pairs.status == "matched", "name"].nunique()
    meta = {
        "source": "Swiss Federal Statistical Office (BFS), Federal Register of Buildings and Dwellings",
        "url": "https://www.housing-stat.ch/de/data/supply/public.html",
        "file": path.name, "export_dates": sorted(records.GEXPDAT.dropna().astype(str).unique()),
        "run_utc": now.isoformat(), "scenario": source.name, "locked": locked,
        "buildings": len(zone), "matched": matched, "review": len(zone) - matched,
        "remap": remap, "changes": len(changes), "created_scenario": None,
        "options": {k: getattr(options, k) for k in (
            "preview_only", "update_year", "update_use", "update_floors", "estimate_height",
            "update_heating", "update_hot_water", "allow_remap")},
    }
    metadata = report / "gwr_metadata.json"
    metadata.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"{matched}/{len(zone)} unique matches. {len(changes)} field changes. "
          f"{len(notes)} warnings. Audit: {report}")
    if target and changes.empty:
        print("No eligible changes. No new scenario created.")
    elif target:
        _apply(source, target, proposed, supply, changes, remap, locked)
        meta["created_scenario"] = target.name
        metadata.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"Created {target}. Source inputs preserved.")
    return report


def main(config):
    """Preview Swiss GWR matches or apply proposed changes to a new scenario."""
    run(config.scenario, config.gwr_mapper)
