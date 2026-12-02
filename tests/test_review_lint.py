"""Tests for the deterministic house-rule checks in skills/review/lint.py."""

import importlib.util
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("lint", os.path.join(ROOT, "skills", "review", "lint.py"))
lint = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lint)


def rules(found):
    return [(f["rule"], f["line"]) for f in found]


class TrailingComma(unittest.TestCase):
    """The last element of a multi-line enum or initializer needs a comma."""

    ENUM = "enum mode {\n    MODE_A,\n    MODE_B\n};\n"

    def setUp(self):
        self.default = lint.MULTILINE_LISTS
        lint.MULTILINE_LISTS = True  # these tests cover the optional multi-line check

    def tearDown(self):
        lint.MULTILINE_LISTS = self.default

    def test_enum(self):
        self.assertEqual(rules(lint.check_trailing_comma("a.h", self.ENUM, {3})), [("trailing-comma", 3)])

    def test_untouched_block_is_legacy(self):
        self.assertEqual(lint.check_trailing_comma("a.h", self.ENUM, {9}), [])

    def test_with_comma_and_comment(self):
        text = "enum mode {\n    MODE_A,\n    MODE_B,   // last\n};\n"
        self.assertEqual(lint.check_trailing_comma("a.h", text, {3}), [])

    def test_initializer_and_single_line(self):
        text = "static const int t[] = {\n    1,\n    2\n};\nint u[] = { 1, 2 };\n"
        self.assertEqual(rules(lint.check_trailing_comma("a.c", text, {3, 5})), [("trailing-comma", 3)])

    def test_nested_initializer(self):
        text = "struct p ps[] = {\n    { 1, 2 },\n    { 3, 4 }\n};\n"
        self.assertEqual(rules(lint.check_trailing_comma("a.c", text, {3})), [("trailing-comma", 3)])

    def test_enum_packed_on_one_line(self):
        text = "x;\nenum RtxStatus { RTX_OFF = 0, RTX_RX, RTX_TX };\nenum One { A };\nenum Ok { A, B, };\n"
        self.assertEqual(rules(lint.check_trailing_comma("a.h", text, {2, 3, 4})), [("trailing-comma", 2)])

    def test_new_content_ignores_moved_and_reindented_lines(self):
        base = "typedef struct\n{\nint a;\n"
        self.assertEqual(lint.new_content(["  typedef struct {", "int b;"], {1, 2}, base), {2})

    def test_new_content_ignores_lines_moved_from_another_file(self):
        moved = "static const int t[] = { 1, 2 };"
        self.assertEqual(lint.new_content(["static const int t[] = { 1, 2 };", "int c;"], {1, 2}, "", moved), {2})

    def test_new_content_ignores_rewrapped_statements(self):
        base = 'static const char *sym[] =\n{\n    " 0", ",.?1",\n    "abc2"\n};\n'
        self.assertEqual(lint.new_content(['static const char *sym[] = { " 0", ",.?1",', "int x;"], {1, 2}, base), {2})

    def test_multiline_lists_are_off_by_default(self):
        self.assertFalse(self.default)
        lint.MULTILINE_LISTS = False
        self.assertEqual(lint.check_trailing_comma("a.h", self.ENUM, {3}), [])

    def test_function_bodies_are_not_lists(self):
        text = "int f(void)\n{\n    return 1\n}\n"
        self.assertEqual(lint.check_trailing_comma("a.c", text, {3}), [])


