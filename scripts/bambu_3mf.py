#!/usr/bin/env python3
"""Unified CLI for inspecting, diffing, extracting, safely patching, and CLI-verifying Bambu Studio .3mf files.

Designed for Bambu Lab P3C (and general Bambu Studio .3mf workflows) with zero third-party dependencies.
Enforces P3C SOP guardrails from `../docs/slicing-sop-and-pitfalls.md`:
  - Automatic P3C pre-flight checks (printer mismatch, Grid/Gyroid warning, PLA aux fan warping,
    leftover PETG temperatures, empty `different_settings_to_system` GUI-reset trap, support/brim audit).
  - Safe `patch` that registers modified global keys in `different_settings_to_system[0]`.
  - Real `--datadir` BambuStudio CLI slice verification (`slice-check`).

Usage:
  python3 bambu_3mf.py inspect path/to/model.3mf [--plate 1] [--geometry] [--json]
  python3 bambu_3mf.py diff old.3mf new.3mf [--all] [--json]
  python3 bambu_3mf.py extract path/to/model.3mf --out /tmp/preview [--plates] [--guides] [--all]
  python3 bambu_3mf.py patch input.3mf -o output.3mf --infill crosshatch --support-snug --support-interface-preset "Bambu PETG HF @BBL P3C"
  python3 bambu_3mf.py build --template base.3mf --stl part.stl -o output.3mf
  python3 bambu_3mf.py compare-slice input.3mf --plate 1 --variant "base:" --variant "crosshatch:--infill crosshatch"
  python3 bambu_3mf.py slice-check path/to/model.3mf [--plate 1]
"""

import argparse
import json
import math
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
NS_PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
NS_BBL = "http://schemas.bambulab.com/package/2021"
NS_MAP = {"m": NS_CORE, "p": NS_PROD}


CORE_PROJECT_KEYS = [
    "printer_model",
    "printer_settings_id",
    "print_settings_id",
    "curr_bed_type",
    "version",
    "layer_height",
    "initial_layer_print_height",
    "wall_loops",
    "top_shell_layers",
    "bottom_shell_layers",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "print_sequence",
    "enable_prime_tower",
    "prime_tower_width",
    "brim_type",
    "brim_width",
    "brim_object_gap",
    "enable_support",
    "support_type",
    "support_style",
    "support_threshold_angle",
    "support_top_z_distance",
    "support_interface_filament",
    "support_interface_top_layers",
    "support_interface_spacing",
    "support_on_build_plate_only",
    "raft_layers",
    "seam_position",
    "wall_generator",
    "wall_sequence",
    "detect_thin_wall",
    "enable_overhang_speed",
    "outer_wall_speed",
    "inner_wall_speed",
    "sparse_infill_speed",
    "xy_contour_compensation",
    "xy_hole_compensation",
    "different_settings_to_system",
]

NOISY_DIFF_KEYS = {
    "version",
    "upward_compatible_machine",
    "flush_volumes_matrix",
    "flush_volumes_vector",
    "filament_ids",
    "filament_settings_id",
}

DEFAULT_BAMBU_CLI_PATHS = [
    r"C:\Program Files\Bambu Studio\bambu-studio.exe",
    r"C:\Program Files (x86)\Bambu Studio\bambu-studio.exe",
    "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio",
    shutil.which("BambuStudio") or "",
    shutil.which("bambu-studio") or "",
]


DEFAULT_BAMBU_PROFILES_ROOTS = [
    r"C:\Program Files\Bambu Studio\resources\profiles\BBL\filament",
    r"C:\Program Files (x86)\Bambu Studio\resources\profiles\BBL\filament",
    "/Applications/BambuStudio.app/Contents/Resources/profiles/BBL/filament",
]

NON_FILAMENT_LIST_KEYS = {
    "printable_area",
    "bed_exclude_area",
    "head_wrap_detect_zone",
    "extruder_offset",
    "nozzle_diameter",
    "nozzle_type",
    "wipe_tower_x",
    "wipe_tower_y",
    "print_compatible_printers",
    "upward_compatible_machine",
    "compatible_printers",
    "outer_wall_speed",
    "inner_wall_speed",
    "sparse_infill_speed",
    "initial_layer_speed",
    "initial_layer_infill_speed",
    "bridge_speed",
    "different_settings_to_system",
    "inherits_group",
    "flush_volumes_matrix",
    "filament_nozzle_map",
    "filament_settings_id",
    "filament_colour",
    "filament_ids",
    "filament_type",
    "filament_vendor",
    "filament_map",
    "filament_volume_map",
    "filament_multi_colour",
}


def _find_profiles_root(override: Optional[str] = None) -> Optional[Path]:
    if override:
        p = Path(override)
        return p if p.is_dir() else None
    for cand in DEFAULT_BAMBU_PROFILES_ROOTS:
        p = Path(cand)
        if p.is_dir():
            return p
    return None


def _index_profile_files(profiles_root: Path) -> Dict[str, Path]:
    idx: Dict[str, Path] = {}
    for jp in profiles_root.rglob("*.json"):
        idx.setdefault(jp.stem, jp)
        try:
            data = json.loads(jp.read_text(encoding="utf-8", errors="ignore"))
            nm = data.get("name")
            if isinstance(nm, str) and nm:
                idx.setdefault(nm, jp)
        except Exception:
            pass
    return idx


def _flatten_filament_profile(preset_or_path: str, profiles_root: Optional[Path]) -> Tuple[str, Dict[str, Any]]:
    """Flatten Bambu Studio filament JSON resolving `inherits` and `include` chains."""
    cand_path = Path(preset_or_path)
    idx: Dict[str, Path] = {}
    if profiles_root is not None and profiles_root.is_dir():
        idx = _index_profile_files(profiles_root)

    if cand_path.is_file():
        leaf_path = cand_path
        if profiles_root is None:
            idx = _index_profile_files(cand_path.parent)
    else:
        if preset_or_path not in idx:
            raise FileNotFoundError(
                f"Filament profile '{preset_or_path}' not found"
                + (f" under {profiles_root}" if profiles_root else " (no profiles dir detected; pass --profiles-dir)")
            )
        leaf_path = idx[preset_or_path]

    def _resolve(jp: Path, seen: set) -> Dict[str, Any]:
        key = str(jp.resolve())
        if key in seen:
            return {}
        seen.add(key)
        raw = json.loads(jp.read_text(encoding="utf-8"))
        merged: Dict[str, Any] = {}
        parent_name = raw.get("inherits")
        if isinstance(parent_name, str) and parent_name in idx:
            merged.update(_resolve(idx[parent_name], seen))
        for inc_name in _as_list(raw.get("include")):
            if isinstance(inc_name, str) and inc_name in idx:
                merged.update(_resolve(idx[inc_name], seen))
        merged.update(raw)
        return merged

    flat = _resolve(leaf_path, set())
    preset_name = str(flat.get("name") or leaf_path.stem)
    return preset_name, flat


def _append_filament_slot(
    project: Dict[str, Any],
    ms_root: ET.Element,
    profile: Dict[str, Any],
    preset_name: str,
    colour: str = "#8A75D1",
) -> int:
    """Append a new filament slot to project_settings.config and model_settings.config plates."""
    existing_ids = [str(x) for x in _as_list(project.get("filament_settings_id"))]
    for i, sid in enumerate(existing_ids):
        if sid == preset_name:
            return i + 1

    old_n = max(len(_as_list(project.get("filament_type"))), len(existing_ids), 1)
    new_n = old_n + 1

    # Explicit metadata keys
    def _append_str(key: str, val: str) -> None:
        arr = [str(x) for x in _as_list(project.get(key))]
        while len(arr) < old_n:
            arr.append(val)
        arr.append(val)
        project[key] = arr

    _append_str("filament_settings_id", preset_name)
    _append_str("filament_colour", colour)
    _append_str("filament_multi_colour", colour)
    setting_id = str(profile.get("setting_id") or "").split("_")[0]
    _append_str("filament_ids", setting_id)
    _append_str("filament_type", str(_idx(profile.get("filament_type"), 0, "PETG")))
    _append_str("filament_vendor", str(_idx(profile.get("filament_vendor"), 0, "Bambu Lab")))
    _append_str("filament_map", "1")
    _append_str("filament_volume_map", "0")

    # Expand flush_volumes_matrix: old_n^2 -> new_n^2
    old_mat = [str(x) for x in _as_list(project.get("flush_volumes_matrix"))]
    if len(old_mat) == old_n * old_n:
        new_mat: List[str] = []
        for r in range(new_n):
            for c in range(new_n):
                if r < old_n and c < old_n:
                    new_mat.append(old_mat[r * old_n + c])
                elif r == c:
                    new_mat.append("0")
                else:
                    new_mat.append("650")
        project["flush_volumes_matrix"] = new_mat

    # Expand different_settings_to_system / inherits_group: insert "" before last (machine) entry
    for meta_key in ("different_settings_to_system", "inherits_group"):
        if isinstance(project.get(meta_key), list):
            arr = [str(x) for x in project[meta_key]]
            if len(arr) == old_n + 2:
                arr.insert(old_n + 1, "")
                project[meta_key] = arr

    # Expand filament_nozzle_map conservatively if present
    if isinstance(project.get("filament_nozzle_map"), list):
        fnm = [str(x) for x in project["filament_nozzle_map"]]
        if len(fnm) == old_n:
            fnm.append("1")
            project["filament_nozzle_map"] = fnm

    # Expand remaining filament arrays (1*N, 2*N, 4*N, 8*N)
    for k, v in list(project.items()):
        if not isinstance(v, list) or k in NON_FILAMENT_LIST_KEYS:
            continue
        if k.startswith(("machine_", "overhang_")):
            continue
        ln = len(v)
        pv = _as_list(profile.get(k)) if k in profile else []
        if ln == old_n:
            val = str(pv[0]) if pv else (str(v[-1]) if v else "")
            v.append(val)
        elif ln == 2 * old_n:
            if len(pv) >= 2:
                v.extend([str(pv[0]), str(pv[1])])
            elif len(pv) == 1:
                v.extend([str(pv[0]), str(pv[0])])
            else:
                v.extend([str(v[-2]), str(v[-1])])
        elif ln == 4 * old_n:
            if len(pv) >= 4:
                v.extend([str(x) for x in pv[:4]])
            else:
                v.extend([str(x) for x in v[-4:]])
        elif ln == 8 * old_n:
            if len(pv) >= 8:
                v.extend([str(x) for x in pv[:8]])
            else:
                v.extend([str(x) for x in v[-8:]])

    # Sync plate filament_maps / filament_volume_maps in model_settings.config
    for pl in ms_root.findall("plate"):
        for m in pl.findall("metadata"):
            mk = m.attrib.get("key")
            if mk == "filament_maps":
                parts = [p for p in (m.attrib.get("value") or "").split() if p]
                while len(parts) < new_n:
                    parts.append("1")
                m.attrib["value"] = " ".join(parts)
            elif mk == "filament_volume_maps":
                parts = [p for p in (m.attrib.get("value") or "").split() if p]
                while len(parts) < new_n:
                    parts.append("0")
                m.attrib["value"] = " ".join(parts)

    return new_n


def _scan_paint_colors(zf: zipfile.ZipFile) -> Dict[str, Any]:
    """Scan per-triangle `paint_color` attributes across 3D model XML files."""
    re_paint = re.compile(r'paint_color="([^"]+)"')
    codes: Counter = Counter()
    files_with_paint: List[str] = []
    total = 0
    for name in sorted(zf.namelist()):
        if not (name == "3D/3dmodel.model" or (name.startswith("3D/Objects/") and name.endswith(".model"))):
            continue
        raw = zf.read(name).decode("utf-8", errors="ignore")
        if "paint_color=" not in raw:
            continue
        matches = re_paint.findall(raw)
        if matches:
            files_with_paint.append(name)
            total += len(matches)
            codes.update(matches)
    return {
        "total_painted_triangles": total,
        "paint_codes": dict(codes.most_common(16)),
        "files_with_paint": files_with_paint,
    }


def _sum_weight_string(raw: str) -> Tuple[Optional[float], str]:
    """Sum a comma-separated filament weight string (e.g. '27.56,25.03') into (total_float, '52.59')."""
    cleaned = raw.strip()
    if not cleaned:
        return None, ""
    vals: List[float] = []
    for tok in cleaned.split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            vals.append(float(tok))
        except ValueError:
            continue
    if not vals:
        return None, cleaned
    total = sum(vals)
    return round(total, 2), f"{total:.2f}"


