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
namespace std {
typedef long ptrdiff_t;
typedef unsigned long size_t;
typedef int int32_t;
typedef long long int64_t;
typedef unsigned short uint16_t;
}
// As a platform and a project configuration define them.
typedef int PlatformIntType;
typedef PlatformIntType FwIndexType;
typedef I64 FwSignedSizeType;
typedef I32 FwEnumStoreType;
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
    static constexpr long long PLAIN_TYPED = 1000;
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
constexpr FwSignedSizeType CFG_TYPED = 1000;
enum CfgEnum { CFG_ENUM_SCALE = 1000000 };
""",
    # Another module's header: not the component's own source.
    "Other/Other.hpp": """
#include "Mod/Types.hpp"
constexpr I64 OTHER_SCALE = 1000000;
""",
}


def _reported(root, files, module="Mod", rule=RULE):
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
        if r["ruleId"] == rule:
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
    // The product is accepted by its range, so the sum must be too: the guard shortcut is off.
    return static_cast<I64>(s) * Mod::US_PER_SECOND + offset;  // BAD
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


@pytest.mark.parametrize("directory", ["config", "Config/Sub", "MyConfig", "cfg", "FlightCfg/Sub"])
def test_component_that_is_itself_configuration_is_not_trusted(tmp_path, directory):
    source = (
        '#include "Mod/Types.hpp"\nconstexpr I64 K = 1000000;\nI64 f(U32 s) {\n    return static_cast<I64>(s) * K;\n}\n'
    )
    assert _reported(tmp_path, {**HEADERS, f"{directory}/A.cpp": source}, module=directory) == {("A.cpp", 4)}


def test_expression_enclosing_a_proved_one_is_proved_or_reported(tmp_path):
    _check(
        tmp_path,
        """
I64 literalAfterProvedProduct(I32 a, I32 b) {
    return static_cast<I64>(a) * b  // OK
        * 2;  // BAD
}
I64 literalBeforeProvedProduct(I32 a, I32 b) {
    return 2 * (static_cast<I64>(a) * b);  // BAD
}
I64 literalMinusProvedProduct(I32 a, I32 b) {
    return -2 - static_cast<I64>(a) * b;  // BAD
}
I64 literalThatStillFits(I32 a, I32 b) {
    return static_cast<I64>(a) * b + 1;  // OK
}
I64 scaledTwiceWithinRange(U32 s) {
    return static_cast<I64>(s) * Mod::US_PER_SECOND * 1000;  // OK
}
I64 scaledTwiceOutOfRange(U32 s) {
    return static_cast<I64>(s) * Mod::US_PER_SECOND  // OK
        * 10000;  // BAD
}
""",
    )


def test_result_must_fit_the_type_it_ends_up_in(tmp_path):
    _check(
        tmp_path,
        """
void take(I32 v);
I32 narrowedByReturn(I32 a, I32 b) {
    return static_cast<I64>(a) * static_cast<I64>(b);  // BAD
}
I16 narrowedByInitialisation(I16 a, I16 b) {
    I16 r = a * b;  // BAD
    return r;
}
I32 narrowedFromWideByInitialisation(I32 a, I32 b) {
    I32 r = static_cast<I64>(a) * b;  // BAD
    return r;
}
void narrowedByAssignment(I32& out, I32 a, I32 b) {
    out = static_cast<I64>(a) * b;  // BAD
}
void narrowedByArgument(I32 a, I32 b) {
    take(static_cast<I64>(a) * b);  // BAD
}
I32 narrowedByCast(I32 a, I32 b) {
    return static_cast<I32>(static_cast<I64>(a) * b);  // BAD
}
I32 narrowedByOldCast(I32 a, I32 b) {
    return (I32)(static_cast<I64>(a) * b);  // BAD
}
I32 narrowedThroughConditional(bool c, I32 a, I32 b) {
    return c ? static_cast<I64>(a) * b : static_cast<I64>(a);  // BAD
}
I32 narrowedThroughComma(I32 a, I32 b) {
    return (take(a), static_cast<I64>(a) * b);  // BAD
}
U64 convertedToUnsigned(I32 a, I32 b) {
    // The signed product is exact; converting it to unsigned is defined and is not this row.
    return static_cast<I64>(a) * b;  // OK
}
FwSignedSizeType narrowedToConfiguredType(I32 a, I32 b) {
    return static_cast<I32>(static_cast<I64>(a) * b);  // BAD
}
I32 narrowedButFits(I16 a, I16 b) {
    return static_cast<I64>(a) * static_cast<I64>(b);  // OK
}
I64 notNarrowed(I32 a, I32 b) {
    const I64 r = static_cast<I64>(a) * b;  // OK
    return r;
}
""",
    )


def test_constant_selected_by_the_preprocessor_is_not_trusted(tmp_path):
    select = """
