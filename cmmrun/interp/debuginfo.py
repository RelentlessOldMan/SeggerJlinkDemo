"""Debug symbols from an ELF's DWARF, for the Var family and bare symbol names.

Needs pyelftools (`pip install cmmrun[elf]`). What is indexed, per compilation unit's top level:
global and file-static variables with a fixed address, functions, typedefs, struct/union/enum
tags and enum constants. Function-local statics are not visible, as in TRACE32. Types are
resolved lazily, on first use.
"""
from __future__ import annotations

import io
import pathlib
import re

from . import hll
from .values import PracticeError

try:
    from elftools.elf.elffile import ELFFile
    from elftools.common.exceptions import ELFError, DWARFError
    HAVE_ELFTOOLS = True
except ImportError:                                  # pragma: no cover - depends on the install
    HAVE_ELFTOOLS = False
    ELFError = DWARFError = Exception

MISSING = "debug symbols need pyelftools (pip install cmmrun[elf])"

DW_OP_addr = 0x03
DW_OP_plus_uconst = 0x23
ATE = {0x01: "unsigned", 0x02: "bool", 0x04: "float", 0x05: "signed", 0x06: "schar", 0x07: "unsigned",
       0x08: "uchar", 0x10: "uchar"}


def _uleb(b: list[int], i: int) -> int:
    v = shift = 0
    while i < len(b):
        c = b[i]
        v |= (c & 0x7F) << shift
        shift += 7
        i += 1
        if not c & 0x80:
            break
    return v