class Lines(unittest.TestCase):
    """Single-line rules."""

    def check(self, path, *lines):
        return rules(lint.check_lines(path, list(lines), set(range(1, len(lines) + 1))))

    def test_typedef(self):
        self.assertEqual(self.check("a.h", "typedef struct {", "typedef int foo_t;"), [("typedef", 1)])

    def test_array_size(self):
        found = lint.check_lines("a.c", ["for(i = 0; i < sizeof(tbl) / sizeof(tbl[0]); i++)"], {1})
        self.assertEqual(found[0]["suggestion"], "for(i = 0; i < ARRAY_SIZE(tbl); i++)")

    def test_std_string_only_in_cpp(self):
        self.assertEqual(self.check("a.cpp", "std::string s;"), [("std-string", 1)])
        self.assertEqual(self.check("a.c", "std::string s;"), [])

    def test_static_constexpr(self):
        self.assertEqual(self.check("a.hpp", "    static const uint8_t TABLE[] = {"), [("static-constexpr", 1)])
        self.assertEqual(self.check("a.hpp", "    static constexpr uint8_t N = 4;"), [])

    def test_pointer_to_const_is_not_a_constant(self):
        self.assertEqual(self.check("a.cpp", "static const rtxStatus_t *config;"), [])
        self.assertEqual(self.check("a.cpp", 'static const char charMap[] = " AB";'), [("static-constexpr", 1)])

    def test_module_prefix_once_per_function(self):
        self.assertEqual(self.check("ui_menu.c", "color_t getColorFromLevel(uint16_t Level);"), [])
        self.assertEqual(self.check("ui.h", "color_t getColorFromLevel(uint16_t Level);"), [("module-prefix", 1)])

    def test_module_prefix_skips_existing_interfaces(self):
        found = lint.check_lines("delays.c", ["void delayUs(unsigned int us)"], {1}, existing={"delayUs"})
        self.assertEqual(found, [])

    def test_module_prefix(self):
        self.assertEqual(self.check("input.c", "bool handleKnobEvents(uint8_t k)"), [("module-prefix", 1)])
        self.assertEqual(self.check("input.c", "bool input_handleKnob(uint8_t k)", "static bool helper(void)",
                                    "int main(void)", "    foo(bar);", "void DMA2_IRQHandler(void)"), [])


class FileLocal(unittest.TestCase):
    """A new C function no header declares should be static."""

    def test_undeclared_function(self):
        lines = ["bool scanKeys(uint8_t k)", "{", "static int helper(void)", "void input_init(void)", "int main(void)"]
        found = lint.check_file_local("input.c", lines, {1, 3, 4, 5}, {"input_init"})
        self.assertEqual(rules(found), [("file-local", 1)])
        self.assertEqual(found[0]["suggestion"], "static bool scanKeys(uint8_t k)")

    def test_file_scope_variable(self):
        lines = ["bool pressAllowed;", "static int ok;", "uint8_t buf[16] = { 0 };", "    int local;",
                 "extern int x;", "int shared;"]
        found = lint.check_file_local("input.c", lines, set(range(1, 7)), {"shared"})
        self.assertEqual(rules(found), [("file-local", 1), ("file-local", 3)])

    def test_extern_in_another_c_file_counts(self):
        lines = ["int _ui_getSpectrumValueName(char *buf)"]
        found = lint.check_file_local("ui_menu.c", lines, {1}, set(),
                                      used_elsewhere=lambda name: name == "_ui_getSpectrumValueName")
        self.assertEqual(found, [])

    def test_only_c_files(self):
        self.assertEqual(lint.check_file_local("a.cpp", ["void f(void)"], {1}, set()), [])


class AppendOnly(unittest.TestCase):
    """Positional lists only grow at the end."""

    LINES = ["struct t {", "    const char *a;", "    const char *new;", "    const char *b;", "};"]

    def test_inserted_in_the_middle(self):
        self.assertEqual(rules(lint.check_append_only("x.h", self.LINES, {3})), [("append-only", 3)])

    def test_appended_at_the_end(self):
        lines = ["struct t {", "    const char *a;", "    const char *b;", "    const char *new;", "};"]
        self.assertEqual(lint.check_append_only("x.h", lines, {4}), [])

    def test_comment_lines_are_not_entries(self):
        lines = ["/*", " * OpenRTX is distributed in the hope that it will be useful,", " */", "struct t {",
                 "    int a;", "};"]
        self.assertEqual(lint.check_append_only("x.h", lines, {2}), [])

    def test_file_level_lines_are_not_entries(self):
        lines = ["int settings_load(struct settings_storage *s);", "", "int settings_save(void);"]
        self.assertEqual(lint.check_append_only("x.h", lines, {1}), [])

    def test_extern_c_block_is_file_level(self):
        lines = ['extern "C" {', "int settings_load(struct settings_storage *s);", "", "int settings_save(void);", "}"]
        self.assertEqual(lint.check_append_only("x.h", lines, {2}), [])

    def test_path_filter(self):
        self.assertTrue(lint.APPEND_ONLY.match("openrtx/include/ui/SpanishStrings.h"))
        self.assertTrue(lint.APPEND_ONLY.match("openrtx/include/core/voicePrompts.h"))
        self.assertFalse(lint.APPEND_ONLY.match("openrtx/include/core/state.h"))


