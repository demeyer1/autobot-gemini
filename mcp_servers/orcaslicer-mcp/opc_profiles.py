"""Lossless reader and inheritance resolver for OrcaSlicer v2.5+ .opc (ZCRO v2) vendor bundles."""

from __future__ import annotations

import json
import math
import os
import struct
import zlib
from pathlib import Path
from typing import Any

ORCASLICER_APP = Path(os.environ.get("ORCASLICER_APP", "/Applications/OrcaSlicer.app")).expanduser()
ORCASLICER_BIN = ORCASLICER_APP / "Contents" / "MacOS" / "OrcaSlicer"
PROFILES_DIR = ORCASLICER_APP / "Contents" / "Resources" / "profiles"
BBL_DIR = PROFILES_DIR / "BBL"
BBL_OPC = PROFILES_DIR / "BBL.opc"
FILAMENT_LIB_OPC = PROFILES_DIR / "OrcaFilamentLibrary.opc"

CACHE_MAGIC = 0x4F52435A  # "ORCZ"
CACHE_VERSION = 2
INT_NIL = 2147483647


class _CerealReader:
    """Minimal reader for cereal::BinaryInputArchive on 64-bit little-endian macOS."""

    __slots__ = ("buf", "pos")

    def __init__(self, buf: bytes) -> None:
        self.buf = buf
        self.pos = 0

    def u8(self) -> int:
        (v,) = struct.unpack_from("<B", self.buf, self.pos)
        self.pos += 1
        return v

    def u16(self) -> int:
        (v,) = struct.unpack_from("<H", self.buf, self.pos)
        self.pos += 2
        return v

    def u32(self) -> int:
        (v,) = struct.unpack_from("<I", self.buf, self.pos)
        self.pos += 4
        return v

    def i32(self) -> int:
        (v,) = struct.unpack_from("<i", self.buf, self.pos)
        self.pos += 4
        return v

    def u64(self) -> int:
        (v,) = struct.unpack_from("<Q", self.buf, self.pos)
        self.pos += 8
        return v

    def f64(self) -> float:
        (v,) = struct.unpack_from("<d", self.buf, self.pos)
        self.pos += 8
        return v

    def string(self) -> str:
        n = self.u64()
        end = self.pos + n
        if end > len(self.buf):
            raise ValueError(f"String length {n} exceeds buffer at {self.pos}")
        s = self.buf[self.pos : end].decode("utf-8")
        self.pos = end
        return s

    def vec_str(self) -> list[str]:
        return [self.string() for _ in range(self.u64())]


def _fmt_float(val: float) -> str:
    if math.isnan(val):
        return "nil"
    return f"{val:g}"


