# PRACTICE semantics notes (for the parser and interpreter)

Facts here are **checked in the TRACE32 Arm instruction-set simulator**. The scripts and
their recorded output are in `tests/cmm/`. Use `tools/t32sim.py` to check anything new.
Items marked *(manual)* come from the public PRACTICE manuals and have not been run yet.

## Lexical
- Labels: column 1, end with `:`, case sensitive. A command may follow on the same line.
- Comments: `;` or `//`. A trailing `\` continues the line.
- An optional device prefix, e.g. `B::`, can come before a command.
- Strings: `"..."`, with `""` for a quote inside. Characters: `'A'` (a number, 0x41).

## Numbers and operators
- **Hex by default**: `1F` and `1e3` are hex. `10.` is decimal. `1.5` and `10.0` are floats. `0x` is hex, `0y` is binary.
- A result is decimal if either operand is decimal, otherwise hex (`10.+0x5` gives `15`, decimal).
- Integers are signed 64 bit and wrap: `0x7FFFFFFF+1` gives `80000000`; `~0` and `-1` print as `0FFFFFFFFFFFFFFFF` in hex; `&n=-1` then `&n<0` is TRUE; `0xFFFFFFFFFFFFFFFF+1` gives `0`; `(0x7FFFFFFFFFFFFFFF+1)<0` is TRUE.
- Integer `/` truncates; `%` is modulo. Precedence is as in C (`1+2*3` = 7).
- Ranges: `0x10++0x4` prints `10--14`; `0x10--0x20` prints `10--20`.
- Floats may have an exponent after the point: `1.0e-5`, `1.5e300`. Without the point, `1e10` is hex.
- `RADIX.Decimal` makes a bare literal decimal: `9+1` prints `10`, `0x10+1` prints `17` (the `1` is decimal), `1F` and `1e3` are errors (`PAR_385 oldfashioned operator and operand locked in current radix mode`). Values still print by their own radix (`Data.Long()` stays hex). The setting is global: a called script's `RADIX.Decimal` stays in force for the caller. `RADIX.Hex` (or `SETUP.RADIX Hex`) goes back; a bare `RADIX` changes nothing. `RADIX()` is 16, or 10 in decimal mode.
- Times: `500.ms` stored in a macro is `0.5000000000s`. The number before a time unit is decimal even without a dot (`10ms` is 0.010 s); `1Fms` is an error (`PAR_109 unexpected character in hex constant`). `1ms/0` is `division by zero`.

## How values print
| Value | PRINT | ECHO | stored in a macro by `&m=` |
|---|---|---|---|
| hex 0x1F | `1F` | `0x1F` | `0x1F` |
| hex 0xAB | `0AB` (leading 0 before a letter) | `0xAB` | `0xAB` |
| hex 0xA | `0A` | `0xA` | `0x0A` (only a single letter digit is padded) |
| decimal 10. | `10` | `10.` | `10.` |
| binary 0y101 | `00000101` (padded to 8 bits) | | |
| float | `1.5`, `5.0`, `33.3333333333333333` (18 digits) | | `1.5` |
| bool | `TRUE ` (trailing space) / `FALSE` | `TRUE()` | `TRUE()` |
| string "a b" | `a b` | `a b` | `a b` (no quotes) |

- Several PRINT arguments are joined with no separator: `PRINT "x" 5 "y"` gives `x5y`.
- A format (`%Decimal`, `%Hex`, `%BINary`) applies to all the values after it.

## Macros
- Plain text replacement before the line runs: in arguments, in strings, in the command name (`&cmd "x"`) and in a sub-command (`STRing.&sub("q")`). `&(a)z` is the bracketed form.
- **Inside a string, the macro text is inserted as characters.** Its own quotes do not end the string: with `&x` = `"arg1"`, `PRINT "s:&x"` prints `s:"arg1"`.
- An undefined macro stays as literal text (`[&undef]` prints `[&undef]`). A declared, empty macro becomes nothing.
- `&q="1+2"` stores `1+2`, so `PRINT &q` prints `3`. `&h="0x10"` then `&h+1` gives `11`.

### Scopes
- A block `( ... )` is a scope for LOCAL and PRIVATE. Both disappear at the end of the block.
- LOCAL is visible in nested blocks, GOSUB subroutines and DO'd scripts.
- PRIVATE is visible in nested blocks only. It is not visible in a GOSUB subroutine.
- GLOBAL is visible everywhere.
- Assigning to a macro nobody declared creates it at the current *call level* (the script or the GOSUB), not in the block. So a macro first assigned inside an IF block is still there after the block, but one first assigned in a subroutine or a DO'd script is gone after it returns.

### Arguments and return values
- ENTRY gets each argument as raw text, quotes kept: `"hello world"`, `0x20`, `abc`.
- PARAMETERS removes the quotes. A missing argument is empty.
- RETURN and ENDDO values are raw text with macros replaced but not evaluated (`RETURN &v+1 "two"` gives `7+1` and `"two"`). The caller picks them up with ENTRY or RETURNVALUES after the GOSUB or DO.
- RETURNVALUES accepts only string literals ("Only string literals allowed here") and removes the quotes. It updates a macro the caller can see.
- ENTRY also updates a visible macro, otherwise it creates one at the call level.
- RETURN in a script started with DO (outside any GOSUB) is an error: `#pra_stackun: PRACTICE stack underflow`.

