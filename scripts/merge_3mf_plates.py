"""Merge a multi-plate Bambu Studio .3mf into a single build plate with exact AABB packing.

Note:
    Before printing or delivering the merged .3mf on Bambu Lab P3C, follow the
    checklist in `../docs/slicing-sop-and-pitfalls.md` (especially
    `different_settings_to_system`, `--datadir` CLI verification, `By object` vs
    `By layer` evaluation, 5mm Brim on tall/small-base parts, and `Cross Hatch`).

Usage:
    python scripts/merge_3mf_plates.py \
        --input "examples/input.3mf" \
        --output "examples/merged.3mf" \
        --preview "examples/preview.png"
"""

import argparse
import json
import math
import os
import re
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NS_CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
NS_PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"
ET.register_namespace("", NS_CORE)
ET.register_namespace("p", NS_PROD)


def parse_transform(t_str: str):
    """Parse 3MF 12-float affine matrix (3x4 column-major in 3MF spec: m00 m01 m02 m10 m11 m12 m20 m21 m22 tx ty tz)."""
    vals = [float(x) for x in t_str.strip().split()]
    if len(vals) != 12:
        raise ValueError(f"Expected 12 floats in transform, got {len(vals)}")
    return vals


def apply_transform(m, x, y, z):
    # 3MF spec: [x' y' z' 1] = [x y z 1] * [[m0 m1 m2 0], [m3 m4 m5 0], [m6 m7 m8 0], [m9 m10 m11 1]]
    nx = x * m[0] + y * m[3] + z * m[6] + m[9]
    ny = x * m[1] + y * m[4] + z * m[7] + m[10]
    nz = x * m[2] + y * m[5] + z * m[8] + m[11]
    return nx, ny, nz


def load_object_vertices(zf: zipfile.ZipFile, model_xml_bytes: bytes):
    """Map object_id -> list of (x, y, z) vertices in object local space."""
    root = ET.fromstring(model_xml_bytes)
    ns = {"m": NS_CORE, "p": NS_PROD}
    file_obj_cache = {}

    def get_verts_from_file(path_in_zip: str, obj_id: str):
        key = (path_in_zip, obj_id)
        if key in file_obj_cache:
            return file_obj_cache[key]
        rel_path = path_in_zip.lstrip("/")
        data = zf.read(rel_path)
        r = ET.fromstring(data)
        verts = []
        for obj in r.findall(".//m:resources/m:object", ns):
            if obj.attrib.get("id") == obj_id:
                for v in obj.findall(".//m:mesh/m:vertices/m:vertex", ns):
                    verts.append((float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])))
                break
        file_obj_cache[key] = verts
        return verts

    obj_verts = {}
    for obj in root.findall(".//m:resources/m:object", ns):
        oid = obj.attrib["id"]
        verts = []
        # Direct mesh
        for v in obj.findall("./m:mesh/m:vertices/m:vertex", ns):
            verts.append((float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])))
        # Components referencing external or internal objects
        for comp in obj.findall("./m:components/m:component", ns):
            c_oid = comp.attrib["objectid"]
            c_path = comp.attrib.get(f"{{{NS_PROD}}}path")
            c_tf = parse_transform(comp.attrib["transform"]) if "transform" in comp.attrib else [1,0,0, 0,1,0, 0,0,1, 0,0,0]
            sub_verts = get_verts_from_file(c_path, c_oid) if c_path else obj_verts.get(c_oid, [])
            for vx, vy, vz in sub_verts:
                verts.append(apply_transform(c_tf, vx, vy, vz))
        obj_verts[oid] = verts
    return obj_verts


def bbox_2d(verts, tf):
    xs, ys, zs = [], [], []
    for vx, vy, vz in verts:
        x, y, z = apply_transform(tf, vx, vy, vz)
        xs.append(x)
        ys.append(y)
        zs.append(z)
    if not xs:
        return (tf[9], tf[10], tf[9], tf[10], 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys), min(zs), max(zs))


def rects_overlap(a, b, gap=0.0):
    return not (a[2] + gap <= b[0] or b[2] + gap <= a[0] or a[3] + gap <= b[1] or b[3] + gap <= a[1])


