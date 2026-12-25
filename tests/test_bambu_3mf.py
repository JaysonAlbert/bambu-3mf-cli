"""Unit tests for bambu_3mf.py and merge_3mf_plates.py (pure stdlib)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import bambu_3mf  # noqa: E402


def _build_box_xml(obj_id: str, w: float, d: float, h: float, z0: float = 0.0) -> str:
    """Create a closed watertight axis-aligned box mesh in 3MF XML."""
    hw, hd = w / 2.0, d / 2.0
    verts = [
        (-hw, -hd, z0),
        (hw, -hd, z0),
        (hw, hd, z0),
        (-hw, hd, z0),
        (-hw, -hd, z0 + h),
        (hw, -hd, z0 + h),
        (hw, hd, z0 + h),
        (-hw, hd, z0 + h),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2),  # bottom (normal -Z)
        (4, 5, 6), (4, 6, 7),  # top (normal +Z)
        (0, 1, 5), (0, 5, 4),
        (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6),
        (3, 0, 4), (3, 4, 7),
    ]
    v_xml = "\n".join(f'     <vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in verts)
    t_xml = "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in tris)
    return (
        f'  <object id="{obj_id}" type="model">\n'
        f'   <mesh>\n'
        f'    <vertices>\n{v_xml}\n    </vertices>\n'
        f'    <triangles>\n{t_xml}\n    </triangles>\n'
        f'   </mesh>\n'
        f'  </object>\n'
    )


def _write_synthetic_3mf(path: Path) -> None:
    obj_model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        ' <resources>\n'
        + _build_box_xml("1", 60.0, 60.0, 20.0, z0=0.0)
        + _build_box_xml("3", 6.0, 6.0, 40.0, z0=0.0)
        + _build_box_xml("4", 6.0, 6.0, 40.0, z0=0.0)
        + _build_box_xml("5", 20.0, 12.0, 10.0, z0=0.0)
        + ' </resources>\n</model>\n'
    )

    main_model_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
        'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
        'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">\n'
        ' <resources>\n'
        '  <object id="2" type="model">\n'
        '   <components>\n'
        '    <component p:path="/3D/Objects/object_1.model" objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        '   </components>\n'
        '  </object>\n'
        '  <object id="8" type="model">\n'
        '   <components>\n'
        '    <component p:path="/3D/Objects/object_1.model" objectid="3" transform="1 0 0 0 1 0 0 0 1 -5 0 0"/>\n'
        '    <component p:path="/3D/Objects/object_1.model" objectid="4" transform="1 0 0 0 1 0 0 0 1 5 0 0"/>\n'
        '    <component p:path="/3D/Objects/object_1.model" objectid="5" transform="1 0 0 0 1 0 0 0 1 0 0 30"/>\n'
        '   </components>\n'
        '  </object>\n'
        ' </resources>\n'
        ' <build>\n'
        '  <item objectid="2" transform="1 0 0 0 1 0 0 0 1 160 128 0" printable="1"/>\n'
        '  <item objectid="8" transform="1 0 0 0 1 0 0 0 1 80 128 0" printable="1"/>\n'
        ' </build>\n'
        '</model>\n'
    )

    model_settings_xml = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="2">
    <metadata key="name" value="Body"/>
    <metadata key="extruder" value="1"/>
    <part id="1" subtype="normal_part">
      <metadata key="name" value="BodyMesh"/>
      <metadata key="extruder" value="1"/>
    </part>
  </object>
  <object id="8">
    <metadata key="name" value="Legs"/>
    <metadata key="extruder" value="1"/>
    <part id="3" subtype="normal_part">
      <metadata key="name" value="LegA"/>
      <metadata key="extruder" value="1"/>
    </part>
    <part id="4" subtype="normal_part">
      <metadata key="name" value="LegB"/>
      <metadata key="extruder" value="1"/>
    </part>
    <part id="5" subtype="modifier_part">
      <metadata key="name" value="SolidModifier"/>
      <metadata key="sparse_infill_density" value="100%"/>
    </part>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value="PlateOne"/>
    <model_instance>
      <metadata key="object_id" value="2"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
    <model_instance>
      <metadata key="object_id" value="8"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
  </plate>
</config>
"""

    project_cfg = {
        "printer_model": "Bambu Lab P3C",
        "printer_settings_id": "Bambu Lab P3C 0.4 nozzle",
        "print_settings_id": "0.20mm Standard @BBL P3C",
        "curr_bed_type": "Textured PEI Plate",
        "layer_height": "0.2",
        "wall_loops": "2",
        "sparse_infill_density": "15%",
        "sparse_infill_pattern": "grid",
        "print_sequence": "by layer",
        "enable_prime_tower": "0",
        "brim_type": "auto_brim",
        "brim_width": "5",
        "enable_support": "1",
        "support_type": "tree(auto)",
        "support_on_build_plate_only": "0",
        "xy_hole_compensation": "0",
        "filament_type": ["PLA", "PETG", "PLA"],
        "filament_colour": ["#F4EE2A", "#8A75D1", "#E24585"],
        "filament_settings_id": [
            "Bambu PLA Basic @BBL P3C",
            "Bambu PETG Basic @BBL P3C",
            "Bambu PLA Basic @BBL P3C",
        ],
        # P3C dual-nozzle array layout: 2 entries per filament slot
        "nozzle_temperature": ["220", "220", "255", "255", "215", "215"],
        "nozzle_temperature_initial_layer": ["220", "220", "245", "245", "215", "215"],
        "textured_plate_temp": ["55", "70", "55"],
        "additional_cooling_fan_speed": ["75", "10", "20"],
        "slow_down_for_layer_cooling": ["1", "1", "1"],
        "slow_down_layer_time": ["4", "8", "8"],
        "different_settings_to_system": ["", "", "", "", ""],
    }

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("3D/Objects/object_1.model", obj_model_xml.encode("utf-8"))
        zf.writestr("3D/3dmodel.model", main_model_xml.encode("utf-8"))
        zf.writestr("Metadata/model_settings.config", model_settings_xml.encode("utf-8"))
        zf.writestr("Metadata/project_settings.config", json.dumps(project_cfg, indent=2).encode("utf-8"))
        zf.writestr("Metadata/plate_1.png", b"\x89PNG\r\n\x1a\nFAKEPNG")
        zf.writestr("Metadata/slice_info.config", "<config/>")


