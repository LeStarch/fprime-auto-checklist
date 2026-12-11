"""Row 3.31 (`cpp/fprime/signed-overflow`): what the range proof accepts and what it must still report.

Every arithmetic line of a fixture ends in `// OK` (proved, not reported) or `// BAD` (reported).
Skipped when the clang-tidy plugin is not built.
"""

import json

import pytest

from fprime_auto_checklist import clang_tidy as ct

RULE = "cpp/fprime/signed-overflow"

TYPES = """
typedef signed char I8;
typedef short I16;
typedef int I32;
typedef long long I64;
typedef unsigned char U8;
typedef unsigned short U16;
typedef unsigned int U32;
typedef unsigned long long U64;
namespace std { typedef long ptrdiff_t; }
"""

HEADERS = {
    "Mod/Types.hpp": TYPES,
    # The component's own header: constants fixed in source the tool can see.
    "Mod/Mod.hpp": """
#include "Mod/Types.hpp"
#include "config/Cfg.hpp"
#include "Other/Other.hpp"
#define MACRO_SCALE 1000000
struct Mod {
    static constexpr I64 US_PER_SECOND = 1000000;
    static constexpr I64 US_PER_MINUTE = 60 * US_PER_SECOND;
    static constexpr I64 HUGE_SCALE = 17179869184LL * 4;
    static constexpr I32 SMALL = 1000;
    static constexpr I64 FROM_CONFIG = CFG_SCALE;
    static constexpr I64 FROM_MACRO = MACRO_SCALE;
    static constexpr I64 FROM_SIZEOF = sizeof(I64);
    static const I64 DEFINED_ELSEWHERE;
    enum Scale { SCALE_MS = 1000, SCALE_US = SCALE_MS * 1000 };
    enum MacroScale { MACRO_ENUM = MACRO_SCALE };
    const I64 m_fixedAtConstruction;
    I64 m_scale;
    U32 seconds() const;
};
static I64 g_mutable = 1000000;
const volatile I64 g_volatile = 1000000;
__attribute__((weak)) extern const I64 g_weak = 1000000;
template <typename T> struct Tmpl { static constexpr I64 VALUE = sizeof(T) > 4 ? 8 : 4; };
""",
    # A configuration header: a project may replace these values.
    "config/Cfg.hpp": """
#include "Mod/Types.hpp"
constexpr I64 CFG_SCALE = 1000000;
enum CfgEnum { CFG_ENUM_SCALE = 1000000 };
""",
    # Another module's header: not the component's own source.
    "Other/Other.hpp": """
#include "Mod/Types.hpp"
constexpr I64 OTHER_SCALE = 1000000;
""",
}


def _reported(root, files, module="Mod"):
    """Analyze root/<module>/A.cpp; returns {(file name, line)} of the rule's findings."""
    try:
        plugin = ct.find_plugin(None)
        ct.find_clang_tidy(None, plugin)
    except ct.ClangTidyError:
        pytest.skip("fprime clang-tidy plugin not built")
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    source = root / module / "A.cpp"
    compdb = root / "compile_commands.json"
    compdb.write_text(
        json.dumps(
            [{"directory": str(root), "command": f"clang++ -std=c++14 -I{root} -c {source}", "file": str(source)}]
        )
    )
    work = root / "work"
    work.mkdir(exist_ok=True)
    run = json.loads(ct.analyze(root, root / module, work, compile_commands=compdb).read_text())["runs"][0]
    assert not run["invocations"][0].get("toolExecutionNotifications")  # every TU parsed
    out = set()
    for r in run["results"]:
        where = r["locations"][0]["physicalLocation"]
        if r["ruleId"] == RULE:
            assert not r.get("suppressions")
            out.add((where["artifactLocation"]["uri"].rsplit("/", 1)[-1], where["region"]["startLine"]))
    return out


def _tagged(text, tag):
    return {n for n, line in enumerate(text.splitlines(), 1) if line.rstrip().endswith(f"// {tag}")}


def _check(tmp_path, source):
    """Exactly the lines tagged BAD are reported; headers report nothing."""
    text = '#include "Mod/Mod.hpp"\n' + source
    assert _tagged(text, "BAD") | _tagged(text, "OK"), "fixture has no tagged line"
    got = _reported(tmp_path, {**HEADERS, "Mod/A.cpp": text})
    assert got == {("A.cpp", n) for n in _tagged(text, "BAD")}