def find_free_spot(w, h, placed, bed_size, margin, gap, step=2.0, anchor=None):
    """Find a non-overlapping placement inside [margin, bed_size - margin].

    If anchor=(ax, ay) is given, pick the valid spot minimizing distance to anchor (keeps same-color parts clustered).
    """
    best = None
    best_dist = float("inf")
    y = margin
    while y + h <= bed_size - margin + 1e-6:
        x = margin
        while x + w <= bed_size - margin + 1e-6:
            cand = (x, y, x + w, y + h)
            if all(not rects_overlap(cand, p, gap) for p in placed):
                if anchor is None:
                    return x, y
                cx = x + w * 0.5
                cy = y + h * 0.5
                dist = (cx - anchor[0]) ** 2 + (cy - anchor[1]) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best = (x, y)
            x += step
        y += step
    return best


def render_preview(out_png: Path, placed_items, bed_size: float, prime_tower_rect=None):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        print("Pillow not installed; skipping PNG preview.")
        return
    scale = 3  # 256mm -> 768px
    pad = 40
    img_w = int(bed_size * scale) + pad * 2
    img = Image.new("RGB", (img_w, img_w), (245, 245, 245))
    draw = ImageDraw.Draw(img)

    # Bed grid
    draw.rectangle([pad, pad, pad + bed_size * scale, pad + bed_size * scale], fill=(52, 56, 62), outline=(20, 20, 20), width=2)
    for g in range(0, int(bed_size) + 1, 16):
        pos = pad + g * scale
        draw.line([(pos, pad), (pos, pad + bed_size * scale)], fill=(68, 73, 80), width=1)
        draw.line([(pad, pos), (pad + bed_size * scale, pos)], fill=(68, 73, 80), width=1)

    def to_px(x, y):
        # Flip Y so +Y is up like Bambu Studio
        return (pad + x * scale, pad + (bed_size - y) * scale)

    if prime_tower_rect:
        x0, y0, x1, y1 = prime_tower_rect
        p0 = to_px(x0, y1)
        p1 = to_px(x1, y0)
        draw.rectangle([p0[0], p0[1], p1[0], p1[1]], outline=(255, 215, 0), width=2)
        draw.text((p0[0] + 4, p0[1] + 4), "Prime Tower Reserve", fill=(255, 215, 0))

    palette = {
        "1": (210, 60, 50),
        "2": (125, 130, 140),
        "3": (25, 25, 30),
        "4": (240, 240, 245),
    }
    for item in placed_items:
        x0, y0, x1, y1 = item["rect"]
        p0 = to_px(x0, y1)
        p1 = to_px(x1, y0)
        col = palette.get(str(item["extruder"]), (80, 180, 220))
        outline = (255, 255, 255) if str(item["extruder"]) == "3" else (20, 20, 20)
        draw.rectangle([p0[0], p0[1], p1[0], p1[1]], fill=col, outline=outline, width=2)
        label = f"#{item['oid']}(T{item['extruder']})"
        txt_col = (20, 20, 20) if str(item["extruder"]) == "4" else (255, 255, 255)
        draw.text((p0[0] + 3, p0[1] + 3), label, fill=txt_col)

    draw.text((pad, 10), f"Merged Single Plate Preview ({int(bed_size)}x{int(bed_size)}mm) - {len(placed_items)} parts, 0 overlaps", fill=(20, 20, 20))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    print(f"Saved preview: {out_png}")