#ifndef MOD_SELECT_HPP
#define MOD_SELECT_HPP
#include "Mod/Types.hpp"
constexpr I64 GUARDED_ONLY = 1000;
#ifdef CFG_X
constexpr I64 SELECTED = 1000;
#else
constexpr I64 SELECTED = 1000000;
#endif
#if 1
constexpr I64 IN_IF = 1000;
#endif
#ifndef CFG_Y
constexpr I64 IN_IFNDEF = 1000;
#endif
#if defined(CFG_X)
#elif !defined(CFG_Z)
constexpr I64 IN_ELIF = 1000;
#endif
#define K_INIT 1000
#define K_TYPE I64
constexpr I64 MACRO_INIT = K_INIT;
constexpr I64 MACRO_PART = 10 * K_INIT;
constexpr K_TYPE MACRO_TYPE = 1000;
constexpr I64 VIA_SELECTED = SELECTED * 2;
constexpr I64 VIA_MACRO = MACRO_PART * 2;
enum Selected {
    PLAIN = 1000,
#ifdef CFG_X
    EXTRA = 1,
#endif
};
enum MacroPart { FIRST = 1000, SECOND = K_INIT };
constexpr I64 SELECTED_INSIDE =
#ifdef CFG_X
    1000 *
#endif
    1000;
#endif
"""
    text = (
        '#include "Mod/Select.hpp"\n'
        + """
I64 guardedOnly(U32 s) {
    return static_cast<I64>(s) * GUARDED_ONLY;  // OK
}
I64 selected(U32 s) {
    return static_cast<I64>(s) * SELECTED;  // BAD
}
I64 inIf(U32 s) {
    return static_cast<I64>(s) * IN_IF;  // BAD
}
I64 inIfndef(U32 s) {
    return static_cast<I64>(s) * IN_IFNDEF;  // BAD
}
I64 inElif(U32 s) {
    return static_cast<I64>(s) * IN_ELIF;  // BAD
}
I64 macroInit(U32 s) {
    return static_cast<I64>(s) * MACRO_INIT;  // BAD
}
I64 macroPart(U32 s) {
    return static_cast<I64>(s) * MACRO_PART;  // BAD
}
I64 macroType(U32 s) {
    return static_cast<I64>(s) * MACRO_TYPE;  // BAD
}
I64 viaSelected(U32 s) {
    return static_cast<I64>(s) * VIA_SELECTED;  // BAD
}
I64 viaMacro(U32 s) {
    return static_cast<I64>(s) * VIA_MACRO;  // BAD
}
I64 enumWithSelectedMember(U32 s) {
    return static_cast<I64>(s) * PLAIN;  // BAD
}
I64 selectedInside(U32 s) {
    return static_cast<I64>(s) * SELECTED_INSIDE;  // BAD
}
I64 enumWithMacroMember(U32 s) {
    return static_cast<I64>(s) * FIRST;  // BAD
}
#ifdef CFG_X
const I64 LOCAL_SELECTED = 10;
#else
const I64 LOCAL_SELECTED = 1000;
#endif
I64 selectedInSource(U32 s) {
    return static_cast<I64>(s) * LOCAL_SELECTED;  // BAD
}
"""
    )
    got = _reported(tmp_path, {**HEADERS, "Mod/Select.hpp": select, "Mod/A.cpp": text})
    assert got == {("A.cpp", n) for n in _tagged(text, "BAD")}


def test_only_fixed_width_types_carry_a_range(tmp_path):
    _check(
        tmp_path,
        """
