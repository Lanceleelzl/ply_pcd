import struct
import math
import tempfile
import unittest
from pathlib import Path

from service.gaussian_merge import merge_level, read_layout, validate_regions, registration_components


def sample(path, offset, points, geo=True):
    header = ("ply\nformat binary_little_endian 1.0\n"
              + ("comment epsg 32650\n"
                 f"comment offsetx {offset[0]}\ncomment offsety {offset[1]}\ncomment offsetz {offset[2]}\n" if geo else "") +
              f"element vertex {len(points)}\n"
              "property float x\nproperty float y\nproperty float z\n"
              "property float scale_0\nproperty float scale_1\nproperty float scale_2\n"
              "property float opacity\n"
              "property float f_dc_0\nproperty float f_dc_1\nproperty float f_dc_2\n"
              "property float rot_0\nproperty float rot_1\nproperty float rot_2\nproperty float rot_3\nend_header\n")
    with path.open("wb") as output:
        output.write(header.encode("ascii"))
        for point in points:
            output.write(struct.pack("<14f", *point, 1, 1, 1, 0.5, 0, 0, 0, 1, 0, 0, 0))


class GaussianMergeTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_registration_matrix_aligns_unknown_source_and_gaussian_shape(self):
        target, source, result = (self.root / name for name in ("target.ply", "source.ply", "merged.ply"))
        sample(target, (1000, 2000, 10), [(0, 0, 0)])
        sample(source, (9000, 2000, 10), [(1, 0, 0)], geo=False)
        matrix = [[0, -2, 0, 5], [2, 0, 0, 7], [0, 0, 2, 0], [0, 0, 0, 1]]
        merge_level([target, source], result, [], correction=[(0, 0, 0), (1, 0, 0)],
                    registration_matrices=[None, matrix])
        layout = read_layout(result)
        with result.open("rb") as data:
            data.seek(layout.data_start + layout.stride)
            row = struct.unpack("<14f", data.read(layout.stride))
        self.assertEqual(row[:3], (6, 9, 0))
        self.assertAlmostEqual(row[3], 1 + math.log(2), places=6)
        self.assertAlmostEqual(row[10], math.sqrt(0.5), places=6)
        self.assertAlmostEqual(row[13], math.sqrt(0.5), places=6)

    def test_registration_matrix_rejects_shear_mirror_and_target_transform(self):
        valid = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
        for matrix in (
            [[1, 0.2, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
        ):
            with self.assertRaises(ValueError):
                registration_components(matrix)
        target, source, result = (self.root / name for name in ("target.ply", "source.ply", "merged.ply"))
        sample(target, (1000, 2000, 10), [(0, 0, 0)])
        sample(source, (1000, 2000, 10), [(0, 0, 0)])
        with self.assertRaisesRegex(ValueError, "待合入模型"):
            merge_level([target, source], result, [], registration_matrices=[valid, None])
        with self.assertRaisesRegex(ValueError, "已有坐标"):
            merge_level([target, source], result, [], registration_matrices=[None, valid])

    def test_merge_offsets_regions_and_attributes(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0), (5, 0, 0)])
        sample(second, (1004, 2000, 10), [(0, 0, 0), (5, 0, 0)])
        region = {"kind": "keep", "model": 0,
                  "polygon": [[-1, -1], [6, -1], [6, 1], [-1, 1]]}
        summary = merge_level([first, second], result, [region])
        self.assertEqual(summary["count"], 3)
        self.assertEqual(summary["by_model"], [2, 1])
        layout = read_layout(result)
        self.assertEqual(layout.offset, (1000, 2000, 10))
        self.assertEqual(layout.count, 3)
        with result.open("rb") as source:
            source.seek(layout.data_start)
            rows = [struct.unpack("<14f", source.read(56)) for _ in range(3)]
        self.assertEqual([row[0] for row in rows], [0, 5, 9])
        self.assertTrue(all(row[6] == 0.5 for row in rows))

    def test_conflicting_regions_stop_merge(self):
        source, result = self.root / "source.ply", self.root / "result.ply"
        sample(source, (1, 2, 3), [(0, 0, 0)])
        polygon = [[-1, -1], [1, -1], [1, 1], [-1, 1]]
        with self.assertRaisesRegex(ValueError, "冲突"):
            merge_level([source, source], result, [
                {"kind": "keep", "model": 0, "polygon": polygon},
                {"kind": "keep", "model": 1, "polygon": polygon},
            ])
        self.assertFalse(result.exists())

    def test_target_model_changes_output_origin_without_rebinding_region(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0)])
        sample(second, (1004, 2000, 10), [(0, 0, 0)])
        region = {"kind": "remove", "model": 1,
                  "polygon": [[-1, -1], [1, -1], [1, 1], [-1, 1]]}
        summary = merge_level([first, second], result, [region], target_model=1)
        self.assertEqual(summary["by_model"], [1, 0])
        layout = read_layout(result)
        self.assertEqual(layout.offset, (1004, 2000, 10))
        with result.open("rb") as source:
            source.seek(layout.data_start)
            self.assertEqual(struct.unpack("<3f", source.read(12)), (-4, 0, 0))

    def test_y_up_axis_maps_north_to_negative_z(self):
        first, second, result = (self.root / name for name in ("one.ply", "two.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0)])
        sample(second, (1000, 2005, 10), [(0, 0, 0)])
        summary = merge_level([first, second], result, [], axes=(1, -3, 2))
        self.assertEqual(summary["count"], 2)
        with result.open("rb") as source:
            source.seek(read_layout(result).data_start + 56)
            self.assertEqual(struct.unpack("<3f", source.read(12)), (0, 0, -5))

    def test_geographic_alignment_precedes_manual_correction(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0)])
        sample(second, (1004, 2002, 13), [(0, 0, 0)])
        merge_level([first, second], result, [], correction=[(0, 0, 0), (1, -2, 5)])
        layout = read_layout(result)
        with result.open("rb") as source:
            source.seek(layout.data_start + layout.stride)
            self.assertEqual(struct.unpack("<3f", source.read(12)), (5, 0, 8))

    def test_region_clips_source_after_geographic_and_manual_translation(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0)])
        sample(second, (1004, 2000, 10), [(0, 0, 0), (2, 0, 0)])
        region = {"kind": "per_model", "actions": ["none", "remove_inside"],
                  "polygon": [[6.5, -1], [7.5, -1], [7.5, 1], [6.5, 1]]}
        summary = merge_level([first, second], result, [region],
                              correction=[(0, 0, 0), (3, 0, 0)])
        self.assertEqual(summary["by_model"], [1, 1])
        layout = read_layout(result)
        with result.open("rb") as source:
            source.seek(layout.data_start)
            self.assertEqual([struct.unpack("<f", source.read(56)[:4])[0] for _ in range(2)], [0, 9])

    def test_rotation_changes_clipping_position_and_gaussian_orientation(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0)])
        sample(second, (1004, 2000, 10), [(1, 0, 0), (2, 0, 0)])
        half = math.sqrt(0.5)
        region = {"kind": "per_model", "actions": ["none", "remove_inside"],
                  "polygon": [[3.5, 0.5], [4.5, 0.5], [4.5, 1.5], [3.5, 1.5]]}
        summary = merge_level([first, second], result, [region],
                              rotations=[(1, 0, 0, 0), (half, 0, 0, half)])
        self.assertEqual(summary["by_model"], [1, 1])
        layout = read_layout(result)
        with result.open("rb") as source:
            source.seek(layout.data_start + layout.stride)
            row = struct.unpack("<14f", source.read(layout.stride))
        self.assertAlmostEqual(row[0], 4)
        self.assertAlmostEqual(row[1], 2)
        self.assertAlmostEqual(row[10], half)
        self.assertAlmostEqual(row[13], half)

    def test_rotation_respects_y_up_file_axes(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (1000, 2000, 10), [(0, 0, 0)])
        sample(second, (1000, 2000, 10), [(1, 0, 0)])
        half = math.sqrt(0.5)
        merge_level([first, second], result, [], axes=(1, -3, 2),
                    rotations=[(1, 0, 0, 0), (half, 0, 0, half)])
        layout = read_layout(result)
        with result.open("rb") as source:
            source.seek(layout.data_start + layout.stride)
            row = struct.unpack("<14f", source.read(layout.stride))
        self.assertAlmostEqual(row[0], 0)
        self.assertAlmostEqual(row[2], -1)
        self.assertAlmostEqual(row[12], half)

    def test_each_model_rules_export_in_target_axis_units_and_gaussian_shape(self):
        target, source, result = (self.root / name for name in ("target.ply", "source.ply", "merged.ply"))
        sample(target, (1000, 2000, 10), [(0, 0, 0)])
        sample(source, (1000, 2000, 10), [(1, 2, 3)])
        models = [
            {"epsg": "32650", "offset": [1000, 2000, 10], "axes": [1, -3, 2],
             "unit": "cm", "scale": 2.0},
            {"epsg": "32650", "offset": [1000, 2000, 10], "axes": [1, 2, 3],
             "unit": "m", "scale": 1.0},
        ]
        merge_level([target, source], result, [], coordinates=models)
        layout = read_layout(result)
        with result.open("rb") as data:
            data.seek(layout.data_start + layout.stride)
            row = struct.unpack("<14f", data.read(layout.stride))
        self.assertAlmostEqual(row[0], 50)
        self.assertAlmostEqual(row[1], 150)
        self.assertAlmostEqual(row[2], -100)
        self.assertAlmostEqual(row[3], 1 + math.log(50), places=6)
        self.assertAlmostEqual(row[10], math.sqrt(0.5))
        self.assertAlmostEqual(row[11], -math.sqrt(0.5))

        region = {"kind": "per_model", "actions": ["none", "remove_inside"],
                  "polygon": [[0.5, 1.5], [1.5, 1.5], [1.5, 2.5], [0.5, 2.5]]}
        self.assertEqual(merge_level([target, source], result, [region], coordinates=models)["by_model"], [1, 0])

    def test_unknown_target_origin_stays_absent_in_output(self):
        first, second, result = (self.root / name for name in ("first.ply", "second.ply", "merged.ply"))
        sample(first, (0, 0, 0), [(0, 0, 0)], geo=False)
        sample(second, (1004, 2000, 10), [(0, 0, 0)])
        summary = merge_level([first, second], result, [], correction=[(0, 0, 0), (3, 0, 0)],
                              coordinates=[{"epsg": "", "offset": None},
                                           {"epsg": "32650", "offset": [1004, 2000, 10]}])
        self.assertIsNone(summary["offset"])
        layout = read_layout(result)
        self.assertEqual(layout.epsg, "")
        self.assertFalse(any(line.startswith("comment offset") for line in layout.header))
        with result.open("rb") as source:
            source.seek(layout.data_start + layout.stride)
            self.assertEqual(struct.unpack("<3f", source.read(12)), (3, 0, 0))

    def test_conflicting_keep_polygons_are_rejected_before_reading_points(self):
        with self.assertRaisesRegex(ValueError, "冲突"):
            validate_regions([
                {"kind": "keep", "model": 0, "polygon": [[0, 0], [2, 0], [2, 2], [0, 2]]},
                {"kind": "keep", "model": 1, "polygon": [[1, 1], [3, 1], [3, 3], [1, 3]]},
            ], 2)

    def test_clip_regions_select_models_and_invert_boundary(self):
        first, second, result = (self.root / name for name in ("one.ply", "two.ply", "result.ply"))
        sample(first, (0, 0, 0), [(-2, 0, 0), (0, 0, 0), (2, 0, 0)])
        sample(second, (0, 0, 0), [(-2, 0, 0), (0, 0, 0), (2, 0, 0)])
        polygon = [[-1, -1], [1, -1], [1, 1], [-1, 1]]
        summary = merge_level([first, second], result, [
            {"kind": "clip", "models": [0], "side": "inside", "polygon": polygon},
            {"kind": "clip", "models": [1], "side": "outside", "polygon": polygon},
        ])
        self.assertEqual(summary["by_model"], [1, 2])

    def test_clip_regions_reject_empty_model_selection(self):
        with self.assertRaisesRegex(ValueError, "作用模型"):
            validate_regions([{"kind": "clip", "models": [], "side": "inside",
                               "polygon": [[0, 0], [1, 0], [0, 1]]}], 2)

    def test_select_region_keeps_only_chosen_models_on_selected_side(self):
        first, second, result = (self.root / name for name in ("one.ply", "two.ply", "result.ply"))
        sample(first, (0, 0, 0), [(0, 0, 0), (2, 0, 0)])
        sample(second, (0, 0, 0), [(0, 0, 0), (2, 0, 0)])
        polygon = [[-1, -1], [1, -1], [1, 1], [-1, 1]]
        summary = merge_level([first, second], result, [
            {"kind": "select", "models": [0], "side": "inside", "polygon": polygon},
        ])
        self.assertEqual(summary["by_model"], [2, 1])

    def test_one_boundary_can_delete_opposite_sides_for_two_models(self):
        first, second, result = (self.root / name for name in ("one.ply", "two.ply", "result.ply"))
        sample(first, (0, 0, 0), [(0, 0, 0), (2, 0, 0)])
        sample(second, (0, 0, 0), [(0, 0, 0), (2, 0, 0)])
        polygon = [[-1, -1], [1, -1], [1, 1], [-1, 1]]
        summary = merge_level([first, second], result, [{"kind": "per_model",
            "actions": ["remove_inside", "remove_outside"], "polygon": polygon}])
        self.assertEqual(summary["by_model"], [1, 1])
        with result.open("rb") as source:
            source.seek(read_layout(result).data_start)
            self.assertEqual([struct.unpack("<f", source.read(56)[:4])[0] for _ in range(2)], [2, 0])

    def test_overlapping_boundaries_apply_independently_without_owner_conflict(self):
        source, result = self.root / "one.ply", self.root / "result.ply"
        sample(source, (0, 0, 0), [(0, 0, 0), (2, 0, 0)])
        polygon = [[-1, -1], [1, -1], [1, 1], [-1, 1]]
        regions = [
            {"kind": "per_model", "actions": ["remove_inside", "none"], "polygon": polygon},
            {"kind": "per_model", "actions": ["none", "remove_outside"], "polygon": polygon},
        ]
        self.assertEqual(merge_level([source, source], result, regions)["by_model"], [1, 1])

    def test_per_model_actions_must_match_model_count(self):
        with self.assertRaisesRegex(ValueError, "逐模型"):
            validate_regions([{"kind": "per_model", "actions": ["remove_inside"],
                               "polygon": [[0, 0], [1, 0], [0, 1]]}], 2)

    def test_cpp_and_python_engines_match_on_mixed_schema_and_transforms(self):
        from service.gaussian_merge import find_merge_worker
        if find_merge_worker() is None:
            self.skipTest("gaussian_merge_worker binary not built")
        first = self.root / "sh0.ply"
        second = self.root / "sh1.ply"
        out_py = self.root / "merged_py.ply"
        out_cpp = self.root / "merged_cpp.ply"
        sample(first, (1000, 2000, 10), [(0, 0, 0), (3, 1, -2), (10, 10, 5)])
        sh1_header = (
            "ply\nformat binary_little_endian 1.0\n"
            "comment epsg 32650\ncomment offsetx 1004\ncomment offsety 2002\ncomment offsetz 12\n"
            "element vertex 3\n"
            "property float x\nproperty float y\nproperty float z\n"
            "property float scale_0\nproperty float scale_1\nproperty float scale_2\n"
            "property float opacity\n"
            "property float f_dc_0\nproperty float f_dc_1\nproperty float f_dc_2\n"
            + "".join(f"property float f_rest_{i}\n" for i in range(9))
            + "property float rot_0\nproperty float rot_1\nproperty float rot_2\nproperty float rot_3\nend_header\n"
        )
        with second.open("wb") as handle:
            handle.write(sh1_header.encode("ascii"))
            for idx, pt in enumerate([(0, 0, 0), (1, -1, 2), (5, 5, 0)]):
                handle.write(struct.pack("<23f", *pt, 0.5, 0.6, 0.7, 0.8, 0.1, 0.2, 0.3,
                                         *[float(idx + j) for j in range(9)], 1, 0, 0, 0))
        half = math.sqrt(0.5)
        regions = [
            {"kind": "per_model", "actions": ["remove_inside", "none"],
             "polygon": [[9, 9], [11, 9], [11, 11], [9, 11]]},
            {"kind": "per_model", "actions": ["none", "remove_outside"],
             "polygon": [[-5, -5], [8, -5], [8, 8], [-5, 8]]},
        ]
        kwargs = dict(
            correction=[(0, 0, 0), (1.5, -0.5, 2.0)],
            rotations=[(1, 0, 0, 0), (half, 0, 0, half)],
            axes=(1, -3, 2),
        )
        res_py = merge_level([first, second], out_py, regions, engine="python", max_sh_degree=1, **kwargs)
        progress_events = []
        res_cpp = merge_level([first, second], out_cpp, regions, engine="cpp", max_sh_degree=1,
                              progress=lambda p, t: progress_events.append((p, t)), **kwargs)
        # Also verify default mixed-SH alignment drops to lowest (SH0, 14 floats = 56B)
        out_default = self.root / "merged_default.ply"
        merge_level([first, second], out_default, regions, engine="cpp", **kwargs)
        self.assertEqual(read_layout(out_default).stride, 56)
        self.assertEqual(res_py["count"], res_cpp["count"])
        self.assertEqual(res_py["by_model"], res_cpp["by_model"])
        for a, b in zip(res_py["bounds"]["min"], res_cpp["bounds"]["min"]):
            self.assertAlmostEqual(a, b, places=6)
        for a, b in zip(res_py["bounds"]["max"], res_cpp["bounds"]["max"]):
            self.assertAlmostEqual(a, b, places=6)
        self.assertTrue(progress_events and progress_events[-1][0] == progress_events[-1][1])
        layout_py = read_layout(out_py)
        layout_cpp = read_layout(out_cpp)
        self.assertEqual(layout_py.count, layout_cpp.count)
        self.assertEqual(layout_py.stride, layout_cpp.stride)
        with out_py.open("rb") as fp, out_cpp.open("rb") as fc:
            fp.seek(layout_py.data_start)
            fc.seek(layout_cpp.data_start)
            for _ in range(layout_py.count):
                row_py = struct.unpack("<23f", fp.read(layout_py.stride))
                row_cpp = struct.unpack("<23f", fc.read(layout_cpp.stride))
                for v1, v2 in zip(row_py, row_cpp):
                    self.assertAlmostEqual(v1, v2, places=5)

    def test_cpp_engine_cancellation_cleans_output(self):
        from service.gaussian_merge import find_merge_worker
        if find_merge_worker() is None:
            self.skipTest("gaussian_merge_worker binary not built")
        src, dst = self.root / "src.ply", self.root / "cancelled.ply"
        sample(src, (1000, 2000, 10), [(float(i), 0.0, 0.0) for i in range(1000)])

        class StopMerge(Exception):
            pass

        def cancel_immediately(_p, _t):
            raise StopMerge()

        with self.assertRaises(StopMerge):
            merge_level([src], dst, [], engine="cpp", progress=cancel_immediately)
        self.assertFalse(dst.exists())

    def test_max_sh_degree_zero_strips_sh_rest_for_both_engines(self):
        from service.gaussian_merge import find_merge_worker, sh_degree_from_fields
        sh1 = self.root / "sh1_in.ply"
        sh1_header = (
            "ply\nformat binary_little_endian 1.0\n"
            "comment epsg 32650\ncomment offsetx 1000\ncomment offsety 2000\ncomment offsetz 10\n"
            "element vertex 2\n"
            "property float x\nproperty float y\nproperty float z\n"
            "property float scale_0\nproperty float scale_1\nproperty float scale_2\n"
            "property float opacity\n"
            "property float f_dc_0\nproperty float f_dc_1\nproperty float f_dc_2\n"
            + "".join(f"property float f_rest_{i}\n" for i in range(9))
            + "property float rot_0\nproperty float rot_1\nproperty float rot_2\nproperty float rot_3\nend_header\n"
        )
        with sh1.open("wb") as handle:
            handle.write(sh1_header.encode("ascii"))
            handle.write(struct.pack("<23f", 1, 2, 3, 0.5, 0.6, 0.7, 0.8, 0.1, 0.2, 0.3,
                                     *[9.0] * 9, 1, 0, 0, 0))
            handle.write(struct.pack("<23f", 4, 5, 6, 0.5, 0.6, 0.7, 0.8, 0.4, 0.5, 0.6,
                                     *[9.0] * 9, 1, 0, 0, 0))
        engines = ["python", "cpp"] if find_merge_worker() is not None else ["python"]
        for eng in engines:
            out = self.root / f"out_sh0_{eng}.ply"
            summary = merge_level([sh1], out, [], engine=eng, max_sh_degree=0)
            self.assertEqual(summary["count"], 2)
            layout = read_layout(out)
            self.assertEqual(sh_degree_from_fields(layout.fields), 0)
            self.assertEqual(layout.stride, 56)
            with out.open("rb") as f:
                f.seek(layout.data_start)
                row = struct.unpack("<14f", f.read(56))
            self.assertAlmostEqual(row[0], 1.0)
            self.assertAlmostEqual(row[7], 0.1)
            self.assertAlmostEqual(row[10], 1.0)
