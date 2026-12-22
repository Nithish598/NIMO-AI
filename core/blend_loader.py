"""
core/blend_loader.py — Native Pure-Python Blender 5.x (.blend) Scene, Mesh,
Shape-Key, Material & Packed-Texture Loader for ULTRON.

Parses zstd-compressed or uncompressed Blender .blend files directly using
Python 3.14's built-in `compression.zstd` and full SDNA introspection — zero
external Blender binary or background process required.

Extracts from the user's `White_Emoji_Expressive_Character_Colored.blend`:
  - All 26 3D mesh objects (positions, triangulated indices, smooth normals,
    per-corner UVs, per-face material indices, object world transforms)
  - All 21 facial Shape-Key datablocks (Basis + relative vertex deltas)
  - All 17 shader node materials (Principled BSDF / Emission / Image links)
  - All 4 packed painted PNG textures
  - Studio camera & lights
  - Caches extracted numpy arrays + PNGs in `assets/kawaii/cache/` for <40ms startup.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import struct
from typing import Any, Optional

import numpy as np

try:
    from compression import zstd as _zstd
except ImportError:
    _zstd = None  # type: ignore[assignment]


@dataclass
class MaterialSpec:
    name: str
    base_color: tuple[float, float, float, float] = (0.9, 0.9, 0.95, 1.0)
    emission_color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    emission_strength: float = 0.0
    roughness: float = 0.35
    metallic: float = 0.0
    alpha: float = 1.0
    coat_weight: float = 0.0
    texture_name: str = ""
    is_transparent: bool = False


@dataclass
class MeshPart:
    name: str
    mesh_name: str
    # Expanded per-corner (or unique vertex-uv) arrays ready for direct GPU upload
    base_positions: np.ndarray        # (N, 3) float32
    normals: np.ndarray               # (N, 3) float32
    uvs: np.ndarray                   # (N, 2) float32
    indices: np.ndarray               # (M, 3) uint32
    mat_indices: np.ndarray           # (M,) int32 — per-triangle material slot
    material_names: list[str]
    # Mapping from expanded vertex index -> original Blender vertex index (for fast shape-key morphing)
    orig_vert_map: np.ndarray         # (N,) int32
    # Original-vertex-space shape key deltas: key_name -> (V_orig, 3) float32
    shape_deltas: dict[str, np.ndarray] = field(default_factory=dict)
    # World transform (location, rotation xyz Euler, scale)
    location: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    # Pre-split draw groups by material slot: list[(material_name, tri_indices uint32 flat)]
    submeshes: list[tuple[str, np.ndarray]] = field(default_factory=list)


@dataclass
class BlendScene:
    parts: dict[str, MeshPart]
    materials: dict[str, MaterialSpec]
    textures: dict[str, Path]
    camera_loc: tuple[float, float, float] = (0.0, -5.8, -0.02)
    lights: list[tuple[str, tuple[float, float, float]]] = field(default_factory=list)
    all_shape_keys: list[str] = field(default_factory=list)
    source_path: str = ""


class _SDNA:
    def __init__(self, dna_bytes: bytes, ptr_size: int = 8, endian: str = "<"):
        self.ptr_size = ptr_size
        self.endian = endian
        dp = 8  # skip b"SDNANAME"
        nn = struct.unpack_from(f"{endian}I", dna_bytes, dp)[0]; dp += 4
        names: list[str] = []
        for _ in range(nn):
            e = dna_bytes.index(b"\x00", dp)
            names.append(dna_bytes[dp:e].decode("utf-8", "replace"))
            dp = e + 1
        dp = (dp + 3) & ~3
        dp += 4  # skip b"TYPE"
        nt = struct.unpack_from(f"{endian}I", dna_bytes, dp)[0]; dp += 4
        types: list[str] = []
        for _ in range(nt):
            e = dna_bytes.index(b"\x00", dp)
            types.append(dna_bytes[dp:e].decode("utf-8", "replace"))
            dp = e + 1
        dp = (dp + 3) & ~3
        dp += 4  # skip b"TLEN"
        tlens = list(struct.unpack_from(f"{endian}{nt}H", dna_bytes, dp)); dp += 2 * nt
        dp = (dp + 3) & ~3
        dp += 4  # skip b"STRC"
        ns = struct.unpack_from(f"{endian}I", dna_bytes, dp)[0]; dp += 4
        self.structs: list[tuple[str, int, dict[str, tuple[str, str, int, int]]]] = []
        self.by_name: dict[str, tuple[str, int, dict[str, tuple[str, str, int, int]]]] = {}
        for _ in range(ns):
            ti, nf = struct.unpack_from(f"{endian}HH", dna_bytes, dp); dp += 4
            fmap: dict[str, tuple[str, str, int, int]] = {}
            off = 0
            for _ in range(nf):
                fti, fni = struct.unpack_from(f"{endian}HH", dna_bytes, dp); dp += 4
                fn, ft = names[fni], types[fti]
                fs = ptr_size if "*" in fn else tlens[fti]
                for m in re.findall(r"\[(\d+)\]", fn):
                    fs *= int(m)
                clean = fn.lstrip("*").split("[")[0]
                fmap[clean] = (ft, fn, off, fs)
                off += fs
            info = (types[ti], tlens[ti], fmap)
            self.structs.append(info)
            self.by_name[types[ti]] = info

    def fld(self, sname: str, cname: str) -> Optional[tuple[str, str, int, int]]:
        st = self.by_name.get(sname)
        return st[2].get(cname) if st else None

    def sizeof(self, sname: str) -> int:
        return self.by_name[sname][1]

    def rptr(self, buf: bytes, sname: str, cname: str, base: int = 0) -> int:
        f = self.fld(sname, cname)
        if not f:
            return 0
        fmt = f"{self.endian}{'Q' if self.ptr_size == 8 else 'I'}"
        return struct.unpack_from(fmt, buf, base + f[2])[0]

    def rint(self, buf: bytes, sname: str, cname: str, base: int = 0) -> int:
        f = self.fld(sname, cname)
        return struct.unpack_from(f"{self.endian}i", buf, base + f[2])[0] if f else 0

    def rshort(self, buf: bytes, sname: str, cname: str, base: int = 0) -> int:
        f = self.fld(sname, cname)
        return struct.unpack_from(f"{self.endian}h", buf, base + f[2])[0] if f else 0

    def rint8(self, buf: bytes, sname: str, cname: str, base: int = 0) -> int:
        f = self.fld(sname, cname)
        return struct.unpack_from(f"{self.endian}b", buf, base + f[2])[0] if f else 0

    def rfloat(self, buf: bytes, sname: str, cname: str, base: int = 0) -> float:
        f = self.fld(sname, cname)
        return struct.unpack_from(f"{self.endian}f", buf, base + f[2])[0] if f else 0.0

    def rfloats(self, buf: bytes, sname: str, cname: str, n: int, base: int = 0) -> tuple[float, ...]:
        f = self.fld(sname, cname)
        if not f:
            return tuple(0.0 for _ in range(n))
        return struct.unpack_from(f"{self.endian}{n}f", buf, base + f[2])

    def rstr(self, buf: bytes, sname: str, cname: str, base: int = 0) -> str:
        f = self.fld(sname, cname)
        if not f:
            return ""
        raw = buf[base + f[2] : base + f[2] + f[3]]
        return raw.split(b"\x00", 1)[0].decode("utf-8", "replace")


def _compute_smooth_normals(positions: np.ndarray, indices: np.ndarray) -> np.ndarray:
    """Compute area-weighted smooth vertex normals cleanly."""
    if len(positions) == 0 or len(indices) == 0:
        return np.zeros_like(positions, dtype=np.float32)
    p0 = positions[indices[:, 0]]
    p1 = positions[indices[:, 1]]
    p2 = positions[indices[:, 2]]
    fn = np.cross(p1 - p0, p2 - p0).astype(np.float64)
    n = np.zeros((len(positions), 3), dtype=np.float64)
    for k in range(3):
        np.add.at(n, indices[:, k], fn)
    lens = np.linalg.norm(n, axis=1, keepdims=True)
    n /= np.maximum(lens, 1e-9)
    return n.astype(np.float32)


def _extract_material(
    mat_buf: bytes,
    sdna: _SDNA,
    by_ptr: dict[int, tuple],
) -> MaterialSpec:
    raw_name = sdna.rstr(mat_buf, "ID", "name")
    name = raw_name[2:] if raw_name.startswith("MA") else raw_name
    spec = MaterialSpec(
        name=name,
        base_color=(
            sdna.rfloat(mat_buf, "Material", "r"),
            sdna.rfloat(mat_buf, "Material", "g"),
            sdna.rfloat(mat_buf, "Material", "b"),
            sdna.rfloat(mat_buf, "Material", "a") or 1.0,
        ),
        roughness=sdna.rfloat(mat_buf, "Material", "roughness") or 0.4,
        metallic=sdna.rfloat(mat_buf, "Material", "metallic"),
    )

    nt_ptr = sdna.rptr(mat_buf, "Material", "nodetree")
    if not nt_ptr or nt_ptr not in by_ptr:
        return spec

    nt_buf = by_ptr[nt_ptr][5]
    nodes_f = sdna.fld("bNodeTree", "nodes")
    if not nodes_f:
        return spec

    # Walk all shader nodes in the material's node tree
    cur_node = struct.unpack_from("<Q", nt_buf, nodes_f[2])[0]
    tex_images: list[str] = []
    while cur_node and cur_node in by_ptr:
        nbuf = by_ptr[cur_node][5]
        idname = sdna.rstr(nbuf, "bNode", "idname")

        if idname == "ShaderNodeTexImage":
            img_ptr = sdna.rptr(nbuf, "bNode", "id")
            if img_ptr and img_ptr in by_ptr:
                iname = sdna.rstr(by_ptr[img_ptr][5], "ID", "name")
                iname = iname[2:] if iname.startswith("IM") else iname
                if iname and iname not in ("Render Result", "Viewer Node"):
                    tex_images.append(iname)

        elif idname in ("ShaderNodeBsdfPrincipled", "ShaderNodeEmission", "ShaderNodeBsdfGlass"):
            inp_f = sdna.fld("bNode", "inputs")
            cur_sock = struct.unpack_from("<Q", nbuf, inp_f[2])[0] if inp_f else 0
            while cur_sock and cur_sock in by_ptr:
                sbuf = by_ptr[cur_sock][5]
                sname = sdna.rstr(sbuf, "bNodeSocket", "name")
                sid = sdna.rstr(sbuf, "bNodeSocket", "identifier")
                dv_ptr = sdna.rptr(sbuf, "bNodeSocket", "default_value")
                if dv_ptr and dv_ptr in by_ptr:
                    dv = by_ptr[dv_ptr][5]
                    if sname == "Base Color" and len(dv) >= 16:
                        r, g, b, a = struct.unpack_from("<4f", dv, 0)
                        spec.base_color = (r, g, b, a)
                    elif sname == "Color" and idname == "ShaderNodeEmission" and len(dv) >= 16:
                        r, g, b, _ = struct.unpack_from("<4f", dv, 0)
                        spec.emission_color = (r, g, b)
                    elif sname == "Emission Color" and len(dv) >= 16:
                        r, g, b, _ = struct.unpack_from("<4f", dv, 0)
                        spec.emission_color = (r, g, b)
                    elif sname == "Emission Strength" and len(dv) >= 8:
                        spec.emission_strength = struct.unpack_from("<f", dv, 4)[0]
                    elif sname == "Strength" and idname == "ShaderNodeEmission" and len(dv) >= 8:
                        spec.emission_strength = struct.unpack_from("<f", dv, 4)[0]
                    elif sname == "Roughness" and len(dv) >= 8:
                        spec.roughness = struct.unpack_from("<f", dv, 4)[0]
                    elif sname == "Metallic" and len(dv) >= 8:
                        spec.metallic = struct.unpack_from("<f", dv, 4)[0]
                    elif sname == "Alpha" and len(dv) >= 8:
                        spec.alpha = struct.unpack_from("<f", dv, 4)[0]
                    elif sid in ("Coat Weight", "Clearcoat") and len(dv) >= 8:
                        spec.coat_weight = struct.unpack_from("<f", dv, 4)[0]
                cur_sock = sdna.rptr(sbuf, "bNodeSocket", "next")

        cur_node = sdna.rptr(nbuf, "bNode", "next")

    if tex_images:
        spec.texture_name = tex_images[0]
    if spec.alpha < 0.98 or "Cornea" in spec.name or "Tear" in spec.name:
        spec.is_transparent = True
    return spec


def _read_mesh_attributes(
    me_buf: bytes,
    sdna: _SDNA,
    by_ptr: dict[int, tuple],
) -> dict[str, tuple[int, int, bytes]]:
    """Read Blender 5.0 AttributeStorage entries -> {attr_name: (data_type, count, raw_bytes)}."""
    out: dict[str, tuple[int, int, bytes]] = {}
    as_f = sdna.fld("Mesh", "attribute_storage")
    if not as_f:
        return out
    as_off = as_f[2]
    attrs_ptr = sdna.rptr(me_buf, "AttributeStorage", "dna_attributes", base=as_off)
    attrs_num = sdna.rint(me_buf, "AttributeStorage", "dna_attributes_num", base=as_off)
    if not attrs_ptr or attrs_ptr not in by_ptr or attrs_num <= 0:
        return out

    arr_buf = by_ptr[attrs_ptr][5]
    attr_sz = sdna.sizeof("Attribute")
    for i in range(attrs_num):
        base = i * attr_sz
        if base + attr_sz > len(arr_buf):
            break
        name_ptr = sdna.rptr(arr_buf, "Attribute", "name", base=base)
        dtype = sdna.rshort(arr_buf, "Attribute", "data_type", base=base)
        storage_type = sdna.rint8(arr_buf, "Attribute", "storage_type", base=base)
        data_ptr = sdna.rptr(arr_buf, "Attribute", "data", base=base)
        if storage_type != 0 or not name_ptr or name_ptr not in by_ptr or not data_ptr or data_ptr not in by_ptr:
            continue
        aname = by_ptr[name_ptr][5].split(b"\x00", 1)[0].decode("utf-8", "replace")
        aa_buf = by_ptr[data_ptr][5]
        if len(aa_buf) < 24:
            continue
        raw_ptr = sdna.rptr(aa_buf, "AttributeArray", "data")
        sz_f = sdna.fld("AttributeArray", "size")
        count = struct.unpack_from("<q", aa_buf, sz_f[2])[0] if sz_f else 0
        if raw_ptr and raw_ptr in by_ptr:
            out[aname] = (dtype, int(count), by_ptr[raw_ptr][5])
    return out


def parse_blend_file(blend_path: Path, cache_dir: Path) -> BlendScene:
    """Parse `.blend` binary and save fast `.npz` + PNG cache inside `cache_dir`."""
    blend_path = Path(blend_path)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)

    raw = blend_path.read_bytes()
    if raw[:4] == b"\x28\xb5\x2f\xfd":
        if _zstd is None:
            raise RuntimeError("Python 3.14 compression.zstd is required to decompress this .blend file.")
        data = _zstd.decompress(raw)
    else:
        data = raw

    if data[:7] != b"BLENDER":
        raise RuntimeError(f"Unsupported Blender file header: {data[:16]!r}")

    if data[7:8] in (b"_", b"-"):
        ptr_size = 4 if data[7:8] == b"_" else 8
        endian = "<" if data[8:9] == b"v" else ">"
        pos = 12
        bhead_fmt = f"{endian}4sI{'Q' if ptr_size == 8 else 'I'}II"
        big_bhead = False
    else:
        hdr_len = int(data[7:9].decode("ascii"))
        ptr_size = 8 if data[9:10] == b"-" else 4
        endian = "<" if data[12:13] == b"v" else ">"
        pos = hdr_len
        bhead_fmt = f"{endian}4siQqq"
        big_bhead = True
    bsz = struct.calcsize(bhead_fmt)

    blocks: list[tuple[str, int, int, int, int, bytes]] = []
    # Top-level ID blocks have unique addresses across the file, while DATA sub-blocks
    # belong strictly to their preceding ID block and may reuse freed heap addresses!
    id_by_ptr: dict[int, tuple[str, int, int, int, int, bytes]] = {}
    id_local_data: dict[int, dict[int, tuple[str, int, int, int, int, bytes]]] = {}
    global_data_by_ptr: dict[int, tuple[str, int, int, int, int, bytes]] = {}
    dna_bytes: Optional[bytes] = None
    cur_owner_ptr = 0
    while pos + bsz <= len(data):
        if big_bhead:
            c, sn, ptr, blen, nr = struct.unpack_from(bhead_fmt, data, pos)
        else:
            c, blen, ptr, sn, nr = struct.unpack_from(bhead_fmt, data, pos)
        pos += bsz
        cs = c.rstrip(b"\x00").decode("latin1")
        pl = data[pos : pos + blen]
        pos += blen
        rec = (cs, sn, ptr, blen, nr, pl)
        blocks.append(rec)
        if cs == "DATA":
            if ptr:
                global_data_by_ptr[ptr] = rec
                if cur_owner_ptr:
                    id_local_data.setdefault(cur_owner_ptr, {})[ptr] = rec
        else:
            cur_owner_ptr = ptr
            if ptr:
                id_by_ptr[ptr] = rec
                id_local_data.setdefault(ptr, {})
        if cs == "DNA1":
            dna_bytes = pl
        if cs == "ENDB":
            break

    if dna_bytes is None:
        raise RuntimeError("DNA1 block missing in .blend file.")
    sdna = _SDNA(dna_bytes, ptr_size=ptr_size, endian=endian)

    def _scope(owner_ptr: int) -> dict[int, tuple]:
        """Lookup map prioritizing an ID's own DATA blocks before top-level IDs."""
        merged = dict(global_data_by_ptr)
        merged.update(id_by_ptr)
        merged.update(id_local_data.get(owner_ptr, {}))
        return merged

    # 1. Extract Packed PNG Textures
    textures: dict[str, Path] = {}
    for c, _sn, ptr, _blen, _nr, pl in blocks:
        if c != "IM":
            continue
        loc_map = _scope(ptr)
        raw_iname = sdna.rstr(pl, "ID", "name")
        iname = raw_iname[2:] if raw_iname.startswith("IM") else raw_iname
        pf_ptr = sdna.rptr(pl, "Image", "packedfile")
        if not pf_ptr:
            pfs_f = sdna.fld("Image", "packedfiles")
            first_ipf = struct.unpack_from("<Q", pl, pfs_f[2])[0] if pfs_f else 0
            if first_ipf and first_ipf in loc_map:
                pf_ptr = sdna.rptr(loc_map[first_ipf][5], "ImagePackedFile", "packedfile")
        if pf_ptr and pf_ptr in loc_map:
            pf = loc_map[pf_ptr][5]
            psz = sdna.rint(pf, "PackedFile", "size")
            dptr = sdna.rptr(pf, "PackedFile", "data")
            if psz > 16 and dptr in loc_map:
                img_bytes = loc_map[dptr][5][:psz]
                safe = re.sub(r"[^\w\-.]", "_", iname) + ".png"
                out_png = cache_dir / safe
                out_png.write_bytes(img_bytes)
                textures[iname] = out_png

    # 2. Extract Materials
    materials: dict[str, MaterialSpec] = {}
    mat_ptr_to_name: dict[int, str] = {}
    for c, _sn, ptr, _blen, _nr, pl in blocks:
        if c == "MA":
            ms = _extract_material(pl, sdna, _scope(ptr))
            materials[ms.name] = ms
            mat_ptr_to_name[ptr] = ms.name

    # 3. Extract Mesh Objects, Geometry, UVs, Shape Keys, Camera & Lights
    parts: dict[str, MeshPart] = {}
    all_keys_set: set[str] = set()
    cam_loc = (0.0, -5.8, -0.02)
    lights: list[tuple[str, tuple[float, float, float]]] = []

    for c, _sn, _ptr, _blen, _nr, pl in blocks:
        if c != "OB":
            continue
        raw_ob = sdna.rstr(pl, "ID", "name")
        ob_name = raw_ob[2:] if raw_ob.startswith("OB") else raw_ob
        otype = sdna.rshort(pl, "Object", "type")
        loc = sdna.rfloats(pl, "Object", "loc", 3)
        rot = sdna.rfloats(pl, "Object", "rot", 3)
        scl = sdna.rfloats(pl, "Object", "size", 3)
        if scl == (0.0, 0.0, 0.0):
            scl = (1.0, 1.0, 1.0)

        if otype == 11:  # Camera
            cam_loc = loc
            continue
        if otype == 10:  # Light
            lights.append((ob_name, loc))
            continue
        if otype != 1:   # Only Mesh objects
            continue

        me_ptr = sdna.rptr(pl, "Object", "data")
        if not me_ptr or me_ptr not in id_by_ptr:
            continue
        me_buf = id_by_ptr[me_ptr][5]
        me_map = _scope(me_ptr)
        raw_me = sdna.rstr(me_buf, "ID", "name")
        me_name = raw_me[2:] if raw_me.startswith("ME") else raw_me

        totvert = sdna.rint(me_buf, "Mesh", "totvert")
        totpoly = sdna.rint(me_buf, "Mesh", "totpoly")
        totloop = sdna.rint(me_buf, "Mesh", "totloop")
        if totvert <= 0 or totpoly <= 0:
            continue

        attrs = _read_mesh_attributes(me_buf, sdna, me_map)
        if "position" not in attrs or ".corner_vert" not in attrs:
            continue

        verts = np.frombuffer(attrs["position"][2], dtype="<f4", count=totvert * 3).reshape((totvert, 3)).copy()
        corner_verts = np.frombuffer(attrs[".corner_vert"][2], dtype="<i4", count=totloop).copy()

        # Face offsets
        po_ptr = sdna.rptr(me_buf, "Mesh", "poly_offset_indices")
        if po_ptr and po_ptr in me_map:
            poly_offsets = np.frombuffer(me_map[po_ptr][5], dtype="<i4", count=totpoly + 1)
        else:
            continue

        # UV map (per corner)
        uv_key = next((k for k in attrs if k.lower().startswith("uv") or "uvmap" in k.lower()), None)
        if uv_key and attrs[uv_key][1] == totloop:
            corner_uvs = np.frombuffer(attrs[uv_key][2], dtype="<f4", count=totloop * 2).reshape((totloop, 2)).copy()
        else:
            corner_uvs = np.zeros((totloop, 2), dtype=np.float32)

        # Per-face material index
        if "material_index" in attrs and attrs["material_index"][1] >= totpoly:
            poly_mat_idx = np.frombuffer(attrs["material_index"][2], dtype="<i4", count=totpoly).copy()
        else:
            poly_mat_idx = np.zeros(totpoly, dtype=np.int32)

        # Material slot list on Mesh
        mat_names: list[str] = []
        totcol = sdna.rshort(me_buf, "Mesh", "totcol")
        mat_arr_ptr = sdna.rptr(me_buf, "Mesh", "mat")
        if mat_arr_ptr and mat_arr_ptr in me_map and totcol > 0:
            mbuf = me_map[mat_arr_ptr][5]
            for mi in range(min(totcol, len(mbuf) // 8)):
                mptr = struct.unpack_from("<Q", mbuf, mi * 8)[0]
                mat_names.append(mat_ptr_to_name.get(mptr, ""))
        if not mat_names:
            mat_names = [""]

        # Compute smooth normals on original vertices first (keeps seams smooth!)
        orig_tris: list[tuple[int, int, int]] = []
        exp_tris: list[tuple[int, int, int]] = []
        tri_mats: list[int] = []

        # Deduplicate (orig_vert, quantized_uv) pairs for compact GPU buffers while preserving UV seams
        pair_to_idx: dict[tuple[int, int, int], int] = {}
        orig_vert_list: list[int] = []
        uv_list: list[tuple[float, float]] = []

        def _intern(ci: int) -> int:
            vi = int(corner_verts[ci])
            u, v = float(corner_uvs[ci, 0]), float(corner_uvs[ci, 1])
            key = (vi, int(round(u * 4096)), int(round(v * 4096)))
            idx = pair_to_idx.get(key)
            if idx is None:
                idx = len(orig_vert_list)
                pair_to_idx[key] = idx
                orig_vert_list.append(vi)
                uv_list.append((u, v))
            return idx

        for fi in range(totpoly):
            s0 = int(poly_offsets[fi])
            s1 = int(poly_offsets[fi + 1])
            n_c = s1 - s0
            if n_c < 3:
                continue
            m_slot = int(poly_mat_idx[fi]) if fi < len(poly_mat_idx) else 0
            c0_orig = int(corner_verts[s0])
            c0_exp = _intern(s0)
            for k in range(1, n_c - 1):
                c1_orig = int(corner_verts[s0 + k])
                c2_orig = int(corner_verts[s0 + k + 1])
                c1_exp = _intern(s0 + k)
                c2_exp = _intern(s0 + k + 1)
                orig_tris.append((c0_orig, c1_orig, c2_orig))
                exp_tris.append((c0_exp, c1_exp, c2_exp))
                tri_mats.append(m_slot)

        orig_tris_arr = np.asarray(orig_tris, dtype=np.int32)
        exp_tris_arr = np.asarray(exp_tris, dtype=np.uint32)
        tri_mats_arr = np.asarray(tri_mats, dtype=np.int32)
        orig_vert_map = np.asarray(orig_vert_list, dtype=np.int32)
        exp_uvs = np.asarray(uv_list, dtype=np.float32)

        # Apply object transform to vertex space (most objects in this blend are at origin)
        verts_x = verts.copy()
        if scl != (1.0, 1.0, 1.0):
            verts_x *= np.asarray(scl, dtype=np.float32)
        if loc != (0.0, 0.0, 0.0):
            verts_x += np.asarray(loc, dtype=np.float32)

        orig_normals = _compute_smooth_normals(verts_x, orig_tris_arr)
        exp_positions = verts_x[orig_vert_map].astype(np.float32)
        exp_normals = orig_normals[orig_vert_map].astype(np.float32)

        # 4. Extract Shape Key Relative Deltas (in original vertex space)
        shape_deltas: dict[str, np.ndarray] = {}
        kptr = sdna.rptr(me_buf, "Mesh", "key")
        if kptr and kptr in id_by_ptr:
            kpl = id_by_ptr[kptr][5]
            k_map = _scope(kptr)
            f_blk = sdna.fld("Key", "block")
            basis_v: Optional[np.ndarray] = None
            raw_keys: list[tuple[str, np.ndarray]] = []
            if f_blk:
                cur = struct.unpack_from("<Q", kpl, f_blk[2])[0]
                while cur and cur in k_map:
                    kb = k_map[cur][5]
                    kname = sdna.rstr(kb, "KeyBlock", "name")
                    telem = sdna.rint(kb, "KeyBlock", "totelem")
                    dptr = sdna.rptr(kb, "KeyBlock", "data")
                    if telem == totvert and dptr and dptr in k_map:
                        kv = np.frombuffer(k_map[dptr][5], dtype="<f4", count=totvert * 3).reshape((totvert, 3)).copy()
                        if scl != (1.0, 1.0, 1.0):
                            kv *= np.asarray(scl, dtype=np.float32)
                        if loc != (0.0, 0.0, 0.0):
                            kv += np.asarray(loc, dtype=np.float32)
                        if basis_v is None or kname == "Basis":
                            basis_v = kv
                        else:
                            raw_keys.append((kname, kv))
                    cur = sdna.rptr(kb, "KeyBlock", "next")
            if basis_v is not None:
                for kname, kv in raw_keys:
                    delta = (kv - basis_v).astype(np.float32)
                    if float(np.max(np.abs(delta))) > 1e-6:
                        shape_deltas[kname] = delta
                        all_keys_set.add(kname)

        # Build per-material submesh index buffers
        submeshes: list[tuple[str, np.ndarray]] = []
        unique_slots = sorted(set(int(x) for x in tri_mats_arr.tolist()))
        for slot in unique_slots:
            mask = tri_mats_arr == slot
            mname = mat_names[slot] if 0 <= slot < len(mat_names) else mat_names[0]
            submeshes.append((mname, exp_tris_arr[mask].reshape(-1).astype(np.uint32)))

        parts[ob_name] = MeshPart(
            name=ob_name,
            mesh_name=me_name,
            base_positions=exp_positions,
            normals=exp_normals,
            uvs=exp_uvs,
            indices=exp_tris_arr,
            mat_indices=tri_mats_arr,
            material_names=mat_names,
            orig_vert_map=orig_vert_map,
            shape_deltas=shape_deltas,
            location=loc,
            rotation=rot,
            scale=scl,
            submeshes=submeshes,
        )

    scene = BlendScene(
        parts=parts,
        materials=materials,
        textures=textures,
        camera_loc=cam_loc,
        lights=lights,
        all_shape_keys=sorted(all_keys_set),
        source_path=str(blend_path),
    )
    _save_cache(scene, blend_path, cache_dir)
    return scene


def _save_cache(scene: BlendScene, blend_path: Path, cache_dir: Path) -> None:
    try:
        st = blend_path.stat()
        arrays: dict[str, np.ndarray] = {}
        parts_meta: list[dict[str, Any]] = []
        for idx, (pname, part) in enumerate(scene.parts.items()):
            p = f"p{idx}"
            arrays[f"{p}_pos"] = part.base_positions
            arrays[f"{p}_nrm"] = part.normals
            arrays[f"{p}_uv"] = part.uvs
            arrays[f"{p}_idx"] = part.indices
            arrays[f"{p}_mat"] = part.mat_indices
            arrays[f"{p}_omap"] = part.orig_vert_map
            sk_names = sorted(part.shape_deltas.keys())
            for ki, kn in enumerate(sk_names):
                arrays[f"{p}_sk_{ki}"] = part.shape_deltas[kn]
            parts_meta.append({
                "key": p,
                "name": pname,
                "mesh_name": part.mesh_name,
                "material_names": part.material_names,
                "shape_keys": sk_names,
                "location": list(part.location),
                "rotation": list(part.rotation),
                "scale": list(part.scale),
            })

        np.savez_compressed(cache_dir / "kawaii_scene.npz", **arrays)
        meta = {
            "blend_size": st.st_size,
            "blend_mtime": int(st.st_mtime),
            "camera_loc": list(scene.camera_loc),
            "lights": [[n, list(l)] for n, l in scene.lights],
            "all_shape_keys": scene.all_shape_keys,
            "textures": {k: v.name for k, v in scene.textures.items()},
            "materials": {
                k: {
                    "base_color": list(m.base_color),
                    "emission_color": list(m.emission_color),
                    "emission_strength": m.emission_strength,
                    "roughness": m.roughness,
                    "metallic": m.metallic,
                    "alpha": m.alpha,
                    "coat_weight": m.coat_weight,
                    "texture_name": m.texture_name,
                    "is_transparent": m.is_transparent,
                }
                for k, m in scene.materials.items()
            },
            "parts": parts_meta,
        }
        (cache_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[BlendLoader] cache save note: {e}")


def load_kawaii_scene(
    blend_path: Optional[Path] = None,
    cache_dir: Optional[Path] = None,
) -> BlendScene:
    """Load the user's Kawaii Blender model (using fast disk cache when up-to-date)."""
    root = Path(__file__).resolve().parent.parent
    if blend_path is None:
        blend_path = root / "assets" / "kawaii" / "White_Emoji_Expressive_Character_Colored.blend"
    if cache_dir is None:
        cache_dir = root / "assets" / "kawaii" / "cache"

    meta_p = cache_dir / "meta.json"
    npz_p = cache_dir / "kawaii_scene.npz"
    if blend_path.is_file() and meta_p.is_file() and npz_p.is_file():
        try:
            st = blend_path.stat()
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            if meta.get("blend_size") == st.st_size and meta.get("blend_mtime") == int(st.st_mtime):
                data = np.load(npz_p)
                materials: dict[str, MaterialSpec] = {}
                for mn, md in meta["materials"].items():
                    materials[mn] = MaterialSpec(
                        name=mn,
                        base_color=tuple(md["base_color"]),
                        emission_color=tuple(md["emission_color"]),
                        emission_strength=float(md["emission_strength"]),
                        roughness=float(md["roughness"]),
                        metallic=float(md["metallic"]),
                        alpha=float(md["alpha"]),
                        coat_weight=float(md["coat_weight"]),
                        texture_name=str(md["texture_name"]),
                        is_transparent=bool(md["is_transparent"]),
                    )
                textures = {k: cache_dir / fn for k, fn in meta["textures"].items()}
                parts: dict[str, MeshPart] = {}
                for pm in meta["parts"]:
                    p = pm["key"]
                    pos = data[f"{p}_pos"].astype(np.float32)
                    nrm = data[f"{p}_nrm"].astype(np.float32)
                    uv = data[f"{p}_uv"].astype(np.float32)
                    idx = data[f"{p}_idx"].astype(np.uint32)
                    mat = data[f"{p}_mat"].astype(np.int32)
                    omap = data[f"{p}_omap"].astype(np.int32)
                    sks = {kn: data[f"{p}_sk_{ki}"].astype(np.float32) for ki, kn in enumerate(pm["shape_keys"])}
                    mnames = list(pm["material_names"])
                    subs = []
                    for slot in sorted(set(int(x) for x in mat.tolist())):
                        mname = mnames[slot] if 0 <= slot < len(mnames) else mnames[0]
                        subs.append((mname, idx[mat == slot].reshape(-1).astype(np.uint32)))
                    parts[pm["name"]] = MeshPart(
                        name=pm["name"],
                        mesh_name=pm["mesh_name"],
                        base_positions=pos,
                        normals=nrm,
                        uvs=uv,
                        indices=idx,
                        mat_indices=mat,
                        material_names=mnames,
                        orig_vert_map=omap,
                        shape_deltas=sks,
                        location=tuple(pm["location"]),
                        rotation=tuple(pm["rotation"]),
                        scale=tuple(pm["scale"]),
                        submeshes=subs,
                    )
                return BlendScene(
                    parts=parts,
                    materials=materials,
                    textures=textures,
                    camera_loc=tuple(meta["camera_loc"]),
                    lights=[(n, tuple(l)) for n, l in meta["lights"]],
                    all_shape_keys=list(meta["all_shape_keys"]),
                    source_path=str(blend_path),
                )
        except Exception as e:
            print(f"[BlendLoader] cache reload fallback: {e}")

    if not blend_path.is_file():
        raise FileNotFoundError(f"Blender character asset not found at: {blend_path}")
    return parse_blend_file(blend_path, cache_dir)
