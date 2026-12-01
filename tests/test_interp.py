"""Interpreter behaviour against the mock target that the TRACE32 golden files can't cover."""
import os
import sys

import pytest

from cmmrun.backends.mock import MockBackend
from cmmrun.interp.interpreter import Interpreter, ScriptFailure


def run(tmp_path, text: str, **kw):
    s = tmp_path / "s.cmm"
    s.write_text(text, encoding="utf-8")
    it = Interpreter(MockBackend(), cwd=str(tmp_path), timeout=kw.pop("timeout", 30), **kw)
    it.run(s)
    return it


def test_flash_create_erase_and_program(tmp_path):
    it = run(tmp_path, "SYStem.Up\n"
                       "FLASH.RESet\n"
                       "FLASH.Create 1. 0x08000000--0x08000FFF 0x400 TARGET Long\n"
                       "FLASH.Erase 0x08000000--0x0800000F\n"
                       "PRINT %Long Data.Long(P:0x08000000)\n"
                       "FLASH.Program ALL\n"
                       "Data.Set P:0x08000000 %Long 0x12345678\n"
                       "FLASH.Program OFF\n"
                       "PRINT %Long Data.Long(P:0x08000000)\n"
                       "ENDDO\n")
    b = it.backend
    assert b.flash_ranges == [(0x08000000, 0x08000FFF)]
    assert it.out_lines == ["0FFFFFFFF", "12345678"]
    ops = [e.op for e in b.events]
    assert ops.index("flash_begin") < ops.index("flash_end")


def test_flash_create_needs_a_range(tmp_path):
    with pytest.raises(ScriptFailure, match="address range"):
        run(tmp_path, "SYStem.Up\nFLASH.Create 1. TARGET\nENDDO\n")



def fails(tmp_path, text, match):
    with pytest.raises(ScriptFailure, match=match) as ei:
        run(tmp_path, text)
    return ei.value.exc


# Each of these used to end in a Python traceback.
@pytest.mark.parametrize("text,match", [
    ('OPEN #1 "no/such/dir/x.txt" /Write\nENDDO\n', "No such file"),
    ('APPEND "no/such/dir/x.txt" "x"\nENDDO\n', "No such file"),
    ('SYStem.Up\nData.SAVE.Binary "no/such/x.bin" 0x0--0xF\nENDDO\n', "No such file"),
    ("PRINT 1Fms\nENDDO\n", "hex constant"),               # TRACE32: PAR_109
    ("PRINT 1ms/0\nENDDO\n", "division by zero"),          # TRACE32: PAR_233
    ("GOSUB f\nENDDO\nf:\nGOSUB f\nRETURN\n", "stack overflow"),
    ("DO s.cmm\nENDDO\n", "stack overflow"),
    ("SYStem.Up\nData.Set 0x10--0x0 %Byte 1\nENDDO\n", "empty address range"),
])
def test_clean_script_errors(tmp_path, text, match):
    fails(tmp_path, text, match)


def test_host_file_errors_reach_on_error(tmp_path):
    it = run(tmp_path, 'ON ERROR CONTinue\nOPEN #1 "no/such/dir/x.txt" /Write\nPRINT "after"\nENDDO\n')
    assert it.out_lines == ["after"]


def test_repeat_count_error_reaches_on_error(tmp_path):
    it = run(tmp_path, 'ON ERROR CONTinue\nRePeaT "x" PRINT 1\nPRINT "after"\nENDDO\n')
    assert it.out_lines == ["after"]


# Behaviour checked in the TRACE32 simulator.
def test_numbers_are_signed_64_bit(tmp_path):
    it = run(tmp_path, '&n=-1\nIF &n<0\n  PRINT "neg"\nPRINT -1\nPRINT 0xFFFFFFFFFFFFFFFF+1\n'
                       'PRINT (0x7FFFFFFFFFFFFFFF+1)<0\nENDDO\n')
    assert it.out_lines == ["neg", "0FFFFFFFFFFFFFFFF", "0", "TRUE "]     # the trailing space is TRACE32's


def test_entry_macro_named_line_and_parameters_after_local(tmp_path):
    it = run(tmp_path, 'GOSUB f "x"\nGOSUB g "a b" c\nENDDO\n'
                       'f:\nLOCAL &a\nPARAMETERS &a\nPRINT "[&a]"\nRETURN\n'
                       'g:\nENTRY &line &x\nPRINT "[&line][&x]"\nRETURN\n')
    assert it.out_lines == ["[x]", '["a b"][c]']


