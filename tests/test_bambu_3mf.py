"""Unit tests for bambu_3mf.py and merge_3mf_plates.py (pure stdlib)."""

from __future__ import annotations

import json
import struct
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

    def test_paint_color_detection(self) -> None:
        painted = self.root / "painted.3mf"
        with zipfile.ZipFile(self.src, "r") as zin, zipfile.ZipFile(painted, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "3D/Objects/object_1.model":
                    txt = data.decode("utf-8").replace('v3="2"/>', 'v3="2" paint_color="4"/>', 2)
                    data = txt.encode("utf-8")
                zout.writestr(item, data)
        res = self._run("inspect", str(painted), "--json")
        data = json.loads(res.stdout)
        self.assertEqual(data["paint_summary"]["total_painted_triangles"], 2)
        self.assertIn("PAINTED_MULTICOLOR", {f["code"] for f in data["preflight"]})

    def test_gcode_3mf_inspection(self) -> None:
        gc_3mf = self.root / "sliced.gcode.3mf"
        fake_gcode = (
            "; model printing time: 1h 10m 0s; total estimated time: 1h 17m 0s\n"
            "; total filament weight [g] : 42.50\n"
            "; total layer number: 200\n"
            "; sparse_infill_pattern = crosshatch\n"
            "; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n"
            "; FEATURE: Outer wall\nG1 X130 Y100 E1\n"
            "; CHANGE_LAYER\n; Z_HEIGHT: 0.4\n"
        )
        with zipfile.ZipFile(self.src, "r") as zin, zipfile.ZipFile(gc_3mf, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr("Metadata/plate_1.gcode", fake_gcode.encode("utf-8"))
        res = self._run("inspect", str(gc_3mf), "--plate", "1", "--json")
        data = json.loads(res.stdout)
        self.assertEqual(len(data["embedded_gcodes"]), 1)
        gc = data["embedded_gcodes"][0]
        self.assertEqual(gc["total_time"], "1h 17m 0s")
        self.assertEqual(gc["total_weight_g"], "42.50")
        self.assertEqual(gc["effective"]["sparse_infill_pattern"], "crosshatch")
        self.assertIn("GCODE_RISKY_PART_NO_BRIM", {f["code"] for f in data["preflight"]})

    def test_gcode_multi_slot_weight_sum(self) -> None:
        gc_3mf = self.root / "multi_slot.gcode.3mf"
        fake_gcode = (
            "; model printing time: 3h 55m 0s; total estimated time: 4h 5m 41s\n"
            "; total filament weight [g] : 27.56,25.03,29.81,19.59,19.47\n"
            "; total layer number: 100\n"
            "; CHANGE_LAYER\n; Z_HEIGHT: 0.2\n"
        )
        with zipfile.ZipFile(self.src, "r") as zin, zipfile.ZipFile(gc_3mf, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr("Metadata/plate_1.gcode", fake_gcode.encode("utf-8"))
        res = self._run("inspect", str(gc_3mf), "--plate", "1", "--json")
        data = json.loads(res.stdout)
        gc = data["embedded_gcodes"][0]
        self.assertEqual(gc["total_weight_g"], "121.46")
        self.assertEqual(gc["total_weight_sum_g"], 121.46)
        self.assertEqual(gc["total_weight_raw"], "27.56,25.03,29.81,19.59,19.47")

    def test_profile_flattening_and_heterogeneous_support_patch(self) -> None:
        # Build a 1-slot 3MF + synthetic profile inheritance/include tree
        one_slot = self.root / "one_slot.3mf"
        with zipfile.ZipFile(self.src, "r") as zin, zipfile.ZipFile(one_slot, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "Metadata/project_settings.config":
                    cfg = json.loads(data.decode("utf-8"))
                    cfg["filament_type"] = ["PLA"]
                    cfg["filament_colour"] = ["#F4EE2A"]
                    cfg["filament_settings_id"] = ["Bambu PLA Basic @BBL P3C"]
                    cfg["filament_ids"] = ["GFA00"]
                    cfg["filament_vendor"] = ["Bambu Lab"]
                    cfg["filament_map"] = ["1"]
                    cfg["filament_volume_map"] = ["0"]
                    cfg["filament_multi_colour"] = ["#F4EE2A"]
                    cfg["nozzle_temperature"] = ["220", "220"]
                    cfg["nozzle_temperature_initial_layer"] = ["220", "220"]
                    cfg["textured_plate_temp"] = ["55"]
                    cfg["additional_cooling_fan_speed"] = ["75"]
                    cfg["slow_down_for_layer_cooling"] = ["1"]
                    cfg["slow_down_layer_time"] = ["4"]
                    cfg["flush_volumes_matrix"] = ["0"]
                    cfg["flush_volumes_vector"] = ["140", "140"]
                    cfg["different_settings_to_system"] = ["", "", ""]
                    data = json.dumps(cfg).encode("utf-8")
                elif item.filename == "Metadata/model_settings.config":
                    ms = data.decode("utf-8").replace(
                        '<metadata key="plater_name" value="PlateOne"/>',
                        '<metadata key="plater_name" value="PlateOne"/>\n    <metadata key="filament_maps" value="1"/>\n    <metadata key="filament_volume_maps" value="0"/>',
                    )
                    data = ms.encode("utf-8")
                zout.writestr(item, data)

        prof_dir = self.root / "profiles"
        prof_dir.mkdir()
        (prof_dir / "base.json").write_text(
            json.dumps({"name": "base", "filament_type": ["PETG"], "textured_plate_temp": ["70"], "additional_cooling_fan_speed": ["20"]}),
            encoding="utf-8",
        )
        (prof_dir / "tpl.json").write_text(
            json.dumps({"name": "tpl", "filament_vendor": ["Bambu Lab"], "additional_cooling_fan_speed": ["15"]}),
            encoding="utf-8",
        )
        (prof_dir / "Bambu PETG HF @BBL P3C.json").write_text(
            json.dumps({
                "name": "Bambu PETG HF @BBL P3C",
                "inherits": "base",
                "include": ["tpl"],
                "setting_id": "GFSG02_45",
                "nozzle_temperature": ["245", "245"],
                "nozzle_temperature_initial_layer": ["240", "240"],
                "additional_cooling_fan_speed": ["10"],
            }),
            encoding="utf-8",
        )

        out = self.root / "hetero.3mf"
        self._run(
            "patch", str(one_slot), "-o", str(out),
            "--support-snug", "--support-interface-preset", "Bambu PETG HF @BBL P3C",
            "--profiles-dir", str(prof_dir),
        )
        with zipfile.ZipFile(out, "r") as zf:
            cfg = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
            ms = zf.read("Metadata/model_settings.config").decode("utf-8")
        self.assertEqual(cfg["filament_type"], ["PLA", "PETG"])
        self.assertEqual(cfg["filament_settings_id"], ["Bambu PLA Basic @BBL P3C", "Bambu PETG HF @BBL P3C"])
        self.assertEqual(cfg["nozzle_temperature"], ["220", "220", "245", "245"])
        self.assertEqual(cfg["additional_cooling_fan_speed"], ["75", "10"])
        self.assertEqual(cfg["flush_volumes_matrix"], ["0", "650", "650", "0"])
        self.assertEqual(len(cfg["different_settings_to_system"]), 4)
        self.assertEqual(cfg["support_type"], "normal(auto)")
        self.assertEqual(cfg["support_style"], "snug")
        self.assertEqual(cfg["support_interface_filament"], "2")
        self.assertEqual(cfg["support_top_z_distance"], "0")
        self.assertEqual(cfg["support_interface_top_layers"], "3")
        self.assertEqual(cfg["enable_prime_tower"], "1")
        self.assertIn('filament_maps" value="1 1"', ms)

    def test_build_from_binary_and_ascii_stl(self) -> None:
        # Write 1 binary STL (cube 10x10x10) and 1 ASCII STL (cube 8x8x20)
        def _cube_tris(w: float, d: float, h: float):
            pts = [(0, 0, 0), (w, 0, 0), (w, d, 0), (0, d, 0), (0, 0, h), (w, 0, h), (w, d, h), (0, d, h)]
            idx = [
                (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
                (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
                (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
            ]
            return [(pts[a], pts[b], pts[c]) for a, b, c in idx]

        bin_stl = self.root / "part_a.stl"
        tris_a = _cube_tris(10, 10, 10)
        buf = bytearray(b"binary stl".ljust(80, b"\x00"))
        buf += struct.pack("<I", len(tris_a))
        for p0, p1, p2 in tris_a:
            buf += struct.pack("<12fH", 0, 0, 0, *p0, *p1, *p2, 0)
        bin_stl.write_bytes(bytes(buf))

        asc_stl = self.root / "part_b.stl"
        lines = ["solid cube"]
        for p0, p1, p2 in _cube_tris(8, 8, 20):
            lines.append("  facet normal 0 0 0\n    outer loop")
            for px, py, pz in (p0, p1, p2):
                lines.append(f"      vertex {px} {py} {pz}")
            lines.append("    endloop\n  endfacet")
        lines.append("endsolid cube")
        asc_stl.write_text("\n".join(lines), encoding="utf-8")

        built = self.root / "built.3mf"
        self._run(
            "build", "--template", str(self.src),
            "--stl", str(bin_stl), "--stl", f"{asc_stl}:2",
            "-o", str(built), "--gap", "12", "--infill", "crosshatch",
        )
        res = self._run("inspect", str(built), "--plate", "1", "--geometry", "--json")
        data = json.loads(res.stdout)
        self.assertEqual(data["global"]["sparse_infill_pattern"], "crosshatch")
        self.assertEqual(len(data["plates"][0]["objects"]), 2)
        self.assertEqual([o["extruder"] for o in data["plates"][0]["objects"]], ["1", "2"])
        self.assertTrue(all(p["min_z"] == 0.0 for p in data["geometry"]["normal_parts"]))
        self.assertGreaterEqual(data["geometry"]["min_base_xy_gap"]["gap_mm"], 11.9)

    def test_compare_slice_help_and_variant_parser(self) -> None:
        res = self._run("compare-slice", "--help")
        self.assertIn("--variant", res.stdout)
        nm, fl = bambu_3mf._parse_variant_spec("snug_petg:--infill crosshatch --support-interface-preset 'Bambu PETG HF @BBL P3C'")
        self.assertEqual(nm, "snug_petg")
        self.assertEqual(fl, ["--infill", "crosshatch", "--support-interface-preset", "Bambu PETG HF @BBL P3C"])


if __name__ == "__main__":
    unittest.main()