class TestBambu3mfCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "sample.3mf"
        _write_synthetic_3mf(self.src)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "bambu_3mf.py"), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )

    def test_p3c_dual_nozzle_temp_indexing_and_geometry(self) -> None:
        res = self._run("inspect", str(self.src), "--plate", "1", "--geometry", "--json")
        data = json.loads(res.stdout)

        # Verify 2-entries-per-slot nozzle_temperature mapping
        temps = [f["nozzle_temp"] for f in data["filaments"]]
        init_temps = [f["nozzle_temp_initial"] for f in data["filaments"]]
        self.assertEqual(temps, ["220", "255", "215"])
        self.assertEqual(init_temps, ["220", "245", "215"])

        # Verify geometry & modifier coverage
        geom = data["geometry"]
        self.assertEqual(len(geom["modifiers"]), 1)
        cov = geom["modifiers"][0]["coverage"]
        self.assertTrue(all(c["inside_xy_pct"] == 100.0 for c in cov))
        self.assertEqual(geom["min_base_xy_gap"]["gap_mm"], 4.0)

        codes = {f["code"] for f in data["preflight"]}
        self.assertIn("INFILL_GRID", codes)
        self.assertIn("GEO_BRIM_RISK", codes)
        self.assertIn("GEO_BRIM_SPACING", codes)

    def test_patch_and_diff_and_layout_scaling(self) -> None:
        out = self.root / "patched.3mf"
        self._run(
            "patch",
            str(self.src),
            "-o",
            str(out),
            "--infill",
            "crosshatch",
            "--support-plate-only",
            "--xy-hole",
            "0.08",
            "--nozzle-temp",
            "210",
            "--slot",
            "1",
            "--plate",
            "1",
            "--object",
            "8",
            "--brim",
            "outer_only",
            "--brim-width",
            "5",
            "--obj-set",
            "enable_support=0",
            "--spread-object-parts",
            "8:2.5,1.0",
            "--move-object",
            "8:-10,0",
        )

        # Verify patched 3MF keeps modifier 100% covered & opens leg gap to 19mm
        res = self._run("inspect", str(out), "--plate", "1", "--geometry", "--json")
        data = json.loads(res.stdout)
        self.assertEqual(data["global"]["sparse_infill_pattern"], "crosshatch")
        self.assertEqual(data["global"]["support_on_build_plate_only"], "1")
        self.assertEqual(data["global"]["xy_hole_compensation"], "0.08")
        diff0 = data["global"]["different_settings_to_system"][0]
        for key in ("sparse_infill_pattern", "support_on_build_plate_only", "xy_hole_compensation"):
            self.assertIn(key, diff0)

        # Verify slot 1 dual-entry nozzle_temperature both updated to 210 while slot 2/3 untouched
        with zipfile.ZipFile(out, "r") as zf:
            self.assertNotIn("Metadata/slice_info.config", zf.namelist())
            cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        self.assertEqual(cfg["nozzle_temperature"], ["210", "210", "255", "255", "215", "215"])
        self.assertIn("nozzle_temperature", cfg["different_settings_to_system"][1])

        geom = data["geometry"]
        self.assertGreaterEqual(geom["min_base_xy_gap"]["gap_mm"], 18.9)
        self.assertTrue(all(c["inside_xy_pct"] == 100.0 for c in geom["modifiers"][0]["coverage"]))

        # Verify diff subcommand runs cleanly
        dres = self._run("diff", str(self.src), str(out), "--json")
        djson = json.loads(dres.stdout)
        self.assertIn("sparse_infill_pattern", djson["project_diffs"])

    def test_extract_preview(self) -> None:
        ext_dir = self.root / "extracted"
        self._run("extract", str(self.src), "--out", str(ext_dir), "--plates")
        self.assertTrue((ext_dir / "plate_1.png").is_file())

    def test_merge_plates_cli_help(self) -> None:
        res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "merge_3mf_plates.py"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertIn("--input", res.stdout)


if __name__ == "__main__":
    unittest.main()