class MoreRules(unittest.TestCase):
    """Layering, unused code, docs and readability rules."""

    def all_added(self, lines):
        return set(range(1, len(lines) + 1))

    def test_layering(self):
        lines = ["void f()", "{", "    radio_setOpmode(OPMODE_FM);", "    display_init();", "}"]
        self.assertEqual(rules(lint.check_calls("openrtx/src/ui/default/ui.c", lines, {3, 4})),
                         [("layering", 3), ("layering", 4)])
        self.assertEqual(lint.check_calls("openrtx/src/rtx/rtx.cpp", lines, {3}), [])
        mutex = ["    pthread_mutex_lock(&state_mutex);"]
        self.assertEqual(rules(lint.check_calls("openrtx/src/rtx/OpMode_M17.cpp", mutex, {1})), [("layering", 1)])
        self.assertEqual(lint.check_calls("openrtx/src/ui/default/ui.c", mutex, {1}), [])

    def test_unused(self):
        lines = ["struct rtxStatus {", "    uint8_t used;", "    uint8_t spare;", "};", "#define MAX_X 4"]
        refs = {"used": 3, "spare": 1, "MAX_X": 1}.get
        found = lint.check_unused("openrtx/include/rtx/rtx.h", lines, {2, 3, 5}, refs)
        self.assertEqual(rules(found), [("unused", 3), ("unused", 5)])
        self.assertEqual(lint.check_unused("platform/mcu/regs.h", lines, {5}, refs), [])

    def test_doxygen(self):
        lines = ["/**", " * Documented.", " */", "void input_a(void);", "", "void input_b(void);"]
        self.assertEqual(rules(lint.check_doxygen("openrtx/include/core/input.h", lines, {4, 6})), [("doxygen", 6)])

    def test_doxygen_cpp_declarations_not_calls(self):
        lines = ["class S {", "public:", "    S()", "    {", "        reset();", "    }", "    void reset();", "};"]
        self.assertEqual(rules(lint.check_doxygen("openrtx/include/S.hpp", lines, {5, 7})), [("doxygen", 7)])

    def test_static_local(self):
        lines = ["static int fileState;", "void f(void)", "{", "    static int count;", "    static const int t[] = {1};", "}"]
        self.assertEqual(rules(lint.check_static_locals("a.c", lines, self.all_added(lines))), [("static-local", 4)])

    def test_define_location(self):
        lines = ["#define TOP 1", "", "void f(void)", "{", "}", "#define LATE 2"]
        self.assertEqual(rules(lint.check_define_location("a.c", lines, {1, 6})), [("define-location", 6)])

    def test_parentheses(self):
        check = lambda *l: rules(lint.check_parentheses("a.c", list(l), set(range(1, len(l) + 1))))
        self.assertEqual(check("    if (pos.x >= W || pos.y >= H ||"), [("parentheses", 1)])
        self.assertEqual(check("    if ((pos.x >= W) || (pos.y >= H))"), [])
        self.assertEqual(check("    bool b = ok && (x == y);"), [])
        self.assertEqual(check("    x = (a << 2) && p->q;"), [])

    def test_switch_chain(self):
        lines = ["if (mode == A)", "    f();", "else if (mode == B)", "    g();", "else if (mode == C)", "    h();"]
        self.assertEqual(rules(lint.check_switch_chain("a.c", lines, {1})), [("switch", 1)])
        self.assertEqual(lint.check_switch_chain("a.c", lines[:4], {1}), [])

    def test_std_array(self):
        lines = ["class Correlator {", "private:", "    int16_t samples[SIZE];", "    char name[8];", "};"]
        self.assertEqual(rules(lint.check_std_array("a.hpp", lines, {3, 4})), [("std-array", 3)])

    def test_redundant_guard(self):
        lines = ["    if (ptr != NULL)", "        free(ptr);", "    if (buf) { free(buf); }", "    if (p) free(q);",
                 "    if (obj)", "        delete obj;", "    if (x) {", "        free(x);", "        x = NULL;", "    }"]
        found = lint.check_redundant_guards("a.c", lines, set(range(1, len(lines) + 1)))
        self.assertEqual(rules(found), [("redundant-guard", 1), ("redundant-guard", 3), ("redundant-guard", 5)])

    def test_hw_literal(self):
        lines = ["    state.channel.rx_frequency = 430000000;", "    x = 1000;"]
        self.assertEqual(rules(lint.check_hw_literals("openrtx/src/core/state.c", lines, {1, 2})), [("hw-literal", 1)])
        self.assertEqual(lint.check_hw_literals("platform/targets/MD-UV3x0/hwconfig.c", lines, {1}), [])


