"""C ("HLL") expressions for the Var family: Var.VALUE(), Var.STRing(), Var.Assign, Var.IF, ...

TRACE32 evaluates these with the program's debug info (types and addresses from the ELF's
DWARF) or on debugger-local variables made with Var.NEWGLOBAL (`\\name`). Every rule here was
checked against the TRACE32 simulator (tests/cmm/hll_*.cmm):

  - Arithmetic is C on a 32-bit target: int and long are 32 bits, long long 64, pointers 32.
    Results wrap at their type's width (`2147483647+1` is INT_MIN). One quirk: a small unsigned
    type promotes to *unsigned* int (`~(unsigned char)200` is 0xFFFFFF37, not -201).
  - Literals are C: decimal by default, `0x` hex, `1.5` / `10.` / `1e6` double, `'A'` int.
  - Var.VALUE() is a PRACTICE number (hex); signed values are sign-extended (-5 shows as
    0FFFFFFFFFFFFFFFB), floats are truncated toward zero, arrays and functions give their address,
    a struct is an error.
  - Var.STRing() is C-like text: decimal integers (chars too), TRUE/FALSE, enum names, `0x..`
    pointers, the string a char pointer or char array holds, `(a = 1, b = 2)` for structs and
    `(10, 20)` for arrays. Floats get 8 significant digits, doubles 17; outside 1e-3..1e7 they use
    engineering notation (`10.0e+6`).
  - Var.Assign evaluates any expression for its side effects (`Var.Assign 1+2` is fine). A
    string literal is only accepted as the source of an assignment to a char array.
  - Arrays in target memory are not bounds-checked (g_arr[4] reads the next variable); arrays
    of `\\` variables are. `\\` variables have no address (`&\\x`, Var.ADDRESS(\\x) are errors).
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field

from .values import PracticeError, UnsupportedError


# ================================================================ types
class CType:
    name = ""

    @property
    def size(self) -> int:
        return 0


class Base(CType):
    """enc: signed unsigned schar uchar bool float void"""

    def __init__(self, name: str, size: int, enc: str):
        self.name, self._size, self.enc = name, size, enc

    @property
    def size(self):
        return self._size

    def __repr__(self):
        return f"Base({self.name})"


class Ptr(CType):
    def __init__(self, target: CType, size: int = 4):
        self.target, self._size = target, size

    @property
    def size(self):
        return self._size


class Arr(CType):
    def __init__(self, elem: CType, count: int):
        self.elem, self.count = elem, count

    @property
    def size(self):
        return self.elem.size * self.count


@dataclass(eq=False)
class Member:
    name: str | None
    type: CType
    offset: int                 # bytes from the start of the record
    bits: int = 0               # bit-field width (0: not a bit-field)
    bitpos: int = 0             # bit-field: bit offset from `offset`, LSB first


class Rec(CType):
    def __init__(self, kind: str, name: str, size: int):
        self.kind, self.name, self._size = kind, name, size
        self.members: list[Member] = []

    @property
    def size(self):
        return self._size

    def member(self, name: str) -> Member | None:
        for m in self.members:
            if m.name == name:
                return m
            if m.name is None:                      # anonymous struct/union member
                inner = strip(m.type)
                if isinstance(inner, Rec) and (sub := inner.member(name)) is not None:
                    return Member(sub.name, sub.type, m.offset + sub.offset, sub.bits, sub.bitpos)
        return None


class Enum(CType):
    def __init__(self, name: str, size: int, signed: bool, consts: dict[str, int]):
        self.name, self._size, self.signed, self.consts = name, size, signed, consts

    @property
    def size(self):
        return self._size


class Func(CType):
    def __init__(self, name: str = ""):
        self.name = name


class Typedef(CType):
    def __init__(self, name: str, target: CType | None):
        self.name, self.target = name, target

    @property
    def size(self):
        return self.target.size if self.target is not None else 0


def strip(t: CType) -> CType:
    while isinstance(t, Typedef):
        t = t.target if t.target is not None else VOID
    return t


VOID = Base("void", 0, "void")
BOOL = Base("_Bool", 1, "bool")
CHAR = Base("char", 1, "uchar")              # plain char is unsigned on Arm
SCHAR = Base("signed char", 1, "schar")
UCHAR = Base("unsigned char", 1, "uchar")
SHORT = Base("short", 2, "signed")
USHORT = Base("unsigned short", 2, "unsigned")
INT = Base("int", 4, "signed")
UINT = Base("unsigned int", 4, "unsigned")
LONG = Base("long", 4, "signed")
ULONG = Base("unsigned long", 4, "unsigned")
LLONG = Base("long long", 8, "signed")
ULLONG = Base("unsigned long long", 8, "unsigned")
FLOAT = Base("float", 4, "float")
DOUBLE = Base("double", 8, "float")

TYPE_WORDS = {"signed", "unsigned", "char", "short", "int", "long", "float", "double", "void", "_Bool",
              "bool", "const", "volatile", "struct", "union", "enum"}


def builtin(words: list[str]) -> CType:
    w = [x for x in words if x not in ("const", "volatile")]
    longs = w.count("long")
    uns = "unsigned" in w
    rest = {x for x in w if x not in ("long", "signed", "unsigned", "int")}
    if rest == {"char"}:
        return UCHAR if uns else SCHAR if "signed" in w else CHAR
    if rest == {"short"}:
        return USHORT if uns else SHORT
    if rest == {"float"} and not longs:
        return FLOAT
    if rest == {"double"}:
        return DOUBLE
    if rest in ({"_Bool"}, {"bool"}):
        return BOOL
    if rest == {"void"}:
        return VOID
    if not rest and w:
        if longs >= 2:
            return ULLONG if uns else LLONG
        if longs == 1:
            return ULONG if uns else LONG
        return UINT if uns else INT
    raise PracticeError("syntax error: bad type " + " ".join(words))


def is_char(t: CType) -> bool:
    t = strip(t)
    return isinstance(t, Base) and t.enc in ("schar", "uchar")


def is_int(t: CType) -> bool:
    t = strip(t)
    return isinstance(t, Enum) or (isinstance(t, Base) and t.enc in ("signed", "unsigned", "schar", "uchar",
                                                                     "bool"))


def is_float(t: CType) -> bool:
    t = strip(t)
    return isinstance(t, Base) and t.enc == "float"


def is_signed(t: CType) -> bool:
    t = strip(t)
    if isinstance(t, Enum):
        return t.signed
    return isinstance(t, Base) and t.enc in ("signed", "schar")


def wrap(t: CType, v: int) -> int:
    """v as a value of integer (or pointer) type t."""
    bits = strip(t).size * 8 or 32
    v &= (1 << bits) - 1
    if is_signed(t) and v >> (bits - 1):
        v -= 1 << bits
    return v


# ================================================================ values
class Space:
    """Where an object lives: target memory or a debugger-local `\\` variable."""
    local = False

    def read(self, addr: int, n: int) -> bytes:
        raise NotImplementedError

    def write(self, addr: int, data: bytes):
        raise NotImplementedError


class LocalVar(Space):
    local = True

    def __init__(self, name: str, ctype: CType):
        self.name, self.type = name, ctype
        self.data = bytearray(ctype.size)

    def read(self, addr, n):
        return bytes(self.data[addr:addr + n]).ljust(n, b"\0")

    def write(self, addr, data):
        end = min(len(self.data), addr + len(data))
        if addr < end:
            self.data[addr:end] = data[:end - addr]


@dataclass
class LV:
    """An object: a typed place in a space."""
    type: CType
    space: Space
    addr: int
    bits: int = 0
    bitpos: int = 0


@dataclass
class RV:
    """A value: int (integers, pointers, enums), float, or bytes (a whole struct)."""
    type: CType
    v: object


@dataclass
class SLit:
    data: bytes


NOT_FOUND = "symbol not found"
NO_ADDRESS = "expression has no address"
NON_NUMERIC = "trying numeric operation with non numeric arguments"


def not_found(name: str) -> PracticeError:
    return PracticeError(f"{NOT_FOUND}: {name}")


# ================================================================ tokens and parse
_TOK_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<float>(?:\d+\.\d+|\.\d+)(?:[eE][+-]?\d+)?[fFlL]?|\d+\.?[eE][+-]?\d+[fFlL]?)
  | (?P<int>0[xX][0-9A-Fa-f]+[uUlL]*|0[yY][01]+|\d+\.(?![0-9A-Za-z_.])|\d+[uUlL]*)
  | (?P<char>'(?:\\[^']+|[^'\\])')
  | (?P<str>"(?:\\.|[^"\\])*")
  | (?P<local>\\[A-Za-z_][A-Za-z0-9_]*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><<=|>>=|->|\+\+|--|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|[-+*/%<>=!~&|^?:()\[\].,])
""", re.X)

