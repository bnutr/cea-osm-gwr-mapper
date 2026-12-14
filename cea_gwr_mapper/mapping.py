"""Build a reviewable proposal without writing scenario inputs."""

from datetime import date

import geopandas as gpd
import pandas as pd

USES = {1110: "SINGLE_RES", 1121: "MULTI_RES", 1122: "MULTI_RES", 1211: "HOTEL",
        1220: "OFFICE", 1230: "RETAIL", 1231: "RESTAURANT", 1242: "PARKING",
        1251: "INDUSTRIAL", 1263: "SCHOOL", 1264: "HOSPITAL"}

# Only allow known CH assemblies with matching descriptions and building scale.
FUELS = {7520: (3, "natural gas"), 7530: (1, "oil-fired"), 7540: (5, "wood"),
         7541: (5, "wood"), 7542: (5, "wood"), 7543: (5, "wood")}
PUMPS = {7501: (7, "air/air"), 7510: (6, "soil/water"),
         7511: (6, "soil/water"), 7512: (6, "soil/water"), 7513: (8, "water/water")}


def number(value):
    if pd.isna(value):
        return None
    try:
        n = float(value)
        return int(n) if n.is_integer() else None
    except (TypeError, ValueError):
        return None


def match(zone, buildings):
    """Keep every candidate, including shared edges and intersecting polygons."""
    if zone.empty or not zone.crs or zone.name.isna().any() or not zone.name.is_unique:
        raise ValueError("The zone requires a CRS and unique nonempty CEA names.")
    if not zone.is_valid.all() or zone.is_empty.any() or not zone.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        raise ValueError("Repair missing or invalid zone footprints before matching.")
    points = gpd.GeoDataFrame(buildings, geometry=gpd.points_from_xy(buildings.GKODE, buildings.GKODN), crs=2056)
    pairs = zone[["name", "geometry"]].to_crs(2056).sjoin(
        points, how="left", predicate="intersects"
    ).reset_index(drop=True)
    pairs["EGID"] = pairs.EGID.astype("Int64")
    pairs["status"] = "matched"
    pairs.loc[pairs.name.duplicated(False), "status"] = "multiple_egids"
    pairs.loc[pairs.EGID.duplicated(False), "status"] = "shared_egid"
    pairs.loc[pairs.EGID.isna(), "status"] = "unmatched"
    for idx, row in pairs[pairs.status == "matched"].iterrows():
        if not row.geometry.contains(points.at[int(row.index_right), "geometry"]):
            pairs.loc[idx, "status"] = "boundary"
    return pairs.drop(columns="index_right")


def supply_code(record, service, database):
    heat = service == "HEATING"
    suffix = "H" if heat else "W"
    tech = number(record[f"GWAERZ{suffix}1"])
    fuel = number(record[f"GEN{suffix}1"])
    extra = number(record[f"GWAERZ{suffix}2"])
    if extra not in (None, 7400 if heat else 7600):
        return None, "multiple generators"
    if tech == (7410 if heat else 7610):
        mapping = PUMPS.get(fuel)
    elif tech in (range(7430, 7437) if heat else {7630, 7632, 7634}):
        mapping = FUELS.get(fuel)
    elif tech in ({7450, 7451, 7452} if heat else {7650, 7651}) and fuel == 7560:
        mapping = (4, "electrical")
    else:
        mapping = None
    if not mapping:
        return None, "unknown or unsupported technology or source"
    index, keyword = mapping
    code = f"SUPPLY_{service}_AS{index}"
    rows = database.loc[database.code == code]
    if len(rows) != 1:
        return None, f"{code} unavailable or duplicated"
    row = rows.iloc[0]
    if row.scale != "BUILDING" or keyword not in str(row.description).lower():
        return None, f"check scenario definition of {code}"
    return code, ""


def propose(zone, pairs, standards, uses, supply, assemblies, locked, options):
    """Return the zone copy, supply copy, changed fields, warnings and remap set."""
    out = zone.copy().set_index("name", drop=False)
    supply = supply.copy()
    changes, notes, remap = [], [], set()

    def set_value(table, field, value, reason):
        old = table.at[name, field]
        if pd.isna(old) or old != value:
            changes.append((name, int(row.EGID), field, old, value, reason))
            table.at[name, field] = value

    for _, row in pairs.loc[pairs.status == "matched"].iterrows():
        name = row["name"]
        current = out.loc[name].copy()
        year = number(row.GBAUJ)
        if options.update_year:
            if not year or not 1000 <= year <= date.today().year:
                notes.append((name, "Missing or invalid GBAUJ. No year imputation."))
            else:
                candidates = standards.loc[(standards.year_start <= year) &
                                           (standards.year_end >= year), "const_type"].unique()
                old = current.const_type
                if old in candidates:
                    set_value(out, "year", year, "GBAUJ, compatible existing standard")
                elif len(candidates) != 1:
                    notes.append((name, "No unique construction standard for GBAUJ"))
                elif not options.allow_remap:
                    notes.append((name, f"Year {year} requires remapping to {candidates[0]}"))
                else:
                    set_value(out, "year", year, "GBAUJ")
                    set_value(out, "const_type", candidates[0], "construction year interval")
                    remap.add(name)
        if options.update_use:
            use = USES.get(number(row.GKLAS))
            mixed = (number(row.GKAT) in {1030, 1040} or current.use_type1r != 1 or
                     current.use_type2r != 0 or current.use_type3r != 0)
            if mixed or use not in uses:
                notes.append((name, "Mixed use or unsupported building class"))
            elif current.use_type1 != use:
                if options.allow_remap:
                    set_value(out, "use_type1", use, "GKLAS")
                    remap.add(name)
                else:
                    notes.append((name, f"Use {use} requires remapping"))
        if options.update_floors:
            floors = number(row.GASTW)
            height = 3.0 * floors if options.estimate_height and floors else current.height_ag
            void = any(pd.notna(current.get(c)) and current[c] != 0 for c in ("height_vd", "void_deck"))
            if void or not floors or floors < 1 or not 2 <= height / floors <= 6:
                notes.append((name, "Review void deck, missing GASTW or implausible storey height"))
            else:
                set_value(out, "floors_ag", floors, "GASTW assumed above ground")
                if options.estimate_height:
                    set_value(out, "height_ag", height, "3 m per GASTW storey")
        for service, field, enabled in [
            ("HEATING", "supply_type_hs", options.update_heating),
            ("HOTWATER", "supply_type_dhw", options.update_hot_water)
        ]:
            if not enabled:
                continue
            if locked:
                notes.append((name, f"{service} override skipped under Archetype Lock"))
            elif name not in supply.index or field not in supply:
                notes.append((name, f"Missing supply row or {field}"))
            else:
                code, warning = supply_code(row, service, assemblies[service])
                if code:
                    set_value(supply, field, code, f"GWR primary {service}")
                else:
                    notes.append((name, f"{service} retained: {warning}"))

    changes = pd.DataFrame(changes, columns=["name", "EGID", "field", "before", "after", "reason"])
    notes = pd.DataFrame(notes, columns=["name", "reason"])
    return out.reset_index(drop=True), supply, changes, notes, sorted(remap)