def test_format_string_fill_is_a_byte(tmp_path):
    it = run(tmp_path, 'PRINT FORMAT.STRing("a",5,0x41)\nPRINT FORMAT.STRing("a",3,0x141)\nENDDO\n')
    assert it.out_lines == ["aAAAA", "aAA"]


def test_wait_honours_the_timeout(tmp_path):
    from cmmrun.interp.interpreter import Timeout
    with pytest.raises(ScriptFailure) as ei:
        run(tmp_path, "WAIT 100000.s\nENDDO\n", timeout=1)
    assert isinstance(ei.value.exc, Timeout)


def test_debugport_type(tmp_path):
    it = run(tmp_path, "SYStem.CONFIG.DEBUGPORTTYPE JTAG\nSYStem.JtagClock CTCK 10MHz\nENDDO\n")
    assert it.backend.options == {"interface": "jtag", "clock": "CTCK 10MHz"}
    fails(tmp_path, "SYStem.CONFIG.DEBUGPORTTYPE CJTAG\nENDDO\n", "only SWD and JTAG")


# ---- pre-flight (cmmrun run)
def _run_cli(tmp_path, text, capsys, *extra):
    from cmmrun.cli import main
    s = tmp_path / "m.cmm"
    s.write_text(text, encoding="utf-8")
    old = os.getcwd()
    os.chdir(tmp_path)          # files the script writes go to tmp_path, not the repo
    try:
        code = main(["run", str(s), *extra])
    finally:
        os.chdir(old)
    return code, capsys.readouterr().err


@pytest.mark.parametrize("text,kind", [
    ("SYStem.Up\nPRINT Data.Long(D:0x0)+my_var\nENDDO\n", "unsupported symbol"),
    ("SYStem.Up\nIF counter==1\n  PRINT 1\nENDDO\n", "unsupported symbol"),
    ('SYStem.Up\nData.LOAD.Elf "~~/demo/x.elf"\nENDDO\n', "unsupported path"),
    ('SYStem.Up\nPRINT Var.TYPEOF(x)\nENDDO\n', "unsupported function"),
])
def test_preflight_refuses_before_touching_the_target(tmp_path, capsys, text, kind):
    code, err = _run_cli(tmp_path, text, capsys)
    assert code == 5 and kind in err


def test_preflight_allows_names_inside_functions(tmp_path, capsys):
    code, err = _run_cli(tmp_path, 'IF TRUE()&&(1==1)\n  PRINT STRing.UPpeR("a") FORMAT.HEX(4,0x1F)\nENDDO\n',
                         capsys)
    assert code == 0, err


def test_preflight_follows_cd(tmp_path, capsys):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "callee.cmm").write_text("PRINT 1\nENDDO\n")
    code, err = _run_cli(tmp_path, 'CD sub\nDO callee.cmm\nENDDO\n', capsys)
    assert code == 0, err


def test_run_control(tmp_path):
    # tests/cmm/run.cmm exercises reset -> go-to-address -> wait-for-halt -> read.
    # The free simulator can't execute, so it is validated here on the mock backend.
    import pathlib
    src = (pathlib.Path(__file__).parent / "cmm" / "run.cmm").read_text(encoding="utf-8")
    it = run(tmp_path, src)
    assert it.out_lines == [
        "sp    :20010000",     # initial SP from vector[0]
        "pc    :8000400",      # reset handler from vector[1], thumb bit cleared
        "halted:TRUE ",
        "stop  :TRUE ",        # core halted after Go + WAIT
        "atpc  :8000450",      # stopped at the Go target address
        "r0    :2A",
    ]
    ops = [e.op for e in it.backend.events]
    assert ops.index("reset") < ops.index("go")      # reset before run


def test_preflight_allows_symbols_the_script_creates(tmp_path, capsys):
    code, err = _run_cli(tmp_path, "sYmbol.CREATE.Label buf 0x2000\nsYmbol.CREATE.Done\n"
                                   "PRINT buf+4 \" \" ADDRESS.OFFSET(buf)\nENDDO\n", capsys)
    assert code == 0, err
    code, err = _run_cli(tmp_path, "sYmbol.CREATE.Label buf 0x2000\nsYmbol.CREATE.Done\n"
                                   "PRINT other\nENDDO\n", capsys)
    assert code == 5 and "other" in err


