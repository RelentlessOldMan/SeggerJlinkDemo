"""PRACTICE functions that cmmrun implements.

Each function receives the raw text of its arguments and decides how to
evaluate them (`Register(PC)` takes a register name, not an expression).
Names are canonical TRACE32 names; the interpreter resolves abbreviations
(`STR.LEN`, `OS.PPD`) through the vocabulary before looking them up here.

`REGISTRY` is the single source of truth for `check` and the run pre-flight:
a function is supported exactly when it is in this table.
"""
from __future__ import annotations

import fnmatch
import os
import pathlib
import sys
import time
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import TYPE_CHECKING, Callable

from .expr import Evaluator, sub_eval
from .values import (Addr, Bool, Flt, Num, PracticeError, Rng, Str, UnsupportedError, Value, float_text, plain, to_int,
                     to_str)

if TYPE_CHECKING:
    from .interpreter import Interpreter

Fn = Callable[["Interpreter", list[str], Evaluator], Value]
REGISTRY: dict[str, Fn] = {}
TARGET_FUNCTIONS: set[str] = set()      # need a connected target


def fn(*names: str, target: bool = False):
    def deco(f: Fn) -> Fn:
        for n in names:
            REGISTRY[n] = f
            if target:
                TARGET_FUNCTIONS.add(n)
        return f
    return deco


def _vals(ev: Evaluator, args: list[str], n: int | None = None, name: str = "") -> list[Value]:
    if n is not None and len(args) != n:
        raise PracticeError(f"{name}: expected {n} argument(s), got {len(args)}")
    return [sub_eval(ev, a) for a in args]


def _s(ev, a):
    return to_str(sub_eval(ev, a))


def _i(ev, a):
    return to_int(sub_eval(ev, a))


def _dec(v: int) -> Num:
    return Num(v, "dec")


# ---- constants
@fn("TRUE")
def _true(it, a, ev):
    return Bool(True)


@fn("FALSE")
def _false(it, a, ev):
    return Bool(False)


@fn("FOUND")
def _found(it, a, ev):
    return Bool(it.found)


# ---- strings
@fn("STRing.LENgth")
def _len(it, a, ev):
    return _dec(len(_s(ev, a[0])))


@fn("STRing.MID")
def _mid(it, a, ev):
    s, start, n = _s(ev, a[0]), _i(ev, a[1]), _i(ev, a[2])
    return Str(s[start:start + n] if start >= 0 else "")


@fn("STRing.CUT")
def _cut(it, a, ev):
    s, n = _s(ev, a[0]), _i(ev, a[1])
    return Str(s[n:] if n >= 0 else s[:len(s) + n])


@fn("STRing.TRIM")
def _trim(it, a, ev):
    return Str(_s(ev, a[0]).strip(" \t"))


@fn("STRing.UPpeR")
def _upper(it, a, ev):
    return Str(_s(ev, a[0]).upper())


@fn("STRing.LoWeR")
def _lower(it, a, ev):
    return Str(_s(ev, a[0]).lower())


@fn("STRing.SCAN")
def _scan(it, a, ev):
    s, sub, start = _s(ev, a[0]), _s(ev, a[1]), _i(ev, a[2])
    return Num(s.find(sub, max(0, start)))


@fn("STRing.FIND")
def _find(it, a, ev):
    s, chars = _s(ev, a[0]), _s(ev, a[1])
    return Bool(any(c in s for c in chars))


@fn("STRing.Replace")
def _replace(it, a, ev):
    s, old, new, count = _s(ev, a[0]), _s(ev, a[1]), _s(ev, a[2]), _i(ev, a[3])
    return Str(s.replace(old, new) if count == 0 else s.replace(old, new, count))


@fn("STRing.ComPare")
def _compare(it, a, ev):
    return Bool(fnmatch.fnmatchcase(_s(ev, a[0]), _s(ev, a[1])))


@fn("STRing.CHAR")
def _char(it, a, ev):
    s, i = _s(ev, a[0]), _i(ev, a[1])
    if not 0 <= i < len(s):
        raise PracticeError("STRing.CHAR: index out of range")
    return Num(ord(s[i]))