def _parse_gcode_metrics(text: str) -> Dict[str, Any]:
    """Extract summary timing, weight, layers, tool changes, and key effective settings from G-code."""
    m_model_t = re.search(r";\s*model printing time:\s*([^;\n]+)", text)
    m_total_t = re.search(r";\s*total estimated time:\s*([^\n]+)", text)
    m_wt = re.search(r";\s*total filament weight \[g\]\s*:\s*([^\n]+)", text)
    m_layers = re.search(r";\s*total layer number:\s*([^\n]+)", text)
    m_flush = re.search(r";\s*filament used \[g\]\s*:\s*([^\n]+)", text)
    raw_wt = m_wt.group(1).strip() if m_wt else ""
    wt_sum, wt_str = _sum_weight_string(raw_wt) if raw_wt else (None, "")
    changes = len(re.findall(r"^\s*M620\s+S\d+", text, flags=re.M))
    if changes > 0:
        changes = max(0, changes - 1)
    else:
        changes = len(re.findall(r";\s*change filament", text, flags=re.I))

    effective: Dict[str, str] = {}
    for k in [
        "sparse_infill_pattern",
        "support_on_build_plate_only",
        "support_type",
        "support_style",
        "support_interface_filament",
        "support_top_z_distance",
        "xy_hole_compensation",
        "brim_type",
        "curr_bed_type",
        "nozzle_temperature",
        "different_settings_to_system",
    ]:
        m = re.search(rf"^;\s*{k}\s*=\s*(.+)$", text, flags=re.M)
        if m:
            effective[k] = m.group(1).strip()

    return {
        "model_time": m_model_t.group(1).strip() if m_model_t else "",
        "total_time": m_total_t.group(1).strip() if m_total_t else "",
        "total_weight_g": wt_str,
        "total_weight_sum_g": wt_sum,
        "total_weight_raw": raw_wt,
        "filament_weights_raw": m_flush.group(1).strip() if m_flush else "",
        "layers": int(m_layers.group(1).strip()) if m_layers and m_layers.group(1).strip().isdigit() else None,
        "filament_changes": changes,
        "has_brim": ("; FEATURE: Brim" in text or ";TYPE:Skirt/Brim" in text),
        "effective": effective,
    }


def _inspect_embedded_gcodes(path: Path, zf: zipfile.ZipFile, plate_filter: Optional[int] = None) -> List[Dict[str, Any]]:
    """Inspect embedded Metadata/plate_*.gcode files inside a .gcode.3mf archive."""
    results: List[Dict[str, Any]] = []
    for name in sorted(zf.namelist()):
        m = re.match(r"^Metadata/plate_(\d+)\.gcode$", name)
        if not m:
            continue
        pidx = int(m.group(1))
        if plate_filter is not None and pidx != plate_filter:
            continue
        text = zf.read(name).decode("utf-8", errors="ignore")
        metrics = _parse_gcode_metrics(text)
        entry: Dict[str, Any] = {"plate": pidx, "entry": name, **metrics}
        try:
            geom = _analyze_plate_geometry(path, plate_id=pidx)
            entry["spatial"] = _verify_gcode_spatial(text, geom)
        except Exception as exc:
            entry["spatial_error"] = str(exc)
        results.append(entry)
    return results


def _load_stl(path: Path) -> Tuple[List[Tuple[float, float, float]], List[Tuple[int, int, int]]]:
    """Load binary or ASCII STL using pure stdlib and deduplicate vertices."""
    data = path.read_bytes()
    is_binary = False
    if len(data) >= 84:
        tri_count = struct.unpack_from("<I", data, 80)[0]
        if 84 + tri_count * 50 == len(data):
            is_binary = True

    vert_map: Dict[Tuple[float, float, float], int] = {}
    verts: List[Tuple[float, float, float]] = []
    tris: List[Tuple[int, int, int]] = []

    def _add_v(x: float, y: float, z: float) -> int:
        key = (round(x, 5), round(y, 5), round(z, 5))
        idx = vert_map.get(key)
        if idx is None:
            idx = len(verts)
            vert_map[key] = idx
            verts.append((float(x), float(y), float(z)))
        return idx

    if is_binary:
        tri_count = struct.unpack_from("<I", data, 80)[0]
        offset = 84
        for _ in range(tri_count):
            # skip 12-byte normal
            v0 = struct.unpack_from("<3f", data, offset + 12)
            v1 = struct.unpack_from("<3f", data, offset + 24)
            v2 = struct.unpack_from("<3f", data, offset + 36)
            offset += 50
            i0, i1, i2 = _add_v(*v0), _add_v(*v1), _add_v(*v2)
            if i0 != i1 and i1 != i2 and i0 != i2:
                tris.append((i0, i1, i2))
    else:
        text = data.decode("utf-8", errors="ignore")
        tri_buf: List[int] = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("vertex "):
                parts = s.split()
                if len(parts) >= 4:
                    tri_buf.append(_add_v(float(parts[1]), float(parts[2]), float(parts[3])))
                    if len(tri_buf) == 3:
                        if len(set(tri_buf)) == 3:
                            tris.append((tri_buf[0], tri_buf[1], tri_buf[2]))
                        tri_buf = []
    if not verts or not tris:
        raise ValueError(f"STL contains no valid triangles: {path}")
    return verts, tris


def _parse_stl_spec(spec: str) -> Tuple[Path, int]:
    """Parse '<path.stl>[:<slot>]' safely on Windows drive letters."""
    slot = 1
    m = re.match(r"^(.*):(\d+)$", spec)
    if m and Path(m.group(1)).suffix.lower() == ".stl":
        return Path(m.group(1)), max(1, int(m.group(2)))
    return Path(spec), slot


def _parse_variant_spec(spec: str) -> Tuple[str, List[str]]:
    if ":" not in spec:
        raise ValueError(f"Invalid --variant '{spec}'. Expected '<name>:<patch flags>'.")
    name, flag_str = spec.split(":", 1)
    name = name.strip() or "variant"
    flags = shlex.split(flag_str, posix=True) if flag_str.strip() else []
    return name, flags


def _default_bambu_datadir() -> str:
    if sys.platform == "win32":
        return os.path.expandvars(r"%APPDATA%\BambuStudio")
    return str(Path.home() / "Library/Application Support/BambuStudio")


def _parse_tf12(t_str: Optional[str]) -> List[float]:
    """Parse 3MF 12-float column-major 3x4 affine transform."""
    if not t_str:
        return [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
    vals = [float(x) for x in t_str.strip().split()]
    if len(vals) != 12:
        raise ValueError(f"Expected 12 floats in 3MF transform, got {len(vals)}")
    return vals


def _fmt_tf12(vals: List[float]) -> str:
    return " ".join(f"{v:.8g}" for v in vals)


def _mul_tf12(a: List[float], b: List[float]) -> List[float]:
    """Compose 3MF affine transforms (world = item_tf @ comp_tf)."""
    # Column-major 3x4: x' = m0*x + m3*y + m6*z + m9, etc.
    out = [0.0] * 12
    for col in range(3):
        bc0, bc1, bc2 = b[col * 3], b[col * 3 + 1], b[col * 3 + 2]
        out[col * 3 + 0] = a[0] * bc0 + a[3] * bc1 + a[6] * bc2
        out[col * 3 + 1] = a[1] * bc0 + a[4] * bc1 + a[7] * bc2
        out[col * 3 + 2] = a[2] * bc0 + a[5] * bc1 + a[8] * bc2
    bx, by, bz = b[9], b[10], b[11]
    out[9] = a[0] * bx + a[3] * by + a[6] * bz + a[9]
    out[10] = a[1] * bx + a[4] * by + a[7] * bz + a[10]
    out[11] = a[2] * bx + a[5] * by + a[8] * bz + a[11]
    return out


def _det_tf12(m: List[float]) -> float:
    return (
        m[0] * (m[4] * m[8] - m[7] * m[5])
        - m[3] * (m[1] * m[8] - m[7] * m[2])
        + m[6] * (m[1] * m[5] - m[4] * m[2])
    )


def _apply_tf12(m: List[float], x: float, y: float, z: float) -> Tuple[float, float, float]:
    return (
        m[0] * x + m[3] * y + m[6] * z + m[9],
        m[1] * x + m[4] * y + m[7] * z + m[10],
        m[2] * x + m[5] * y + m[8] * z + m[11],
    )


def _xy_box_edge_gap(a: List[float], b: List[float]) -> float:
    dx = max(0.0, max(a[0] - b[2], b[0] - a[2]))
    dy = max(0.0, max(a[1] - b[3], b[1] - a[3]))
    return math.hypot(dx, dy)


def _load_meshes_from_xml(data: bytes) -> Dict[str, Tuple[List[Tuple[float, float, float]], List[Tuple[int, int, int]]]]:
    root = ET.fromstring(data)
    meshes: Dict[str, Tuple[List[Tuple[float, float, float]], List[Tuple[int, int, int]]]] = {}
    for obj in root.findall(".//m:resources/m:object", NS_MAP):
        mesh = obj.find("m:mesh", NS_MAP)
        if mesh is None:
            continue
        oid = obj.attrib["id"]
        verts = [
            (float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"]))
            for v in mesh.findall("m:vertices/m:vertex", NS_MAP)
        ]
        tris = [
            (int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"]))
            for t in mesh.findall("m:triangles/m:triangle", NS_MAP)
        ]
        if verts and tris:
            meshes[oid] = (verts, tris)
    return meshes


def _analyze_plate_geometry(path: Path, plate_id: Optional[int] = None) -> Dict[str, Any]:
    """Pure-stdlib geometry, modifier coverage, overhang, and XY spacing audit."""
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        proj: Dict[str, Any] = {}
        if "Metadata/project_settings.config" in names:
            proj = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))
        brim_width = _to_float(proj.get("brim_width")) or 5.0

        # Parse model_settings.config for object names, part subtypes, plate filtering
        obj_meta: Dict[str, Dict[str, Any]] = {}
        plate_oids: Optional[set] = None
        if "Metadata/model_settings.config" in names:
            ms_root = ET.fromstring(zf.read("Metadata/model_settings.config"))
            for obj_el in ms_root.findall("object"):
                oid = obj_el.attrib.get("id", "")
                meta = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in obj_el.findall("metadata")}
                parts = {}
                for pt in obj_el.findall("part"):
                    pid = pt.attrib.get("id", "")
                    pm = {m.attrib.get("key", ""): m.attrib.get("value", "") for m in pt.findall("metadata")}
                    pm["subtype"] = pt.attrib.get("subtype", "normal_part")
                    parts[pid] = pm
                obj_meta[oid] = {"meta": meta, "parts": parts}
            if plate_id is not None and plate_id > 0:
                plate_oids = set()
                for pl in ms_root.findall("plate"):
                    pid = next(
                        (m.attrib.get("value") for m in pl.findall("metadata") if m.attrib.get("key") == "plater_id"),
                        "",
                    )
                    if str(pid) == str(plate_id):
                        for inst in pl.findall("model_instance"):
                            oid = next(
                                (m.attrib.get("value") for m in inst.findall("metadata") if m.attrib.get("key") == "object_id"),
                                "",
                            )
                            if oid:
                                plate_oids.add(oid)

        model_xml = zf.read("3D/3dmodel.model")
        model_root = ET.fromstring(model_xml)
        mesh_cache: Dict[str, Dict[str, Any]] = {"3D/3dmodel.model": _load_meshes_from_xml(model_xml)}

        def _get_mesh(rel_path: str, oid: str):
            rp = rel_path.lstrip("/")
            if rp not in mesh_cache:
                mesh_cache[rp] = _load_meshes_from_xml(zf.read(rp)) if rp in names else {}
            return mesh_cache[rp].get(oid)

        res_objs: Dict[str, Dict[str, Any]] = {}
        for obj_el in model_root.findall(".//m:resources/m:object", NS_MAP):
            oid = obj_el.attrib["id"]
            comps = [
                (
                    c.attrib.get(f"{{{NS_PROD}}}path") or "3D/3dmodel.model",
                    c.attrib["objectid"],
                    _parse_tf12(c.attrib.get("transform")),
                )
                for c in obj_el.findall("m:components/m:component", NS_MAP)
            ]
            res_objs[oid] = {"components": comps, "inline": obj_el.find("m:mesh", NS_MAP) is not None}

        cos45 = math.cos(math.radians(45))
        cos30 = math.cos(math.radians(30))
        normal_parts: List[Dict[str, Any]] = []
        modifiers: List[Dict[str, Any]] = []
        objects_out: List[Dict[str, Any]] = []

        for item in model_root.findall(".//m:build/m:item", NS_MAP):
            oid = item.attrib["objectid"]
            if plate_oids is not None and oid not in plate_oids:
                continue
            it_tf = _parse_tf12(item.attrib.get("transform"))
            om = obj_meta.get(oid, {"meta": {}, "parts": {}})
            oname = om["meta"].get("name", f"object_{oid}")
            res = res_objs.get(oid, {"components": [], "inline": False})
            comps = res["components"] or ([("3D/3dmodel.model", oid, _parse_tf12(None))] if res["inline"] else [])

            obj_norm_verts: List[Tuple[str, List[Tuple[float, float, float]]]] = []
            obj_mods: List[Tuple[Dict[str, Any], List[Tuple[float, float, float]]]] = []
            obj_norm_parts: List[Dict[str, Any]] = []

            for cpath, cid, c_tf in comps:
                mesh = _get_mesh(cpath, cid)
                if not mesh:
                    continue
                verts, tris = mesh
                tf = _mul_tf12(it_tf, c_tf)
                det = _det_tf12(tf)
                vw = [_apply_tf12(tf, vx, vy, vz) for vx, vy, vz in verts]

                pm = om["parts"].get(cid, {})
                subtype = pm.get("subtype", "normal_part")
                pname = pm.get("name", f"part_{cid}")

                xs = [p[0] for p in vw]
                ys = [p[1] for p in vw]
                zs = [p[2] for p in vw]
                bbox = [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]

                if subtype == "modifier_part":
                    m_info = {
                        "object_id": oid,
                        "object_name": oname,
                        "part_id": cid,
                        "name": pname,
                        "bbox": [round(v, 2) for v in bbox],
                        "coverage": [],
                    }
                    obj_mods.append((m_info, vw))
                    continue

                bed_area = 0.0
                ov45 = 0.0
                ov30 = 0.0
                flat_down = 0.0
                flat_z_counts: Counter = Counter()
                for i0, i1, i2 in tris:
                    p0, p1, p2 = vw[i0], vw[i1], vw[i2]
                    ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
                    vx_, vy_, vz_ = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
                    cx = uy * vz_ - uz * vy_
                    cy = uz * vx_ - ux * vz_
                    cz = ux * vy_ - uy * vx_
                    nlen = math.sqrt(cx * cx + cy * cy + cz * cz)
                    if nlen <= 1e-12:
                        continue
                    area = 0.5 * nlen
                    nz = cz / nlen
                    z_max_f = max(p0[2], p1[2], p2[2])
                    z_min_f = min(p0[2], p1[2], p2[2])
                    if z_max_f <= 0.15 and nz < -0.95:
                        bed_area += area
                    if z_min_f > 0.3:
                        if nz < -cos45:
                            ov45 += area
                        if nz < -cos30:
                            ov30 += area
                        if nz < -0.98:
                            flat_down += area
                            flat_z_counts[round((p0[2] + p1[2] + p2[2]) / 3.0, 1)] += 1

                bverts = [p for p in vw if p[2] <= 0.5]
                base_bbox = (
                    [
                        round(min(p[0] for p in bverts), 2),
                        round(min(p[1] for p in bverts), 2),
                        round(max(p[0] for p in bverts), 2),
                        round(max(p[1] for p in bverts), 2),
                    ]
                    if bverts
                    else None
                )
                sz = [bbox[3] - bbox[0], bbox[4] - bbox[1], bbox[5] - bbox[2]]
                tall_small = bool(bed_area < 150.0 or (sz[2] > 20.0 and bed_area < 250.0))
                eff_brim = pm.get("brim_type") or om["meta"].get("brim_type") or str(proj.get("brim_type", ""))

                p_info = {
                    "object_id": oid,
                    "object_name": oname,
                    "part_id": cid,
                    "name": pname,
                    "bbox": [round(v, 2) for v in bbox],
                    "size": [round(v, 2) for v in sz],
                    "min_z": round(bbox[2], 3),
                    "det": round(det, 2),
                    "bed_contact_area_mm2": round(bed_area, 1),
                    "base_bbox_xy": base_bbox,
                    "tall_small_base_risk": tall_small,
                    "effective_brim_type": eff_brim,
                    "overhang_45_mm2": round(ov45, 1),
                    "overhang_30_mm2": round(ov30, 1),
                    "flat_down_mm2": round(flat_down, 1),
                    "flat_down_z_heights": [z for z, _ in flat_z_counts.most_common(6)],
                }
                obj_norm_parts.append(p_info)
                obj_norm_verts.append((pname, vw))
                normal_parts.append(p_info)

            for m_info, mverts in obj_mods:
                mx0, my0, mz0, mx1, my1, mz1 = m_info["bbox"]
                for pname, pverts in obj_norm_verts:
                    in_z = [p for p in pverts if mz0 - 1e-3 <= p[2] <= mz1 + 1e-3]
                    if not in_z:
                        continue
                    in_xy = sum(
                        1
                        for p in in_z
                        if mx0 - 1e-3 <= p[0] <= mx1 + 1e-3 and my0 - 1e-3 <= p[1] <= my1 + 1e-3
                    )
                    m_info["coverage"].append(
                        {"part_name": pname, "verts_in_z_span": len(in_z), "inside_xy_pct": round(100.0 * in_xy / len(in_z), 1)}
                    )
                modifiers.append(m_info)

            obbox = None
            if obj_norm_parts:
                obbox = [
                    round(min(p["bbox"][0] for p in obj_norm_parts), 2),
                    round(min(p["bbox"][1] for p in obj_norm_parts), 2),
                    round(min(p["bbox"][2] for p in obj_norm_parts), 2),
                    round(max(p["bbox"][3] for p in obj_norm_parts), 2),
                    round(max(p["bbox"][4] for p in obj_norm_parts), 2),
                    round(max(p["bbox"][5] for p in obj_norm_parts), 2),
                ]
            objects_out.append({"object_id": oid, "name": oname, "bbox": obbox, "normal_parts": obj_norm_parts, "modifiers": [m for m, _ in obj_mods]})

        min_3d_gap = None
        min_base_gap = None
        tight_pairs: List[Dict[str, Any]] = []
        for i in range(len(normal_parts)):
            for j in range(i + 1, len(normal_parts)):
                pi, pj = normal_parts[i], normal_parts[j]
                label = f"{pi['object_name']}/{pi['name']} <-> {pj['object_name']}/{pj['name']}"
                g3 = _xy_box_edge_gap(
                    [pi["bbox"][0], pi["bbox"][1], pi["bbox"][3], pi["bbox"][4]],
                    [pj["bbox"][0], pj["bbox"][1], pj["bbox"][3], pj["bbox"][4]],
                )
                if min_3d_gap is None or g3 < min_3d_gap["gap_mm"]:
                    min_3d_gap = {"pair": label, "gap_mm": round(g3, 2)}
                bi, bj = pi["base_bbox_xy"], pj["base_bbox_xy"]
                if bi and bj:
                    gb = _xy_box_edge_gap(bi, bj)
                    if min_base_gap is None or gb < min_base_gap["gap_mm"]:
                        min_base_gap = {"pair": label, "gap_mm": round(gb, 2)}
                    if gb < 2.0 * brim_width + 1.0:
                        tight_pairs.append({"pair": label, "gap_mm": round(gb, 2)})

        return {
            "brim_width": brim_width,
            "objects": objects_out,
            "normal_parts": normal_parts,
            "modifiers": modifiers,
            "min_3d_xy_gap": min_3d_gap,
            "min_base_xy_gap": min_base_gap,
            "tight_base_pairs": tight_pairs,
        }