def test_symbol_exist_without_pyelftools_is_unsupported(tmp_path):
    from cmmrun.interp import debuginfo
    it = Interpreter(MockBackend())
    it._set_debug(None, debuginfo.MISSING)     # an ELF was loaded but its symbols can't be read
    s = tmp_path / "m.cmm"
    s.write_text("PRINT sYmbol.EXIST(main)\nENDDO\n")
    with pytest.raises(ScriptFailure, match="pyelftools"):
        it.run(s)


def test_enter_reads_a_line_and_fails_at_end_of_input(tmp_path):
    import io
    s = tmp_path / "m.cmm"
    s.write_text('LOCAL &a &b\nloop:\nENTER &a &b\nPRINT "got:&a/&b"\nGOTO loop\n')
    it = Interpreter(MockBackend())
    it.stdin = io.StringIO('GPIOA "two words"\nRCC\n')
    with pytest.raises(ScriptFailure, match="ENTER: no input"):
        it.run(s)
    assert it.out_lines == ['got:GPIOA/"two words"', "got:RCC/"]


# The simulator rejects each of these (STDPAR_101 wrong result type, STDPAR_100 expression
# expected, cbf_nomorearg); they are script errors that ON ERROR can catch.
@pytest.mark.parametrize("line,match", [
    ('PRINTF "%s" 0x12', "wrong result type"),
    ('PRINTF "%d" "abc"', "wrong result type"),
    ('PRINTF "%c" "A"', "wrong result type"),
    ('PRINTF "%d %d" 1.', "expression expected"),
    ('PRINTF "%d" 1. 2.', "no more arguments"),
])
def test_printf_errors(tmp_path, line, match):
    from cmmrun.interp.values import PracticeError
    assert isinstance(fails(tmp_path, line + "\nENDDO\n", match), PracticeError)


@pytest.mark.skipif(sys.platform != "win32", reason="OS.VERSION() is only known for Windows hosts")
def test_os_version_on_windows(tmp_path):
    it = run(tmp_path, 'PRINT OS.VERSION(0) " " OS.VERSION(1) " " OS.VERSION(4)\nENDDO\n')
    from cmmrun.interp.values import Num, plain
    assert it.out_lines == [f"2 {plain(Num(sys.getwindowsversion().major))} 0"]    # 10 prints 0A


@pytest.mark.parametrize("line,match", [
    ("PER.Set.Field SD:0x100 0xFF00 0xAB", "only <address>"),         # TRACE32: silently nothing
    ("PER.Set.Field SD:0x100 %Long 0xFF00", "only <address>"),        # TRACE32: silently nothing
    ("PER.Set.Field SD:0x100 %Long 0xFF00 0xAB /Verify", "too many keywords"),
])
def test_per_set_field_refuses_forms_that_would_skip_the_write(tmp_path, line, match):
    it_text = "SYStem.Up\nData.Set SD:0x100 %Long 0x12345678\n" + line + "\nENDDO\n"
    fails(tmp_path, it_text, match)


# Simulator: QUIT ends the script and TRACE32 exits with the code (QUIT -> 0, QUIT 0x10 -> 16).
@pytest.mark.parametrize("body,code", [("QUIT", 0), ("QUIT 3", 3), ("QUIT 0x10", 16), ("&c=7\nQUIT &c", 7)])
def test_quit_sets_the_exit_code(tmp_path, capsys, body, code):
    got, err = _run_cli(tmp_path, f'PRINT "before"\n{body}\nPRINT "after"\n', capsys)
    assert got == code, err
    it = run(tmp_path, f'PRINT "before"\n{body}\nPRINT "after"\n')
    assert it.out_lines == ["before"] and it.quit_code == code


def test_store_gui_items_writes_a_restorable_script(tmp_path):
    it = run(tmp_path, 'STOre "saved.cmm" Win HISTory\nWinCLEAR\nDO "saved.cmm"\nPRINT "restored"\nENDDO\n')
    assert it.out_lines == ["restored"]
    text = (tmp_path / "saved.cmm").read_text()
    assert text.startswith("// cmmrun ") and "B::" in text and text.endswith("ENDDO\n")


def test_store_debugger_state_is_unsupported(tmp_path):
    from cmmrun.interp.values import UnsupportedError
    assert isinstance(fails(tmp_path, 'STOre "state.cmm" Win SYStem\nENDDO\n', "STOre SYStem"), UnsupportedError)
    assert not (tmp_path / "state.cmm").exists()


def test_preflight_refuses_store_of_debugger_state(tmp_path, capsys):
    code, err = _run_cli(tmp_path, 'STOre "st.cmm" Win\nENDDO\n', capsys)
    assert code == 0, err
    code, err = _run_cli(tmp_path, 'SYStem.Up\nSTOre "st.cmm" Win SYStem\nENDDO\n', capsys)
    assert code == 5 and "STOre SYStem" in err