@fn("STRing.SPLIT")
def _split(it, a, ev):
    s, sep, i = _s(ev, a[0]), _s(ev, a[1]), _i(ev, a[2])
    parts = s.split(sep) if sep else [s]
    return Str(parts[i] if 0 <= i < len(parts) else "")


@fn("STRing.COUNT")
def _count(it, a, ev):
    return _dec(_s(ev, a[0]).count(_s(ev, a[1])))


@fn("STRing.SCANAndExtract")
def _scanx(it, a, ev):
    # The key must start a whitespace-separated word; the value is the rest of that word.
    s, key, default = _s(ev, a[0]), _s(ev, a[1]), _s(ev, a[2])
    for word in s.split():
        if word.startswith(key):
            return Str(word[len(key):])
    return Str(default)


# ---- formatting and conversion
@fn("FORMAT.HEX")
def _fhex(it, a, ev):
    w, v = _i(ev, a[0]), _i(ev, a[1])
    return Str(format(v & ((1 << 64) - 1), "X").rjust(w, "0"))


@fn("FORMAT.FLOAT")
def _ffloat(it, a, ev):
    """FORMAT.FLOAT(<width>,<precision>,<float>), right-aligned. Simulator: the value must be a
    float (`10.` is an error); digits after the point are dropped until the text fits the width,
    down to `3.`; precision 0 or less gives the plain float text. Rounding is half away from zero
    on the binary value (`-2.005` -> `-2.00`)."""
    if len(a) < 3:
        raise PracticeError("FORMAT.FLOAT: more parameter required")
    w, p, x = _i(ev, a[0]), _i(ev, a[1]), sub_eval(ev, a[2])
    if not isinstance(x, Flt):
        raise PracticeError("FORMAT.FLOAT: wrong parameter type : expected FLOAT")
    if abs(x.v) >= 10 ** 10:
        raise UnsupportedError("FORMAT.FLOAT of a number of 1e10 or more (TRACE32 switches to an "
                               "exponent form cmmrun does not reproduce)")
    if p <= 0:
        return Str(float_text(x.v).rjust(w))
    d = Decimal(float(x.v))
    for q in range(p, -1, -1):
        s = format(d.quantize(Decimal(1).scaleb(-q), ROUND_HALF_UP), "f") + ("." if q == 0 else "")
        if len(s) <= w:
            return Str(s.rjust(w))
    # nothing fits: the sign column stays (simulator: (1.,2.,3.14159) is " 3.", (2.,2.,-1.5) "-2.")
    return Str(s if s.startswith("-") else " " + s)


@fn("RADIX")
def _radix(it, a, ev):
    # simulator: 16 by default (PRINTs as 10), 10 after RADIX.Decimal (PRINTs as 0A)
    return Num(10 if ev.decimal else 16)


@fn("EOF")
def _eof(it, a, ev):
    # simulator: TRUE once the last READ (any channel) found nothing left; FALSE before any READ
    if a and a[0].strip():
        raise PracticeError("EOF: no actual parameter expected")
    return Bool(it.files.last_eof)


@fn("FORMAT.Decimal")
def _fdec(it, a, ev):
    w, v = _i(ev, a[0]), _i(ev, a[1])
    return Str(str(v).rjust(w))


@fn("FORMAT.DecimalU", "FORMAT.UDECIMAL")
def _fudec(it, a, ev):
    w, v = _i(ev, a[0]), _i(ev, a[1])
    return Str(str(v & ((1 << 64) - 1)).rjust(w))


@fn("FORMAT.BINary")
def _fbin(it, a, ev):
    w, v = _i(ev, a[0]), _i(ev, a[1])
    return Str(format(v & ((1 << 64) - 1), "b").rjust(w, "0"))


@fn("FORMAT.STRing")
def _fstr(it, a, ev):
    s, w, fill = _s(ev, a[0]), _i(ev, a[1]), sub_eval(ev, a[2])
    ch = chr(to_int(fill) & 0xFF) if isinstance(fill, Num) else to_str(fill)[:1] or " "   # a byte, as in TRACE32
    return Str(s.ljust(w, ch) if w >= 0 else s.rjust(-w, ch))


@fn("CONVert.CHAR")
def _cchar(it, a, ev):
    return Str(chr(_i(ev, a[0]) & 0xFF))