def _evaluate_geometry_findings(geom: Dict[str, Any]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    risky_auto = [
        f"{p['object_name']}/{p['name']}({p['bed_contact_area_mm2']}mm²,H={p['size'][2]:.1f}mm,brim={p['effective_brim_type']})"
        for p in geom["normal_parts"]
        if p["tall_small_base_risk"] and p["effective_brim_type"] in ("auto_brim", "no_brim", "")
    ]
    if risky_auto:
        out.append({
            "level": "WARN",
            "code": "GEO_BRIM_RISK",
            "message": "瘦高/小底面件未锁定外侧 Brim（建议改用 outer_only 5mm 并用 slice-check 实测 Layer 1）: " + "; ".join(risky_auto),
        })
    if geom["tight_base_pairs"]:
        bw = geom["brim_width"]
        pairs_s = "; ".join(f"{t['pair']}({t['gap_mm']}mm)" for t in geom["tight_base_pairs"])
        out.append({
            "level": "WARN",
            "code": "GEO_BRIM_SPACING",
            "message": f"底面间距小于 2×Brim+1 ({2 * bw + 1:.1f}mm)，开 Brim 易粘连: {pairs_s}",
        })
    floating = [f"{p['object_name']}/{p['name']}(min_z={p['min_z']}mm)" for p in geom["normal_parts"] if abs(p["min_z"]) > 0.05]
    if floating:
        out.append({"level": "WARN", "code": "GEO_FLOATING", "message": "存在未贴床部件: " + ", ".join(floating)})
    mirrored = [f"{p['object_name']}/{p['name']}(det={p['det']})" for p in geom["normal_parts"] if p["det"] <= 0]
    if mirrored:
        out.append({"level": "WARN", "code": "GEO_MIRROR", "message": "检测到非正行列式（镜像翻转）: " + ", ".join(mirrored)})
    partial_mods = [
        f"{m['object_name']}/{m['name']}->{c['part_name']}({c['inside_xy_pct']}%)"
        for m in geom["modifiers"]
        for c in m["coverage"]
        if 0.0 < c["inside_xy_pct"] < 100.0
    ]
    if partial_mods:
        out.append({"level": "WARN", "code": "GEO_MODIFIER_PARTIAL", "message": "修改器未完全覆盖同组零件 XY 范围: " + "; ".join(partial_mods)})
    return out


def _verify_gcode_spatial(gcode_text: str, geom: Dict[str, Any]) -> Dict[str, Any]:
    """Verify Layer 1 Brim per part and all-layer Support per object spatially from G-code."""
    parts = gcode_text.split("; CHANGE_LAYER\n")
    l1_text = parts[1] if len(parts) > 2 else ""
    re_x = re.compile(r"X(-?[0-9]+(?:\.[0-9]+)?)")
    re_y = re.compile(r"Y(-?[0-9]+(?:\.[0-9]+)?)")

    brim_pts: List[Tuple[float, float]] = []
    cur_feat = ""
    x = y = None
    for line in l1_text.splitlines():
        if line.startswith("; FEATURE: "):
            cur_feat = line[11:].strip()
        elif cur_feat == "Brim" and line.startswith("G1 ") and "E" in line:
            mx, my = re_x.search(line), re_y.search(line)
            if mx:
                x = float(mx.group(1))
            if my:
                y = float(my.group(1))
            if x is not None and y is not None:
                brim_pts.append((x, y))

    margin = geom["brim_width"] + 1.5
    brim_by_part = []
    for p in geom["normal_parts"]:
        box = p["base_bbox_xy"]
        if not box or not brim_pts:
            cnt = 0
        else:
            x0, y0, x1, y1 = box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin
            cnt = sum(1 for bx, by in brim_pts if x0 <= bx <= x1 and y0 <= by <= y1)
        brim_by_part.append({
            "part": f"{p['object_name']}/{p['name']}",
            "has_brim": cnt >= 10,
            "nearby_pts": cnt,
            "risk": p["tall_small_base_risk"],
        })

    # All-layer Support by object XY bbox (+5mm margin)
    obj_sup_z: Dict[str, set] = {o["name"]: set() for o in geom["objects"]}
    obj_boxes = [
        (o["name"], [o["bbox"][0] - 5.0, o["bbox"][1] - 5.0, o["bbox"][3] + 5.0, o["bbox"][4] + 5.0])
        for o in geom["objects"]
        if o["bbox"]
    ]
    cur_z = 0.0
    cur_feat = ""
    x = y = None
    for line in gcode_text.splitlines():
        if line.startswith("; Z_HEIGHT: "):
            try:
                cur_z = float(line[12:].strip())
            except ValueError:
                pass
        elif line.startswith("; FEATURE: "):
            cur_feat = line[11:].strip()
        elif "Support" in cur_feat and line.startswith("G1 ") and "E" in line:
            mx, my = re_x.search(line), re_y.search(line)
            if mx:
                x = float(mx.group(1))
            if my:
                y = float(my.group(1))
            if x is not None and y is not None:
                for oname, ob in obj_boxes:
                    if ob[0] <= x <= ob[2] and ob[1] <= y <= ob[3]:
                        obj_sup_z[oname].add(round(cur_z, 2))

    support_by_object = {
        oname: {"layers": len(zs), "z_min": min(zs) if zs else None, "z_max": max(zs) if zs else None}
        for oname, zs in obj_sup_z.items()
    }
    return {
        "layer1_brim_total_pts": len(brim_pts),
        "brim_by_part": brim_by_part,
        "support_by_object": support_by_object,
    }


def _parse_oid_pair(spec: str, flag: str) -> Tuple[str, float, float]:
    if ":" not in spec or "," not in spec:
        raise ValueError(f"Invalid {flag} '{spec}'. Expected '<object_id>:<x>,<y>'.")
    oid, rest = spec.split(":", 1)
    xs, ys = rest.split(",", 1)
    return oid.strip(), float(xs.strip()), float(ys.strip())


def _as_list(val: Any) -> List[Any]:
    if val is None:
        return []
    return val if isinstance(val, list) else [val]


def _idx(val: Any, i: int, default: Any = None) -> Any:
    lst = _as_list(val)
    if i < len(lst):
        return lst[i]
    return lst[0] if lst else default


def _filament_idx(val: Any, i: int, slot_count: int, default: Any = None) -> Any:
    """Index filament list, handling P3C dual-nozzle arrays of length 2 * slot_count."""
    lst = _as_list(val)
    if slot_count > 0 and len(lst) == 2 * slot_count:
        return lst[i * 2]
    return _idx(val, i, default)


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(str(val).strip().rstrip("%"))
    except ValueError:
        return None


def load_3mf_summary(path: Path) -> Dict[str, Any]:
    """Parse key metadata from a Bambu Studio .3mf archive."""
    if not path.exists():
        raise FileNotFoundError(f"3MF file not found: {path}")

    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        project: Dict[str, Any] = {}
        if "Metadata/project_settings.config" in names:
            project = json.loads(zf.read("Metadata/project_settings.config").decode("utf-8"))

        # Parse filaments
        f_types = _as_list(project.get("filament_type"))
        f_colors = _as_list(project.get("filament_colour"))
        f_presets = _as_list(project.get("filament_settings_id"))
        slot_count = max(len(f_types), len(f_colors), len(f_presets))
        filaments = []
        for i in range(slot_count):
            filaments.append(
                {
                    "slot": i + 1,
                    "type": _idx(f_types, i, ""),
                    "color": _idx(f_colors, i, ""),
                    "preset": _idx(f_presets, i, ""),
                    "nozzle_temp": _filament_idx(project.get("nozzle_temperature"), i, slot_count),
                    "nozzle_temp_initial": _filament_idx(project.get("nozzle_temperature_initial_layer"), i, slot_count),
                    "bed_temp_textured": _idx(project.get("textured_plate_temp"), i),
                    "bed_temp_textured_initial": _idx(project.get("textured_plate_temp_initial_layer"), i),
                    "fan_min": _idx(project.get("fan_min_speed"), i),
                    "fan_max": _idx(project.get("fan_max_speed"), i),
                    "aux_fan": _idx(project.get("additional_cooling_fan_speed"), i),
                    "slow_down_cooling": _idx(project.get("slow_down_for_layer_cooling"), i),
                    "layer_time": _idx(project.get("slow_down_layer_time"), i),
                }
            )

        # Parse model_settings.config
        objects: Dict[str, Dict[str, Any]] = {}
        plates: List[Dict[str, Any]] = []
        if "Metadata/model_settings.config" in names:
            ms_root = ET.fromstring(zf.read("Metadata/model_settings.config"))
            for obj in ms_root.findall("object"):
                oid = obj.attrib.get("id", "")
                meta = {
                    m.attrib.get("key"): m.attrib.get("value")
                    for m in obj.findall("metadata")
                    if m.attrib.get("key")
                }
                parts = []
                modifier_count = 0
                part_extruders = set()
                for pt in obj.findall("part"):
                    subtype = pt.attrib.get("subtype", "normal_part")
                    pm = {
                        m.attrib.get("key"): m.attrib.get("value")
                        for m in pt.findall("metadata")
                        if m.attrib.get("key")
                    }
                    if subtype == "modifier_part":
                        modifier_count += 1
                    ex = pm.get("extruder")
                    if ex and subtype != "modifier_part":
                        part_extruders.add(str(ex))
                    parts.append(
                        {
                            "id": pt.attrib.get("id", ""),
                            "name": pm.get("name", ""),
                            "subtype": subtype,
                            "extruder": ex,
                            "overrides": {
                                k: v
                                for k, v in pm.items()
                                if k not in {"name", "extruder", "matrix"} and not k.startswith("source_")
                            },
                        }
                    )
                obj_extr = meta.get("extruder")
                effective_extruders = sorted(
                    part_extruders if part_extruders else ({str(obj_extr)} if obj_extr else set()),
                    key=lambda x: int(x) if x.isdigit() else 999,
                )
                overrides = {k: v for k, v in meta.items() if k not in {"name", "extruder"}}
                objects[oid] = {
                    "id": oid,
                    "name": meta.get("name", ""),
                    "extruder": obj_extr,
                    "effective_extruders": effective_extruders,
                    "is_multicolor": len(effective_extruders) > 1,
                    "modifier_count": modifier_count,
                    "overrides": overrides,
                    "parts": parts,
                }

            for pl in ms_root.findall("plate"):
                pm = {
                    m.attrib.get("key"): m.attrib.get("value")
                    for m in pl.findall("metadata")
                    if m.attrib.get("key")
                }
                pid = pm.get("plater_id", "")
                inst_objs = []
                plate_extruders = set()
                for inst in pl.findall("model_instance"):
                    im = {
                        m.attrib.get("key"): m.attrib.get("value")
                        for m in inst.findall("metadata")
                        if m.attrib.get("key")
                    }
                    oid = im.get("object_id", "")
                    obj_rec = objects.get(oid, {"id": oid, "name": oid, "effective_extruders": [], "overrides": {}})
                    for e in obj_rec.get("effective_extruders", []):
                        plate_extruders.add(e)
                    inst_objs.append(obj_rec)
                plates.append(
                    {
                        "id": pid,
                        "name": pm.get("plater_name", ""),
                        "filament_maps": pm.get("filament_maps", ""),
                        "used_slots": sorted(plate_extruders, key=lambda x: int(x) if x.isdigit() else 999),
                        "objects": inst_objs,
                    }
                )

        # Parse slice_info.config if sliced
        slice_plates = []
        if "Metadata/slice_info.config" in names:
            si_root = ET.fromstring(zf.read("Metadata/slice_info.config"))
            for pl in si_root.findall("plate"):
                pmeta = {
                    m.attrib.get("key"): m.attrib.get("value")
                    for m in pl.findall("metadata")
                    if m.attrib.get("key")
                }
                pfils = [dict(f.attrib) for f in pl.findall("filament")]
                slice_plates.append({"meta": pmeta, "filaments": pfils})

        # Auxiliaries & previews
        previews = sorted(
            n for n in names if re.match(r"^Metadata/plate_\d+\.png$", n)
        )
        guides = sorted(
            n for n in names if n.startswith("Auxiliaries/") and not n.startswith("Auxiliaries/.thumbnails/")
        )
        paint_summary = _scan_paint_colors(zf)
        embedded_gcodes = _inspect_embedded_gcodes(path, zf, plate_filter=None)

    global_settings = {k: project.get(k) for k in CORE_PROJECT_KEYS if k in project}
    return {
        "file": str(path),
        "global": global_settings,
        "raw_project": project,
        "filaments": filaments,
        "plates": plates,
        "slice_info": slice_plates,
        "previews": previews,
        "auxiliaries": guides,
        "paint_summary": paint_summary,
        "embedded_gcodes": embedded_gcodes,
    }


def run_preflight_checks(summary: Dict[str, Any], target_printer: str = "P3C") -> List[Dict[str, str]]:
    """Evaluate Bambu Lab P3C SOP pre-flight checks and return structured findings."""
    findings: List[Dict[str, str]] = []
    g = summary["global"]
    filaments = summary["filaments"]
    plates = summary["plates"]

    # 1. Printer compatibility
    printer_id = str(g.get("printer_settings_id") or g.get("printer_model") or "")
    if target_printer and target_printer.upper() not in printer_id.upper():
        findings.append(
            {
                "level": "ERROR",
                "code": "PRINTER_MISMATCH",
                "message": f"机型预设为 '{printer_id}'，与目标机型 {target_printer} 不匹配（发送打印会报错）。请先在 Prepare 左上角切换至 Bambu Lab {target_printer} 0.4 nozzle 并点 Transfer。",
            }
        )

    # 2. Infill pattern check (Red Line #4)
    infill = str(g.get("sparse_infill_pattern") or "").lower()
    if infill == "grid":
        findings.append(
            {
                "level": "WARN",
                "code": "INFILL_GRID",
                "message": "填充图案为 Grid（网格），同层十字交叉易在 P3C 高速下刮喷嘴撞件；建议改为 Cross Hatch（日常首选）或 Gyroid（承重/TPU）。",
            }
        )
    elif infill == "gyroid":
        findings.append(
            {
                "level": "INFO",
                "code": "INFILL_GYROID",
                "message": "填充图案为 Gyroid（螺旋体）：各向受力极佳，但在 P3C 高加速度下易共振偏吵；如为普通外壳件可改 Cross Hatch，如保留 Gyroid 建议将 Sparse infill 加速度降至 50%。",
            }
        )

    # 3. Used slots & filament checks
    used_slots = set()
    for pl in plates:
        for s in pl.get("used_slots", []):
            if str(s).isdigit():
                used_slots.add(int(s))

    for f in filaments:
        slot = f["slot"]
        if used_slots and slot not in used_slots:
            continue
        ftype = str(f.get("type") or "").upper()
        ntemp = _to_float(f.get("nozzle_temp"))
        btemp = _to_float(f.get("bed_temp_textured"))
        aux = _to_float(f.get("aux_fan"))

        if ftype == "PLA":
            if ntemp is not None and ntemp > 235:
                findings.append(
                    {
                        "level": "ERROR",
                        "code": "PLA_TEMP_TOO_HIGH",
                        "message": f"槽位 {slot} 为 PLA 但喷嘴温度高达 {ntemp:.0f}°C（疑似残留 PETG 温度）。",
                    }
                )
            if btemp is not None and btemp > 65:
                findings.append(
                    {
                        "level": "WARN",
                        "code": "PLA_BED_TOO_HIGH",
                        "message": f"槽位 {slot} 为 PLA 但热床温度为 {btemp:.0f}°C（常规纹理 PEI 为 55°C）。",
                    }
                )
            if aux is not None and aux >= 50:
                findings.append(
                    {
                        "level": "WARN",
                        "code": "PLA_AUX_FAN_HIGH",
                        "message": f"槽位 {slot}（PLA）辅助风扇为 {aux:.0f}%，大底面/薄壁件左侧易被吹翘；建议在 Filament → Cooling → Auxiliary part cooling fan 降至 0%–20%。",
                    }
                )
            sd_cool = str(f.get("slow_down_cooling") or "1")
            ltime = _to_float(f.get("layer_time"))
            if sd_cool == "0" or (ltime is not None and ltime < 6):
                findings.append(
                    {
                        "level": "INFO",
                        "code": "PLA_LAYER_TIME_SHORT",
                        "message": f"槽位 {slot}（PLA）最小层冷却时间偏短（slow_down={sd_cool}, layer_time={ltime}s）；打印细高立柱/飞檐等小截面结构易过热变疙瘩，精细件建议提至 8s 并前门留缝/揭顶盖。",
                    }
                )

    # 3.5 Raft & Wall sequence checks (bottom spaghetti / curved overhang guardrails)
    raft_layers = _to_float(g.get("raft_layers"))
    if raft_layers is not None and raft_layers > 0:
        findings.append(
            {
                "level": "WARN",
                "code": "RAFT_ENABLED",
                "message": f"全局开启了底筏（raft_layers={int(raft_layers)}），会导致整个底面出现支撑接触面一样的粗糙/面条感；非特殊需求建议在 Support → Raft 将 Raft layers 设为 0。",
            }
        )

    wall_seq = str(g.get("wall_sequence") or "").lower()
    if wall_seq.startswith("outer"):
        findings.append(
            {
                "level": "WARN",
                "code": "WALL_ORDER_OUTER_FIRST",
                "message": f"墙打印顺序为 '{g.get('wall_sequence')}'（先外后内），在圆弧悬垂/斜坡处极易拉直脱轨炒面；建议在 Quality → Order of walls 改回 Inner/Outer。",
            }
        )

    # 4. Global auto_brim & object-level support / multicolor audit
    if str(g.get("brim_type") or "") == "auto_brim":
        findings.append(
            {
                "level": "INFO",
                "code": "AUTO_BRIM",
                "message": "全局 Brim 为 auto_brim（Red Line #3：对瘦高件/小底面件常不生效，高风险件建议显式设对象级 Outer brim only 5mm）。",
            }
        )

    global_sup = str(g.get("enable_support") or "0") == "1"
    global_top_z = _to_float(g.get("support_top_z_distance"))
    global_iface_layers = _to_float(g.get("support_interface_top_layers"))
    global_iface_spacing = _to_float(g.get("support_interface_spacing"))
    global_iface_slot = str(g.get("support_interface_filament") or "0")
    slot_type_map = {str(f["slot"]): str(f.get("type") or "").upper() for f in filaments}

    any_support_enabled = global_sup
    for pl in plates:
        for obj in pl["objects"]:
            ov = obj.get("overrides", {})
            obj_sup = str(ov.get("enable_support", "1" if global_sup else "0")) == "1"
            if obj_sup:
                any_support_enabled = True
                tz = _to_float(ov.get("support_top_z_distance"))
                eff_tz = tz if tz is not None else global_top_z
                iface_slot = str(ov.get("support_interface_filament") or global_iface_slot)
                obj_slots = obj.get("effective_extruders") or []
                main_type = slot_type_map.get(str(obj_slots[0]), "") if obj_slots else ""
                iface_type = slot_type_map.get(iface_slot, "") if iface_slot != "0" else main_type
                is_hetero = bool(iface_slot != "0" and main_type and iface_type and iface_type != main_type)

                if is_hetero:
                    if eff_tz is not None and eff_tz > 0.01:
                        findings.append(
                            {
                                "level": "INFO",
                                "code": "SUPPORT_HETEROGENEOUS_ZERO_Z",
                                "message": f"Plate {pl['id']} 对象 '{obj['name']}' 使用异质支撑接触面（{main_type} + 槽{iface_slot} {iface_type}），当前 Top Z={eff_tz:.2f}mm；P3C 多头可直接设 Top Z=0mm、Top interface spacing=0mm 获得热床级平整底面。",
                            }
                        )
                elif eff_tz is not None and eff_tz < 0.15:
                    findings.append(
                        {
                            "level": "WARN",
                            "code": "SUPPORT_TOP_Z",
                            "message": f"Plate {pl['id']} 对象 '{obj['name']}'（id={obj['id']}）同材质支撑 Top Z distance={eff_tz:.2f}mm 过紧，容易焊死难拆；单料 PLA 建议 0.16–0.20mm（精细防炒面 0.16–0.18mm，易拆优先 0.20mm）。",
                        }
                    )
            if obj.get("is_multicolor"):
                findings.append(
                    {
                        "level": "INFO",
                        "code": "MULTICOLOR_OBJECT",
                        "message": f"Plate {pl['id']} 对象 '{obj['name']}' 为多色件，使用槽位 {obj['effective_extruders']}（发打印时请核对对应槽位映射）。",
                    }
                )

    if any_support_enabled and global_iface_slot == "0":
        if (global_iface_spacing is not None and global_iface_spacing >= 0.45) or (
            global_iface_layers is not None and global_iface_layers < 2
        ):
            findings.append(
                {
                    "level": "INFO",
                    "code": "SUPPORT_INTERFACE_SPARSE",
                    "message": f"同材质支撑接触面较稀疏（Top interface layers={global_iface_layers}, spacing={global_iface_spacing}mm）；遇到圆弧凹槽/环形斜坡易炒面，建议加密至 3 层 + 0.20–0.25mm（或改用 P3C 异质 PLA+PETG 0mm 接触面）。",
                }
            )

    # 5. different_settings_to_system check (Red Line #1)
    diff_sys = _as_list(g.get("different_settings_to_system"))
    if diff_sys and all(str(x).strip() == "" for x in diff_sys):
        findings.append(
            {
                "level": "INFO",
                "code": "EMPTY_DIFF_TO_SYSTEM",
                "message": "different_settings_to_system 为空（若曾用外部脚本修改全局参数，GUI 打开时会被系统预设重置；用本工具 patch 命令会自动登记）。",
            }
        )

    # 6. Per-triangle paint_color detection
    paint = summary.get("paint_summary") or {}
    if paint.get("total_painted_triangles", 0) > 0:
        codes_str = ", ".join(list(paint.get("paint_codes", {}).keys())[:6])
        findings.append(
            {
                "level": "INFO",
                "code": "PAINTED_MULTICOLOR",
                "message": f"检测到逐面涂色（paint_color）共 {paint['total_painted_triangles']} 个三角面（编码: {codes_str}）；请勿当作纯单色件走 By object，改网格时需注意保留涂色属性。",
            }
        )

    # 7. Embedded .gcode.3mf risky-part Brim check
    for gc in summary.get("embedded_gcodes") or []:
        spat = gc.get("spatial") or {}
        missing = [bp["part"] for bp in spat.get("brim_by_part", []) if bp.get("risk") and not bp.get("has_brim")]
        if missing:
            findings.append(
                {
                    "level": "WARN",
                    "code": "GCODE_RISKY_PART_NO_BRIM",
                    "message": f"内嵌 Plate {gc['plate']} G-code 中瘦高/小底面件缺少 Brim: {', '.join(missing)}（远程打印易倾倒炒面）。",
                }
            )

    return findings


def cmd_inspect(args: argparse.Namespace) -> int:
    summary = load_3mf_summary(Path(args.file))
    findings = run_preflight_checks(summary, target_printer=args.target_printer)

    geom = None
    if getattr(args, "geometry", False):
        geom = _analyze_plate_geometry(Path(args.file), plate_id=args.plate)
        findings.extend(_evaluate_geometry_findings(geom))

    plates_filtered = summary["plates"]
    if args.plate is not None:
        plates_filtered = [p for p in plates_filtered if str(p["id"]) == str(args.plate)]

    if args.json:
        eg_filtered = summary.get("embedded_gcodes", [])
        if args.plate is not None:
            eg_filtered = [e for e in eg_filtered if e.get("plate") == args.plate]
        out: Dict[str, Any] = {
            "file": summary["file"],
            "global": summary["global"],
            "filaments": summary["filaments"],
            "plates": plates_filtered,
            "slice_info": summary["slice_info"],
            "previews": summary["previews"],
            "auxiliaries": summary["auxiliaries"],
            "paint_summary": summary.get("paint_summary", {}),
            "embedded_gcodes": eg_filtered,
            "preflight": findings,
        }
        if geom is not None:
            out["geometry"] = geom
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    g = summary["global"]
    print(f"=== 3MF 审查报告: {Path(summary['file']).name} ===")
    print(f"机型预设 : {g.get('printer_settings_id')} | 工艺预设: {g.get('print_settings_id')}")
    print(f"热床类型 : {g.get('curr_bed_type')} | 切片版本: {g.get('version')}")
    print(
        f"核心工艺 : 层高 {g.get('layer_height')}mm | 墙 {g.get('wall_loops')} 层 | "
        f"顶/底 {g.get('top_shell_layers')}/{g.get('bottom_shell_layers')} | "
        f"填充 {g.get('sparse_infill_density')} ({g.get('sparse_infill_pattern')})"
    )
    print(
        f"排盘/防倒: 顺序 {g.get('print_sequence')} | 擦料塔 {'开' if str(g.get('enable_prime_tower')) == '1' else '关'} | "
        f"Brim {g.get('brim_type')} ({g.get('brim_width')}mm) | "
        f"支撑 {'开' if str(g.get('enable_support')) == '1' else '关'} ({g.get('support_type')}, TopZ={g.get('support_top_z_distance')}mm)"
    )

    print("\n--- 耗材槽位 ---")
    slot_map = {f["slot"]: f for f in summary["filaments"]}
    for f in summary["filaments"]:
        print(
            f"  槽 {f['slot']}: {f['type']:<5} {f['color']:<8} | 喷嘴 {f['nozzle_temp']}°C | "
            f"热床 {f['bed_temp_textured']}°C | 主扇 {f['fan_max']}% | 辅助扇 {f['aux_fan']}% | {f['preset']}"
        )

    print("\n--- 盘面与对象 ---")
    for pl in plates_filtered:
        slots_desc = ", ".join(
            f"{s}({slot_map[int(s)]['type']} {slot_map[int(s)]['color']})"
            if str(s).isdigit() and int(s) in slot_map
            else str(s)
            for s in pl["used_slots"]
        )
        print(f"  Plate {pl['id']} ({pl['name'] or '未命名'}) | 用槽: [{slots_desc}] | 共 {len(pl['objects'])} 个对象")
        for obj in pl["objects"]:
            tags = []
            if obj.get("is_multicolor"):
                tags.append(f"多色:{obj['effective_extruders']}")
            else:
                tags.append(f"槽{obj.get('extruder')}")
            if obj.get("modifier_count"):
                tags.append(f"修改器×{obj['modifier_count']}")
            if obj.get("overrides"):
                ov_str = ", ".join(f"{k}={v}" for k, v in obj["overrides"].items())
                tags.append(f"覆盖[{ov_str}]")
            print(f"    - obj {obj['id']} ({obj['name']}): {' | '.join(tags)}")

    if summary["slice_info"]:
        print("\n--- 已保存切片统计 ---")
        for sp in summary["slice_info"]:
            m = sp["meta"]
            pred_s = _to_float(m.get("prediction"))
            pred_str = f"{int(pred_s // 3600)}h{int((pred_s % 3600) // 60)}m" if pred_s else str(m.get("prediction"))
            fil_str = ", ".join(
                f"槽{f.get('id')}({f.get('type')}):{f.get('used_g')}g" for f in sp["filaments"]
            )
            print(f"  Plate {m.get('index')}: 总重 {m.get('weight')}g | 耗时 {pred_str} | {fil_str}")

    if summary["previews"] or summary["auxiliaries"]:
        print("\n--- 内嵌资源 ---")
        if summary["previews"]:
            print(f"  盘面预览图 ({len(summary['previews'])}): {', '.join(summary['previews'])}")
        if summary["auxiliaries"]:
            print(f"  附件/说明书 ({len(summary['auxiliaries'])}): {', '.join(summary['auxiliaries'][:8])}" + (" ..." if len(summary["auxiliaries"]) > 8 else ""))

    if geom is not None:
        print("\n--- 几何 / 修改器覆盖 / 间距审计 ---")
        for obj in geom["objects"]:
            print(f"  Object #{obj['object_id']} '{obj['name']}' bbox={obj['bbox']}")
            for p in obj["normal_parts"]:
                risk = " [TALL/SMALL-BASE]" if p["tall_small_base_risk"] else ""
                print(
                    f"    - {p['name']}: {p['size'][0]}x{p['size'][1]}x{p['size'][2]}mm | "
                    f"min_z={p['min_z']} | bed={p['bed_contact_area_mm2']}mm² | "
                    f"det={p['det']} | ov>60°={p['overhang_30_mm2']}mm²{risk}"
                )
            for m in obj["modifiers"]:
                cov = ", ".join(f"{c['part_name']}={c['inside_xy_pct']}%" for c in m["coverage"])
                print(f"    - [Modifier] {m['name']}: bbox={m['bbox']} | XY覆盖=[{cov}]")
        if geom["min_3d_xy_gap"]:
            print(f"  最小 3D 包围盒 XY 间距: {geom['min_3d_xy_gap']['gap_mm']}mm ({geom['min_3d_xy_gap']['pair']})")
        if geom["min_base_xy_gap"]:
            print(f"  最小底面(Z<=0.5) XY 间距: {geom['min_base_xy_gap']['gap_mm']}mm ({geom['min_base_xy_gap']['pair']})")

    paint = summary.get("paint_summary") or {}
    if paint.get("total_painted_triangles", 0) > 0:
        print(f"\n--- 逐面涂色 (paint_color) ---")
        print(f"  共 {paint['total_painted_triangles']} 个涂色三角面 | 文件: {', '.join(paint['files_with_paint'])} | 编码: {paint['paint_codes']}")

    eg_list = summary.get("embedded_gcodes") or []
    if args.plate is not None:
        eg_list = [e for e in eg_list if e.get("plate") == args.plate]
    if eg_list:
        print("\n--- 内嵌 G-code 飞前验真 (.gcode.3mf) ---")
        for gc in eg_list:
            print(
                f"  Plate {gc['plate']} ({gc['entry']}): 耗时 {gc.get('total_time') or '-'} | "
                f"重量 {gc.get('total_weight_g') or '-'}g | 层数 {gc.get('layers') or '-'} | "
                f"换料 {gc.get('filament_changes', 0)} 次 | Brim={'YES' if gc.get('has_brim') else 'NO'}"
            )
            if gc.get("effective"):
                print(f"    Effective: {json.dumps(gc['effective'], ensure_ascii=False)}")
            spat = gc.get("spatial")
            if spat:
                for bp in spat.get("brim_by_part", []):
                    rtag = " [RISK]" if bp.get("risk") else ""
                    print(f"    Brim {bp['part']}: {'YES' if bp['has_brim'] else 'NO'} (nearby={bp['nearby_pts']}){rtag}")
                for oname, sinfo in spat.get("support_by_object", {}).items():
                    if sinfo["layers"]:
                        print(f"    Support '{oname}': {sinfo['layers']} layers, Z=[{sinfo['z_min']}, {sinfo['z_max']}]mm")

    print(f"\n--- P3C 飞前检查（共 {len(findings)} 项提示）---")
    if not findings:
        print("  ✅ 全部检查通过，无风险项！")
    else:
        icon = {"ERROR": "❌", "WARN": "⚠️", "INFO": "ℹ️"}
        for item in findings:
            print(f"  {icon.get(item['level'], '•')} [{item['code']}] {item['message']}")
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    old_s = load_3mf_summary(Path(args.old_file))
    new_s = load_3mf_summary(Path(args.new_file))

    po = old_s["raw_project"]
    pn = new_s["raw_project"]

    proj_diffs = {}
    for k in sorted(set(po.keys()) | set(pn.keys())):
        if not args.all and k in NOISY_DIFF_KEYS:
            continue
        if po.get(k) != pn.get(k):
            proj_diffs[k] = {"old": po.get(k), "new": pn.get(k)}

    fil_diffs = []
    max_slots = max(len(old_s["filaments"]), len(new_s["filaments"]))
    for i in range(max_slots):
        fo = old_s["filaments"][i] if i < len(old_s["filaments"]) else None
        fn = new_s["filaments"][i] if i < len(new_s["filaments"]) else None
        if fo != fn:
            fil_diffs.append({"slot": i + 1, "old": fo, "new": fn})

    plate_diffs = {
        "old_plates": [
            {"id": p["id"], "name": p["name"], "count": len(p["objects"]), "used_slots": p["used_slots"]}
            for p in old_s["plates"]
        ],
        "new_plates": [
            {"id": p["id"], "name": p["name"], "count": len(p["objects"]), "used_slots": p["used_slots"]}
            for p in new_s["plates"]
        ],
    }

    if args.json:
        print(
            json.dumps(
                {"project_diffs": proj_diffs, "filament_diffs": fil_diffs, "plates": plate_diffs},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"=== 3MF 对比: {Path(args.old_file).name} -> {Path(args.new_file).name} ===")
    print(f"\n--- 耗材变化 ({len(fil_diffs)}) ---")
    if not fil_diffs:
        print("  (无变化)")
    def _fmt_fil(f: Optional[Dict[str, Any]]) -> str:
        if not f:
            return "无"
        return f"{f['type']} {f['color']} ({f['nozzle_temp']}°C/辅扇{f['aux_fan']}%)"

    for d in fil_diffs:
        print(f"  槽 {d['slot']}: {_fmt_fil(d['old'])} -> {_fmt_fil(d['new'])}")

    print(f"\n--- 全局工艺变化 ({len(proj_diffs)}) ---")
    if not proj_diffs:
        print("  (无变化)")
    for k, v in proj_diffs.items():
        if not args.all and k not in CORE_PROJECT_KEYS and k not in {
            "nozzle_temperature",
            "textured_plate_temp",
            "additional_cooling_fan_speed",
            "fan_min_speed",
            "fan_max_speed",
            "filament_type",
            "filament_colour",
        }:
            continue
        print(f"  {k}: {v['old']} -> {v['new']}")
    if not args.all:
        hidden = sum(
            1
            for k in proj_diffs
            if k not in CORE_PROJECT_KEYS
            and k
            not in {
                "nozzle_temperature",
                "textured_plate_temp",
                "additional_cooling_fan_speed",
                "fan_min_speed",
                "fan_max_speed",
                "filament_type",
                "filament_colour",
            }
        )
        if hidden:
            print(f"  ... 另有 {hidden} 项底层/次要键变化（加 --all 查看全部）")

    print("\n--- 盘面变化 ---")
    print("  旧版:", ", ".join(f"P{p['id']}({p['name'] or '-'},{p['count']}件,槽{p['used_slots']})" for p in plate_diffs["old_plates"]))
    print("  新版:", ", ".join(f"P{p['id']}({p['name'] or '-'},{p['count']}件,槽{p['used_slots']})" for p in plate_diffs["new_plates"]))
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    src = Path(args.file)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    want_plates = args.plates or args.all or (not args.guides)
    want_guides = args.guides or args.all

    extracted = []
    with zipfile.ZipFile(src, "r") as zf:
        for name in zf.namelist():
            if want_plates and re.match(r"^Metadata/plate_\d+\.png$", name):
                dest = out_dir / Path(name).name
                dest.write_bytes(zf.read(name))
                extracted.append(str(dest.resolve()))
            elif want_guides and name.startswith("Auxiliaries/") and not name.startswith("Auxiliaries/.thumbnails/"):
                if not name.endswith("/"):
                    rel = Path(name).relative_to("Auxiliaries")
                    dest = out_dir / "Auxiliaries" / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(zf.read(name))
                    extracted.append(str(dest.resolve()))

    print(f"Extracted {len(extracted)} file(s) to {out_dir.resolve()}:")
    for p in sorted(extracted):
        print(f"  {p}")
    return 0


def _register_diff_to_system(
    project: Dict[str, Any],
    process_keys: List[str],
    filament_keys_by_slot: Optional[Dict[int, List[str]]] = None,
) -> None:
    """Enforce Red Line #1: register modified keys in different_settings_to_system.

    Bambu Studio layout of `different_settings_to_system`:
      - index 0: print/process settings
      - index 1..N: filament settings for 1-based slot 1..N
      - index N+1: machine/printer settings
    """
    n_slots = max(len(_as_list(project.get("filament_type"))), 1)
    needed_len = n_slots + 2
    arr = project.get("different_settings_to_system")
    if not isinstance(arr, list):
        arr = [""] * needed_len
    while len(arr) < needed_len:
        arr.append("")

    def _merge(idx: int, keys: List[str]) -> None:
        existing = [k.strip() for k in str(arr[idx]).split(";") if k.strip()]
        for k in keys:
            if k not in existing:
                existing.append(k)
        arr[idx] = ";".join(existing)

    if process_keys:
        _merge(0, process_keys)
    if filament_keys_by_slot:
        for slot_idx, keys in filament_keys_by_slot.items():
            if 1 <= slot_idx <= n_slots and keys:
                _merge(slot_idx, keys)

    project["different_settings_to_system"] = arr


def _set_xml_metadata(parent: ET.Element, key: str, value: str) -> None:
    for m in parent.findall("metadata"):
        if m.attrib.get("key") == key:
            m.attrib["value"] = str(value)
            return
    m = ET.SubElement(parent, "metadata")
    m.attrib["key"] = key
    m.attrib["value"] = str(value)


def _parse_kv_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def cmd_patch(args: argparse.Namespace) -> int:
    src = Path(args.file)
    dst = Path(args.output)
    if src.resolve() == dst.resolve() and not args.in_place:
        print("Error: output path equals input path; pass --in-place or use a different -o path.", file=sys.stderr)
        return 2

    with zipfile.ZipFile(src, "r") as zin:
        project = json.loads(zin.read("Metadata/project_settings.config").decode("utf-8"))
        ms_root = ET.fromstring(zin.read("Metadata/model_settings.config"))

        global_modified: List[str] = []
        filament_modified: Dict[int, List[str]] = {}
        obj_changes: List[str] = []

        # Determine if changes are object-scoped (--plate or --object provided)
        scoped = args.plate is not None or args.object is not None
        target_obj_ids = set()
        if scoped:
            plate_obj_ids = set()
            for pl in ms_root.findall("plate"):
                pid = next(
                    (m.attrib.get("value") for m in pl.findall("metadata") if m.attrib.get("key") == "plater_id"),
                    "",
                )
                if args.plate is None or str(pid) == str(args.plate):
                    for inst in pl.findall("model_instance"):
                        oid = next(
                            (
                                m.attrib.get("value")
                                for m in inst.findall("metadata")
                                if m.attrib.get("key") == "object_id"
                            ),
                            "",
                        )
                        if oid:
                            plate_obj_ids.add(oid)
            for obj in ms_root.findall("object"):
                oid = obj.attrib.get("id", "")
                if oid not in plate_obj_ids:
                    continue
                oname = next(
                    (m.attrib.get("value") for m in obj.findall("metadata") if m.attrib.get("key") == "name"),
                    "",
                )
                if args.object is None or args.object in {oid, oname}:
                    target_obj_ids.add(oid)
            if not target_obj_ids:
                print(
                    f"Error: no objects matched --plate={args.plate} --object={args.object}",
                    file=sys.stderr,
                )
                return 2

        # 1. Global-only flags
        if args.infill:
            project["sparse_infill_pattern"] = args.infill
            global_modified.append("sparse_infill_pattern")
        if args.support_plate_only:
            project["support_on_build_plate_only"] = "1"
            global_modified.append("support_on_build_plate_only")
        if args.support_snug:
            project["enable_support"] = "1"
            project["support_type"] = "normal(auto)"
            project["support_style"] = "snug"
            project["support_on_build_plate_only"] = "1"
            global_modified.extend(["enable_support", "support_type", "support_style", "support_on_build_plate_only"])
        if args.support_interface_preset:
            proot = _find_profiles_root(args.profiles_dir)
            preset_name, flat_prof = _flatten_filament_profile(args.support_interface_preset, proot)
            slot_num = _append_filament_slot(
                project, ms_root, flat_prof, preset_name, colour=args.support_interface_color
            )
            project["enable_support"] = "1"
            project["support_filament"] = "0"
            project["support_interface_filament"] = str(slot_num)
            project["support_top_z_distance"] = "0"
            project["support_interface_top_layers"] = str(args.support_interface_layers if args.support_interface_layers is not None else 3)
            project["support_interface_spacing"] = "0"
            project["support_interface_pattern"] = "rectilinear_interlaced"
            project["independent_support_layer_height"] = "0"
            project["enable_prime_tower"] = "1"
            global_modified.extend([
                "enable_support",
                "support_filament",
                "support_interface_filament",
                "support_top_z_distance",
                "support_interface_top_layers",
                "support_interface_spacing",
                "support_interface_pattern",
                "independent_support_layer_height",
                "enable_prime_tower",
            ])
            obj_changes.append(f"support interface slot {slot_num} = {preset_name}")
        if args.xy_hole is not None:
            project["xy_hole_compensation"] = f"{args.xy_hole:g}"
            global_modified.append("xy_hole_compensation")
        if args.prime_tower is not None:
            project["enable_prime_tower"] = str(args.prime_tower)
            global_modified.append("enable_prime_tower")
        if args.print_sequence:
            project["print_sequence"] = args.print_sequence
            global_modified.append("print_sequence")
        if args.wall_generator:
            project["wall_generator"] = args.wall_generator
            global_modified.append("wall_generator")

        def _patch_filament_list(key: str, value: str, fallback: str = "0") -> None:
            slot_count = max(len(_as_list(project.get("filament_type"))), 1)
            arr = [str(x) for x in _as_list(project.get(key))]
            is_paired = key in ("nozzle_temperature", "nozzle_temperature_initial_layer") and len(arr) == 2 * slot_count
            if is_paired:
                target_slots = args.slot if args.slot else list(range(1, slot_count + 1))
                for s in target_slots:
                    if 1 <= s <= slot_count:
                        arr[(s - 1) * 2] = value
                        arr[(s - 1) * 2 + 1] = value
                        filament_modified.setdefault(s, []).append(key)
            else:
                n_slots = max(slot_count, len(arr))
                while len(arr) < n_slots:
                    arr.append(arr[0] if arr else fallback)
                target_slots = args.slot if args.slot else list(range(1, len(arr) + 1))
                for s in target_slots:
                    if 1 <= s <= len(arr):
                        arr[s - 1] = value
                        filament_modified.setdefault(s, []).append(key)
            project[key] = arr

        if args.aux_fan is not None:
            _patch_filament_list("additional_cooling_fan_speed", str(args.aux_fan), "0")
        if args.nozzle_temp is not None:
            _patch_filament_list("nozzle_temperature", str(args.nozzle_temp), "210")
        if args.layer_time is not None:
            _patch_filament_list("slow_down_layer_time", str(args.layer_time), "8")

        for kv in args.set or []:
            if "=" not in kv:
                print(f"Error: invalid --set '{kv}', expected key=value", file=sys.stderr)
                return 2
            k, v = kv.split("=", 1)
            project[k] = _parse_kv_value(v)
            global_modified.append(k)

        # 2. Scoped OR global flags (wall_loops, brim, brim_width, support_top_z)
        scoped_pairs: List[Tuple[str, str]] = []
        if args.wall_loops is not None:
            scoped_pairs.append(("wall_loops", str(args.wall_loops)))
        if args.brim is not None:
            scoped_pairs.append(("brim_type", args.brim))
        if args.brim_width is not None:
            scoped_pairs.append(("brim_width", str(args.brim_width)))
        if args.support_top_z is not None:
            scoped_pairs.append(("support_top_z_distance", str(args.support_top_z)))
        if args.support_interface_layers is not None:
            scoped_pairs.append(("support_interface_top_layers", str(args.support_interface_layers)))
        if args.support_interface_spacing is not None:
            scoped_pairs.append(("support_interface_spacing", str(args.support_interface_spacing)))
        for kv in args.obj_set or []:
            if "=" not in kv:
                print(f"Error: invalid --obj-set '{kv}', expected key=value", file=sys.stderr)
                return 2
            k, v = kv.split("=", 1)
            scoped_pairs.append((k, v))

        if scoped:
            for obj in ms_root.findall("object"):
                oid = obj.attrib.get("id", "")
                if oid in target_obj_ids:
                    for k, v in scoped_pairs:
                        _set_xml_metadata(obj, k, v)
                        obj_changes.append(f"obj {oid}: {k}={v}")
        else:
            for k, v in scoped_pairs:
                project[k] = v
                global_modified.append(k)

        _register_diff_to_system(project, global_modified, filament_modified)

        # 3. Optional 3D layout edits (--spread-object-parts / --move-object)
        spread_specs = [_parse_oid_pair(s, "--spread-object-parts") for s in (args.spread_object_parts or [])]
        move_specs = [_parse_oid_pair(s, "--move-object") for s in (args.move_object or [])]
        m3d_bytes: Optional[bytes] = None
        layout_changes: List[str] = []
        if (spread_specs or move_specs) and "3D/3dmodel.model" in zin.namelist():
            ET.register_namespace("", NS_CORE)
            ET.register_namespace("p", NS_PROD)
            ET.register_namespace("BambuStudio", NS_BBL)
            m3d_root = ET.fromstring(zin.read("3D/3dmodel.model"))
            part_subtypes: Dict[str, Dict[str, str]] = {
                o.attrib.get("id", ""): {p.attrib.get("id", ""): p.attrib.get("subtype", "normal_part") for p in o.findall("part")}
                for o in ms_root.findall("object")
            }
            for oid, sx, sy in spread_specs:
                matched = False
                for obj_el in m3d_root.findall(".//m:resources/m:object", NS_MAP):
                    if obj_el.attrib.get("id") != oid:
                        continue
                    matched = True
                    normal_idx = 0
                    sub_map = part_subtypes.get(oid, {})
                    for comp in obj_el.findall("m:components/m:component", NS_MAP):
                        cid = comp.attrib["objectid"]
                        tf = _parse_tf12(comp.attrib.get("transform"))
                        if sub_map.get(cid, "normal_part") == "modifier_part":
                            tf[0] *= sx
                            tf[3] *= sx
                            tf[6] *= sx
                            tf[9] *= sx
                            tf[1] *= sy
                            tf[4] *= sy
                            tf[7] *= sy
                            tf[10] *= sy
                            comp.attrib["transform"] = _fmt_tf12(tf)
                        else:
                            tf[9] *= sx
                            tf[10] *= sy
                            comp.attrib["transform"] = _fmt_tf12(tf)
                            for ai in ms_root.findall("assemble/assemble_item"):
                                if ai.attrib.get("object_id") == oid and ai.attrib.get("volume_id") == str(normal_idx):
                                    atf = _parse_tf12(ai.attrib.get("transform"))
                                    atf[9] *= sx
                                    atf[10] *= sy
                                    ai.attrib["transform"] = _fmt_tf12(atf)
                            normal_idx += 1
                    layout_changes.append(f"spread obj {oid} ({normal_idx} parts + modifiers) by ({sx}, {sy})")
                    break
                if not matched:
                    print(f"Error: object #{oid} not found for --spread-object-parts", file=sys.stderr)
                    return 2

            for oid, dx, dy in move_specs:
                matched = False
                for item_el in m3d_root.findall(".//m:build/m:item", NS_MAP):
                    if item_el.attrib.get("objectid") != oid:
                        continue
                    matched = True
                    tf = _parse_tf12(item_el.attrib.get("transform"))
                    tf[9] += dx
                    tf[10] += dy
                    if not (12.0 <= tf[9] <= 244.0 and 12.0 <= tf[10] <= 244.0):
                        print(f"Error: moved obj {oid} origin ({tf[9]:.1f}, {tf[10]:.1f}) too close to 256mm bed edge.", file=sys.stderr)
                        return 2
                    item_el.attrib["transform"] = _fmt_tf12(tf)
                    layout_changes.append(f"move obj {oid} by ({dx:+g}, {dy:+g}) -> ({tf[9]:.2f}, {tf[10]:.2f})")
                    break
                if not matched:
                    print(f"Error: build item #{oid} not found for --move-object", file=sys.stderr)
                    return 2

            m3d_bytes = ET.tostring(m3d_root, encoding="utf-8", xml_declaration=True)

        # Write new .3mf atomically via temp file
        dst.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dst.parent, suffix=".3mf", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    if m3d_bytes is not None and item.filename == "Metadata/slice_info.config":
                        continue
                    if m3d_bytes is not None and item.filename == "3D/3dmodel.model":
                        zout.writestr(item, m3d_bytes)
                    elif item.filename == "Metadata/project_settings.config":
                        zout.writestr(item, json.dumps(project, indent=4, ensure_ascii=False).encode("utf-8"))
                    elif item.filename == "Metadata/model_settings.config":
                        xml_bytes = ET.tostring(ms_root, encoding="utf-8", xml_declaration=True)
                        zout.writestr(item, xml_bytes)
                    else:
                        zout.writestr(item, zin.read(item.filename))
            shutil.move(str(tmp_path), str(dst))
        finally:
            if tmp_path.exists():
                tmp_path.unlink()

    print(f"✅ Patched 3MF written to: {dst}")
    if global_modified:
        print(f"  Process keys updated (registered in different_settings_to_system[0]): {', '.join(dict.fromkeys(global_modified))}")
    if filament_modified:
        print(f"  Filament keys updated (registered in different_settings_to_system[1..N]): {filament_modified}")
    if obj_changes:
        print(f"  Object overrides updated: {', '.join(obj_changes)}")
    if layout_changes:
        print(f"  Layout updated: {', '.join(layout_changes)}")
    return 0


def _find_bambu_cli() -> Optional[str]:
    for p in DEFAULT_BAMBU_CLI_PATHS:
        if p and Path(p).exists():
            return p
    return None


def cmd_slice_check(args: argparse.Namespace) -> int:
    cli = args.bambu_cli or _find_bambu_cli()
    if not cli:
        print("Error: BambuStudio CLI not found. Pass --bambu-cli /path/to/BambuStudio.", file=sys.stderr)
        return 2

    src = Path(args.file).resolve()
    datadir = args.datadir or _default_bambu_datadir()
    plate_arg = str(args.plate) if args.plate is not None else "0"

    keep_dir = Path(args.keep_out).resolve() if args.keep_out else None
    tmp_ctx = None
    if keep_dir:
        keep_dir.mkdir(parents=True, exist_ok=True)
        out_dir = keep_dir
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="bambu_slice_check_")
        out_dir = Path(tmp_ctx.name)

    try:
        cmd = [
            cli,
            "--datadir",
            datadir,
            "--slice",
            plate_arg,
            "--outputdir",
            str(out_dir),
            str(src),
        ]
        print(f"Running real-datadir CLI slice: {' '.join(cmd)}")
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=args.timeout)
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")

        print(f"Exit code: {proc.returncode}")
        for line in combined.splitlines():
            low = line.lower()
            if any(tok in low for tok in ["error", "warn", "conflict", "collision", "prime tower", "time", "filament", "weight", "plate"]):
                print("  " + line)

        res_json = out_dir / "result.json"
        if res_json.exists():
            rj = json.loads(res_json.read_text(encoding="utf-8", errors="replace"))
            print(f"  result.json: error_string='{rj.get('error_string', '')}'")
            for sp in rj.get("sliced_plates", []):
                if plate_arg == "0" or str(sp.get("id")) == plate_arg:
                    warn = sp.get("warning_message", "")
                    print(f"    Plate {sp.get('id')}: changes={sp.get('filament_change_times', 0)} | warning='{warn}'")

        # Inspect generated gcode files for effective config & spatial Layer 1 Brim/Support verification
        gcodes = sorted(out_dir.glob("*.gcode"))
        if gcodes:
            print(f"\nGenerated G-code ({len(gcodes)}):")
            for gc in gcodes:
                text = gc.read_text(encoding="utf-8", errors="ignore")
                has_brim = "; FEATURE: Brim" in text or ";TYPE:Skirt/Brim" in text
                est_time = re.search(r";\s*total estimated time:\s*(.+)", text)
                est_wt = re.search(r";\s*total filament weight \[g\]\s*:\s*(.+)", text)
                changes = re.search(r";\s*total layer number:\s*(.+)", text)
                wt_disp = ""
                if est_wt:
                    raw_wt = est_wt.group(1).strip()
                    _, sum_wt = _sum_weight_string(raw_wt)
                    wt_disp = f" | Weight={sum_wt}g ({raw_wt})" if "," in raw_wt else f" | Weight={sum_wt}g"
                print(
                    f"  - {gc.name}: Brim={'YES' if has_brim else 'NO'}"
                    + (f" | Time={est_time.group(1).strip()}" if est_time else "")
                    + wt_disp
                    + (f" | Layers={changes.group(1).strip()}" if changes else "")
                )
                eff = {}
                for k in ["sparse_infill_pattern", "support_on_build_plate_only", "xy_hole_compensation", "brim_type", "different_settings_to_system"]:
                    m = re.search(rf"^;\s*{k}\s*=\s*(.+)$", text, flags=re.M)
                    if m:
                        eff[k] = m.group(1).strip()
                if eff:
                    print(f"    Effective: {json.dumps(eff, ensure_ascii=False)}")
                pm = re.match(r"plate_(\d+)\.gcode$", gc.name)
                pidx = int(pm.group(1)) if pm else (args.plate if args.plate else 1)
                geom = _analyze_plate_geometry(src, plate_id=pidx)
                spat = _verify_gcode_spatial(text, geom)
                print(f"    Layer 1 Brim extruding pts: {spat['layer1_brim_total_pts']}")
                for bp in spat["brim_by_part"]:
                    mark = "YES" if bp["has_brim"] else "NO"
                    rtag = " [RISK]" if bp["risk"] else ""
                    print(f"      Brim {bp['part']}: {mark} (nearby={bp['nearby_pts']}){rtag}")
                for oname, sinfo in spat["support_by_object"].items():
                    if sinfo["layers"]:
                        print(f"      Support '{oname}': {sinfo['layers']} layers, Z=[{sinfo['z_min']}, {sinfo['z_max']}]mm")
                    else:
                        print(f"      Support '{oname}': 0 layers")
        return proc.returncode
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def cmd_build(args: argparse.Namespace) -> int:
    """Build a ready-to-slice Bambu Studio .3mf by injecting STLs into a template .3mf."""
    tpl_path = Path(args.template).resolve()
    out_path = Path(args.output).resolve()
    if not tpl_path.is_file():
        print(f"Error: template .3mf not found: {tpl_path}", file=sys.stderr)
        return 2

    specs = [_parse_stl_spec(s) for s in args.stl]
    bed_size = float(args.bed_size)
    margin = float(args.margin)
    gap = float(args.gap)

    ET.register_namespace("", NS_CORE)
    ET.register_namespace("p", NS_PROD)
    ET.register_namespace("BambuStudio", NS_BBL)

    # Load STLs, center XY around (0,0) and Z around 0 so item tz = H/2 seats min_z at 0.000
    loaded = []
    for stl_path, slot in specs:
        if not stl_path.is_file():
            print(f"Error: STL not found: {stl_path}", file=sys.stderr)
            return 2
        verts, tris = _load_stl(stl_path)
        xs = [v[0] for v in verts]
        ys = [v[1] for v in verts]
        zs = [v[2] for v in verts]
        cx, cy, cz = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0, (min(zs) + max(zs)) / 2.0
        w, d, h = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)
        centered = [(v[0] - cx, v[1] - cy, v[2] - cz) for v in verts]
        loaded.append({"name": stl_path.stem, "slot": slot, "verts": centered, "tris": tris, "w": w, "d": d, "h": h})

    # Simple shelf packing inside [margin, bed_size - margin]
    cur_x = margin
    cur_y = margin
    row_d = 0.0
    for it in loaded:
        if cur_x + it["w"] > bed_size - margin + 1e-6 and cur_x > margin:
            cur_x = margin
            cur_y += row_d + gap
            row_d = 0.0
        if cur_y + it["d"] > bed_size - margin + 1e-6 or it["w"] > bed_size - 2 * margin + 1e-6:
            print(f"Error: part '{it['name']}' ({it['w']:.1f}x{it['d']:.1f}mm) does not fit on {bed_size:.0f}mm bed.", file=sys.stderr)
            return 2
        it["tx"] = cur_x + it["w"] / 2.0
        it["ty"] = cur_y + it["d"] / 2.0
        it["tz"] = it["h"] / 2.0
        cur_x += it["w"] + gap
        row_d = max(row_d, it["d"])

    # Build 3D/Objects/object_1.model (mesh IDs: 1, 3, 5, ...)
    obj_root = ET.Element(f"{{{NS_CORE}}}model", {"unit": "millimeter", "xml:lang": "en-US"})
    obj_res = ET.SubElement(obj_root, f"{{{NS_CORE}}}resources")

    m3d_root = ET.Element(f"{{{NS_CORE}}}model", {"unit": "millimeter", "xml:lang": "en-US"})
    md_app = ET.SubElement(m3d_root, f"{{{NS_CORE}}}metadata", {"name": "Application"})
    md_app.text = "BambuStudio-02.09.02.65"
    md_ver = ET.SubElement(m3d_root, f"{{{NS_CORE}}}metadata", {"name": "BambuStudio:3mfVersion"})
    md_ver.text = "1"
    m3d_res = ET.SubElement(m3d_root, f"{{{NS_CORE}}}resources")
    m3d_build = ET.SubElement(m3d_root, f"{{{NS_CORE}}}build", {f"{{{NS_PROD}}}UUID": str(uuid.uuid4())})

    ms_root = ET.Element("config")
    plate_el = ET.SubElement(ms_root, "plate")
    _set_xml_metadata(plate_el, "plater_id", "1")
    _set_xml_metadata(plate_el, "plater_name", "")
    _set_xml_metadata(plate_el, "locked", "false")
    _set_xml_metadata(plate_el, "filament_map_mode", "Auto For Match")

    max_slot = max(it["slot"] for it in loaded)
    with zipfile.ZipFile(tpl_path, "r") as ztpl:
        tpl_names = set(ztpl.namelist())
        project = json.loads(ztpl.read("Metadata/project_settings.config").decode("utf-8"))
        tpl_fil_n = max(len(_as_list(project.get("filament_type"))), 1)
        fil_n = max(tpl_fil_n, max_slot)
        _set_xml_metadata(plate_el, "filament_maps", " ".join(["1"] * fil_n))
        _set_xml_metadata(plate_el, "filament_volume_maps", " ".join(["0"] * fil_n))

        content_types = ztpl.read("[Content_Types].xml") if "[Content_Types].xml" in tpl_names else (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            b'<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
            b'<Default Extension="config" ContentType="text/xml"/>'
            b'</Types>'
        )
        root_rels = ztpl.read("_rels/.rels") if "_rels/.rels" in tpl_names else (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            b'</Relationships>'
        )
        model_rels = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            b'</Relationships>'
        )

    global_modified: List[str] = []
    if args.infill:
        project["sparse_infill_pattern"] = args.infill
        global_modified.append("sparse_infill_pattern")
    if args.support_plate_only:
        project["support_on_build_plate_only"] = "1"
        global_modified.append("support_on_build_plate_only")
    if args.xy_hole is not None:
        project["xy_hole_compensation"] = f"{args.xy_hole:g}"
        global_modified.append("xy_hole_compensation")
    if global_modified:
        _register_diff_to_system(project, global_modified)

    for idx, it in enumerate(loaded, start=1):
        mesh_id = str(idx * 2 - 1)
        obj_id = str(idx * 2)

        m_obj = ET.SubElement(obj_res, f"{{{NS_CORE}}}object", {"id": mesh_id, "type": "model"})
        mesh_el = ET.SubElement(m_obj, f"{{{NS_CORE}}}mesh")
        verts_el = ET.SubElement(mesh_el, f"{{{NS_CORE}}}vertices")
        for vx, vy, vz in it["verts"]:
            ET.SubElement(verts_el, f"{{{NS_CORE}}}vertex", {"x": f"{vx:.5f}", "y": f"{vy:.5f}", "z": f"{vz:.5f}"})
        tris_el = ET.SubElement(mesh_el, f"{{{NS_CORE}}}triangles")
        for a, b, c in it["tris"]:
            ET.SubElement(tris_el, f"{{{NS_CORE}}}triangle", {"v1": str(a), "v2": str(b), "v3": str(c)})

        r_obj = ET.SubElement(m3d_res, f"{{{NS_CORE}}}object", {"id": obj_id, f"{{{NS_PROD}}}UUID": str(uuid.uuid4()), "type": "model"})
        comps_el = ET.SubElement(r_obj, f"{{{NS_CORE}}}components")
        ET.SubElement(
            comps_el,
            f"{{{NS_CORE}}}component",
            {
                f"{{{NS_PROD}}}path": "/3D/Objects/object_1.model",
                "objectid": mesh_id,
                f"{{{NS_PROD}}}UUID": str(uuid.uuid4()),
                "transform": "1 0 0 0 1 0 0 0 1 0 0 0",
            },
        )
        ET.SubElement(
            m3d_build,
            f"{{{NS_CORE}}}item",
            {
                "objectid": obj_id,
                f"{{{NS_PROD}}}UUID": str(uuid.uuid4()),
                "transform": f"1 0 0 0 1 0 0 0 1 {it['tx']:.6g} {it['ty']:.6g} {it['tz']:.6g}",
                "printable": "1",
            },
        )

        ms_obj = ET.SubElement(ms_root, "object", {"id": obj_id})
        _set_xml_metadata(ms_obj, "name", it["name"])
        _set_xml_metadata(ms_obj, "extruder", str(it["slot"]))
        pt_el = ET.SubElement(ms_obj, "part", {"id": mesh_id, "subtype": "normal_part", "uuid": str(uuid.uuid4())})
        _set_xml_metadata(pt_el, "name", it["name"])
        _set_xml_metadata(pt_el, "extruder", str(it["slot"]))
        _set_xml_metadata(pt_el, "matrix", "1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1")

        inst_el = ET.SubElement(plate_el, "model_instance")
        _set_xml_metadata(inst_el, "object_id", obj_id)
        _set_xml_metadata(inst_el, "instance_id", "0")
        _set_xml_metadata(inst_el, "identify_id", str(100 + idx))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", content_types)
        zout.writestr("_rels/.rels", root_rels)
        zout.writestr("3D/_rels/3dmodel.model.rels", model_rels)
        zout.writestr("3D/Objects/object_1.model", ET.tostring(obj_root, encoding="utf-8", xml_declaration=True))
        zout.writestr("3D/3dmodel.model", ET.tostring(m3d_root, encoding="utf-8", xml_declaration=True))
        zout.writestr("Metadata/model_settings.config", ET.tostring(ms_root, encoding="utf-8", xml_declaration=True))
        zout.writestr("Metadata/project_settings.config", json.dumps(project, indent=4, ensure_ascii=False).encode("utf-8"))

    print(f"✅ Built .3mf ({len(loaded)} object(s)) -> {out_path}")
    for it in loaded:
        print(f"  - {it['name']}: {it['w']:.1f}x{it['d']:.1f}x{it['h']:.1f}mm | slot={it['slot']} | pos=({it['tx']:.1f}, {it['ty']:.1f}, {it['tz']:.1f})")
    return 0