class CppClasses(unittest.TestCase):
    """Class layout per AGENTS.md § C++ Class Conventions."""

    def check(self, text, added=None):
        n = text.count("\n") + 1
        return [(f["title"].split(" in ")[0].split(" `")[0], f["line"])
                for f in lint.check_cpp_classes("a.hpp", text, set(range(1, n + 1)) if added is None else added)]

    GOOD = ("class Demodulator\n{\npublic:\n    Demodulator();\n    ~Demodulator();\n    bool update();\n"
            "private:\n    void reset();\n    static constexpr size_t N = 4;\n    enum State { A, B };\n"
            "    uint8_t state;\n};\n")

    def test_reference_layout(self):
        self.assertEqual(self.check(self.GOOD), [])

    def test_method_after_constants(self):
        text = ("class S\n{\npublic:\n    S();\n    ~S();\nprivate:\n    static constexpr int N = 4;\n"
                "    void helper();\n    int x;\n};\n")
        self.assertEqual(self.check(text), [("Member out of order", 8)])

    def test_variable_between_methods(self):
        text = "class S\n{\npublic:\n    S();\n    ~S();\nprivate:\n    int x;\n    void helper();\n};\n"
        self.assertEqual(self.check(text), [("Member out of order", 8)])

    def test_constructor_destructor_and_public_data(self):
        text = "class Registry\n{\npublic:\n    void init();\n    int count;\n};\n"
        self.assertEqual(sorted(self.check(text)), [("Public data member", 5), ("`Registry` has no explicit destructor", 1),
                                                    ("`Registry` uses an init method, not a constructor", 4)])

    def test_lifecycle_findings_sit_at_the_methods(self):
        text = "class Registry\n{\npublic:\n    void init(const Src *s);\n    void terminate();\n};\n"
        self.assertEqual(self.check(text), [("`Registry` uses an init method, not a constructor", 4),
                                            ("`Registry` uses a terminate method, not a destructor", 5)])

    def test_access_specifier_column(self):
        text = "class S\n{\n  public:\n    S();\n    ~S();\n};\n"
        self.assertEqual(self.check(text), [("Access specifier indented", 3)])

    def test_untouched_class_is_legacy(self):
        text = "class S\n{\npublic:\n    S();\n    ~S();\nprivate:\n    int x;\n    void helper();\n};\n"
        self.assertEqual(self.check(text, added={20}), [])

    def test_reference_returns_operators_and_function_pointers(self):
        text = ("class F\n{\npublic:\n    F();\n    ~F();\n    const Lsf &getLsf()\n    {\n        return lsf;\n    }\n"
                "    operator const char *() const;\n    bool operator==(const F &o) const;\nprivate:\n"
                "    static constexpr size_t N = 9;\n    void (*callback)(int);\n    Lsf lsf;\n};\n")
        self.assertEqual(self.check(text), [])

    def test_inline_bodies_and_enum_class(self):
        text = ("enum class Mode { A, B };\nclass S\n{\npublic:\n    S() { reset(); }\n    ~S() { }\n"
                "    int get() const { return x; }\nprivate:\n    void reset() { x = 0; }\n    int x;\n};\n")
        self.assertEqual(self.check(text), [])


