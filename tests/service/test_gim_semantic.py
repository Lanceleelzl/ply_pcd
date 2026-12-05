# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for Document 57 GIM semantic OBB extraction, Gaussian labeling, and label-based PLY export."""
from __future__ import annotations

import json
import math
import struct
import tempfile
import unittest
from pathlib import Path

from service.gaussian_editor_rules import contains, export_ply_by_labels, validate_rules
from service.gaussian_merge import read_layout
from service.gim_semantic import (
    ALGORITHM_VERSION,
    LABEL_AMBIGUOUS,
    LABEL_UNKNOWN,
    PRIORITY_COMPONENT,
    PRIORITY_PRIMARY_DEVICE,
    SemanticEntitySpec,
    build_layer_to_common_matrix,
    fit_obb,
    label_gaussian_ply,
    mat4_transform_point,
)


def _write_binary_ply(path: Path, points: list[tuple[float, float, float]]) -> None:
    props = [
        "x", "y", "z",
        "f_dc_0", "f_dc_1", "f_dc_2",
        "opacity",
        "scale_0", "scale_1", "scale_2",
        "rot_0", "rot_1", "rot_2", "rot_3",
    ]
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        f"element vertex {len(points)}\n"
        + "".join(f"property float {p}\n" for p in props)
        + "end_header\n"
    ).encode("ascii")
    with path.open("wb") as handle:
        handle.write(header)
        for idx, (x, y, z) in enumerate(points):
            handle.write(struct.pack("<14f", x, y, z, 0.5, 0.5, 0.5, float(idx), -3.0, -3.0, -3.0, 1.0, 0.0, 0.0, 0.0))


