"""Create task-local Gaussian PLYs in a common projected reference frame."""
import hashlib
import math
import struct
from pathlib import Path

from pyproj import CRS, Transformer

from service.gaussian_merge import (axes_rotation, model_transform, multiply_rotation, read_layout,
                                    rotate_point, scene_vector)


def projection(source: str, target: str) -> Transformer:
    crs = [CRS.from_epsg(code) for code in (source, target)]
    if any(not item.is_projected or any(axis.unit_conversion_factor != 1 for axis in item.axis_info[:2])
           for item in crs):
        raise ValueError("自动转换需要以米为单位的投影 EPSG")
    return Transformer.from_crs(*crs, always_xy=True)


def reproject_lod(path: Path, destination: Path, transform: Transformer, source_origin: list,
                  target_origin: list, target_epsg: str, settings: dict) -> tuple[int, str]:
    layout = read_layout(path)
    axes, factor = model_transform(settings)
    basis = axes_rotation(axes)
    fields = {name: (struct.Struct("<" + code), pos) for name, code, pos in layout.fields}

    def components(names):
        return [fields[name] for name in names]

    xyz = components("xyz")
    rot = components([f"rot_{i}" for i in range(4)])
    scale = components([f"scale_{i}" for i in range(3)])
    normals = components(["nx", "ny", "nz"]) if all(k in fields for k in ("nx", "ny", "nz")) else []

    def read(row, props):
        return [fmt.unpack_from(row, pos)[0] for fmt, pos in props]

    def write(row, props, values):
        for (fmt, pos), value in zip(props, values):
            fmt.pack_into(row, pos, value)

    remove = {"epsg", *(prefix + axis for prefix in ("offset", "min", "max") for axis in "xyz")}
    header = [line for line in layout.header[:-1] if not (
        line.startswith("comment ") and line.split(maxsplit=2)[1].lower() in remove)]
    header.extend([f"comment epsg {target_epsg}", *(f"comment offset{a} {v:.17g}" for a, v in zip("xyz", target_origin)),
                   "end_header"])
    digest = hashlib.sha256()
    with path.open("rb") as source, destination.open("xb") as output:
        data = ("\n".join(header) + "\n").encode("ascii")
        output.write(data)
        digest.update(data)
        source.seek(layout.data_start)
        for start in range(0, layout.count, 8192):
            count = min(8192, layout.count - start)
            block = bytearray(source.read(count * layout.stride))
            view = memoryview(block)
            rows = [view[i:i + layout.stride] for i in range(0, len(block), layout.stride)]
            local = [scene_vector(read(row, xyz), axes, factor) for row in rows]
            east = [p[0] + source_origin[0] for p in local]
            north = [p[1] + source_origin[1] for p in local]
            x, y = transform.transform(east, north, errcheck=True)
            # Transform a short eastward tangent to account for local grid convergence.
            ex, ey = transform.transform([v + 0.1 for v in east], north, errcheck=True)
            for i, row in enumerate(rows):
                angle = math.atan2(ey[i] - y[i], ex[i] - x[i]) / 2
                rotation = multiply_rotation((math.cos(angle), 0, 0, math.sin(angle)), basis)
                write(row, xyz, (x[i] - target_origin[0], y[i] - target_origin[1], local[i][2]))
                write(row, rot, multiply_rotation(rotation, read(row, rot)))
                if normals:
                    write(row, normals, rotate_point(rotation, read(row, normals)))
                if factor != 1:
                    write(row, scale, [v + math.log(factor) for v in read(row, scale)])
            output.write(block)
            digest.update(block)
    return destination.stat().st_size, digest.hexdigest()