class StandardLibrary(unittest.TestCase):
    """C++ clamps that want std::min/std::max, code for newer standards, templates' Doxygen."""

    def test_saturation_chain(self):
        lines = ["    const int32_t out = (acc + Q15_HALF) >> 15;", "    if (out > INT16_MAX)", "        *sample = INT16_MAX;",
                 "    else if (out < INT16_MIN)", "        *sample = INT16_MIN;", "    else",
                 "        *sample = static_cast<int16_t>(out);"]
        self.assertEqual(rules(lint.check_saturation("dsp.cpp", lines, set(range(1, 8)))), [("saturation", 2)])
        self.assertEqual(lint.check_saturation("dsp.c", lines, set(range(1, 8))), [])

    def test_not_saturation(self):
        lines = ["if (count > ratio)", "    count = 0;", "if (len > MAX) {", "    return -EINVAL;", "}"]
        self.assertEqual(lint.check_saturation("a.cpp", lines, set(range(1, 6))), [])

    def test_cxx_version(self):
        lines = ["#if __cplusplus >= 201703L", "#if __cplusplus >= 201103L"]
        self.assertEqual(rules(lint.check_cxx_version("fir.hpp", lines, {1, 2})), [("cxx-version", 1)])

    def test_doxygen_above_template(self):
        lines = ["/**", " * Push a sample.", " */", "template < typename T >",
                 "void firPush(T *hist, const size_t len, size_t &pos, const T input)"]
        self.assertEqual(lint.check_doxygen("openrtx/include/core/fir.hpp", lines, {5}), [])


class Placement(unittest.TestCase):
    """Protocol constants outside the protocol, and constant runs that want an enum."""

    DEFS = ["#define M17_GNSS_SOURCE_M17CLIENT        ((uint8_t)0)", "#define M17_GNSS_SOURCE_OPENRTX          ((uint8_t)1)",
            "", "#define M17_GNSS_STATION_FIXED           ((uint8_t)0)", "#define M17_GNSS_STATION_MOBILE          ((uint8_t)1)",
            "#define M17_GNSS_STATION_HANDHELD        ((uint8_t)2)"]

    def test_protocol_constant(self):
        found = lint.check_protocol_constants("openrtx/include/rtx/OpMode_M17.hpp", self.DEFS, {1, 2}, {"M17"})
        self.assertEqual(rules(found), [("protocol-constant", 1), ("protocol-constant", 2)])
        self.assertEqual(lint.check_protocol_constants("openrtx/include/protocols/M17/LinkSetupFrame.hpp",
                                                       self.DEFS, {1}, {"M17"}), [])
        self.assertEqual(lint.check_protocol_constants("openrtx/src/ui/ui.c", ["#define CONFIG_M17 1"], {1}, {"M17"}), [])
        self.assertEqual(lint.check_protocol_constants("openrtx/include/core/m17_sms.h", ["#define M17_SMS_H"], {1}, {"M17"}), [])
        self.assertEqual(lint.check_protocol_constants("platform/drivers/baseband/radio_C62.cpp",
                                                       ["static constexpr uint16_t M17_TX_DEVIATION = 0x582;"], {1}, {"M17"}), [])

    def test_enum_candidates(self):
        found = lint.check_enum_candidates("a.hpp", self.DEFS, set(range(1, 7)))
        self.assertEqual(rules(found), [("enum-candidate", 1), ("enum-candidate", 4)])

    def test_not_enum_candidates(self):
        lines = ["#define BUF_SIZE 64", "#define BUF_COUNT 2", "#define MASK_A 0x01", "#define MASK_B 0x02",
                 "#define TX_RATE 48000", "#define TX_DIV 3"]
        self.assertEqual(lint.check_enum_candidates("a.c", lines, set(range(1, 7))), [])

    DIR = "platform/drivers/baseband/"
    TARGET = ["template< class M >", "void HR_Cx000< M >::init()", "{", "}",
              "template< class M >", "void HR_Cx000< M >::fmMode()", "{", "}"]
    SIBLINGS = {DIR + "HR_C6000_GDx.cpp": "\n".join(TARGET),
                DIR + "HR_Cx000.cpp": "template <>\nvoid HR_Cx000< C6000_SpiOpModes >::setDacGain(int8_t gain)\n{\n}",
                DIR + "radio_GDx.cpp": "static AT1846S& at1846s = AT1846S::instance();"}

    def test_member_only_one_target_defines(self):
        # #604: setModLimit() added to HR_C6000_CS7000.cpp only
        lines = self.TARGET + ["template< class M >", "void HR_Cx000< M >::setModLimit(const FmConfig cfg)", "{", "}"]
        found = lint.check_target_members(self.DIR + "HR_C6000_CS7000.cpp", lines, {9, 10, 11, 12}, self.SIBLINGS)
        self.assertEqual(rules(found), [("target-member", 10)])
        self.assertIn("`HR_Cx000.cpp`", found[0]["body"])

    def test_members_every_target_defines_and_the_shared_file(self):
        self.assertEqual(lint.check_target_members(self.DIR + "HR_C6000_CS7000.cpp", self.TARGET, {2, 6},
                                                   self.SIBLINGS), [])
        shared = ["template <>", "void HR_Cx000< C6000_SpiOpModes >::setModLimit(const FmConfig cfg)", "{", "}"]
        siblings = dict(self.SIBLINGS, **{self.DIR + "HR_C6000_CS7000.cpp": "\n".join(self.TARGET)})
        del siblings[self.DIR + "HR_Cx000.cpp"]
        self.assertEqual(lint.check_target_members(self.DIR + "HR_Cx000.cpp", shared, {2}, siblings), [])