def load_opc_bundle(opc_path: str | Path) -> dict[str, Any]:
    """Read and CRC32-verify an OrcaSlicer .opc (ZCRO v2) vendor preset bundle."""
    p = Path(opc_path)
    raw = p.read_bytes()
    if len(raw) < 20:
        raise ValueError(f"Invalid .opc file (too short): {p}")
    magic, hdr_ver, data_size, expected_crc = struct.unpack_from("<IIQI", raw, 0)
    if magic != CACHE_MAGIC or hdr_ver != CACHE_VERSION:
        raise ValueError(f"Unsupported .opc header magic={hex(magic)} version={hdr_ver} in {p}")
    body = raw[20:]
    if len(body) != data_size:
        raise ValueError(f"Body size mismatch in {p}: header={data_size}, actual={len(body)}")
    actual_crc = zlib.crc32(body) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise ValueError(f"CRC32 mismatch in {p}: expected={hex(expected_crc)}, actual={hex(actual_crc)}")

    r = _CerealReader(body)
    body_ver = r.u32()
    if body_ver != CACHE_VERSION:
        raise ValueError(f"Unsupported .opc body version={body_ver} in {p}")
    vendor_name = r.string()
    vendor_version = r.string()

    m_keys = r.vec_str()
    m_types = [r.u16() for _ in range(r.u64())]
    m_enums = r.vec_str()

    vendors: dict[str, Any] = {}
    for _ in range(r.u64()):
        vkey = r.string()
        vp_name = r.string()
        vp_id = r.string()
        vp_ver = r.string()
        vp_update_url = r.string()
        vp_changelog_url = r.string()
        models = []
        for _ in range(r.u64()):
            m_id = r.string()
            m_name = r.string()
            m_model_id = r.string()
            m_tech = r.u8()
            m_family = r.string()
            m_variants = [r.string() for _ in range(r.u64())]
            m_default_materials = r.vec_str()
            m_not_support_beds = r.vec_str()
            m_bed_model = r.string()
            m_bed_texture = r.string()
            m_image_bed_type = r.string()
            m_bottom_tex_end = r.string()
            m_double_ext_tex = r.string()
            m_bottom_rect = r.string()
            m_bottom_rect_long = r.string()
            m_middle_rect = r.string()
            m_hotend_model = r.string()
            models.append(
                {
                    "id": m_id,
                    "name": m_name,
                    "model_id": m_model_id,
                    "technology": m_tech,
                    "family": m_family,
                    "variants": m_variants,
                    "default_materials": m_default_materials,
                    "not_support_bed_types": m_not_support_beds,
                    "bed_model": m_bed_model,
                    "bed_texture": m_bed_texture,
                    "hotend_model": m_hotend_model,
                }
            )
        default_filaments = r.vec_str()
        default_sla_materials = r.vec_str()
        vendors[vkey] = {
            "name": vp_name,
            "id": vp_id,
            "version": vp_ver,
            "config_update_url": vp_update_url,
            "changelog_url": vp_changelog_url,
            "models": models,
            "default_filaments": default_filaments,
            "default_sla_materials": default_sla_materials,
        }

    def read_option(opt_type: int) -> Any:
        if opt_type == 1:  # coFloat
            return _fmt_float(r.f64())
        if opt_type == 0x4001:  # coFloats
            return [_fmt_float(r.f64()) for _ in range(r.u64())]
        if opt_type == 2:  # coInt
            v = r.i32()
            return "nil" if v == INT_NIL else str(v)
        if opt_type == 0x4002:  # coInts
            return ["nil" if v == INT_NIL else str(v) for v in (r.i32() for _ in range(r.u64()))]
        if opt_type == 3:  # coString
            return r.string()
        if opt_type == 0x4003:  # coStrings
            return r.vec_str()
        if opt_type == 4:  # coPercent
            return _fmt_float(r.f64()) + "%"
        if opt_type == 0x4004:  # coPercents
            return [
                "nil" if math.isnan(v) else _fmt_float(v) + "%"
                for v in (r.f64() for _ in range(r.u64()))
            ]
        if opt_type == 5:  # coFloatOrPercent
            v = r.f64()
            pct = r.u8() != 0
            return "nil" if math.isnan(v) else _fmt_float(v) + ("%" if pct else "")
        if opt_type == 0x4005:  # coFloatsOrPercents
            out = []
            for _ in range(r.u64()):
                v = r.f64()
                pct = r.u8() != 0
                out.append("nil" if math.isnan(v) else _fmt_float(v) + ("%" if pct else ""))
            return out
        if opt_type == 6:  # coPoint
            return f"{_fmt_float(r.f64())}x{_fmt_float(r.f64())}"
        if opt_type == 0x4006:  # coPoints
            return [f"{_fmt_float(r.f64())}x{_fmt_float(r.f64())}" for _ in range(r.u64())]
        if opt_type == 7:  # coPoint3
            return f"{_fmt_float(r.f64())}x{_fmt_float(r.f64())}x{_fmt_float(r.f64())}"
        if opt_type == 8:  # coBool
            return "1" if r.u8() else "0"
        if opt_type == 0x4008:  # coBools
            return ["nil" if b == 255 else ("1" if b else "0") for b in (r.u8() for _ in range(r.u64()))]
        if opt_type in (9, 0x4009):  # coEnum / coEnums
            cnt = r.u32()
            vals = []
            for _ in range(cnt):
                eidx = r.u16()
                if eidx == 0:
                    ri = r.i32()
                    vals.append("nil" if ri == INT_NIL else str(ri))
                else:
                    vals.append(m_enums[eidx])
            return vals[0] if opt_type == 9 else vals
        if opt_type == 0x400A:  # coPointsGroups
            return [
                ",".join(f"{_fmt_float(r.f64())}x{_fmt_float(r.f64())}" for _ in range(r.u64()))
                for _ in range(r.u64())
            ]
        if opt_type == 0x400B:  # coIntsGroups
            return [
                ",".join(str(r.i32()) for _ in range(r.u64()))
                for _ in range(r.u64())
            ]
        raise ValueError(f"Unsupported ConfigOptionType {hex(opt_type)} at byte {r.pos}")

    def read_entries(ptype: str) -> dict[str, dict[str, Any]]:
        cnt = r.u32()
        entries: dict[str, dict[str, Any]] = {}
        for _ in range(cnt):
            name = r.string()
            sub_path = r.string()
            ncfg = r.u32()
            cfg: dict[str, Any] = {}
            for _ in range(ncfg):
                kidx = r.u16()
                cfg[m_keys[kidx]] = read_option(m_types[kidx])
            inherits = r.string()
            includes = r.vec_str()
            description = r.string()
            instantiation = r.string()
            setting_id = r.string()
            filament_id = r.string()
            renamed_from = r.vec_str()
            entries[name] = {
                "name": name,
                "type": ptype,
                "sub_path": sub_path,
                "config": cfg,
                "inherits": inherits,
                "includes": includes,
                "description": description,
                "instantiation": instantiation,
                "setting_id": setting_id,
                "filament_id": filament_id,
                "renamed_from": renamed_from,
            }
        return entries

    process_entries = read_entries("process")
    filament_entries = read_entries("filament")
    machine_entries = read_entries("machine")
    parse_errors = r.u64()
    if r.pos != len(body):
        raise ValueError(f"Trailing bytes in {p}: pos={r.pos}, len={len(body)}")

    return {
        "vendor": vendor_name,
        "version": vendor_version,
        "opc_path": str(p),
        "crc32": f"{expected_crc:08x}",
        "parse_errors": parse_errors,
        "vendors": vendors,
        "machine": machine_entries,
        "process": process_entries,
        "filament": filament_entries,
    }