@fn("CONVert.HEXTOINT")
def _hex2int(it, a, ev):
    # Takes a number (not a string) and gives it decimal radix: CONVert.HEXTOINT(0x1F) prints 31.
    return _dec(_i(ev, a[0]))


@fn("CONVert.INTTOHEX")
def _int2hex(it, a, ev):
    return Num(_i(ev, a[0]), "hex")


@fn("CONVert.BOOLTOINT")
def _b2i(it, a, ev):
    v = sub_eval(ev, a[0])
    return _dec(1 if (v.v if isinstance(v, Bool) else to_int(v)) else 0)


@fn("CONVert.INTTOFLOAT")
def _i2f(it, a, ev):
    return Flt(Fraction(_i(ev, a[0])))


@fn("CONVert.FLOATTOINT")
def _f2i(it, a, ev):
    v = sub_eval(ev, a[0])
    return _dec(int(v.v) if isinstance(v, Flt) else to_int(v))


# ---- host: files, directories, environment
@fn("OS.PresentPracticeDirectory")
def _ppd(it, a, ev):
    return Str(str(it.script_dir()))


@fn("ADDRESS.OFFSET")
def _addr_offset(it, a, ev):
    v = sub_eval(ev, a[0])
    return Num(v.v if isinstance(v, Addr) else to_int(v, "address"), "hex")


@fn("sYmbol.EXIST")
def _symexist(it, a, ev):
    # takes a symbol name, not an expression; only symbols the script made with sYmbol.CREATE
    name = a[0].strip() if a else ""
    if name in it.symbols:
        return Bool(True)
    dbg = it.hll.scope.debug
    if dbg is not None:
        # simulator: variables (file statics too), functions and enum constants; not types,
        # not function-local statics; case-sensitive
        return Bool(dbg.has(name))
    if it.elf_loaded:
        # a wrong FALSE would silently change what the script does
        raise UnsupportedError(f"sYmbol.EXIST({name}): {it.hll.scope.debug_note}")
    return Bool(False)


def _elf_symbol(it, a, what):
    name = a[0].strip() if a else ""
    if name in it.symbols:
        return it.symbols[name].access, it.symbols[name].v, 1
    dbg = it.hll.scope.debug
    if dbg is None:
        if it.elf_loaded:
            raise UnsupportedError(f"{what}({name}): {it.hll.scope.debug_note}")
        raise PracticeError(f"symbol not found: {name}")
    s = dbg.symbol(name)
    if s is None:
        raise PracticeError(f"symbol not found: {name}")
    return s


@fn("sYmbol.BEGIN")
def _sym_begin(it, a, ev):
    acc, addr, size = _elf_symbol(it, a, "sYmbol.BEGIN")
    return Addr(acc, addr)


@fn("sYmbol.END")
def _sym_end(it, a, ev):
    # simulator: sYmbol.END(g_int) is D:0x2000004B (the last byte)
    acc, addr, size = _elf_symbol(it, a, "sYmbol.END")
    return Addr(acc, addr + max(size, 1) - 1)


@fn("sYmbol.FUNCTION")
def _sym_function(it, a, ev):
    # simulator: sYmbol.FUNCTION(main+2) is \\vars\vars\main (program, module, function);
    # an address in no function gives "", a plain number is an error
    if len(a) != 1:
        raise PracticeError("sYmbol.FUNCTION: one address expected")
    ad = sub_eval(ev, a[0])
    if not isinstance(ad, Addr):
        raise PracticeError("sYmbol.FUNCTION: wrong parameter type : expected ADDRESS")
    dbg = it.hll.scope.debug
    if dbg is None:
        if it.elf_loaded:
            raise UnsupportedError(f"sYmbol.FUNCTION: {it.hll.scope.debug_note}")
        return Str("")
    return Str(dbg.function_at(ad.v))


@fn("sYmbol.SIZEOF")
def _sym_sizeof(it, a, ev):
    acc, addr, size = _elf_symbol(it, a, "sYmbol.SIZEOF")
    return Num(size, "hex")


# ---- HLL (C) expressions: the argument is C, passed through raw (see expr.tokenize)
def _c(it, a) -> str:
    if len(a) != 1:
        raise PracticeError("one C expression expected")
    return a[0]


@fn("Var.VALUE")
def _var_value(it, a, ev):
    return Num(it.hll.value(_c(it, a)), "hex")