def cmd_compare_slice(args: argparse.Namespace) -> int:
    """Run A/B headless Bambu Studio CLI slices across patch variants and print a comparison table."""
    cli = args.bambu_cli or _find_bambu_cli()
    if not cli:
        print("Error: BambuStudio CLI not found. Pass --bambu-cli /path/to/BambuStudio.", file=sys.stderr)
        return 2

    src = Path(args.file).resolve()
    datadir = args.datadir or _default_bambu_datadir()
    plate_num = int(args.plate)
    variants = [_parse_variant_spec(s) for s in args.variant]

    rows: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="bambu_compare_slice_") as td:
        troot = Path(td)
        for vname, vflags in variants:
            vdir = troot / re.sub(r"[^A-Za-z0-9_-]+", "_", vname)
            vdir.mkdir(parents=True, exist_ok=True)
            v3mf = src
            if vflags:
                v3mf = vdir / f"{vname}.3mf"
                patch_argv = ["patch", str(src), "-o", str(v3mf), *vflags]
                if args.profiles_dir and "--profiles-dir" not in vflags:
                    patch_argv.extend(["--profiles-dir", args.profiles_dir])
                pargs = build_parser().parse_args(patch_argv)
                rc_p = cmd_patch(pargs)
                if rc_p != 0:
                    rows.append({"variant": vname, "exit_code": rc_p, "error": "patch failed"})
                    continue

            s_out = vdir / "slice"
            s_out.mkdir(parents=True, exist_ok=True)
            cmd = [cli, "--datadir", datadir, "--slice", str(plate_num), "--outputdir", str(s_out), str(v3mf)]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=args.timeout)
            row: Dict[str, Any] = {
                "variant": vname,
                "exit_code": proc.returncode,
                "time": "-",
                "total_weight_g": "-",
                "total_weight_raw": "",
                "filament_weights": "-",
                "changes": 0,
                "flush_g": 0.0,
                "risky_brim": "-",
                "warning": "",
            }
            rj_path = s_out / "result.json"
            fils: List[Dict[str, Any]] = []
            if rj_path.exists():
                rj = json.loads(rj_path.read_text(encoding="utf-8", errors="replace"))
                sp = next((p for p in rj.get("sliced_plates", []) if int(p.get("id", -1)) == plate_num), {})
                row["changes"] = sp.get("filament_change_times", 0)
                row["warning"] = sp.get("warning_message", "")
                fils = sp.get("filaments", [])
                if fils:
                    row["filament_weights"] = ", ".join(f"S{f.get('id')}:{float(f.get('total_used_g', 0)):.2f}g" for f in fils)
                    row["flush_g"] = round(sum(max(0.0, float(f.get("total_used_g", 0)) - float(f.get("main_used_g", 0))) for f in fils), 2)
            gc_path = s_out / f"plate_{plate_num}.gcode"
            if gc_path.exists():
                gtxt = gc_path.read_text(encoding="utf-8", errors="ignore")
                gm = _parse_gcode_metrics(gtxt)
                row["time"] = gm["total_time"] or "-"
                row["total_weight_g"] = gm["total_weight_g"] or "-"
                row["total_weight_raw"] = gm["total_weight_raw"]
                try:
                    geom = _analyze_plate_geometry(v3mf, plate_id=plate_num)
                    spat = _verify_gcode_spatial(gtxt, geom)
                    risky = [bp for bp in spat["brim_by_part"] if bp["risk"]]
                    if risky:
                        ok = sum(1 for bp in risky if bp["has_brim"])
                        row["risky_brim"] = f"{ok}/{len(risky)}"
                except Exception:
                    pass
            if row["total_weight_g"] == "-" and fils:
                row["total_weight_g"] = f"{sum(float(f.get('total_used_g', 0)) for f in fils):.2f}"
            rows.append(row)

    if args.json:
        print(json.dumps({"file": str(src), "plate": plate_num, "variants": rows}, ensure_ascii=False, indent=2))
        return 0

    print("\n| Variant | Exit | Time | Total Weight | Per-Slot | Changes | Flush≈ | Risky Brim | Warning |")
    print("| :--- | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :--- |")
    for r in rows:
        print(
            f"| `{r['variant']}` | {r['exit_code']} | {r.get('time','-')} | {r.get('total_weight_g','-')}g "
            f"| {r.get('filament_weights','-')} | {r.get('changes',0)} | {r.get('flush_g',0)}g "
            f"| {r.get('risky_brim','-')} | {r.get('warning','') or '-'} |"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="bambu_3mf.py",
        description="Unified CLI for Bambu Studio .3mf inspection, diff, extraction, safe patching, and CLI slice verification.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("inspect", help="Inspect .3mf settings, plates, objects, and run P3C pre-flight checks")
    sp.add_argument("file", help="Path to .3mf file")
    sp.add_argument("--plate", type=int, default=None, help="Filter to specific plate index")
    sp.add_argument("--target-printer", default="P3C", help="Target printer check token (default: P3C)")
    sp.add_argument("--geometry", action="store_true", help="Run pure-Python geometry, overhang, modifier coverage & spacing audit")
    sp.add_argument("--json", action="store_true", help="Output JSON")
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("diff", help="Compare settings, filaments, and plates between two .3mf files")
    sp.add_argument("old_file", help="Baseline .3mf file")
    sp.add_argument("new_file", help="Updated .3mf file")
    sp.add_argument("--all", action="store_true", help="Show all changed keys including internal fields")
    sp.add_argument("--json", action="store_true", help="Output JSON")
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("extract", help="Extract plate preview PNGs and/or embedded assembly guides")
    sp.add_argument("file", help="Path to .3mf file")
    sp.add_argument("--out", required=True, help="Output directory")
    sp.add_argument("--plates", action="store_true", help="Extract Metadata/plate_*.png previews")
    sp.add_argument("--guides", action="store_true", help="Extract Auxiliaries/ guides and photos")
    sp.add_argument("--all", action="store_true", help="Extract both plate previews and auxiliaries")
    sp.set_defaults(func=cmd_extract)

    sp = sub.add_parser("patch", help="Safely patch .3mf settings with GUI-reset protection (different_settings_to_system)")
    sp.add_argument("file", help="Input .3mf file")
    sp.add_argument("-o", "--output", required=True, help="Output .3mf file")
    sp.add_argument("--in-place", action="store_true", help="Allow overwriting input file")
    sp.add_argument("--plate", type=int, default=None, help="Scope wall/brim/support overrides to objects on plate N")
    sp.add_argument("--object", default=None, help="Scope overrides to object ID or exact name")
    sp.add_argument("--infill", default=None, help="Set global sparse_infill_pattern (e.g. crosshatch, gyroid)")
    sp.add_argument("--support-plate-only", action="store_true", help="Set global support_on_build_plate_only=1")
    sp.add_argument("--xy-hole", type=float, default=None, help="Set global xy_hole_compensation in mm")
    sp.add_argument("--wall-loops", type=int, default=None, help="Set wall_loops (global or scoped)")
    sp.add_argument("--brim", default=None, help="Set brim_type (outer_only, outer_and_inner, inner_only, no_brim, auto_brim)")
    sp.add_argument("--brim-width", type=float, default=None, help="Set brim_width in mm")
    sp.add_argument("--support-top-z", type=float, default=None, help="Set support_top_z_distance in mm")
    sp.add_argument("--support-interface-layers", type=int, default=None, help="Set support_interface_top_layers (e.g. 2 or 3)")
    sp.add_argument("--support-interface-spacing", type=float, default=None, help="Set support_interface_spacing in mm (e.g. 0 or 0.2)")
    sp.add_argument("--support-snug", action="store_true", help="Set Normal (auto) + Snug + On build plate only support")
    sp.add_argument("--support-interface-preset", default=None, help="Flatten Bambu filament profile (e.g. 'Bambu PETG HF @BBL P3C') & enable 0mm heterogeneous support interface")
    sp.add_argument("--support-interface-color", default="#8A75D1", help="Hex color for added support interface slot (default: #8A75D1)")
    sp.add_argument("--profiles-dir", default=None, help="Override Bambu Studio filament profiles directory")
    sp.add_argument("--wall-generator", choices=["classic", "arachne"], default=None, help="Set global wall_generator")
    sp.add_argument("--aux-fan", type=int, default=None, help="Set additional_cooling_fan_speed (0-100)")
    sp.add_argument("--nozzle-temp", type=int, default=None, help="Set nozzle_temperature in C (uses --slot if given)")
    sp.add_argument("--layer-time", type=float, default=None, help="Set slow_down_layer_time in seconds (uses --slot if given)")
    sp.add_argument("--slot", type=int, action="append", help="1-based slot index for filament flags (repeatable; default all)")
    sp.add_argument("--prime-tower", type=int, choices=[0, 1], default=None, help="Enable (1) or disable (0) prime tower")
    sp.add_argument("--print-sequence", choices=["by layer", "by object"], default=None, help="Set print_sequence")
    sp.add_argument("--set", action="append", help="Arbitrary global project_settings.config key=value (repeatable)")
    sp.add_argument("--obj-set", action="append", help="Arbitrary object override key=value when --plate/--object is used")
    sp.add_argument("--move-object", action="append", default=[], help="Translate build item in XY: <oid>:<dx>,<dy> (repeatable)")
    sp.add_argument("--spread-object-parts", action="append", default=[], help="Spread parts inside object & scale modifiers: <oid>:<sx>,<sy> (repeatable)")
    sp.set_defaults(func=cmd_patch)

    sp = sub.add_parser("slice-check", help="Run BambuStudio CLI with real --datadir to verify slicing & Brim")
    sp.add_argument("file", help="Path to .3mf file")
    sp.add_argument("--plate", type=int, default=0, help="Plate index (0 = all plates, default: 0)")
    sp.add_argument("--datadir", default=None, help="BambuStudio preset datadir (auto-detects Windows/macOS)")
    sp.add_argument("--bambu-cli", default=None, help="Explicit path to BambuStudio executable")
    sp.add_argument("--keep-out", default=None, help="Keep generated gcode/outputs in this directory")
    sp.add_argument("--timeout", type=int, default=180, help="CLI timeout seconds (default: 180)")
    sp.set_defaults(func=cmd_slice_check)

    sp = sub.add_parser("build", help="Inject STL mesh(es) into a Bambu template .3mf to create a ready-to-slice project")
    sp.add_argument("--template", required=True, help="Base Bambu Studio template .3mf path")
    sp.add_argument("--stl", action="append", required=True, help="STL file path, optional ':slot' suffix (repeatable)")
    sp.add_argument("-o", "--output", required=True, help="Output .3mf path")
    sp.add_argument("--gap", type=float, default=12.0, help="Minimum XY spacing between placed parts in mm (default: 12)")
    sp.add_argument("--margin", type=float, default=16.0, help="Bed edge margin in mm (default: 16)")
    sp.add_argument("--bed-size", type=float, default=256.0, help="Bed width/depth in mm (default: 256)")
    sp.add_argument("--infill", default=None, help="Override sparse_infill_pattern (e.g. crosshatch)")
    sp.add_argument("--support-plate-only", action="store_true", help="Set support_on_build_plate_only=1")
    sp.add_argument("--xy-hole", type=float, default=None, help="Set xy_hole_compensation in mm")
    sp.set_defaults(func=cmd_build)

    sp = sub.add_parser("compare-slice", help="Run A/B headless Bambu Studio CLI slices across patch variants")
    sp.add_argument("file", help="Source .3mf file")
    sp.add_argument("--plate", type=int, default=1, help="Plate index (default: 1)")
    sp.add_argument("--variant", action="append", required=True, help="Variant spec '<name>:<patch flags>' (repeatable)")
    sp.add_argument("--datadir", default=None, help="BambuStudio preset datadir (auto-detects Windows/macOS)")
    sp.add_argument("--bambu-cli", default=None, help="Explicit path to BambuStudio executable")
    sp.add_argument("--profiles-dir", default=None, help="Override Bambu Studio filament profiles directory")
    sp.add_argument("--timeout", type=int, default=180, help="CLI timeout seconds per variant (default: 180)")
    sp.add_argument("--json", action="store_true", help="Output JSON")
    sp.set_defaults(func=cmd_compare_slice)

    return p


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