## Control flow
- `IF c` / `ELSE` / `ELSE IF c`, each with a one-statement body or a block.
- `WHILE c` with a body. `RePeaT n` with a body, or inline: `RePeaT 3. PRINT "x"`.
- `RePeaT` + body + `WHILE c` (no count) is a do-while loop.
- GOSUB to a label (with arguments), GOTO a label, DO a script with arguments.
- `ENTRY &line &x` with arguments `"a b" c` gives `&line` = `"a b"` (the quotes are kept): `&line` is a macro, only `%LINE` takes the whole line.
- `LOCAL &a` then `PARAMETERS &a` fills the local `&a` (prints `[x]` for argument `x`).
- *(cmmrun)* Nesting of DO and GOSUB is limited to 100 levels (`PRACTICE stack overflow`). Host file errors (OPEN, APPEND, Data.SAVE) are script errors that `ON ERROR` catches.
- `ON ERROR GOTO label` catches an unknown command. The message looks like `##cbf_invcomm: unknown command`.
- END ends all scripts. ENDDO returns to the caller. STOP pauses (cmmrun ends with a warning).
- *(manual)* `JUMPTO` clears the stack. ON events other than ERROR (`STOP`, `TIME`, `ALWAYS`, `CMD`) are not supported by cmmrun.

## Functions (checked)
- `STRing.LENgth` returns a decimal number. `STRing.MID("abcdef",1,2)` = `bc`. `STRing.SCAN("abcdef","cd",0)` = `2`.
- `STRing.CUT("abcdef",2)` = `cdef`; with `-2` it is `abcd`. `STRing.CHAR("abc",1)` = `62` (hex).
- `STRing.SPLIT("a,b,c",",",1)` = `b`. `STRing.FIND("abcdef","dx")` is TRUE if any of the characters is found.
- `STRing.SCANAndExtract(s,key,default)`: the key must start a whitespace-separated word, and the result is the rest of that word (`"a=1 b=2"`, `"b="` gives `2`; `"a=1,b=2"`, `"b="` gives the default).
- `FORMAT.STRing("a",5,0x41)` = `aAAAA`: a number as the fill is a character code, taken as a byte.
- `FORMAT.HEX(4,0x1F)` = `001F`. `FORMAT.Decimal(5,42.)` = `   42`. `FORMAT.BINary(8,5)` = `00000101`.
- `CONVert.HEXTOINT` takes a **number**, not a string, and makes it decimal (`0x1F` gives `31`). `CONVert.INTTOHEX(31.)` gives hex `1F`. Neither is a command.
- `OS.FILE(path)` is a bool. `OS.PPD()` is the directory of the running script.
- `EOF()` takes no argument. It is FALSE until a `READ` finds no line left (that READ gives ""), then TRUE until the next READ on any channel; opening another file does not reset it.
- `FORMAT.FLOAT(w,p,x)`: `x` must be a float (`10.` is `PAR_273 expected FLOAT`). Right-aligned in `w` with `p` decimals; decimals are dropped until it fits (`(5.,3.,123.456)` = `123.5`), and when even `3.` is too wide a sign column stays (`(1.,2.,3.14159)` = ` 3.`, `(2.,2.,-1.5)` = `-2.`). `p` of 0 or less gives the plain float (`2.5`). From 1e10 an exponent form appears (`10.0e+9`), which cmmrun does not reproduce.
- `Data.Long.BigEndian(D:a)` / `.LittleEndian` (also `.BE` / `.LE`, and for Word, Short, Quad; not Byte) read in a fixed byte order. The address must carry an access class.
- `sYmbol.FUNCTION(addr)` = `\\vars\vars\main` (program, module = source file, function) for any address inside the function; "" for a variable or no function; a plain number is `expected ADDRESS`.
- `Var.PRINT g_int " " g_u8` prints `-5 200`: C values and quoted text joined. A char array lists its elements (`(104, 101, ...)`), unlike `Var.STRing()`; `%Hex` gives `0xFFFFFFFB`; a bare `Var.PRINT` prints an empty line.
- `Data.LOAD.PureHex file addr`: hex digit pairs, whitespace ignored; the address is required; a range cuts the load short; any other character is `character (78 H), offset 2.`.
- `OS.Hidden cmd` waits for the command, like `OS.Area`.