def test_widened_operands_times_component_constant_are_proved(tmp_path):
    _check(
        tmp_path,
        """
I64 timeConverter(U32 s, U32 us) {
    const I64 t = static_cast<I64>(s) * Mod::US_PER_SECOND + us;  // OK
    return t;
}
I64 derivedConstant(U32 s) {
    return static_cast<I64>(s) * Mod::US_PER_MINUTE;  // OK
}
I64 throughGetter(const Mod& m) {
    return static_cast<I64>(m.seconds()) * Mod::US_PER_SECOND;  // OK
}
I64 enumerator(U16 s) {
    return static_cast<I64>(s) * Mod::SCALE_US;  // OK
}
I64 localConstant(U32 s) {
    const I64 k = 1000;
    return static_cast<I64>(s) * k;  // OK
}
I64 bothWidened(I32 a, I32 b) {
    return static_cast<I64>(a) * static_cast<I64>(b);  // OK
}
I64 oneWidened(I32 a, I32 b) {
    return static_cast<I64>(a) * b;  // OK
}
I32 promoted(I16 a, I16 b) {
    return a * b;  // OK
}
I32 smallTimesConstant(I16 a) {
    return a * Mod::SMALL;  // OK
}
I64 difference(U32 a, U32 b) {
    return static_cast<I64>(a) * Mod::SMALL - static_cast<I64>(b) * Mod::SMALL;  // OK
}
""",
    )


def test_range_that_does_not_fit_is_reported(tmp_path):
    _check(
        tmp_path,
        """
I64 castAfterMultiply(I32 a, I32 b) {
    return static_cast<I64>(a * b);  // BAD
}
I32 i32Result(I32 a) {
    return a * Mod::SMALL;  // BAD
}
I32 i32ResultOfUnsignedOperand(U16 a, U16 b) {
    return a * b;  // BAD
}
I64 bothWidenedUnsigned(U32 a, U32 b) {
    return static_cast<I64>(a) * static_cast<I64>(b);  // BAD
}
I64 constantTooLarge(U32 s) {
    return static_cast<I64>(s) * Mod::HUGE_SCALE;  // BAD
}
I64 wideOperand(I64 t) {
    return t * Mod::US_PER_SECOND;  // BAD
}
I64 wideUnsignedOperand(U64 t) {
    return static_cast<I64>(t) * Mod::SMALL;  // BAD
}
I64 runTimeAddend(U32 s, I64 offset) {
    const I64 t = static_cast<I64>(s) * Mod::US_PER_SECOND;  // OK
    return t + offset;  // BAD
}
I64 sumOfWide(U32 s, I64 offset) {
    return static_cast<I64>(s) * Mod::US_PER_SECOND + offset;  // BAD
}
I64 wideDifference(I64 a, U32 s) {
    return a - static_cast<I64>(s) * Mod::SMALL;  // BAD
}
I32 unsignedToSignedNarrowing(U32 u, I32 a) {
    return static_cast<I32>(u) + a;  // BAD
}
I32 narrowedBeforeMultiply(I64 wide) {
    return static_cast<I16>(wide) * Mod::US_PER_SECOND > 0 ? static_cast<I32>(wide) * Mod::SMALL : 0;  // BAD
}
I64 shifted(U32 s, U32 n) {
    return (static_cast<I64>(s) << n) * Mod::US_PER_SECOND;  // BAD
}
I64 divided(I64 a, I64 b) {
    return (a / b) * Mod::US_PER_SECOND;  // BAD
}
I64 negated(I64 a) {
    return (-a) * Mod::SMALL;  // BAD
}
I64 conditional(bool c, I64 a) {
    return (c ? a : 1) * Mod::US_PER_SECOND;  // BAD
}
I64 accumulate(I64 acc) {
    acc = acc * Mod::US_PER_SECOND;  // BAD
    return acc;
}
I64 compoundOperand(I64 acc, U32 s) {
    return (acc += s) * Mod::US_PER_SECOND;  // BAD
}
I64 compoundTarget(I64 acc, I32 a, I32 b) {
    acc += a * b;  // BAD
    return acc;
}
I64 mixed(I32 a, I32 b, I32 c) {
    return static_cast<I64>(a) * Mod::US_PER_SECOND  // OK
        + b * c;  // BAD
}
std::ptrdiff_t pointerDifference(const U8* p, const U8* base) {
    return p - base;  // BAD
}
I64 pointerDifferenceScaled(const U8* p, const U8* base) {
    return (p - base) * Mod::SMALL;  // BAD
}
I64 guardedByEarlierCondition(U32 s, I64 offset) {
    if (offset == 0) {
        return 0;
    }
    // Existing rule, unchanged: an operand tested in an earlier condition counts as range-checked.
    return static_cast<I64>(s) * Mod::US_PER_SECOND + offset;  // OK
}
I64 nestedProduct(U32 a, U32 b, U32 c) {
    return static_cast<I64>(a) * Mod::SMALL  // OK
        * static_cast<I64>(b)  // BAD
        * static_cast<I64>(c);  // BAD
}
""",
    )