def test_writeb_writes_raw_bytes(tmp_path):
    # Simulator: WRITEB #1 0x41 0x42 0x343 then "xy" 0x0A gives the bytes "ABCxy\n"
    run(tmp_path, 'OPEN #1 "w.bin" /Create\nWRITE #1 "t"\nWRITEB #1 0x41 0x42 0x343\n'
                  'WRITEB #1 "xy" 0x0A 0x96\nCLOSE #1\nENDDO\n')
    assert (tmp_path / "w.bin").read_bytes() == b"t\nABCxy\n\x96"


def test_system_config_keys(tmp_path):
    it = run(tmp_path, "SYStem.CONFIG DEBUGPORTTYPE JTAG\nSYStem.CONFIG CoreNumber 2.\nENDDO\n")
    assert it.backend.options["interface"] == "jtag"
    assert it.backend.options["config.CORENUMBER"] == "2."
    assert any("CoreNumber" in w for w in it.warnings)
    fails(tmp_path, "SYStem.CONFIG DEBUGPORTTYPE SWV\nENDDO\n", "only SWD and JTAG")


def test_system_mode_command(tmp_path):
    it = run(tmp_path, "SYStem.Mode Up\nPRINT SYStem.Mode()\nSYStem.Mode NoDebug\nPRINT SYStem.Up()\nENDDO\n")
    assert it.out_lines == ["0B", "FALSE"]
    fails(tmp_path, "SYStem.Mode StandBy\nENDDO\n", "only Up, Attach")


def test_store_register_round_trip(tmp_path):
    # Simulator format: one "Register.Set <reg> 0x<HEX>" per core register, R0..R14 PC XPSR MSP
    # PSP CONTROL FAULTMASK BASEPRI PRIMASK; DO of the file restores them.
    it = run(tmp_path, 'SYStem.Up\nRegister.Set R0 0xABCDEF12\nRegister.Set PC 0x2000\n'
                       'STOre "regs.cmm" Register\nRegister.Set R0 0\nDO "regs.cmm"\n'
                       'PRINT Register(R0)\nENDDO\n')
    assert it.out_lines == ["0ABCDEF12"]
    lines = (tmp_path / "regs.cmm").read_text().splitlines()
    regs = [ln.split()[1] for ln in lines if ln.startswith("Register.Set")]
    assert regs == Interpreter.STORE_REGS
    assert "Register.Set R0 0xABCDEF12" in lines and "Register.Set PC 0x2000" in lines
    assert lines[2] == "B::" and lines[-1] == "ENDDO"


def test_store_register_while_down_writes_no_registers(tmp_path):
    run(tmp_path, 'STOre "regs.cmm" Win Register\nENDDO\n')
    assert "Register.Set" not in (tmp_path / "regs.cmm").read_text()


def test_host_commands(tmp_path):
    import sys
    py = f'"{sys.executable}" -c'
    it = run(tmp_path, f'OS.Area {py} "open(\'a.txt\',\'w\').write(\'x\')"\n'
                       'PRINT OS.FILE("a.txt")\n'
                       'OS.Area no_such_program_xyz\nOS.Window exit 3\nENDDO\n')
    assert it.out_lines == ["TRUE "]          # waited for; failures are not script errors
    it = run(tmp_path, f'OS.Area {py} "open(\'b.txt\',\'w\')"\nENDDO\n', )
    assert (tmp_path / "b.txt").exists()


def test_host_commands_off(tmp_path):
    s = tmp_path / "s.cmm"
    s.write_text('OS.Area echo x > c.txt\nENDDO\n', encoding="utf-8")
    it = Interpreter(MockBackend(), cwd=str(tmp_path), timeout=30)
    it.host_commands = False
    it.run(s)
    assert not (tmp_path / "c.txt").exists() and "not run" in it.warnings[0]


def test_dry_run_does_not_run_host_commands(tmp_path, capsys):
    code, err = _run_cli(tmp_path, 'OS.Area echo x > d.txt\nENDDO\n', capsys, "--dry-run")
    assert code == 0 and "not run" in err
    assert not (tmp_path / "d.txt").exists()