class _File:
    """One loaded ELF: its symbol index and a lazy type resolver."""

    def __init__(self, path: pathlib.Path):
        self.stream = io.BytesIO(path.read_bytes())
        self.elf = ELFFile(self.stream)
        self.types: dict[int, hll.CType] = {}
        self.vars: dict[str, tuple[int, object]] = {}       # name -> (address, type DIE or None)
        self.funcs: dict[str, tuple[int, int]] = {}         # name -> (address, size)
        self.consts: dict[str, tuple[int, object]] = {}     # enumerator -> (value, enum DIE)
        self.typedefs: dict[str, object] = {}
        self.tags: dict[tuple[str, str], object] = {}
        self.sizes: dict[str, int] = {}                     # symbol table sizes
        self.program = path.stem                            # TRACE32's program name
        self.modules: dict[str, str] = {}                   # function -> module (its source file)
        self._symtab()
        if self.elf.has_dwarf_info():
            self._dwarf()

    def _symtab(self):
        tab = self.elf.get_section_by_name(".symtab")
        if tab is None:
            return
        for s in tab.iter_symbols():
            name, typ = s.name, s["st_info"]["type"]
            if not name or "." in name or s["st_shndx"] == "SHN_UNDEF":
                continue
            if typ == "STT_FUNC":
                self.funcs.setdefault(name, (s["st_value"] & ~1, s["st_size"]))
            elif typ == "STT_OBJECT":
                self.sizes.setdefault(name, s["st_size"])

    def _dwarf(self):
        dw = self.elf.get_dwarf_info()
        for cu in dw.iter_CUs():
            top = cu.get_top_DIE()
            module = re.split(r"[\\/]", _name(top) or "")[-1].rsplit(".", 1)[0]
            for die in top.iter_children():
                tag = die.tag
                if tag == "DW_TAG_variable":
                    self._var(die)
                elif tag == "DW_TAG_subprogram":
                    name = _name(die)
                    if name and "DW_AT_low_pc" in die.attributes:
                        self.modules.setdefault(name, module)
                    low = die.attributes.get("DW_AT_low_pc")
                    if name and low is not None and name not in self.funcs:
                        self.funcs[name] = (low.value & ~1, 0)
                elif tag == "DW_TAG_typedef":
                    if (name := _name(die)) and name not in self.typedefs:
                        self.typedefs[name] = die
                elif tag in ("DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_enumeration_type"):
                    self._tag(die)

    def _tag(self, die):
        kind = {"DW_TAG_structure_type": "struct", "DW_TAG_union_type": "union"}.get(die.tag, "enum")
        name = _name(die)
        if name and "DW_AT_declaration" not in die.attributes:
            self.tags.setdefault((kind, name), die)
        if kind == "enum":
            for e in die.iter_children():
                if e.tag == "DW_TAG_enumerator" and (n := _name(e)):
                    self.consts.setdefault(n, (e.attributes["DW_AT_const_value"].value, die))

    def _var(self, die):
        loc = die.attributes.get("DW_AT_location")
        if loc is None or not isinstance(loc.value, list) or len(loc.value) < 2 or loc.value[0] != DW_OP_addr:
            return
        n = self.elf.elfclass // 8
        addr = int.from_bytes(bytes(loc.value[1:1 + n]), "little" if self.elf.little_endian else "big")
        decl = die
        for ref in ("DW_AT_specification", "DW_AT_abstract_origin"):
            if ref in die.attributes:
                decl = die.get_DIE_from_attribute(ref)
        name = _name(die) or _name(decl)
        if not name or name in self.vars:
            return
        tdie = die if "DW_AT_type" in die.attributes else decl
        self.vars[name] = (addr, tdie)

    # ---- types
    def type_of(self, die) -> hll.CType:
        """The type a DIE's DW_AT_type names (void when it has none)."""
        if die is None or "DW_AT_type" not in die.attributes:
            return hll.VOID
        return self.resolve(die.get_DIE_from_attribute("DW_AT_type"))

    def resolve(self, die) -> hll.CType:
        if die.offset in self.types:
            return self.types[die.offset]
        tag = die.tag
        a = die.attributes
        size = a["DW_AT_byte_size"].value if "DW_AT_byte_size" in a else 0
        if tag == "DW_TAG_base_type":
            enc = ATE.get(a["DW_AT_encoding"].value, "unsigned") if "DW_AT_encoding" in a else "unsigned"
            t = hll.Base(_name(die) or "?", size, enc)
        elif tag in ("DW_TAG_const_type", "DW_TAG_volatile_type", "DW_TAG_restrict_type",
                     "DW_TAG_atomic_type"):
            t = self.type_of(die)
        elif tag == "DW_TAG_pointer_type" or tag == "DW_TAG_reference_type":
            t = hll.Ptr(hll.VOID, size or 4)
            self.types[die.offset] = t                # before the target: `struct node *next`
            t.target = self.type_of(die)
            return t
        elif tag == "DW_TAG_typedef":
            t = hll.Typedef(_name(die) or "?", None)
            self.types[die.offset] = t
            t.target = self.type_of(die)
            return t
        elif tag in ("DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_class_type"):
            if "DW_AT_declaration" in a:
                kind = "union" if tag == "DW_TAG_union_type" else "struct"
                full = self.tags.get((kind, _name(die) or ""))
                if full is not None and full.offset != die.offset:
                    t = self.resolve(full)
                    self.types[die.offset] = t
                    return t
            t = hll.Rec("union" if tag == "DW_TAG_union_type" else "struct", _name(die) or "", size)
            self.types[die.offset] = t
            for m in die.iter_children():
                if m.tag == "DW_TAG_member":
                    t.members.append(self._member(m))
            return t
        elif tag == "DW_TAG_enumeration_type":
            consts = {_name(e): e.attributes["DW_AT_const_value"].value for e in die.iter_children()
                      if e.tag == "DW_TAG_enumerator"}
            under = self.type_of(die) if "DW_AT_type" in a else None
            signed = hll.is_signed(under) if under is not None else any(v < 0 for v in consts.values())
            t = hll.Enum(_name(die) or "", size or 4, signed, consts)
        elif tag == "DW_TAG_array_type":
            dims = []
            for s in die.iter_children():
                if s.tag != "DW_TAG_subrange_type":
                    continue
                sa = s.attributes
                if "DW_AT_count" in sa:
                    dims.append(sa["DW_AT_count"].value)
                elif "DW_AT_upper_bound" in sa and isinstance(sa["DW_AT_upper_bound"].value, int):
                    dims.append(sa["DW_AT_upper_bound"].value + 1)
                else:
                    dims.append(0)
            t = self.type_of(die)
            for d in reversed(dims or [0]):
                t = hll.Arr(t, d)
        elif tag == "DW_TAG_subroutine_type":
            t = hll.Func()
        elif tag == "DW_TAG_unspecified_type":
            t = hll.VOID
        else:
            t = hll.Base(_name(die) or tag, size, "unsigned")
        self.types[die.offset] = t
        return t

    def _member(self, m) -> hll.Member:
        a = m.attributes
        typ = self.type_of(m)
        off = 0
        if "DW_AT_data_member_location" in a:
            v = a["DW_AT_data_member_location"].value
            if isinstance(v, int):
                off = v
            elif isinstance(v, list) and v and v[0] == DW_OP_plus_uconst:
                off = _uleb(v, 1)
        bits = a["DW_AT_bit_size"].value if "DW_AT_bit_size" in a else 0
        if not bits:
            return hll.Member(_name(m), typ, off)
        if "DW_AT_data_bit_offset" in a:
            abs_bit = off * 8 + a["DW_AT_data_bit_offset"].value
        else:                                         # DWARF 2-4: counted from the storage unit's MSB
            unit = a["DW_AT_byte_size"].value if "DW_AT_byte_size" in a else typ.size
            abs_bit = off * 8 + unit * 8 - a.get("DW_AT_bit_offset").value - bits \
                if "DW_AT_bit_offset" in a else off * 8
        return hll.Member(_name(m), typ, abs_bit // 8, bits, abs_bit % 8)


def _name(die) -> str:
    a = die.attributes.get("DW_AT_name")
    if a is None:
        return ""
    v = a.value
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)