_ESC = {"n": 10, "t": 9, "r": 13, "0": 0, "a": 7, "b": 8, "f": 12, "v": 11, "\\": 92, "'": 39, '"': 34}


def _unescape(body: str) -> bytes:
    out, i = bytearray(), 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            d = body[i + 1]
            if d in "xX":
                m = re.match(r"[0-9A-Fa-f]{1,2}", body[i + 2:])
                out.append(int(m.group(0), 16) if m else 0)
                i += 2 + (len(m.group(0)) if m else 0)
                continue
            if d in "01234567":
                m = re.match(r"[0-7]{1,3}", body[i + 1:])
                out.append(int(m.group(0), 8) & 0xFF)
                i += 1 + len(m.group(0))
                continue
            out.append(_ESC.get(d, ord(d) & 0xFF))
            i += 2
            continue
        out.append(ord(c) & 0xFF)
        i += 1
    return bytes(out)


def _int_literal(text: str) -> RV:
    if text.endswith("."):                  # `10.`: decimal, as in PRACTICE (simulator: 10. is 0A)
        text = text[:-1]
    t = text.rstrip("uUlL")
    suf = text[len(t):].lower()
    if t[:2].lower() == "0y":
        v, hexlike = int(t[2:], 2), True
    elif t[:2].lower() == "0x":
        v, hexlike = int(t, 16), True
    else:
        v, hexlike = int(t, 10), False
    uns = "u" in suf
    big = suf.count("l") >= 2
    if not big and not uns and v < 2**31:
        return RV(INT, v)
    if not big and (uns or hexlike) and v < 2**32:
        return RV(UINT, v)
    if not uns and v < 2**63:
        return RV(LLONG, v)
    return RV(ULLONG, v & (2**64 - 1))