class MergeEdits(unittest.TestCase):
    """Layout and comment edits a maintainer made by hand when merging #524."""

    HPP = "openrtx/include/protocols/M17/FrameDecoder.hpp"
    TREE = {"openrtx/include/protocols/M17/" + h for h in ("Viterbi.hpp", "Constants.hpp", "FrameDecoder.hpp")} \
        | {"openrtx/include/protocols/M17/Golay.hpp", "openrtx/src/protocols/M17/Utils.hpp",
           "openrtx/include/core/battery.h", "platform/targets/MD-3x0/hwconfig.h"}

    def test_include_form_follows_the_file(self):
        lines = ['#include <array>', '#include "Viterbi.hpp"', '#include "protocols/M17/Constants.hpp"',
                 '#include "core/utils.h"']
        self.assertEqual(rules(lint.check_include_form(self.HPP, lines, {3}, self.TREE)), [("include-form", 3)])
        lines[2] = '#include "Constants.hpp"'
        self.assertEqual(lint.check_include_form(self.HPP, lines, {3}, self.TREE), [])
        # a .cpp whose includes are root-relative keeps them so; other directories don't count
        cpp = ['#include "protocols/M17/Golay.hpp"', '#include "Utils.hpp"', '#include "core/utils.h"']
        found = lint.check_include_form("openrtx/src/protocols/M17/Golay.cpp", cpp, {2, 3}, self.TREE)
        self.assertEqual(rules(found), [("include-form", 2)])
        # a bare target header isn't a sibling: the root-relative include it sits beside is right
        core = ['#include "hwconfig.h"', '#include "core/battery.h"']
        self.assertEqual(lint.check_include_form("openrtx/src/core/battery.c", core, {2}, self.TREE), [])

    def test_declaration_layout_only_when_it_fits_and_the_file_never_splits(self):
        lines = ["class A", "{", "private:", "    int8_t", "    hardSlice(const int16_t sample,",
                 "              const std::pair< int32_t, int32_t >& dev);", "    void reset();", "};"]
        self.assertEqual(rules(lint.check_declaration_layout("a.hpp", lines, {5, 6})),
                         [("declaration-layout", 4)])
        # joined, the continuation would run past 80 columns: the split is the formatter's
        lines[3] = "    std::array< uint16_t, 2 >"
        self.assertEqual(lint.check_declaration_layout("a.hpp", lines, {5, 6}), [])
        # the file already splits an existing declaration this way
        lines[3] = "    int8_t"
        old = ["    uint16_t", "    other(int x);"]
        self.assertEqual(lint.check_declaration_layout("a.hpp", lines[:6] + old + lines[6:], {5, 6}), [])

    def test_comment_layout(self):
        lines = ["using a_t = std::array< uint8_t, 2 >;   // A", "// Soft bits of a frame",
                 "using soft_t = std::array< uint16_t, 384 >;", "using b_t = std::array< uint8_t, 2 >;   // B"]
        self.assertEqual(rules(lint.check_comment_layout("a.hpp", lines, {2, 3})), [("comment-layout", 2)])
        own = ["    int a;", "    ///< Coded bits.", "    static constexpr size_t N = 2;"]
        self.assertEqual(rules(lint.check_comment_layout("a.hpp", own, {2, 3})), [("comment-layout", 2)])
        # a comment above a declaration among neighbours without trailing comments is fine
        plain = ["int a;", "// Why b is 3", "int b = 3;", "int c;"]
        self.assertEqual(lint.check_comment_layout("a.cpp", plain, {2, 3}), [])
        # a step comment in a function body, even a const method's, is not a declaration's
        body = ["void f() const", "{", "    a = b;  // note", "    // Now the second step", "    int c = d;", "}"]
        self.assertEqual(lint.check_comment_layout("a.cpp", body, set(range(1, 7))), [])
        # nor is one above a statement at file scope continuing a trailing comment
        cont = ["    write(0x59, 0x0B90);   // Set c_dev", "    // and xmitter_dev", "    write(0x47, 0x7F2F);"]
        self.assertEqual(lint.check_comment_layout("a.cpp", cont, {1, 2, 3}), [])
        # nor one that wouldn't fit trailing its line
        long = ["int a;  // A", "// Raw deviation tuning (not Hz), set for the TX DAC gain in hwconfig.h",
                "static constexpr uint16_t M17_TX_DEVIATION = 0x582;", "int b;  // B"]
        self.assertEqual(lint.check_comment_layout("a.cpp", long, {2, 3}), [])
        # a class member is
        member = ["struct s", "{", "    int a;  // A", "    // B", "    int b;", "};"]
        self.assertEqual(rules(lint.check_comment_layout("a.h", member, {4, 5})), [("comment-layout", 4)])

    def test_restated_comment(self):
        lines = ["    /**", "     * Coded bits of the sync word.", "     */",
                 "    static constexpr size_t SYNC_BITS = 16;"]
        self.assertEqual(rules(lint.check_restated_comment("a.hpp", lines, {2, 4})), [("restated-comment", 1)])
        # a word of the name missing from the comment, or a comment that says why: kept
        lines[1] = "     * Maximum allowed hamming distance when determining the frame type."
        lines[3] = "    static constexpr uint8_t MAX_SYNC_HAMM_DISTANCE = 4;"
        self.assertEqual(lint.check_restated_comment("a.hpp", lines, {2, 4}), [])
        kept = ["/// Bits in a Golay(24,12) codeword.", "static constexpr uint8_t CODE_BITS = 24;"]
        self.assertEqual(lint.check_restated_comment("a.cpp", kept, {1, 2}), [])
        # an existing comment above a new constant isn't the change's
        old = ["// Golay blocks", "static constexpr size_t GOLAY_BLOCKS = 4;"]
        self.assertEqual(lint.check_restated_comment("a.cpp", old, {2}), [])

    def test_restated_comment_false_positives(self):
        added = lambda ls: set(range(1, len(ls) + 1))
        cases = {
            # the previous line's trailing comment isn't the comment above
            "trailing": ['#define CTCSS_OUT GPIOC,7   /* System "beep" */', "#define BEEP_OUT  GPIOC,8"],
            # a reason, an invariant or a cited source is what a name can't say
            "since": ["// Define PROGMEM macro, since it is not used in our platforms", "#define PROGMEM"],
            "always": ["// The name of the voice prompt file is always encoded as the last prompt.",
                       "#define PROMPT_VOICE_NAME (NUM_VOICE_PROMPTS + 1)"],
            "source": ["// Timeout in ms, from the AT1846S datasheet p. 12", "#define TIMEOUT_MS 50"],
            # a one-word name only mentioned in a longer comment
            "one-word": ["/*", " * Display properties are encoded in the devicetree", " */",
                         "#define DISPLAY DT_CHOSEN(zephyr_display)"],
            # a function-like macro isn't a constant
            "macro": ["/** Max of a and b. */", "#define MAX(a, b) ((a) > (b) ? (a) : (b))"],
        }
        for name, lines in cases.items():
            with self.subTest(name):
                self.assertEqual(lint.check_restated_comment("a.h", lines, added(lines)), [])
        short = ["/** Max value. */", "#define MAX 10"]
        self.assertEqual(rules(lint.check_restated_comment("a.h", short, {1, 2})), [("restated-comment", 1)])