@fn("Var.STRing")
def _var_string(it, a, ev):
    return Str(it.hll.string(_c(it, a)))


@fn("Var.ADDRESS")
def _var_address(it, a, ev):
    return Addr("D", it.hll.lvalue(_c(it, a)).addr)


@fn("Var.END")
def _var_end(it, a, ev):
    lv = it.hll.lvalue(_c(it, a))
    return Addr("D", lv.addr + max(lv.type.size, 1) - 1)


@fn("Var.RANGE")
def _var_range(it, a, ev):
    lv = it.hll.lvalue(_c(it, a))
    return Rng(Addr("D", lv.addr), lv.addr + max(lv.type.size, 1) - 1)


@fn("Var.SIZEOF")
def _var_sizeof(it, a, ev):
    return Num(it.hll.sizeof(_c(it, a)), "hex")


@fn("Var.EXIST")
def _var_exist(it, a, ev):
    return Bool(it.hll.exists(_c(it, a)))


@fn("OS.PresentPracticeFile")
def _ppf(it, a, ev):
    # the absolute path of the script being run (also inside its GOSUB subroutines)
    return Str(str(it.frame.prog.path.resolve())) if it.frame else Str("")


@fn("OS.VERSION")
def _osversion(it, a, ev):
    # Simulator on Windows 10/11: (0)=2 (the host OS kind), (1)=0A, (2)=0, (3)=0, (4)=0, i.e.
    # Windows' major and minor version. Other hosts are not probed, so not guessed.
    import sys
    i = _i(ev, a[0])
    if sys.platform != "win32":
        raise UnsupportedError("OS.VERSION() is only known for Windows hosts")
    if not 0 <= i <= 4:
        raise UnsupportedError(f"OS.VERSION({i}) is not known")
    w = sys.getwindowsversion()
    return Num({0: 2, 1: w.major, 2: w.minor}.get(i, 0), "hex")


@fn("OS.PresentWorkingDirectory")
def _pwd(it, a, ev):
    return Str(str(it.cwd))


@fn("OS.FILE", "OS.FILE.EXIST", "FILE.EXIST")
def _osfile(it, a, ev):
    return Bool(it.resolve_host_path(_s(ev, a[0]) if a[0].lstrip().startswith('"') else a[0].strip()).is_file())


def _name_arg(ev, a) -> str:
    return _s(ev, a[0]) if a and a[0].lstrip().startswith('"') else (a[0].strip() if a else "")


@fn("OS.FILE.ABSPATH")
def _absfile(it, a, ev):
    # Simulator: relative to the working directory, normalized ("a\..\b.cmm" -> "<cwd>\b.cmm").
    return Str(os.path.normpath(os.path.join(str(it.cwd), it._expand(_name_arg(ev, a)))))


@fn("OS.NAME")
def _osname(it, a, ev):
    # "Windows" checked in the simulator; the names for other hosts are unverified.
    return Str({"win32": "Windows", "darwin": "MacOSX"}.get(sys.platform, "Linux"))


@fn("CLOCK.DATE")
def _date(it, a, ev):
    t = time.localtime()        # simulator: "18. Nov 2026" (day padding for 1-9 unverified)
    return Str(f"{t.tm_mday}. {time.strftime('%b', t)} {t.tm_year}")


@fn("CLOCK.TIME")
def _time(it, a, ev):
    return Str(time.strftime("%H:%M:%S"))


@fn("CLOCK.UNIX")
def _unix(it, a, ev):
    return _dec(int(time.time()))


@fn("AREA.EXIST")
def _area_exist(it, a, ev):
    return Bool(_name_arg(ev, a) in it.areas)       # simulator: case-sensitive (a000 is FALSE)


@fn("InterCom.PING")
def _ping(it, a, ev):
    return Bool(False)          # no other TRACE32 instance to talk to


@fn("OS.DIR")
def _osdir(it, a, ev):
    return Bool(it.resolve_host_path(_s(ev, a[0]) if a[0].lstrip().startswith('"') else a[0].strip()).is_dir())


@fn("OS.ENV")
def _env(it, a, ev):
    name = _s(ev, a[0]) if a[0].lstrip().startswith('"') else a[0].strip()
    return Str(os.environ.get(name, ""))