def test_clock_os_and_path_functions(tmp_path):
    import pathlib
    import re
    it = run(tmp_path, 'PRINT CLOCK.DATE()\nPRINT CLOCK.TIME()\nPRINT OS.FILE.ABSPATH("a\\..\\b.cmm")\n'
                       'PRINT OS.FILE.ABSPATH(".")\nAREA.Create myarea\nPRINT AREA.EXIST(myarea)\nENDDO\n')
    date, clock, absb, absdot, area = it.out_lines
    assert re.fullmatch(r"\d{1,2}\. [A-Z][a-z]{2} \d{4}", date)
    assert re.fullmatch(r"\d\d:\d\d:\d\d", clock)
    assert pathlib.Path(absb) == tmp_path / "b.cmm" and pathlib.Path(absdot) == tmp_path
    assert area == "TRUE "


def test_symbol_delete_needs_a_finished_symbol(tmp_path):
    # Simulator: deleting a name not yet made by sYmbol.CREATE.Done is "symbol not found".
    fails(tmp_path, "sYmbol.CREATE.Label x 0x10\nsYmbol.Delete x\nENDDO\n", "symbol not found")


def test_var_view_warns(tmp_path):
    it = run(tmp_path, "Var some_global\nVar.View other\nVar a\nENDDO\n")
    assert len(it.warnings) == 2 and "shows nothing" in it.warnings[0]


# ---- Var: C expressions and debug symbols (values are in the hll_* golden fixtures)
import pathlib as _pl

from cmmrun.interp import debuginfo as _dbg

ELF = (_pl.Path(__file__).parent / "elf" / "vars.elf").as_posix()
needs_elf = pytest.mark.skipif(not _dbg.HAVE_ELFTOOLS, reason="needs pyelftools")
UP = f'SYStem.CPU CortexM4\nSYStem.Up\nData.LOAD.Elf "{ELF}"\n'


@needs_elf
@pytest.mark.parametrize("body,match", [
    ("PRINT Var.VALUE(nosuch)\n", "symbol not found"),
    ("PRINT Var.VALUE(g_small.zz)\n", "no field zz in structure"),
    ("Var.Assign g_small=g_n1\n", "illegal cast to struct"),
    ("PRINT Var.VALUE(&1)\n", "no address"),
    ("Var.NEWGLOBAL int[3] \\a\nPRINT Var.VALUE(\\a[3])\n", "out of range"),
    ("PRINT Var.VALUE(g_n1+1)\n", "non numeric"),
    ("Var.Assign \\x=1 \\y=2\n", "no more arguments"),
    ("Var.NEWGLOBAL int \\x\nVar.Assign \\x=\\x * 3\n", "no more arguments"),
    ("Var.NEWGLOBAL int \\x\nVar.Assign \\x += 3\n", "no more arguments"),
    ("Var.NEWGLOBAL int \\x = 2 + 3\n", "no more arguments"),
    ("Var.NEWGLOBAL int \\x\nVar.IF \\x == 0\n  PRINT 1\n", "no more arguments"),
    ("Var.NEWGLOBAL int \\x\nVar.WHILE \\x < 1\n  Var.Assign \\x++\n", "no more arguments"),
    ("Var.NEWGLOBAL int \\x\nVar.IF \\x==0 PRINT 1\n", "no more arguments"),
    ("PRINT Var.STRing(0x10.)\n", "syntax error"),
    ("SYStem.Down\nPRINT Var.VALUE(g_int)\n", "target system down"),
    ("Var.Assign g_int=\"text\"\n", "char array"),       # the simulator skips the write silently
])
def test_var_errors(tmp_path, body, match):
    fails(tmp_path, UP + body + "ENDDO\n", match)


def test_var_without_debug_symbols(tmp_path):
    # Simulator: with no ELF a target name is "symbol not found"; \variables still work.
    it = run(tmp_path, "Var.NEWGLOBAL int \\x=5\nPRINT Var.VALUE(\\x*2) \" \" Var.EXIST(g_int)\nENDDO\n")
    assert it.out_lines == ["0A FALSE"]
    fails(tmp_path, "PRINT Var.VALUE(g_int)\nENDDO\n", "symbol not found")


@needs_elf
def test_load_elf_options(tmp_path):
    # /NoCODE needs no target; /NosYmbol loads code only; sYmbol.RESet drops the symbols.
    it = run(tmp_path, f'Data.LOAD.Elf "{ELF}" /NoCODE\nPRINT sYmbol.EXIST(g_int)\n'
                       f'sYmbol.RESet\nPRINT sYmbol.EXIST(g_int)\n'
                       f'SYStem.Up\nData.LOAD.Elf "{ELF}" /NosYmbol\n'
                       f'PRINT sYmbol.EXIST(g_int) " " Data.Long(D:0x20000048)\nENDDO\n')
    assert it.out_lines == ["TRUE ", "FALSE", "FALSE 0FFFFFFFB"]
    fails(tmp_path, f'Data.LOAD.Elf "{ELF}"\nENDDO\n', "down|SYStem.Up|target")