def merge_plates(input_path: Path, output_path: Path, bed_size: float, margin: float, gap: float, preview_path: Path | None):
    with zipfile.ZipFile(input_path, "r") as zf:
        all_names = zf.namelist()
        model_bytes = zf.read("3D/3dmodel.model")
        ms_bytes = zf.read("Metadata/model_settings.config")
        ps_bytes = zf.read("Metadata/project_settings.config") if "Metadata/project_settings.config" in all_names else None

        obj_verts = load_object_vertices(zf, model_bytes)

        ms_root = ET.fromstring(ms_bytes)
        obj_extruder = {}
        for obj in ms_root.findall("object"):
            oid = obj.attrib["id"]
            ext = "1"
            for m in obj.findall("metadata"):
                if m.attrib.get("key") == "extruder":
                    ext = m.attrib.get("value", "1")
            obj_extruder[oid] = ext

        plates = ms_root.findall("plate")
        if len(plates) <= 1:
            print("Already a single plate; copying directly.")
            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(input_path, output_path)
            return

        # Track which objects belong to plate 1 vs plates 2..N
        plate1 = plates[0]
        plate1_oids = set()
        for mi in plate1.findall("model_instance"):
            for m in mi.findall("metadata"):
                if m.attrib.get("key") == "object_id":
                    plate1_oids.add(m.attrib["value"])

        # Move all model_instance elements from plates 2..N into plate 1
        for pl in plates[1:]:
            for mi in list(pl.findall("model_instance")):
                plate1.append(mi)
            ms_root.remove(pl)

        # Rename plate 1 cleanly
        for m in plate1.findall("metadata"):
            if m.attrib.get("key") == "plater_name":
                m.attrib["value"] = "合并单盘-多色一盘出"

        # Parse 3D/3dmodel.model build items
        m3d_root = ET.fromstring(model_bytes)
        ns = {"m": NS_CORE}
        items = m3d_root.findall(".//m:build/m:item", ns)

        placed_rects = []
        placed_items = []

        # Reserve top-right area for Prime Tower (approx 55x55mm in upper right, typical Bambu placement)
        prime_tower_rect = (bed_size - 72.0, bed_size - 65.0, bed_size - 12.0, bed_size - 12.0)
        placed_rects.append(prime_tower_rect)

        to_place = []
        for it in items:
            oid = it.attrib["objectid"]
            tf = parse_transform(it.attrib["transform"])
            x0, y0, x1, y1, z0, z1 = bbox_2d(obj_verts.get(oid, []), tf)
            if oid in plate1_oids:
                # Keep plate 1 items at their original author-tuned positions!
                placed_rects.append((x0, y0, x1, y1))
                placed_items.append({"oid": oid, "extruder": obj_extruder.get(oid, "1"), "rect": (x0, y0, x1, y1), "moved": False})
            else:
                to_place.append((it, oid, tf, x0, y0, x1, y1))

        # Group moved parts by extruder (color) so same-color parts stay tightly clustered,
        # reducing travel distance and stringing. Within each color, place largest part first.
        to_place.sort(key=lambda t: (int(obj_extruder.get(t[1], "1")), -((t[5] - t[3]) * (t[6] - t[4]))))

        # Track centroid of already-placed parts for each extruder to cluster new same-color parts nearby
        color_anchors = {}
        # Prime tower center as default pull for multi-color parts when starting a new color cluster
        pt_center = ((prime_tower_rect[0] + prime_tower_rect[2]) * 0.5, (prime_tower_rect[1] + prime_tower_rect[3]) * 0.5)

        for it, oid, tf, x0, y0, x1, y1 in to_place:
            w = x1 - x0
            h = y1 - y0
            ext = obj_extruder.get(oid, "1")
            anchor = color_anchors.get(ext, pt_center)
            spot = find_free_spot(w, h, placed_rects, bed_size, margin, gap, step=2.0, anchor=anchor)
            if spot is None:
                raise RuntimeError(f"Cannot fit object {oid} ({w:.1f}x{h:.1f}mm) onto single {bed_size}mm plate!")
            nx0, ny0 = spot
            dx = nx0 - x0
            dy = ny0 - y0
            tf[9] += dx
            tf[10] += dy
            it.attrib["transform"] = " ".join(f"{v:.8g}" for v in tf)
            new_rect = (nx0, ny0, nx0 + w, ny0 + h)
            placed_rects.append(new_rect)
            placed_items.append({"oid": oid, "extruder": ext, "rect": new_rect, "moved": True})
            # Update color anchor to average of placed parts of this extruder
            same_rects = [p["rect"] for p in placed_items if p["extruder"] == ext and p["moved"]]
            ax = sum((r[0] + r[2]) * 0.5 for r in same_rects) / len(same_rects)
            ay = sum((r[1] + r[3]) * 0.5 for r in same_rects) / len(same_rects)
            color_anchors[ext] = (ax, ay)

        # Verify zero pairwise overlaps involving any moved part (original plate-1 concave nestings stay untouched)
        part_rects = [p["rect"] for p in placed_items]
        for i in range(len(part_rects)):
            for j in range(i + 1, len(part_rects)):
                if (placed_items[i]["moved"] or placed_items[j]["moved"]) and rects_overlap(part_rects[i], part_rects[j], gap=0.5):
                    raise RuntimeError(f"Overlap detected between {placed_items[i]['oid']} and {placed_items[j]['oid']}!")

        # Ensure print_sequence is "by layer" and drop per-object variable layer heights
        # (Bambu Studio rejects prime tower when objects on the same plate have different layer heights)
        has_var_lh = "Metadata/layer_heights_profile.txt" in all_names
        new_ps_bytes = ps_bytes
        if ps_bytes:
            ps = json.loads(ps_bytes.decode("utf-8"))
            ps["print_sequence"] = "by layer"
            if has_var_lh and float(ps.get("layer_height", "0.2")) > 0.16:
                ps["layer_height"] = "0.16"
            new_ps_bytes = json.dumps(ps, ensure_ascii=False, indent=4).encode("utf-8")

        # Write merged 3mf
        output_path.parent.mkdir(parents=True, exist_ok=True)
        skip_pattern = re.compile(
            r"^Metadata/(plate|plate_no_light|top|pick)_[2-9]\d*\.(png|json)$"
            r"|^Metadata/slice_info\.config$"
            r"|^Metadata/layer_heights_profile\.txt$"
        )
        new_model_bytes = ET.tostring(m3d_root, encoding="utf-8", xml_declaration=True)
        new_ms_bytes = ET.tostring(ms_root, encoding="utf-8", xml_declaration=True)

        with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zf.infolist():
                name = info.filename
                if skip_pattern.match(name):
                    continue
                if name == "3D/3dmodel.model":
                    zout.writestr(name, new_model_bytes)
                elif name == "Metadata/model_settings.config":
                    zout.writestr(name, new_ms_bytes)
                elif name == "Metadata/project_settings.config" and new_ps_bytes is not None:
                    zout.writestr(name, new_ps_bytes)
                else:
                    zout.writestr(name, zf.read(name))

    xs_all = [r[0] for r in part_rects] + [r[2] for r in part_rects]
    ys_all = [r[1] for r in part_rects] + [r[3] for r in part_rects]
    print(f"SUCCESS: Merged {len(plates)} plates -> 1 plate ({len(placed_items)} parts, 0 overlaps)")
    print(f"Combined footprint: X=[{min(xs_all):.1f}, {max(xs_all):.1f}] mm, Y=[{min(ys_all):.1f}, {max(ys_all):.1f}] mm on {int(bed_size)}x{int(bed_size)} mm bed")
    print(f"Output 3MF: {output_path}")
    if preview_path:
        render_preview(preview_path, placed_items, bed_size, prime_tower_rect)


def main():
    ap = argparse.ArgumentParser(description="Merge a multi-plate Bambu Studio .3mf into one plate.")
    ap.add_argument("--input", required=True, help="Source multi-plate .3mf path")
    ap.add_argument("--output", required=True, help="Destination single-plate .3mf path")
    ap.add_argument("--bed-size", type=float, default=256.0, help="Build plate size in mm (default 256 for P3C)")
    ap.add_argument("--margin", type=float, default=16.0, help="Safe margin from plate edge in mm")
    ap.add_argument("--gap", type=float, default=6.0, help="Minimum gap between moved parts in mm")
    ap.add_argument("--preview", help="Optional PNG top-down layout preview path")
    args = ap.parse_args()
    merge_plates(
        Path(args.input),
        Path(args.output),
        bed_size=args.bed_size,
        margin=args.margin,
        gap=args.gap,
        preview_path=Path(args.preview) if args.preview else None,
    )


if __name__ == "__main__":
    main()