class DebugInfo:
    """Symbols of every ELF loaded (Data.LOAD.Elf ... /NoClear adds to the set)."""

    def __init__(self):
        self.files: list[_File] = []

    def load(self, path: str | pathlib.Path):
        try:
            self.files.append(_File(pathlib.Path(path)))
        except (ELFError, DWARFError, KeyError, ValueError, IndexError) as e:
            raise PracticeError(f"{pathlib.Path(path).name}: cannot read debug info ({e})") from None

    def var(self, name):
        for f in self.files:
            if name in f.vars:
                addr, die = f.vars[name]
                return addr, f.type_of(die)
        return None

    def func(self, name):
        for f in self.files:
            if name in f.funcs:
                return f.funcs[name]
        return None

    def function_at(self, addr: int) -> str:
        """sYmbol.FUNCTION: the function holding `addr` as `\\\\program\\module\\function`
        (simulator: `\\\\vars\\vars\\main`), or "" when none does."""
        for f in self.files:
            for name, (lo, size) in f.funcs.items():
                if lo <= addr < lo + max(size, 1):
                    mod = f.modules.get(name)
                    return f"\\\\{f.program}\\{mod}\\{name}" if mod else f"\\\\{f.program}\\\\{name}"
        return ""

    def const(self, name):
        for f in self.files:
            if name in f.consts:
                v, die = f.consts[name]
                return v, f.resolve(die)
        return None

    def typedef(self, name):
        for f in self.files:
            if name in f.typedefs:
                return f.resolve(f.typedefs[name])
        return None

    def tag(self, kind, name):
        for f in self.files:
            if (kind, name) in f.tags:
                return f.resolve(f.tags[(kind, name)])
        return None

    def symbol(self, name) -> tuple[str, int, int] | None:
        """A name as a PRACTICE symbol: (access class, address, size)."""
        for f in self.files:
            if name in f.vars:
                addr, die = f.vars[name]
                size = f.sizes.get(name) or f.type_of(die).size
                return "D", addr, size
            if name in f.funcs:
                addr, size = f.funcs[name]
                return "P", addr, size
        return None

    def has(self, name) -> bool:
        """sYmbol.EXIST: variables, functions and enum constants (not types)."""
        return self.symbol(name) is not None or self.const(name) is not None