I64 configuredIndex(FwIndexType i) {
    return static_cast<I64>(i) * Mod::US_PER_SECOND;  // BAD
}
I64 configuredAliasOfFixedWidth(FwEnumStoreType e) {
    return static_cast<I64>(e) * Mod::US_PER_SECOND;  // BAD
}
I64 platformType(PlatformIntType i) {
    return static_cast<I64>(i) * Mod::US_PER_SECOND;  // BAD
}
I64 plainInt(int i) {
    return static_cast<I64>(i) * Mod::US_PER_SECOND;  // BAD
}
I64 plainUnsigned(unsigned i) {
    return static_cast<I64>(i) * Mod::US_PER_SECOND;  // BAD
}
I64 plainShort(short i) {
    return static_cast<I64>(i) * Mod::US_PER_SECOND;  // BAD
}
I64 plainChar(unsigned char i) {
    return static_cast<I64>(i) * Mod::US_PER_SECOND;  // BAD
}
I64 plainLong(long a, I32 b) {
    return a * b;  // BAD
}
I64 sizeType(std::size_t n, U16 b) {
    return static_cast<I64>(n) * b;  // BAD
}
I64 pointerDifferenceType(std::ptrdiff_t d, U16 b) {
    return d * b;  // BAD
}
long long computedInPlainType(U32 s) {
    return static_cast<long long>(s) * Mod::SMALL;  // BAD
}
FwSignedSizeType computedInConfiguredType(U32 s) {
    return static_cast<FwSignedSizeType>(s) * Mod::SMALL;  // BAD
}
int promotedToInt(I16 a, I16 b) {
    return a * b;  // BAD
}
I32 promotedToIntNamedFixed(I16 a, I16 b) {
    return a * b;  // BAD
}
I64 configuredConstant(U32 s) {
    return static_cast<I64>(s) * CFG_TYPED;  // BAD
}
I64 plainTypedConstant(U32 s) {
    return static_cast<I64>(s) * Mod::PLAIN_TYPED;  // BAD
}
std::int64_t standardFixedWidth(std::int32_t a, std::uint16_t b) {
    return static_cast<std::int64_t>(a) * b;  // OK
}
""",
    )


def test_call_argument_in_a_condition_is_not_a_guard(tmp_path):
    _check(
        tmp_path,
        """
bool lookup(I64& out);
bool inRange(I64 value);
I64 outArgument(I64 base) {
    I64 offset = 0;
    if (!lookup(offset)) {
        return 0;
    }
    return base + offset;  // BAD
}
I64 passedToPredicate(I64 base, I64 offset) {
    if (!inRange(offset) || !inRange(base)) {
        return 0;
    }
    return base + offset;  // BAD
}
I64 compared(I64 base, I64 offset) {
    if (offset > 1000 || offset < -1000) {
        return 0;
    }
    return base + offset;  // OK
}
""",
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"Mod/settings.ini": "[fprime]\n"},
        {"Mod/project.cmake": ""},
        {"Mod/CMakeLists.txt": 'register_fprime_config(\n  HEADERS "K.hpp"\n)\n'},
        {"Mod/sub/CMakeLists.txt": "register_fprime_config(Mod_sub)\n"},
    ],
)
def test_constant_below_a_project_root_or_in_a_config_module_is_not_trusted(tmp_path, extra):
    files = {
        **HEADERS,
        "Mod/sub/K.hpp": '#include "Mod/Types.hpp"\nconstexpr I64 K = 1000000;\n',
        "Mod/A.cpp": '#include "Mod/sub/K.hpp"\nI64 f(U32 s) {\n    return static_cast<I64>(s) * K;\n}\n',
    }
    assert _reported(tmp_path, files) == set()
    assert _reported(tmp_path, {**files, **extra}) == {("A.cpp", 3)}


def test_call_argument_guards_an_array_index_but_not_signed_arithmetic(tmp_path):
    text = """#include "Mod/Types.hpp"
enum Status { SUCCESS, FAILURE };
Status toIndex(I32 sev, I64& index);
struct Filter {
    bool m_enabled[8];
    I64 m_base;
    void set(I32 sev, bool enabled) {
        I64 index = 0;
        if (toIndex(sev, index) == SUCCESS) {
            this->m_enabled[index] = enabled;
            this->m_base = this->m_base + index;
        }
    }
    void unguarded(I64 index) {
        I64 copy = index;
        this->m_enabled[copy] = true;
    }
};
"""
    files = {**HEADERS, "Mod/A.cpp": text}
    assert _reported(tmp_path, files, rule="cpp/fprime/unchecked-array-index") == {("A.cpp", 16)}
    assert _reported(tmp_path, files) == {("A.cpp", 11)}