def test_operand_that_is_not_a_component_constant_is_reported(tmp_path):
    _check(
        tmp_path,
        """
const I64 Mod::DEFINED_ELSEWHERE = CFG_SCALE;
I64 parameter(U32 s, I64 scale) {
    return static_cast<I64>(s) * scale;  // BAD
}
I64 constParameter(U32 s, const I64 scale) {
    return static_cast<I64>(s) * scale;  // BAD
}
I64 constReference(U32 s, const I64& scale) {
    return static_cast<I64>(s) * scale;  // BAD
}
I64 localCopyOfParameter(U32 s, I64 scale) {
    const I64 k = scale;
    return static_cast<I64>(s) * k;  // BAD
}
I64 configConstant(U32 s) {
    return static_cast<I64>(s) * CFG_SCALE;  // BAD
}
I64 configEnumerator(U32 s) {
    return static_cast<I64>(s) * CFG_ENUM_SCALE;  // BAD
}
I64 otherModuleConstant(U32 s) {
    return static_cast<I64>(s) * OTHER_SCALE;  // BAD
}
I64 constantInitialisedFromConfig(U32 s) {
    return static_cast<I64>(s) * Mod::FROM_CONFIG;  // BAD
}
I64 constantDefinedFromConfig(U32 s) {
    return static_cast<I64>(s) * Mod::DEFINED_ELSEWHERE;  // BAD
}
I64 localInitialisedFromConfig(U32 s) {
    const I64 k = CFG_SCALE;
    return static_cast<I64>(s) * k;  // BAD
}
I64 constantInitialisedFromMacro(U32 s) {
    return static_cast<I64>(s) * Mod::FROM_MACRO;  // BAD
}
I64 enumeratorInitialisedFromMacro(U32 s) {
    return static_cast<I64>(s) * Mod::MACRO_ENUM;  // BAD
}
#define SCALE_ALIAS Mod::US_PER_SECOND
I64 constantNamedByMacro(U32 s) {
    return static_cast<I64>(s) * SCALE_ALIAS;  // BAD
}
#define WIDEN(x) static_cast<I64>(x)
I64 operandInsideMacro(U32 s, I64 scale) {
    return WIDEN(s) * scale;  // BAD
}
I64 constantFromSizeof(U32 s) {
    return static_cast<I64>(s) * Mod::FROM_SIZEOF;  // BAD
}
I64 constantOfTemplate(U32 s) {
    return static_cast<I64>(s) * Tmpl<I64>::VALUE;  // BAD
}
I64 mutableGlobal(U32 s) {
    return static_cast<I64>(s) * g_mutable;  // BAD
}
I64 volatileConstant(U32 s) {
    return static_cast<I64>(s) * g_volatile;  // BAD
}
I64 weakConstant(U32 s) {
    return static_cast<I64>(s) * g_weak;  // BAD
}
I64 mutableMember(const Mod& m, U32 s) {
    return static_cast<I64>(s) * m.m_scale;  // BAD
}
I64 constMemberSetByConstructor(const Mod& m, U32 s) {
    return static_cast<I64>(s) * m.m_fixedAtConstruction;  // BAD
}
extern const I64 g_declaredOnly;
I64 constantWithoutVisibleValue(U32 s) {
    return static_cast<I64>(s) * g_declaredOnly;  // BAD
}
""",
    )


@pytest.mark.parametrize("directory", ["config", "Config/Sub", "MyConfig"])
def test_component_that_is_itself_configuration_is_not_trusted(tmp_path, directory):
    source = (
        '#include "Mod/Types.hpp"\nconstexpr I64 K = 1000000;\nI64 f(U32 s) {\n    return static_cast<I64>(s) * K;\n}\n'
    )
    assert _reported(tmp_path, {**HEADERS, f"{directory}/A.cpp": source}, module=directory) == {("A.cpp", 4)}