class GimSemanticTests(unittest.TestCase):
    def test_fit_obb_matches_editor_contains_quaternion_convention(self) -> None:
        # Build a tilted 4m x 0.4m x 0.4m bushing rotated 35 deg around Z
        angle = math.radians(35.0)
        ca, sa = math.cos(angle), math.sin(angle)
        pts: list[tuple[float, float, float]] = []
        for lx in (-2.0, -1.0, 0.0, 1.0, 2.0):
            for ly in (-0.2, 0.2):
                for lz in (-0.2, 0.2):
                    wx = 10.0 + ca * lx - sa * ly
                    wy = 5.0 + sa * lx + ca * ly
                    wz = 3.0 + lz
                    pts.append((wx, wy, wz))
        obb = fit_obb(pts, padding_m=0.05)
        validate_rules([obb])
        for pt in pts:
            self.assertTrue(contains(obb, pt), f"OBB should contain vertex {pt}")
        # Point far off the tilted axis but inside AABB corner should be rejected by compact OBB
        self.assertFalse(contains(obb, (11.5, 3.8, 3.0)))
        vol_obb = obb["size"][0] * obb["size"][1] * obb["size"][2]
        aabb_vol = (
            (obb["aabb_max"][0] - obb["aabb_min"][0])
            * (obb["aabb_max"][1] - obb["aabb_min"][1])
            * (obb["aabb_max"][2] - obb["aabb_min"][2])
        )
        self.assertLess(vol_obb, aabb_vol * 0.6)

    def test_layer_to_common_matrix_chain(self) -> None:
        # 1000 mm -> 1 m, rotated +90 deg around Z -> (0, 1, 0), shifted by (10, 20, 30)
        m = build_layer_to_common_matrix(
            layer_transform={"translation": [10.0, 20.0, 30.0], "rotation_degrees": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]},
            gim_scale=0.001,
            gim_azimuth_deg=90.0,
            origin_offset=(1.0, 2.0, 3.0),
        )
        x, y, z = mat4_transform_point(m, (1000.0, 0.0, 0.0))
        self.assertAlmostEqual(x, 11.0, places=6)
        self.assertAlmostEqual(y, 23.0, places=6)
        self.assertAlmostEqual(z, 33.0, places=6)

    def test_two_stage_labeling_disambiguation_rejection_and_exact_label_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Entity 1: transformer body at x in [0, 2], y in [0, 2], z in [0, 2]
            body_pts = [(x, y, z) for x in (0.0, 1.0, 2.0) for y in (0.0, 1.0, 2.0) for z in (0.0, 1.0, 2.0)]
            body_obb = fit_obb(body_pts, padding_m=0.2)
            # Entity 2: high-voltage bushing component attached near (1, 1, 2.0..3.0), higher priority
            bushing_pts = [(1.0, 1.0, 1.99)] + [(x, y, z) for x in (0.9, 1.1) for y in (0.9, 1.1) for z in (1.95, 2.5, 3.0)]
            bushing_obb = fit_obb(bushing_pts, padding_m=0.2)
            # Entity 3 & 4: two equal-priority sibling devices overlapping at (10.0, 0.0, 0.0)
            sib_a_pts = [(9.0, 0.0, 0.0), (9.9, 0.0, 0.0)]
            sib_b_pts = [(10.1, 0.0, 0.0), (11.0, 0.0, 0.0)]
            sib_a_obb = fit_obb(sib_a_pts, padding_m=0.2)
            sib_b_obb = fit_obb(sib_b_pts, padding_m=0.2)

            extraction = {
                "algorithm_version": ALGORITHM_VERSION,
                "coordinate_transform": {},
                "ifc_files": [],
                "entities": [
                    SemanticEntitySpec(
                        label_id=1, entity_id="主变/本体", level="component", area_name="主变区",
                        bay_name="主变本体01", main_device_name="主变", component_name="本体",
                        device_type="1", device_type_name="油浸式变压器(电抗器)",
                        priority=PRIORITY_PRIMARY_DEVICE, padding_m=0.2, max_dist_m=0.25,
                        mapping_basis="test", status="confirmed", source_nodes=["cbm/a"],
                        obbs=[body_obb], virtual_inspection_points=[], sample_points=body_pts,
                    ),
                    SemanticEntitySpec(
                        label_id=2, entity_id="主变/高压套管", level="component", area_name="主变区",
                        bay_name="主变本体01", main_device_name="主变", component_name="高压套管",
                        device_type="1", device_type_name="油浸式变压器(电抗器)",
                        priority=PRIORITY_COMPONENT, padding_m=0.2, max_dist_m=0.25,
                        mapping_basis="test", status="confirmed", source_nodes=["cbm/b"],
                        obbs=[bushing_obb], virtual_inspection_points=[], sample_points=bushing_pts,
                    ),
                    SemanticEntitySpec(
                        label_id=3, entity_id="间隔1/设备A", level="main_device", area_name="220kV",
                        bay_name="间隔1", main_device_name="设备A", component_name="",
                        device_type="6", device_type_name="电流互感器",
                        priority=PRIORITY_PRIMARY_DEVICE, padding_m=0.2, max_dist_m=0.25,
                        mapping_basis="test", status="confirmed", source_nodes=["cbm/c"],
                        obbs=[sib_a_obb], virtual_inspection_points=[], sample_points=sib_a_pts,
                    ),
                    SemanticEntitySpec(
                        label_id=4, entity_id="间隔1/设备B", level="main_device", area_name="220kV",
                        bay_name="间隔1", main_device_name="设备B", component_name="",
                        device_type="6", device_type_name="电流互感器",
                        priority=PRIORITY_PRIMARY_DEVICE, padding_m=0.2, max_dist_m=0.25,
                        mapping_basis="test", status="confirmed", source_nodes=["cbm/d"],
                        obbs=[sib_b_obb], virtual_inspection_points=[], sample_points=sib_b_pts,
                    ),
                ],
            }

            ply_points = [
                (0.05, 0.05, 0.05),   # 0: body only -> label 1
                (1.0, 1.0, 2.5),      # 1: bushing only -> label 2
                (1.0, 1.0, 1.98),     # 2: overlap between body & bushing -> component priority wins -> label 2
                (10.0, 0.0, 0.0),     # 3: exact midpoint of equal-priority siblings -> AMBIGUOUS (65535)
                (50.0, 50.0, 50.0),   # 4: outside all OBBs -> UNKNOWN (0)
                (0.5, 0.5, 0.5),      # 5: inside body OBB but > 0.25m from any sample vertex -> UNKNOWN (0)
            ]
            ply_path = tmp_dir / "scene.ply"
            _write_binary_ply(ply_path, ply_points)

            labels_path = tmp_dir / "scene.labels.u16"
            meta_path = tmp_dir / "scene.semantic.json"
            meta = label_gaussian_ply(ply_path, extraction, labels_path, meta_path)

            raw_labels = struct.unpack(f"<{len(ply_points)}H", labels_path.read_bytes())
            self.assertEqual(raw_labels, (1, 2, 2, LABEL_AMBIGUOUS, LABEL_UNKNOWN, LABEL_UNKNOWN))
            self.assertEqual(meta["summary"]["labeled_gaussians"], 3)
            self.assertEqual(meta["summary"]["ambiguous_gaussians"], 1)
            self.assertEqual(meta["summary"]["unknown_gaussians"], 2)
            self.assertTrue(json.loads(meta_path.read_text(encoding="utf-8"))["source_ply"]["sha256"])

            # Export entity 1 (body) by labels: must export ONLY point 0 (not point 2 which was inside body OBB!)
            out_body = tmp_dir / "body_only.ply"
            written = export_ply_by_labels(ply_path, out_body, labels_path, {1})
            self.assertEqual(written, 1)
            self.assertEqual(read_layout(out_body).count, 1)

            # Error path: mismatched labels length or empty target set
            with self.assertRaises(ValueError):
                export_ply_by_labels(ply_path, tmp_dir / "bad.ply", labels_path, set())
            bad_labels = tmp_dir / "short.u16"
            bad_labels.write_bytes(b"\x01\x00")
            with self.assertRaises(ValueError):
                export_ply_by_labels(ply_path, tmp_dir / "bad2.ply", bad_labels, {1})


if __name__ == "__main__":
    unittest.main()