@fn("OS.FILE.NAME")
def _fname(it, a, ev):
    return Str(pathlib.PureWindowsPath(_s(ev, a[0])).name)


@fn("OS.FILE.PATH")
def _fpath(it, a, ev):
    return Str(str(pathlib.PureWindowsPath(_s(ev, a[0])).parent))


@fn("OS.FILE.EXTENSION")
def _fext(it, a, ev):
    return Str(pathlib.PureWindowsPath(_s(ev, a[0])).suffix)


@fn("FILE.EOF", "FILE.EOFLASTREAD")
def _eof(it, a, ev):
    return Bool(it.files.eof(a[0].strip().lstrip("#") if a else "1"))


@fn("PRACTICE.ARG.SIZE")
def _argsize(it, a, ev):
    return _dec(len(it.frame.call_level().entry_args))


@fn("PRACTICE.ARG")
def _arg(it, a, ev):
    args = it.frame.call_level().entry_args
    i = _i(ev, a[0])
    return Str(args[i] if 0 <= i < len(args) else "")


# ---- target
def _addr(ev, text) -> Addr:
    v = sub_eval(ev, text)
    return v if isinstance(v, Addr) else Addr("", to_int(v, "address"))


def _read(it, ev, text, size, signed=False) -> Value:
    ad = _addr(ev, text)
    data = it.backend.read(ad.access, ad.v, size)
    order = "big" if it.big_endian else "little"
    return Num(int.from_bytes(data, order, signed=signed))


for _name, _size in [("Data.Byte", 1), ("Data.Word", 2), ("Data.Short", 2), ("Data.Long", 4),
                     ("Data.Quad", 8)]:
    def _mk(size):
        def f(it, a, ev):
            if len(a) != 1:
                raise PracticeError("expected one address")
            return _read(it, ev, a[0], size)
        return f
    fn(_name, target=True)(_mk(_size))


# Data.Long.BigEndian(D:0x100) and friends: a fixed byte order whatever the target's. Simulator:
# Word/Short/Long/Quad have them (not Byte), and .BE / .LE are accepted abbreviations.
for _name, _size in [("Data.Word", 2), ("Data.Short", 2), ("Data.Long", 4), ("Data.Quad", 8)]:
    for _order in ("BigEndian", "LittleEndian"):
        def _mk_endian(size, order):
            def f(it, a, ev):
                if len(a) != 1:
                    raise PracticeError("expected one address")
                ad = _addr(ev, a[0])
                return Num(int.from_bytes(it.backend.read(ad.access, ad.v, size), order))
            return f
        fn(f"{_name}.{_order}", target=True)(_mk_endian(_size, "big" if _order == "BigEndian" else "little"))


@fn("Data.STRing", target=True)
def _dstr(it, a, ev):
    ad = _addr(ev, a[0])
    out = bytearray()
    while len(out) < 4096:
        b = it.backend.read(ad.access, ad.v + len(out), 1)[0]
        if b == 0:
            break
        out.append(b)
    return Str(out.decode("latin-1"))


@fn("Register", target=True)
def _reg(it, a, ev):
    if len(a) != 1:
        raise PracticeError("Register() takes one register name")
    return Num(it.backend.read_reg(a[0].strip()))


@fn("STATE.RUN", "RUN", target=True)
def _run(it, a, ev):
    return Bool(it.backend.is_running())


@fn("STATE.HALT", target=True)
def _halt(it, a, ev):
    return Bool(not it.backend.is_running())


@fn("SYStem.Up", "SYStem.UP")
def _sysup(it, a, ev):
    return Bool(it.backend.connected)


@fn("SYStem.Mode")
def _sysmode(it, a, ev):
    # Simulator: 0 when down, 0x0B when up (Attach and Prepare also read 0x0B there; real
    # hardware may report other values for those, unverified).
    return Num(0x0B if it.backend.connected else 0, "hex")


def call(it: "Interpreter", canon: str, args: list[str], ev: Evaluator) -> Value:
    f = REGISTRY.get(canon)
    if f is None:
        from .values import UnsupportedError
        raise UnsupportedError(f"function {canon}() is not supported by cmmrun")
    try:
        return f(it, args, ev)
    except IndexError:
        raise PracticeError(f"{canon}(): wrong number of arguments") from None


def describe(v: Value) -> str:
    return plain(v)