def tokenize(s: str) -> list[tuple[str, object]]:
    out, i = [], 0
    while i < len(s):
        m = _TOK_RE.match(s, i)
        if not m:
            raise PracticeError(f"syntax error in {s!r} at {s[i:]!r}")
        i = m.end()
        k = m.lastgroup
        t = m.group(k)
        if k == "ws":
            continue
        if k == "float":
            out.append(("num", RV(FLOAT if t[-1] in "fF" else DOUBLE, float(t.rstrip("fFlL")))))
        elif k == "int":
            out.append(("num", _int_literal(t)))
        elif k == "char":
            b = _unescape(t[1:-1])
            out.append(("num", RV(INT, b[0] if b else 0)))
        elif k == "str":
            out.append(("str", _unescape(t[1:-1])))
        else:
            out.append((k, t))
    out.append(("end", None))
    return out


ASSIGN_OPS = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>="}
BIN_LEVELS = [["||"], ["&&"], ["|"], ["^"], ["&"], ["==", "!="], ["<", "<=", ">", ">="], ["<<", ">>"],
              ["+", "-"], ["*", "/", "%"]]


class Parser:
    def __init__(self, text: str, scope: "Scope"):
        self.text, self.scope = text, scope
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def take(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_op(self, op, k=0):
        t = self.peek(k)
        return t[0] == "op" and t[1] == op

    def expect(self, op):
        if not self.is_op(op):
            raise PracticeError(f"syntax error: {op!r} expected in {self.text!r}")
        self.i += 1

    def parse(self):
        if self.peek()[0] == "end":
            return None
        node = self.assign()
        if self.peek()[0] != "end":                 # `a=1, b=2`, `\i=1 \j=2` (simulator)
            raise PracticeError("no more arguments expected")
        return node

    def assign(self):
        left = self.cond()
        t = self.peek()
        if t[0] == "op" and t[1] in ASSIGN_OPS:
            self.i += 1
            return ("asg", t[1], left, self.assign())
        return left

    def cond(self):
        c = self.binary(0)
        if self.is_op("?"):
            self.i += 1
            a = self.assign()
            self.expect(":")
            return ("cond", c, a, self.cond())
        return c

    def binary(self, level):
        if level == len(BIN_LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while (t := self.peek())[0] == "op" and t[1] in BIN_LEVELS[level]:
            self.i += 1
            left = ("bin", t[1], left, self.binary(level + 1))
        return left

    def unary(self):
        t = self.peek()
        if t[0] == "op" and t[1] in ("++", "--"):
            self.i += 1
            return ("pre", t[1], self.unary())
        if t[0] == "op" and t[1] in ("-", "+", "!", "~", "*", "&"):
            self.i += 1
            return ("un", t[1], self.unary())
        if t == ("ident", "sizeof"):
            self.i += 1
            if self.is_op("(") and self.starts_type(1):
                self.i += 1
                ty = self.type_name()
                self.expect(")")
                return ("sizeof_t", ty)
            return ("sizeof", self.unary())
        if t[0] == "op" and t[1] == "(" and self.starts_type(1):
            self.i += 1
            ty = self.type_name()
            self.expect(")")
            return ("cast", ty, self.unary())
        return self.postfix()

    def postfix(self):
        n = self.primary()
        while True:
            t = self.peek()
            if t[0] != "op":
                return n
            if t[1] == "[":
                self.i += 1
                idx = self.assign()
                self.expect("]")
                n = ("idx", n, idx)
            elif t[1] in (".", "->"):
                self.i += 1
                m = self.take()
                if m[0] != "ident":
                    raise PracticeError(f"syntax error: member name expected in {self.text!r}")
                n = ("mem" if t[1] == "." else "arrow", n, m[1])
            elif t[1] in ("++", "--"):
                self.i += 1
                n = ("post", t[1], n)
            else:
                return n

    def primary(self):
        t = self.take()
        if t[0] == "num":
            return ("num", t[1])
        if t[0] == "str":
            return ("str", t[1])
        if t[0] == "local":
            return ("loc", t[1][1:])
        if t[0] == "ident":
            return ("id", t[1])
        if t[0] == "op" and t[1] == "(":
            n = self.assign()
            self.expect(")")
            return n
        if t[0] == "end":
            raise PracticeError(f"syntax error: expression expected in {self.text!r}")
        raise PracticeError(f"syntax error in {self.text!r} at {t[1]!r}")

    # ---- type names: specifiers, then `*`s and `[n]`s (TRACE32's `char[4][16]`)
    def starts_type(self, k=0) -> bool:
        t = self.peek(k)
        return t[0] == "ident" and (t[1] in TYPE_WORDS or self.scope.typedef(t[1]) is not None)

    def type_name(self) -> CType:
        words = []
        base = None
        while (t := self.peek())[0] == "ident":
            w = t[1]
            if w in ("struct", "union", "enum"):
                self.i += 1
                tag = self.take()
                if tag[0] != "ident":
                    raise PracticeError(f"syntax error: {w} name expected")
                base = self.scope.tag(w, tag[1])
                if base is None:
                    raise not_found(f"{w} {tag[1]}")
            elif w in TYPE_WORDS:
                self.i += 1
                words.append(w)
            elif base is None and not [x for x in words if x not in ("const", "volatile")] \
                    and (td := self.scope.typedef(w)) is not None:
                self.i += 1
                base = td
            else:
                break
        if base is None:
            if not words:
                raise PracticeError(f"syntax error: type expected in {self.text!r}")
            base = builtin(words)
        dims = []
        while True:
            if self.is_op("*"):
                self.i += 1
                base = Ptr(base)
            elif self.is_op("["):
                self.i += 1
                n = self.take()
                if n[0] != "num" or not isinstance(n[1].v, int):
                    raise PracticeError("syntax error: array size expected")
                self.expect("]")
                dims.append(n[1].v)
            elif self.peek() in (("ident", "const"), ("ident", "volatile")):
                self.i += 1
            else:
                break
        for d in reversed(dims):
            base = Arr(base, d)
        return base


# ================================================================ scope: names the expression can use
class Scope:
    """Name lookup. `debug` is a DebugInfo (or None); `locals_` returns the `\\` variables
    visible now (innermost first); `target` reads and writes target memory."""

    def __init__(self, target: Space):
        self.target = target
        self.debug = None
        self.debug_note = ""                 # why debug info is unavailable (UnsupportedError)
        self.globals: dict[str, LocalVar] = {}
        self.locals_ = lambda: []
        self.gen = 0                         # bumped when the names change (parse cache key)

    def typedef(self, name: str) -> CType | None:
        return self.debug.typedef(name) if self.debug is not None else None

    def tag(self, kind: str, name: str) -> CType | None:
        return self.debug.tag(kind, name) if self.debug is not None else None

    def local(self, name: str) -> LocalVar:
        for d in self.locals_():
            if name in d:
                return d[name]
        if name in self.globals:
            return self.globals[name]
        raise not_found("\\" + name)

    def ident(self, name: str):
        if self.debug is not None:
            if (v := self.debug.var(name)) is not None:
                addr, t = v
                return LV(t, self.target, addr)
            if (f := self.debug.func(name)) is not None:
                return LV(Func(name), self.target, f[0])
            if (c := self.debug.const(name)) is not None:
                return RV(c[1], c[0])
        if self.debug_note:
            raise UnsupportedError(f"symbol {name!r}: {self.debug_note}")
        raise not_found(name)


# ================================================================ evaluation
class Eval:
    def __init__(self, scope: Scope, dry: bool = False):
        self.scope = scope
        self.dry = dry               # type only: no memory is read or written

    # ---- memory
    def read(self, lv: LV, n: int) -> bytes:
        if self.dry:
            return bytes(n)
        return lv.space.read(lv.addr, n)

    def load(self, x) -> RV:
        """The value of an expression result (lvalue conversion, array and function decay)."""
        if isinstance(x, RV):
            return x
        if isinstance(x, SLit):
            raise not_found('"' + x.data.decode("latin-1") + '"')
        t = strip(x.type)
        if isinstance(t, Arr):
            if x.space.local:
                raise PracticeError(NO_ADDRESS)
            return RV(Ptr(t.elem), x.addr)
        if isinstance(t, Func):
            return RV(Ptr(t), x.addr)
        if isinstance(t, Rec):
            return RV(x.type, self.read(x, t.size))
        if x.bits:
            return RV(x.type, self._getbits(x))
        return RV(x.type, decode(x.type, self.read(x, t.size)))

    def _getbits(self, x: LV) -> int:
        nbytes = (x.bitpos % 8 + x.bits + 7) // 8
        raw = int.from_bytes(self.read(LV(x.type, x.space, x.addr + x.bitpos // 8), nbytes), "little")
        v = (raw >> (x.bitpos % 8)) & ((1 << x.bits) - 1)
        if is_signed(x.type) and v >> (x.bits - 1):
            v -= 1 << x.bits
        return v

    def store(self, x, src) -> RV:
        if not isinstance(x, LV):
            raise PracticeError("expression is not assignable")
        t = strip(x.type)
        if isinstance(src, SLit):
            if not (isinstance(t, Arr) and is_char(t.elem)):
                # The simulator silently skips this write; cmmrun refuses, as a lost write on
                # real hardware is worse than a stopped script.
                raise PracticeError("a string can only be assigned to a char array")
            data = (src.data + b"\0")[:t.size]
            if not self.dry:
                x.space.write(x.addr, data)
            return RV(x.type, 0)
        if isinstance(t, (Rec, Arr)):
            v = self.load(src) if not isinstance(src, LV) or not isinstance(strip(src.type), Arr) else None
            if v is None or not isinstance(v.v, bytes) or len(v.v) != t.size:
                raise PracticeError("illegal cast to " + ("struct" if isinstance(t, Rec) else "array"))
            if not self.dry:
                x.space.write(x.addr, v.v)
            return v
        if isinstance(t, Func):
            raise PracticeError("expression is not assignable")
        v = convert(self.load(src), x.type)
        if self.dry:
            return v
        if x.bits:
            nbytes = (x.bitpos % 8 + x.bits + 7) // 8
            at = LV(x.type, x.space, x.addr + x.bitpos // 8)
            raw = int.from_bytes(self.read(at, nbytes), "little")
            mask = ((1 << x.bits) - 1) << (x.bitpos % 8)
            raw = (raw & ~mask) | ((v.v << (x.bitpos % 8)) & mask)
            x.space.write(at.addr, raw.to_bytes(nbytes, "little"))
            return RV(x.type, self._getbits(x))
        x.space.write(x.addr, encode(x.type, v.v))
        return v

    # ---- the tree
    def ev(self, n):
        k = n[0]
        if k == "num":
            return n[1]
        if k == "str":
            return SLit(n[1])
        if k == "loc":
            lv = self.scope.local(n[1])
            return LV(lv.type, lv, 0)
        if k == "id":
            return self.scope.ident(n[1])
        if k == "bin":
            return binop(n[1], self.load(self.ev(n[2])), self.load(self.ev(n[3])))
        if k == "un":
            return self.unop(n[1], n[2])
        if k == "asg":
            target = self.ev(n[2])
            src = self.ev(n[3])
            if n[1] != "=":
                src = binop(n[1][:-1], self.load(target), self.load(src))
            return self.store(target, src)
        if k in ("pre", "post"):
            target = self.ev(n[2])
            old = self.load(target)
            new = binop("+" if n[1] == "++" else "-", old, RV(INT, 1))
            new = self.store(target, new)
            return new if k == "pre" else old
        if k == "cond":
            return self.load(self.ev(n[2])) if truth(self.load(self.ev(n[1]))) else self.load(self.ev(n[3]))
        if k == "idx":
            return self.index(self.ev(n[1]), self.load(self.ev(n[2])))
        if k == "mem":
            return self.member(self.ev(n[1]), n[2])
        if k == "arrow":
            p = self.load(self.ev(n[1]))
            pt = strip(p.type)
            if not isinstance(pt, Ptr):
                raise PracticeError(f"'->' needs a pointer (member {n[2]})")
            return self.member(LV(pt.target, self.scope.target, p.v), n[2])
        if k == "cast":
            t = strip(n[1])
            v = self.load(self.ev(n[2]))
            if isinstance(t, (Rec, Arr)):
                raise PracticeError("cannot cast to " + (n[1].name or "an aggregate"))
            return convert(v, n[1])
        if k == "sizeof_t":
            return RV(UINT, n[1].size)
        if k == "sizeof":
            x = Eval(self.scope, dry=True).ev(n[1])
            return RV(UINT, x.type.size if not isinstance(x, SLit) else len(x.data) + 1)
        raise PracticeError(f"unsupported expression {k}")

    def unop(self, op, operand):
        if op == "&":
            x = self.ev(operand)
            if not isinstance(x, LV) or x.space.local or x.bits:
                raise PracticeError(NO_ADDRESS)
            return RV(Ptr(x.type), x.addr)
        if op == "*":
            x = self.ev(operand)
            if isinstance(x, LV) and isinstance(strip(x.type), Arr):
                return LV(strip(x.type).elem, x.space, x.addr)
            p = self.load(x)
            pt = strip(p.type)
            if not isinstance(pt, Ptr):
                raise PracticeError("'*' needs a pointer")
            return LV(pt.target, self.scope.target, p.v)
        v = self.load(self.ev(operand))
        if op == "!":
            return RV(INT, 0 if truth(v) else 1)
        need_arith(v)
        if op == "+":
            return RV(promote(v.type), v.v)
        if op == "-":
            t = promote(v.type)
            return RV(t, -v.v if is_float(t) else wrap(t, -v.v))
        if op == "~":
            if is_float(v.type):
                raise PracticeError(NON_NUMERIC)
            t = promote(v.type)
            return RV(t, wrap(t, ~v.v))
        raise PracticeError(f"unsupported operator {op}")

    def index(self, base, i: RV):
        if not is_int(i.type):
            raise PracticeError("array index must be an integer")
        k = i.v
        if isinstance(base, LV) and isinstance(strip(base.type), Arr):
            a = strip(base.type)
            if base.space.local and not 0 <= k < a.count:
                raise PracticeError("array index out of range")
            return LV(a.elem, base.space, base.addr + k * a.elem.size)
        p = self.load(base)
        pt = strip(p.type)
        if not isinstance(pt, Ptr):
            raise PracticeError("'[]' needs an array or a pointer")
        return LV(pt.target, self.scope.target, (p.v + k * pt.target.size) & 0xFFFFFFFF)

    def member(self, x, name):
        if not isinstance(x, LV):
            raise PracticeError(f"member {name}: not a struct or union")
        r = strip(x.type)
        if not isinstance(r, Rec):
            raise PracticeError(f"member {name}: not a struct or union")
        m = r.member(name)
        if m is None:
            raise PracticeError(f"no field {name} in structure")       # simulator: hll_nofield
        if m.bits:
            return LV(m.type, x.space, x.addr + m.offset, m.bits, m.bitpos)
        return LV(m.type, x.space, x.addr + m.offset)


def truth(v: RV) -> bool:
    if isinstance(v.v, bytes):
        raise PracticeError(NON_NUMERIC)
    return v.v != 0


def need_arith(v: RV):
    if isinstance(v.v, bytes) or isinstance(strip(v.type), (Ptr, Func)):
        raise PracticeError(NON_NUMERIC)


def promote(t: CType) -> CType:
    s = strip(t)
    if isinstance(s, Enum):
        return INT if s.signed else UINT
    if isinstance(s, Base):
        if s.enc == "float":
            return DOUBLE
        if s.size < 4:
            return INT if s.enc in ("signed", "schar") else UINT      # TRACE32: unsigned stays unsigned
        if s.size == 4:
            return INT if s.enc == "signed" else UINT
        return LLONG if s.enc == "signed" else ULLONG
    return UINT


def usual(a: CType, b: CType) -> CType:
    if is_float(a) or is_float(b):
        return DOUBLE
    a, b = promote(a), promote(b)
    if a.size == b.size:
        return a if a is b else (UINT if a.size == 4 else ULLONG)
    return a if a.size > b.size else b


def binop(op: str, a: RV, b: RV) -> RV:
    if isinstance(a.v, bytes) or isinstance(b.v, bytes):
        raise PracticeError(NON_NUMERIC)
    pa, pb = isinstance(strip(a.type), Ptr), isinstance(strip(b.type), Ptr)
    if op in ("&&", "||"):
        r = (truth(a) and truth(b)) if op == "&&" else (truth(a) or truth(b))
        return RV(INT, int(r))
    if op in ("+", "-") and (pa or pb):
        if pa and pb and op == "-":
            size = strip(a.type).target.size or 1
            return RV(INT, wrap(INT, (a.v - b.v) // size))
        p, n = (a, b) if pa else (b, a)
        if not is_int(n.type) or (pb and op == "-"):
            raise PracticeError(NON_NUMERIC)
        step = strip(p.type).target.size or 1
        return RV(p.type, (p.v + (n.v if op == "+" else -n.v) * step) & 0xFFFFFFFF)
    if op in ("==", "!=", "<", "<=", ">", ">="):
        if pa or pb:
            x, y = a.v & 0xFFFFFFFF, b.v & 0xFFFFFFFF
        else:
            t = usual(a.type, b.type)
            x, y = (float(a.v), float(b.v)) if is_float(t) else (wrap(t, a.v), wrap(t, b.v))
        r = {"==": x == y, "!=": x != y, "<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]
        return RV(INT, int(r))
    if pa or pb or isinstance(strip(a.type), Func) or isinstance(strip(b.type), Func):
        raise PracticeError(NON_NUMERIC)
    if op in ("<<", ">>"):
        if is_float(a.type) or is_float(b.type):
            raise PracticeError(NON_NUMERIC)
        t = promote(a.type)
        n = b.v
        if n < 0:
            n = 0
        return RV(t, wrap(t, wrap(t, a.v) << n if op == "<<" else wrap(t, a.v) >> min(n, 64)))
    t = usual(a.type, b.type)
    if is_float(t):
        x, y = float(a.v), float(b.v)
        if op == "+":
            return RV(t, x + y)
        if op == "-":
            return RV(t, x - y)
        if op == "*":
            return RV(t, x * y)
        if op == "/":
            if y == 0:
                raise PracticeError("division by zero")
            return RV(t, x / y)
        raise PracticeError(NON_NUMERIC)
    x, y = wrap(t, a.v), wrap(t, b.v)
    if op == "+":
        r = x + y
    elif op == "-":
        r = x - y
    elif op == "*":
        r = x * y
    elif op in ("/", "%"):
        if y == 0:
            raise PracticeError("division by zero")
        q = abs(x) // abs(y)
        if (x < 0) != (y < 0):
            q = -q
        r = q if op == "/" else x - q * y
    elif op == "&":
        r = x & y
    elif op == "|":
        r = x | y
    elif op == "^":
        r = x ^ y
    else:
        raise PracticeError(f"unsupported operator {op}")
    return RV(t, wrap(t, r))


def convert(v: RV, t: CType) -> RV:
    s = strip(t)
    if isinstance(v.v, bytes):
        raise PracticeError(NON_NUMERIC)
    if is_float(s):
        return RV(t, float(v.v))
    if isinstance(s, Base) and s.enc == "bool":
        return RV(t, int(v.v != 0))
    x = v.v
    if isinstance(x, float):
        if math.isnan(x) or math.isinf(x):
            x = 0
        x = int(x)                         # toward zero
    if isinstance(s, (Ptr, Func)):
        return RV(t, x & ((1 << (s.size * 8 if s.size else 32)) - 1))
    if is_int(s):
        return RV(t, wrap(s, x))
    raise PracticeError(NON_NUMERIC)


def decode(t: CType, data: bytes):
    s = strip(t)
    if is_float(s):
        return struct.unpack("<f" if s.size == 4 else "<d", data[:s.size])[0] if s.size in (4, 8) else 0.0
    v = int.from_bytes(data, "little")
    if isinstance(s, Base) and s.enc == "bool":
        return v
    return wrap(s, v) if (is_int(s) or isinstance(s, Ptr)) else v


def encode(t: CType, v) -> bytes:
    s = strip(t)
    if is_float(s):
        return struct.pack("<f" if s.size == 4 else "<d", float(v))
    return (int(v) & ((1 << (s.size * 8)) - 1)).to_bytes(s.size, "little")


# ================================================================ display (Var.STRing)
def float_text(x: float, digits: int) -> str:
    if math.isnan(x):
        return "NAN"
    if math.isinf(x):
        return "+INF" if x > 0 else "-INF"
    if x == 0:
        return "-0.0" if math.copysign(1, x) < 0 else "0.0"
    sign = "-" if x < 0 else ""
    m = format(abs(x), f".{digits - 1}e")
    mant, exp = m.split("e")
    d = mant.replace(".", "")
    e = int(exp)
    if -3 <= e < 7:
        if e >= 0:
            ip, fp = d[:e + 1].ljust(e + 1, "0"), d[e + 1:]
        else:
            ip, fp = "0", "0" * (-e - 1) + d
        return f"{sign}{ip}.{fp.rstrip('0') or '0'}"
    e3 = (e // 3) * 3
    k = e - e3 + 1
    ip, fp = d[:k], d[k:]
    return f"{sign}{ip}.{fp.rstrip('0') or '0'}e{'+' if e3 >= 0 else '-'}{abs(e3)}"


class Formatter:
    """C values as text. Var.STRing shows a char array as its string; Var.PRINT (`char_text`
    False) lists its elements, and `%Hex` / `%Decimal` (`radix`) change how integers show."""

    def __init__(self, ev: Eval, char_text: bool = True, radix: str | None = None):
        self.ev = ev
        self.char_text = char_text
        self.radix = radix

    def c_string(self, addr: int, limit: int = 4096) -> str:
        out = bytearray()
        target = self.ev.scope.target
        while len(out) < limit:
            chunk = target.read(addr + len(out), 64)
            z = chunk.find(b"\0")
            if z >= 0:
                out += chunk[:z]
                break
            out += chunk
        return out.decode("latin-1")

    def text(self, t: CType, data: bytes, top: bool) -> str:
        s = strip(t)
        if isinstance(s, Base):
            if s.enc == "void":
                return ""
            v = decode(s, data)
            if s.enc == "bool":
                return "TRUE" if v else "FALSE"
            if s.enc == "float":
                return float_text(v, 8 if s.size == 4 else 17)
            if self.radix == "hex":
                return f"0x{v & ((1 << 8 * s.size) - 1):X}"
            return str(v)
        if isinstance(s, Enum):
            v = decode(s, data)
            return next((k for k, c in s.consts.items() if c == v), str(v))
        if isinstance(s, Ptr):
            v = int.from_bytes(data[:s.size], "little")
            if is_char(s.target) and v:
                txt = self.c_string(v)
                return txt if top else f'"{txt}"'
            return f"0x{v:X}"
        if isinstance(s, Func):
            return ""
        if isinstance(s, Arr):
            if is_char(s.elem) and self.char_text:
                z = data.find(b"\0")
                txt = (data if z < 0 else data[:z]).decode("latin-1")
                return txt if top else f'"{txt}"'
            n = s.elem.size
            return "(" + ", ".join(self.text(s.elem, data[i * n:(i + 1) * n], False)
                                   for i in range(s.count)) + ")"
        if isinstance(s, Rec):
            parts = []
            for m in s.members:
                if m.bits:
                    nbytes = (m.bitpos % 8 + m.bits + 7) // 8
                    at = m.offset + m.bitpos // 8
                    raw = int.from_bytes(data[at:at + nbytes], "little") >> (m.bitpos % 8)
                    v = raw & ((1 << m.bits) - 1)
                    if is_signed(m.type) and v >> (m.bits - 1):
                        v -= 1 << m.bits
                    txt = self.text(m.type, encode(m.type, v), False)
                else:
                    txt = self.text(m.type, data[m.offset:m.offset + m.type.size], False)
                parts.append(f"{m.name} = {txt}" if m.name else txt)
            return "(" + ", ".join(parts) + ")"
        return ""


# ================================================================ command arguments
def c_args(text: str) -> list[str]:
    """A Var command's arguments: split at whitespace outside parentheses and strings, but a
    word starting with `=` joins the one before, and a lone `=` the one after too. Simulator:
    `\\x = \\x*3` and `\\x =3` are one argument; `\\x= 3`, `\\x += 3`, `\\x = 3 + 4` are not
    ("no more arguments expected"); inside parentheses anything goes."""
    from ..lang import lexer
    out: list[str] = []
    glue_next = False
    for t in lexer.split_args(text):
        if out and (glue_next or t.startswith("=")):
            out[-1] += t
        else:
            out.append(t)
        glue_next = t == "="
    return out


def one_arg(text: str) -> str | None:
    """The single C expression of Var.Assign / Var.IF / Var.WHILE (None when there is none)."""
    args = c_args(text)
    if len(args) > 1:
        raise PracticeError("no more arguments expected")
    return args[0] if args else None


# ================================================================ entry points
class Hll:
    """The Var family's engine, shared by the interpreter's commands and functions."""

    def __init__(self, target: Space):
        self.scope = Scope(target)
        self._cache: dict[tuple[str, int], object] = {}

    def parse(self, text: str):
        key = (text, self.scope.gen)
        node = self._cache.get(key)
        if node is None:
            node = Parser(text, self.scope).parse()
            if len(self._cache) > 512:
                self._cache.clear()
            self._cache[key] = node
        return node

    def changed(self):
        self.scope.gen += 1

    def evaluate(self, text: str, dry: bool = False):
        node = self.parse(text)
        if node is None:
            raise PracticeError("expression expected")
        return Eval(self.scope, dry).ev(node)

    def run(self, text: str):
        """Var.Assign / Var.set: evaluate for the side effects."""
        node = self.parse(text)
        if node is not None:
            Eval(self.scope).ev(node)

    def value(self, text: str) -> int | float:
        ev = Eval(self.scope)
        v = ev.load(ev.ev(self._need(text)))
        if isinstance(v.v, bytes):
            raise PracticeError(NON_NUMERIC)
        if isinstance(v.v, float):
            if math.isnan(v.v) or math.isinf(v.v):
                raise PracticeError(NON_NUMERIC)
            return int(v.v)
        return v.v

    def condition(self, text: str) -> bool:
        ev = Eval(self.scope)
        return truth(ev.load(ev.ev(self._need(text))))

    def string(self, text: str, char_text: bool = True, radix: str | None = None) -> str:
        ev = Eval(self.scope)
        x = ev.ev(self._need(text))
        if isinstance(x, SLit):
            ev.load(x)                       # raises, as TRACE32 does
        f = Formatter(ev, char_text, radix)
        if isinstance(x, LV):
            t = strip(x.type)
            if isinstance(t, Func):
                return ""
            data = encode(x.type, ev._getbits(x)) if x.bits else ev.read(x, t.size)
            return f.text(x.type, data, True)
        if isinstance(x.v, bytes):
            return f.text(x.type, x.v, True)
        return f.text(x.type, encode(x.type, x.v), True)

    def lvalue(self, text: str) -> LV:
        """The object an expression names (Var.ADDRESS, Var.END, Var.RANGE)."""
        x = Eval(self.scope, dry=True).ev(self._need(text))
        if not isinstance(x, LV) or x.space.local or x.bits:
            raise PracticeError(NO_ADDRESS)
        return x

    def sizeof(self, text: str) -> int:
        x = Eval(self.scope, dry=True).ev(self._need(text))
        if isinstance(x, SLit):
            raise not_found('"' + x.data.decode("latin-1") + '"')
        return x.type.size

    def exists(self, text: str) -> bool:
        try:
            Eval(self.scope, dry=True).ev(self._need(text))
            return True
        except UnsupportedError:
            raise
        except PracticeError:
            return False

    def declare(self, text: str, local_scope: dict | None):
        """Var.NEWGLOBAL / NEWLOCAL / NEW: `<type> \\name[=value]`."""
        args = c_args(text)
        k = next((i for i, a in enumerate(args) if a.startswith("\\")), -1)
        if k <= 0:
            raise PracticeError(f"syntax error: Var.NEW... <type> \\<name> expected, got {text.strip()!r}")
        if k + 1 < len(args):
            raise PracticeError("no more arguments expected")
        m = re.fullmatch(r"\\([A-Za-z_][A-Za-z0-9_]*)(?:=(.*))?", args[k], re.S)
        if not m:
            raise PracticeError(f"syntax error in {args[k]!r}")
        type_text = " ".join(args[:k])
        p = Parser(type_text, self.scope)
        t = p.type_name()
        if p.peek()[0] != "end":
            raise PracticeError(f"syntax error in type {type_text!r}")
        if strip(t).size == 0:
            raise PracticeError(f"type {type_text!r} has no size")
        name = m.group(1)
        (local_scope if local_scope is not None else self.scope.globals)[name] = LocalVar(name, t)
        if m.group(2):
            self.run(f"\\{name}={m.group(2)}")

    def _need(self, text: str):
        node = self.parse(text)
        if node is None:
            raise PracticeError("expression expected")
        return node
