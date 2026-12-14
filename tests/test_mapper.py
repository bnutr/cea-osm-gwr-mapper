"""Run with python -m unittest discover -s tests in the CEA environment."""

import io
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import cea
from cea.config import Configuration
from cea.datamanagement.archetype_lock import read_lock, write_lock
from cea.datamanagement.archetypes_mapper import archetypes_mapper
from cea.inputlocator import InputLocator
from cea.scripts import for_interface
import geopandas as gpd
import pandas as pd
from shapely.geometry import box

from cea_gwr_mapper.mapper import run
from cea_gwr_mapper.mapping import match, supply_code
from cea_gwr_mapper.source import BUILDING_FILE, read_buildings, source_path


def zone():
    return gpd.GeoDataFrame(dict(
        name=["B100", "B200"], floors_ag=3, height_ag=9., floors_bg=0, height_bg=0.,
        year=1990, const_type="STANDARD4", use_type1="MULTI_RES", use_type1r=1.,
        use_type2="NONE", use_type2r=0., use_type3="NONE", use_type3r=0.,
        geometry=[box(2681000, 1225000, 2681010, 1225010),
                  box(2681010, 1225000, 2681020, 1225010)]
    ), crs=2056)


class MapperTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.path = self.folder / BUILDING_FILE
        self.path.write_text(
            "extra\tGKODN\tEGID\tGSTAT\tGKODE\tGBAUJ\tGKLAS\tGWAERZH1\tGENH1\tGASTW\n"
            "x\t1225005\t100\t1004\t2681005\t1910\t1110\t7430\t7520\t2\n"
            "x\t1225005\t200\t1007\t2681015\t1988\t1110\t7430\t7520\t3\n"
            "x\t1225005\t300\t1004\t2699000\t1988\t1110\t7430\t7520\t3\n",
            encoding="utf-8",
        )
        self.bounds = zone().total_bounds

    def test_csv_sqlite_and_zip_agree(self):
        archive = self.folder / "data.zip"
        with ZipFile(archive, "w") as data:
            data.write(self.path, "sub/" + BUILDING_FILE)
        database = self.folder / "data.sqlite"
        db = sqlite3.connect(database)
        try:
            pd.read_csv(self.path, sep="\t").to_sql("building", db, index=False)
        finally:
            db.close()
        for path in [self.path, archive, database]:
            self.assertEqual(read_buildings(path, self.bounds).EGID.tolist(), [100])

    def test_bad_headers_and_duplicates(self):
        self.path.write_bytes(self.path.read_bytes() * 2)
        with self.assertRaisesRegex(ValueError, "Duplicate EGIDs"):
            read_buildings(self.path, self.bounds)
        self.path.write_text("EGID\tGSTAT\n1\t1004\n")
        with self.assertRaisesRegex(ValueError, "Missing GWR"):
            read_buildings(self.path, self.bounds)

    @patch("cea_gwr_mapper.source.requests.get")
    def test_download_cache(self, get):
        data = io.BytesIO()
        with ZipFile(data, "w") as archive:
            archive.write(self.path, BUILDING_FILE)
        response = get.return_value.__enter__.return_value
        response.iter_content.return_value = [data.getvalue()]
        path = source_path("", "ZH", self.folder)
        self.assertEqual(path, source_path("", "zh", self.folder))
        self.assertEqual(get.call_count, 1)
        self.assertEqual(read_buildings(path, self.bounds).EGID.tolist(), [100])

    def test_ambiguous_geometry_is_excluded(self):
        records = read_buildings(self.path, self.bounds)
        records.loc[0, "GKODE"] = 2681010
        self.assertEqual(match(zone(), records).status.tolist(), ["shared_egid"] * 2)
        records.loc[0, "GKODE"] = 2681000
        self.assertEqual(match(zone(), records).status.tolist(), ["boundary", "unmatched"])
        records.loc[0, "GKODE"] = 2681005
        records.loc[1] = records.iloc[0]
        records.loc[1, "EGID"] = 101
        pairs = match(zone(), records)
        self.assertCountEqual(pairs.status, ["multiple_egids", "multiple_egids", "unmatched"])
        self.assertEqual(set(pairs.EGID.dropna()), {100, 101})

    def test_missing_dhw_and_unknown_supply_are_not_as0(self):
        row = dict(GWAERZW1=7610, GENW1=7501, GWAERZW2=7600)
        code, msg = supply_code(row, "HOTWATER", pd.DataFrame({"code": []}))
        self.assertIsNone(code)
        self.assertIn("AS7 unavailable", msg)
        row["GWAERZW1"] = 7699
        self.assertIsNone(supply_code(row, "HOTWATER", pd.DataFrame())[0])

    def test_cea_preview_and_apply(self):
        config_path = self.folder / "cea.config"
        config_path.write_text("[general]\nplugins = cea_gwr_mapper.GWRMapperPlugin\n")
        config = Configuration(str(config_path))
        for surface in ["cli", "dashboard"]:
            self.assertIn("gwr-mapper", [t.name for t in for_interface(surface, config.plugins)])
        base = self.folder / "base"
        loc = InputLocator(str(base))
        shp = Path("inputs/building-geometry/zone.shp")
        (base / shp).parent.mkdir(parents=True, exist_ok=True)
        zone().to_file(base / shp, index=False)
        shutil.copytree(Path(cea.__file__).parent / "databases/CH", loc.get_db4_folder())
        archetypes_mapper(loc, True, True, True, True, True, True, ["B100", "B200"])
        opts = config.gwr_mapper
        opts.gwr_path = str(self.path)
        opts.update_heating = True
        opts.allow_remap = True
        self.assertTrue(opts.preview_only)
        meta = json.loads((run(base, opts) / "gwr_metadata.json").read_text())
        self.assertEqual((meta["matched"], meta["review"]), (1, 1))
        self.assertFalse((self.folder / opts.new_scenario).exists())
        opts.preview_only = False
        for locked in [False, True]:
            if locked:
                write_lock(loc, locked=True)
            opts.new_scenario = "locked" if locked else "unlocked"
            target = self.folder / opts.new_scenario
            report = run(base, opts)
            new = InputLocator(str(target))
            self.assertEqual(read_lock(new).locked, locked)
            self.assertEqual(gpd.read_file(target / shp).year.tolist(), [1910, 1990])
            self.assertEqual(gpd.read_file(base / shp).year.tolist(), [1990, 1990])
            supply = pd.read_csv(new.get_building_supply()).set_index("name")
            self.assertEqual(len(supply), 2)
            self.assertEqual(supply.at["B100", "supply_type_hs"],
                             "SUPPLY_HEATING_AS1" if locked else "SUPPLY_HEATING_AS3")
            self.assertTrue((report / "gwr_mapping.gpkg").exists())
            with self.assertRaises(FileExistsError):
                run(base, opts)
        opts.new_scenario = "../escape"
        with self.assertRaises(ValueError):
            run(base, opts)


if __name__ == "__main__":
    unittest.main()