class PrText(unittest.TestCase):
    """The PR template's sections."""

    def test_empty_testing(self):
        body = "### Testing performed\n\n**Tested on:**\n\n- [ ] Linux emulator\n- [ ] MD-3x0\n\n### Changelog entry\n\n"
        self.assertEqual([f["rule"] for f in lint.check_pr_text(body)], ["pr-testing", "pr-changelog"])

    def test_filled_in(self):
        body = ("### Testing performed\n\nOn air on one CS7000-PLUS.\n\n- [x] CS7000 / CS7000-PLUS\n\n"
                "### Changelog entry\n\nCS7000-PLUS: fix CTCSS\n")
        self.assertEqual(lint.check_pr_text(body), [])

    def test_no_template(self):
        self.assertEqual(lint.check_pr_text("Fixes the thing."), [])


class SettingsCounts(unittest.TestCase):
    """settings_t fields against default_settings values."""

    TEXT = ("typedef struct\n{\n    uint8_t a;\n    uint8_t b : 4,\n            c : 4;\n    char d[10];\n}\n"
            "__attribute__((packed)) settings_t;\n\nstatic const settings_t default_settings =\n{\n    1,\n"
            "#ifdef X\n    X_DEFAULT,\n#else\n    2,\n#endif\n    0,\n    \"N0CALL\",\n};\n")

    def test_fields_under_ifdef(self):
        text = ("typedef struct\n{\n    uint8_t a;\n    #ifdef X\n    uint8_t b;\n    #endif\n\n}\n"
                "__attribute__((packed)) settings_t;\n\nstatic const settings_t default_settings =\n{\n    1,\n"
                "    #ifdef X\n    2\n    #endif\n};\n")
        self.assertEqual(lint.struct_members(text, "settings_t"), lint.initializer_entries(text, "default_settings"))

    def test_counts(self):
        # one value per field, counting one branch of the #ifdef
        self.assertEqual(lint.struct_members(self.TEXT, "settings_t"), 4)
        self.assertEqual(lint.initializer_entries(self.TEXT, "default_settings"), 4)