def test_var_with_unreadable_debug_info_is_unsupported(tmp_path):
    it = Interpreter(MockBackend())
    it._set_debug(None, _dbg.MISSING)          # an ELF was loaded, pyelftools is missing
    s = tmp_path / "m.cmm"
    s.write_text("PRINT Var.VALUE(g_int)\nENDDO\n")
    with pytest.raises(ScriptFailure, match="pyelftools"):
        it.run(s)


@needs_elf
def test_preflight_accepts_symbols_when_an_elf_is_loaded(tmp_path, capsys):
    code, err = _run_cli(tmp_path, UP + "PRINT Data.Long(g_int) \" \" Var.VALUE(g_arr[1])\nENDDO\n", capsys)
    assert code == 0, err
    code, err = _run_cli(tmp_path, f'SYStem.Up\nData.LOAD.Elf "{ELF}" /NosYmbol\n'
                                   "PRINT Data.Long(g_int)\nENDDO\n", capsys)
    assert code == 5 and "g_int" in err


def test_os_hidden_waits(tmp_path):
    py = f'"{sys.executable}" -c'
    it = run(tmp_path, f'OS.Hidden {py} "import time; time.sleep(0.3); open(\'h.txt\',\'w\')"\n'
                       'PRINT OS.FILE("h.txt")\nOS.Hidden\nENDDO\n')
    assert it.out_lines == ["TRUE "]          # simulator: waits; a bare OS.Hidden is no error


@pytest.mark.parametrize("text,match", [
    ("RADIX.Decimal\nPRINT 1F\nENDDO\n", "locked in current radix mode"),
    ("RADIX.Decimal\nPRINT 1e3\nENDDO\n", "locked in current radix mode"),
    ("PRINT EOF(1)\nENDDO\n", "no actual parameter expected"),
    ("PRINT FORMAT.FLOAT(8.,2.,10.)\nENDDO\n", "expected FLOAT"),
    ("PRINT FORMAT.FLOAT(8.,2.)\nENDDO\n", "more parameter required"),
    ("PRINT sYmbol.FUNCTION(0x0)\nENDDO\n", "expected ADDRESS"),
    ('SYStem.Up\nData.LOAD.PureHex "x.hex"\nENDDO\n', "expression expected"),
    ('SYStem.Up\nData.LOAD.PureHex "nosuch.hex" 0x0\nENDDO\n', "file not found"),
    ("SYStem.Up\nPER.Set.simple D:0x100 %Long\nENDDO\n", "no value"),    # TRACE32: silently nothing
])
def test_quick_win_errors(tmp_path, text, match):
    (tmp_path / "x.hex").write_text("01\n")
    fails(tmp_path, text, match)


def test_purehex_bad_character(tmp_path):
    (tmp_path / "p.hex").write_bytes(b"01 02 0x03\n")
    fails(tmp_path, 'SYStem.Up\nData.LOAD.PureHex "p.hex" D:0x100\nENDDO\n', r"character \(78 H\), offset 7\.")


def test_format_float_huge_is_unsupported(tmp_path):
    from cmmrun.interp.values import UnsupportedError
    assert isinstance(fails(tmp_path, "PRINT FORMAT.FLOAT(12.,4.,1.0e10)\nENDDO\n", "exponent"), UnsupportedError)


def test_radix_is_global(tmp_path):
    # simulator: RADIX.Decimal in a called script stays in force for the caller
    (tmp_path / "dec.cmm").write_text("RADIX.Decimal\nENDDO\n")
    it = run(tmp_path, "PRINT 9+1\nDO dec.cmm\nPRINT 9+1\nSETUP.RADIX Hex\nPRINT 9+1\nENDDO\n")
    assert it.out_lines == ["0A", "10", "0A"]


def test_read_with_macro_channel(tmp_path):
    (tmp_path / "t.txt").write_text("a\nb\n")
    it = run(tmp_path, '&ch=1\nOPEN #&ch "t.txt" /Read\nREAD #&ch %LINE &l\nREAD #&ch %LINE &l\n'
                       'PRINT "&l"\nENDDO\n')
    assert it.out_lines == ["b"]