## Target (in the simulator, after `SYStem.CPU CortexM4` and `SYStem.Up`)
- `Data.Set SD:0x1000 %Long 0x12345678`, then `Data.Long` = `12345678`, `Data.Byte(SD:0x1000)` = `78`, `Data.Word(SD:0x1002)` = `1234` (little endian).
- `Data.Set SD:0x1004 %Byte 0x1 0x2 0x3` writes three bytes.
- `%LE` / `%BE` choose the byte order for one Data.Set.
- `Register.Set PC 0x400`, then `Register(PC)` = `400`. `STATE.RUN()` is FALSE while halted.
- Expressions work inside addresses: `Data.Long(SD:&addr+4)`.

## Var: C expressions on debug symbols (after `Data.LOAD.Elf`)
Checked with `tests/elf/vars.elf` (Cortex-M4, GCC, DWARF 4 and 5); see `tests/cmm/hll_*.cmm`.
- **Arguments.** Spaces split arguments, outside parentheses and strings. A word starting with `=` joins the word before it, and a lone `=` also joins the word after it: `Var.Assign \x = \x*3` and `\x =3` are one argument, but `\x=\x * 3`, `\x= 3`, `\x += 3` and `\x = 3 + 4` are "no more arguments expected". Inside a function's parentheses anything goes: `Var.VALUE(\x * 3)`. `Var.Assign \i=1 \j=2` is an error. An empty `Var.Assign` does nothing.
- **Var.IF / Var.WHILE** take one argument, by the same rule, and have no inline body (`Var.IF c PRINT x` is an error; `Var.IF c (` is a block-nesting error). The body is on the next line, or in a `( )` block. `ELSE`, `ELSE IF <practice>` and `ELSE Var.IF <c>` chain as with IF.
- **Literals.** C rules, except that `10.` is the decimal integer 10 (as in PRACTICE), `1.e3`, `1e3` and `.5` are floats, and `0x10.` is a syntax error. Plain `char` is unsigned; `long` is 32 bits.
- **Var.VALUE** prints integers in hex, sign-extended to 64 bits when the C type is signed (`-5` prints `0FFFFFFFFFFFFFFFB`). Floats are truncated toward zero. An array or function gives its address.
- **Var.STRing** prints C values: decimal integers, `TRUE`/`FALSE` for `_Bool`, enum names, `0x...` for pointers, string contents for char arrays, `(a = 1, b = 2)` for structs and `(10, 20)` for arrays. Doubles have 17 significant digits and floats 8, with exponents in multiples of 3 (`10.0e+6`, `100.0e-6`) outside about 1e-3 to 1e7.
- **Var.ADDRESS / END / RANGE** print `D:0x...`. **Var.SIZEOF** is hex. **Var.EXIST** is FALSE for anything that does not evaluate, including a missing struct member.
- **Bare symbols** in PRACTICE expressions are addresses: a variable is `D:`, a function `P:` (Thumb bit cleared). Static file-scope symbols work too. `sYmbol.SIZEOF(main)` is the symbol-table size; `sYmbol.END` is `BEGIN + size - 1`.
- **Errors**, as TRACE32 words them: `symbol not found` (also for any target name when no ELF is loaded), `no field zz in structure`, `illegal cast to struct`, `array index out of range` (for `\` variables only; target arrays are not bounds-checked), `expression has no address`, `target system down` (reading target variables after `SYStem.Down`; `\` variables still work).
- **`\` variables.** `Var.NEWGLOBAL <type> \name[=value]` takes any C type, including `int[3]` and `char[2][8]`, and starts at zero. Declaring again resets the value and may change the type. `Var.NEWLOCAL` is like LOCAL: subroutines see it, a subroutine's own NEWLOCAL shadows it, and it is gone after RETURN. `Var.NEW` is the same as NEWGLOBAL.
- **`Data.LOAD.Elf` options.** `/NoCODE` loads symbols only, and works with the target down. `/NosYmbol` loads code only (afterwards `sYmbol.EXIST` is FALSE). `/NoClear` adds symbols to the ones already loaded. `sYmbol.RESet` drops them.
- `Var.View <name>` with an unknown name is silent (cmmrun shows nothing, with a warning).
- *(cmmrun)* `Var.Assign g_int="text"`: the simulator silently skips this write. cmmrun stops with an error instead, because a skipped write on hardware is worse.

## Paths
- `~~~~` is the directory of the running script. `~~` is the TRACE32 system directory (cmmrun refuses it). `~~~` is the temp directory.
- A script path without an extension gets `.cmm`. Relative paths are tried against the working directory, then against the calling script's directory.