class Repo(unittest.TestCase):
    """Commit and build checks on a throwaway repository."""

    def git(self, *args):
        subprocess.run(["git", "-C", self.dir] + list(args), check=True, capture_output=True)

    def commit(self, files, message):
        for path, text in files.items():
            full = os.path.join(self.dir, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(text)
            self.git("add", path)
        self.git("commit", "-q", "-m", message)
        return subprocess.run(["git", "-C", self.dir, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.base = self.commit({"meson.build": "src = ['a.c']\n", "a.c": "int a_x;\n"}, "build: base\n\nSigned-off-by: t")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_commit_checks(self):
        self.commit({"a.c": "int a_x;\nint a_f(void)\n{\n    return 1;\n}\n"}, "core: add a_f\n\nSigned-off-by: t")
        self.commit({"a.c": "int a_x;\nint a_f(void)\n{\n    return 2;\n}\n", "b.c": "#ifdef CONFIG_NOPE\n#endif\n"},
                    "address review comments")
        rules_found = sorted(f["rule"] for f in lint.pr_checks(self.dir, self.base, "HEAD"))
        # no commit-signoff: the second commit has none, but sign-off is left to CI
        self.assertEqual(rules_found, ["build-unlisted", "commit-fixup", "commit-prefix", "config-undefined"])

    def test_building_on_an_earlier_commit_is_fine(self):
        self.commit({"a.c": "int a_x;\nint a_f(void)\n{\n    return 1;\n}\n"}, "core: add a_f\n\nSigned-off-by: t")
        self.commit({"a.c": "int a_x;\nint a_f(void)\n{\n    return 2;\n}\n"}, "core: make a_f return 2\n\nSigned-off-by: t")
        self.assertEqual([f["rule"] for f in lint.pr_checks(self.dir, self.base, "HEAD")], [])

    def test_defined_config_is_fine(self):
        self.commit({"meson.build": "src = ['a.c', 'b.c']\ndefs = {'CONFIG_YES': ''}\n",
                     "b.c": "#ifdef CONFIG_YES\n#endif\n"}, "core: add b\n\nSigned-off-by: t")
        self.assertEqual([f["rule"] for f in lint.pr_checks(self.dir, self.base, "HEAD")], [])

    def test_mixed_formatting(self):
        text = "".join("int a_%d;\n\n\n\n" % i for i in range(4))
        self.commit({"a.c": text}, "core: add vars\n\nSigned-off-by: t")
        reformatted = "".join("int  a_%d;\n\n\n\n" % i for i in range(3)) + "int a_3;\n\n\n\nint a_new;\n"
        self.commit({"a.c": reformatted}, "core: add a_new\n\nSigned-off-by: t")
        found = [f["rule"] for f in lint.pr_checks(self.dir, self.base, "HEAD")]
        self.assertIn("commit-mixed-format", found)


if __name__ == "__main__":
    unittest.main()