class BambuProfileStore:
    """Cached access and inheritance resolution for OrcaSlicer BBL profiles."""

    def __init__(self) -> None:
        self._bbl: dict[str, Any] | None = None
        self._fil_lib: dict[str, Any] | None = None
        self._resolved_cache: dict[tuple[str, str], dict[str, Any]] = {}

    def _ensure_loaded(self) -> None:
        if self._bbl is None:
            self._bbl = load_opc_bundle(BBL_OPC)
            if FILAMENT_LIB_OPC.exists():
                self._fil_lib = load_opc_bundle(FILAMENT_LIB_OPC)
            else:
                self._fil_lib = {"machine": {}, "process": {}, "filament": {}}
            # Also overlay any loose JSON profiles if present under Resources/profiles/BBL/{machine,process,filament}
            for ptype in ("machine", "process", "filament"):
                subdir = BBL_DIR / ptype
                if subdir.is_dir():
                    for jf in sorted(subdir.rglob("*.json")):
                        try:
                            data = json.loads(jf.read_text(encoding="utf-8"))
                            if isinstance(data, dict) and "name" in data and data["name"] not in self._bbl[ptype]:
                                cfg = {
                                    k: v
                                    for k, v in data.items()
                                    if k
                                    not in {
                                        "type",
                                        "name",
                                        "from",
                                        "inherits",
                                        "include",
                                        "instantiation",
                                        "setting_id",
                                        "filament_id",
                                        "description",
                                    }
                                }
                                self._bbl[ptype][data["name"]] = {
                                    "name": data["name"],
                                    "type": ptype,
                                    "sub_path": str(jf.relative_to(BBL_DIR)),
                                    "config": cfg,
                                    "inherits": data.get("inherits", ""),
                                    "includes": data.get("include", []) if isinstance(data.get("include"), list) else [],
                                    "description": data.get("description", ""),
                                    "instantiation": str(data.get("instantiation", "true")).lower(),
                                    "setting_id": data.get("setting_id", ""),
                                    "filament_id": data.get("filament_id", ""),
                                    "renamed_from": [],
                                }
                        except Exception:
                            continue

    @property
    def bbl(self) -> dict[str, Any]:
        self._ensure_loaded()
        assert self._bbl is not None
        return self._bbl

    def models(self) -> list[dict[str, Any]]:
        return list(self.bbl["vendors"].get("BBL", {}).get("models", []))

    def model_id_for_printer_model(self, printer_model: str) -> str:
        for m in self.models():
            if m["name"] == printer_model or m["id"] == printer_model:
                return m.get("model_id", "")
        return ""

    def resolve_preset(self, ptype: str, name_or_path: str) -> dict[str, Any]:
        """Resolve a BBL preset name or external JSON path into a standalone OrcaSlicer JSON dict."""
        self._ensure_loaded()
        assert self._bbl is not None and self._fil_lib is not None

        p = Path(name_or_path)
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            parent = raw.get("inherits", "")
            merged: dict[str, Any] = {}
            fid = raw.get("filament_id", "")
            if parent:
                parent_resolved = self.resolve_preset(ptype, parent)
                merged.update(parent_resolved)
                if not fid:
                    fid = parent_resolved.get("filament_id", "")
            for inc in raw.get("include", []) if isinstance(raw.get("include"), list) else []:
                merged.update(self.resolve_preset(ptype, inc))
            merged.update(raw)
            merged["type"] = ptype
            merged["from"] = "system"
            merged.pop("inherits", None)
            merged.pop("include", None)
            if ptype == "filament" and fid:
                merged["filament_id"] = fid
            return merged

        cache_key = (ptype, name_or_path)
        if cache_key in self._resolved_cache:
            return dict(self._resolved_cache[cache_key])

        table = self._bbl[ptype]
        base_table = self._fil_lib[ptype]

        # Allow convenient shorthand aliases for printer names
        target_name = name_or_path
        if target_name not in table and target_name not in base_table:
            if ptype == "machine":
                shorthand_map = {
                    "p1s": "Bambu Lab P1S 0.4 nozzle",
                    "bambu lab p1s": "Bambu Lab P1S 0.4 nozzle",
                    "p1p": "Bambu Lab P1P 0.4 nozzle",
                    "x1c": "Bambu Lab X1 Carbon 0.4 nozzle",
                    "bambu lab x1c": "Bambu Lab X1 Carbon 0.4 nozzle",
                    "x1 carbon": "Bambu Lab X1 Carbon 0.4 nozzle",
                    "x1e": "Bambu Lab X1E 0.4 nozzle",
                    "a1": "Bambu Lab A1 0.4 nozzle",
                    "a1 mini": "Bambu Lab A1 mini 0.4 nozzle",
                    "h2d": "Bambu Lab H2D 0.4 nozzle",
                    "bambu lab h2d": "Bambu Lab H2D 0.4 nozzle",
                    "h2d pro": "Bambu Lab H2D Pro 0.4 nozzle",
                    "h2s": "Bambu Lab H2S 0.4 nozzle",
                    "h2c": "Bambu Lab H2C 0.4 nozzle",
                    "p2s": "Bambu Lab P2S 0.4 nozzle",
                }
                mapped = shorthand_map.get(target_name.strip().lower())
                if mapped and mapped in table:
                    target_name = mapped
            # Case-insensitive fallback match
            if target_name not in table and target_name not in base_table:
                low = target_name.strip().lower()
                for cand in table:
                    if cand.lower() == low:
                        target_name = cand
                        break

        def _walk(nm: str, stack: tuple[str, ...] = ()) -> tuple[dict[str, Any], str]:
            if nm in stack:
                raise ValueError(f"Inheritance cycle detected: {' -> '.join(stack + (nm,))}")
            entry = table.get(nm) or base_table.get(nm)
            if entry is None:
                raise KeyError(f"Unknown {ptype} preset '{nm}' in OrcaSlicer BBL bundle")
            acc: dict[str, Any] = {}
            fid_val = entry["filament_id"]
            if entry["inherits"]:
                parent_cfg, parent_fid = _walk(entry["inherits"], stack + (nm,))
                acc.update(parent_cfg)
                if not fid_val:
                    fid_val = parent_fid
            for inc_name in entry["includes"]:
                inc_cfg, _ = _walk(inc_name, stack + (nm,))
                acc.update(inc_cfg)
            acc.update(entry["config"])
            return acc, fid_val

        resolved_cfg, resolved_fid = _walk(target_name)
        entry_meta = table.get(target_name) or base_table.get(target_name) or {}
        out = dict(resolved_cfg)
        out["type"] = ptype
        out["name"] = target_name
        out["from"] = "system"
        out["version"] = self._bbl["version"]
        out.pop("inherits", None)
        out.pop("include", None)
        if entry_meta.get("setting_id"):
            out["setting_id"] = entry_meta["setting_id"]
        if ptype == "filament" and resolved_fid:
            out["filament_id"] = resolved_fid

        self._resolved_cache[cache_key] = dict(out)
        return out

    def search_profiles(
        self,
        printer: str = "",
        profile_type: str = "all",
        query: str = "",
        instantiated_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Search BBL machine, process, and filament presets by printer keyword and query."""
        self._ensure_loaded()
        assert self._bbl is not None

        pt_norm = profile_type.strip().lower()
        if pt_norm in ("", "all"):
            types_to_scan = ("machine", "process", "filament")
        elif pt_norm in ("machine", "printer"):
            types_to_scan = ("machine",)
        elif pt_norm in ("process", "print"):
            types_to_scan = ("process",)
        elif pt_norm in ("filament", "material"):
            types_to_scan = ("filament",)
        else:
            raise ValueError(f"Invalid profile_type '{profile_type}'; expected all, machine, process, or filament")

        printer_kw = printer.strip().lower()
        query_kw = query.strip().lower()

        # Also expand common shorthand like X1C -> X1 Carbon for machine matching
        printer_aliases = [printer_kw] if printer_kw else []
        if printer_kw == "x1c":
            printer_aliases.append("x1 carbon")
        elif printer_kw == "h2dp":
            printer_aliases.append("h2d pro")

        results: list[dict[str, Any]] = []
        for pt in types_to_scan:
            for name, entry in sorted(self._bbl[pt].items()):
                is_inst = entry["instantiation"] == "true"
                if instantiated_only and not is_inst:
                    continue

                resolved_compat: list[str] = []
                if is_inst:
                    try:
                        rcfg = self.resolve_preset(pt, name)
                        cp = rcfg.get("compatible_printers", [])
                        if isinstance(cp, list):
                            resolved_compat = cp
                    except Exception:
                        resolved_compat = []

                haystack_name = f"{name} {entry['sub_path']} {entry['inherits']}".lower()
                haystack_compat = " ".join(resolved_compat).lower()

                if printer_aliases:
                    name_hit = any(a in haystack_name for a in printer_aliases)
                    compat_hit = any(a in haystack_compat for a in printer_aliases)
                    if not (name_hit or compat_hit):
                        continue
                    match_kind = "direct" if name_hit else "compatible_printer"
                else:
                    match_kind = "all"

                if query_kw and query_kw not in haystack_name and query_kw not in haystack_compat:
                    continue

                item: dict[str, Any] = {
                    "name": name,
                    "type": pt,
                    "sub_path": entry["sub_path"],
                    "inherits": entry["inherits"],
                    "instantiation": is_inst,
                    "setting_id": entry["setting_id"],
                    "match_kind": match_kind,
                }
                if pt == "filament" and entry["filament_id"]:
                    item["filament_id"] = entry["filament_id"]
                if resolved_compat:
                    item["compatible_printers_sample"] = resolved_compat[:6]
                    item["compatible_printers_count"] = len(resolved_compat)
                results.append(item)
                if limit > 0 and len(results) >= limit:
                    return results
        return results

    def pick_default_process(self, machine_cfg: dict[str, Any]) -> str:
        dp = machine_cfg.get("default_print_profile")
        if isinstance(dp, str) and dp in self.bbl["process"]:
            return dp
        if isinstance(dp, list) and dp and dp[0] in self.bbl["process"]:
            return dp[0]
        mname = machine_cfg.get("name", "")
        # Search compatible 0.20mm Standard process
        for pname in sorted(self.bbl["process"]):
            if "0.20mm Standard" in pname and self.bbl["process"][pname]["instantiation"] == "true":
                rcfg = self.resolve_preset("process", pname)
                if mname in rcfg.get("compatible_printers", []):
                    return pname
        raise ValueError(f"Could not auto-select default process profile for {mname}")

    def pick_default_filament(self, machine_cfg: dict[str, Any]) -> str:
        mname = machine_cfg.get("name", "")
        df = machine_cfg.get("default_filament_profile")
        candidates: list[str] = []
        if isinstance(df, list):
            candidates.extend(df)
        elif isinstance(df, str) and df:
            candidates.append(df)
        # Prefer Bambu PLA Basic compatible with this exact printer variant
        for fname in sorted(self.bbl["filament"]):
            if fname.startswith("Bambu PLA Basic @BBL") and self.bbl["filament"][fname]["instantiation"] == "true":
                rcfg = self.resolve_preset("filament", fname)
                if mname in rcfg.get("compatible_printers", []):
                    return fname
        for c in candidates:
            if c in self.bbl["filament"]:
                rcfg = self.resolve_preset("filament", c)
                if not rcfg.get("compatible_printers") or mname in rcfg.get("compatible_printers", []):
                    return c
        raise ValueError(f"Could not auto-select default PLA filament profile for {mname}")


STORE = BambuProfileStore()
