# fprime-auto-checklist

Pre-fills the **F Prime Component Development Checklist v1.2.0** (73 items) for
one component from automated evidence, and hands the remainder to a human or
LLM reviewer.

* **CodeQL** — the F Prime JPL-standard query pack (`cpp/fprime/*`, vendored
  from [nasa/fprime](https://github.com/nasa/fprime) `.github/codeql/`) plus
  one stock `codeql/cpp-queries` rule decide 31 implementation items.
  Requirement coverage (1.1-1.6) is a reviewer judgement (`REVIEW`, rule CL-6):
  no column or keyword convention is imposed on the requirements table.
* **Check scripts** — the `component-checks` scripts (vendored from
  [nasa/fprime-actions](https://github.com/nasa/fprime-actions)) decide 37
  requirements / design / build / close-out items from the FPP model, the SDD,
  CMake files, build output and GitHub CI.
* **Review** — 5 items no tool can prove (ISR enable ordering, interrupt
  init, units in names, implementation-vs-SDD, boundary tests) are emitted as
  `🔵 REVIEW` with the rule a reviewer should apply.  Running on hardware
  (5.3) is attested by a `docs/hardware-run.md` record that the tool checks.

Where a script covers an item that also has an LLM-quality residue, the
script verdict is taken as sufficient: 1.1 (R9/R1), 2.1 (SDD grade), 2.4
(D10), 3.10 (float rules), and 5.4 "SDD reflects the final state" (D7/D8/D9
consistency with the FPP model plus the structural SDD grade are the objective
proxy for "accurately reflects").

## Install

```bash
python3 -m pip install git+https://github.com/LeStarch/fprime-auto-checklist.git
```

Python ≥ 3.10, **no third-party Python dependencies**.  For the CodeQL items
install the [CodeQL CLI](https://github.com/github/codeql-cli-binaries/releases)
(≥ 2.20) on your `PATH` (or pass `--codeql`); it is *not* bundled — see
[Licensing](#codeql-licensing).  For the FPP/build items activate the
project's `fprime-venv` so `fpp-check`, `fpp-depend` and `fprime-util` are on
`PATH`.

## Use

```bash
cd my-fprime-project
fprime-util generate                      # build cache (locs.fpp) for the FPP checks
fprime-auto-checklist run --module Svc/MyComponent -o MyComponent-checklist.md --json-output results.json
```

`run` will

1. check the project's license (see below), create a CodeQL database by
   tracing `fprime-util build` (or reuse `--codeql-db` / `--sarif`), install
   the vendored pack's dependency (`codeql/cpp-all`, downloaded from the
   public GitHub package registry) and run the checklist rules;
2. run the model/doc/source checks in-process; add build-level checks with
   `--build` (`I2` warnings, `U4` leaks, `U5` coverage, and `C1` with
   `--deployment`), `U1` with `--artifacts-dir`, `C3` when `GITHUB_TOKEN` is
   set (repo/sha default to `origin`/`HEAD`);
3. write the checklist Markdown with every item marked

   | Status | Meaning |
   |---|---|
   | 🟢 YES | verified by a tool (or attested by the checked hardware-run record) |
   | 🟠 NO | a tool found a violation; the Notes column lists each one (file:line) |
   | ⚪ N/A | the model declares nothing the item concerns (e.g. no state machines) |
   | 🔵 REVIEW | needs a human/LLM; Notes carries the review rule |
   | ⚫ UNCHECKED | the deciding tool did not run (no build, no CodeQL, no token, …); Notes says why |

   and a **Hand-off** section listing what is left for the reviewer.

Exit codes: `0` no item is NO; `1` at least one item is NO; `2` usage error;
`3` CodeQL was requested (no `--skip-codeql`) but could not run — license gate
refused, CLI missing, or database/analysis failed — so its items are
UNCHECKED.

Useful variants:

```bash
fprime-auto-checklist run --module Svc/X --skip-codeql           # scripts only
fprime-auto-checklist run --module Svc/X --codeql-db ../db        # reuse a database
fprime-auto-checklist run --module Svc/X --sarif codeql.sarif     # reuse an analysis
fprime-auto-checklist run --module Svc/X --build --deployment Ref -j8
fprime-auto-checklist items                                       # item → evidence map
fprime-auto-checklist license-check --project .                   # CodeQL terms gate only
```

Each check is also a stand-alone CLI with the upstream conventions
(`--module`, `--json-output`, `FAIL:` lines, exit 0/1/2):

```bash
python3 -m fprime_auto_checklist.checks.check_sdd_port_table --module Svc/X
```

CodeQL results in autocoded files (`build-fprime-*/…Ac.cpp`) are set aside and
counted in the header, not charged to the component.

## clang-tidy mode (no CodeQL, no network)

The same `cpp/fprime/*` rules are available as native clang-tidy checks
(`native/`, loaded with `clang-tidy --load`), for projects that cannot use the
CodeQL CLI (closed source without GHAS) or must run fully offline:

```bash
cmake -S native -B native/build -DClang_DIR=/usr/lib/llvm-15/lib/cmake/clang && cmake --build native/build
fprime-util generate -DCMAKE_EXPORT_COMPILE_COMMANDS=ON && fprime-util build
fprime-auto-checklist run --analyzer clang-tidy --module Svc/MyComponent -o MyComponent-checklist.md
```

`--analyzer clang-tidy` runs the plugin over the module's translation units
from `compile_commands.json` (`--compile-commands` to point elsewhere;
`--clang-tidy`/`--tidy-plugin` or `$CLANG_TIDY`/`$FPRIME_TIDY_PLUGIN` to pick
the binaries) and writes `checklist.sarif` with CodeQL's rule ids
(`cpp/fprime/<rule>`), one result per finding and content-based
`partialFingerprints`, so the SARIF can be uploaded to code scanning and
individual alerts dismissed through the GitHub API exactly as today.  Nothing
in this mode contacts the network; wrap it in `unshare -rn`/`--network none`
for belt-and-braces.  The plugin must be loaded by the clang-tidy of the LLVM
major it was built against (15 tested).

### Suppressing a finding in source

A finding judged not to be a defect is marked in the source, on the line
directly above it, and only in this form:

```cpp
// NOLINTNEXTLINE(fprime-loop-bounds): bounded by the size of m_table
```

The check name must be exact (several may be listed, comma-separated; no
globs, no empty list) and the reason after the colon is required (10
characters or more).  A suppressed finding is not dropped: it is written to
the SARIF with `suppressions: [{kind: inSource, justification}]`, does not
count against its row, and is listed in the row's note
("`<rule>` 1 suppressed in source: file:line (reason)").  Every other
`NOLINT` form that would cover a check the tool runs (trailing `NOLINT`,
`NOLINTBEGIN`/`NOLINTEND`, no check name, a glob, no reason) suppresses
nothing and is reported as `cpp/fprime/suppression-format` under row 3.37, as
is a suppression whose check reports nothing on the next line.  The tool
hides `NOLINT` from clang-tidy through a VFS overlay and applies the
suppressions itself; the sources are not modified.

Convergence with CodeQL is tested three ways: `tests/test_convergence.py` runs
every vendored CodeQL fixture (`codeql/fprime-queries-tests/*/test.cpp`)
through the matching check and requires the same flagged lines (43/43); the
same test runs the adversarial tier (`codeql/fprime-queries-tests-adversarial/`,
hand-written inputs per check — macros wrapping the construct, templates,
lambdas, explicit casts, labels, `do`/`while`, ternaries, references aliasing
guarded values — whose `.expected` CodeQL itself produced via
`native/test/adversarial.py learn`; 43/43); and
`tools/compare_sarif.py codeql.sarif clang-tidy.sarif --common-rules` diffs
two full runs finding by finding.  Where CodeQL is wrong the port does not
mirror it: each such case is listed in the fixture's `divergence.txt`
(`-line reason` for a CodeQL false positive, `+line reason` for a false
negative) and the oracle applies it, so the CodeQL-generated `.expected` stays
untouched and a stale entry fails the test.  Current divergences:
`[[fallthrough]];` is a fall-through annotation; `#define ONE() 1` is a
function-like macro, not a constant; a call through a const-qualified
function-pointer *variable* is a const call; an `if`/`switch` whose condition
reads a field gates a cyclic event even inside `&&`/`||`; an array-typed
parameter is a pointer that must be checked before use; a signed product or
sum whose worst case over its operand types fits the result type cannot
overflow.  On nasa/fprime the two engines agree on
~81% of findings; the residue is CodeQL's global call-graph purity analysis
(`no-boolean-side-effects`), its range analysis (`signed-overflow`),
cross-translation-unit deferred command responses, and CodeQL's reporting of
template-instantiation literals at the template's line (`magic-numbers`).  A literal that is
the whole array subscript (`a[14]`) is not a magic number; `a[n + 14]` is.

`signed-overflow` (clang-tidy mode) does not report a signed `+`, `-` or `*`
whose exact worst-case range fits the type it is computed in and every integer
type the result is then converted to (return, initialisation, assignment,
argument, cast; also through `?:` and the comma operator).  The rules:

* Only a type spelled with a fixed-width name (`I8`..`I64`, `U8`..`U64`,
  `[u]intN_t`, `bool`) has a range.  `int`, `long`, `size_t`, `ptrdiff_t`,
  enumerations and configurable typedefs (`FwIndexType`, `FwSizeType`,
  `PlatformIntType`, ...) have none, also when they alias a fixed-width type,
  so arithmetic on them or computed in them is never proved.
* An operand is narrowed below its type only when it is an integer literal, or
  a `const`/`constexpr` fixed-width integer or an enumerator whose initialiser
  is built from literals and other such constants with `+ - *`.
* Such a constant is trusted only when it is written in a file under the
  analysed source's own directory, outside any macro and any `#if`/`#ifdef`
  region (an include guard aside), with no conditional inside its declaration.
  It is not trusted when the path contains `config` or `cfg`, when its
  directory or a parent up to the analysed one registers a configuration
  module (`register_fprime_config`), or when the analysed directory is a
  project or repository root (`settings.ini`, `project.cmake`, `.git`).
* A parameter, a non-const, volatile or weak variable, a member field, a
  template-dependent value, a call result, a shift, a division and a
  conditional are bounded by their type only.
* An expression that contains an operation accepted this way must itself be
  accepted this way or it is reported: the shortcuts below do not apply to it.

Known limits, inherited from the CodeQL query and unchanged: an operation is
not reported when an operand is an integer or character literal (`a + 1`,
`a * 1000000`), when it is a compound assignment (`+=`, `*=`), an increment
or decrement, a unary minus, or a shift, when its result is converted to an
unsigned type, when both operands are narrower than the result or are
constants, or when an operand was read in an earlier condition or assertion
on the way to it.  The last is why a pointer difference `ptr - base` is
reported unless one of the two pointers was tested or asserted beforehand; it
is never proved by range.

For `signed-overflow` (clang-tidy mode) an operand counts as read in an
earlier condition only when the condition reads it directly: an argument of a
call in the condition, such as an out-argument or `ok(x)`, is not a check.
The other guard checks (`division-guard`, `float-division-guard`,
`unchecked-array-index`, `checking-parameter-values`) still accept it, so
`if (toIndex(sev, index) == OK) { a[index] = v; }` is not reported.

`command-response` accepts a handler that responds on every path, stores the
opcode and sequence number in two members, or passes a record holding both
to a call (such as a state machine `sendSignal`) or stores it in a member.  The
record may be built from both, or be a local filled in with both by setters or
field assignments before it is passed on.  It shows that the pair leaves the handler,
not that a response is later sent: a callee that drops the record, or members
that are never read back, are not detected.  A pair stored in an array slot
(`m_slots[i].m_op = opCode`) or passed by pointer is reported although it is kept.

## CodeQL licensing

The CodeQL CLI is distributed under the
[GitHub CodeQL Terms and Conditions](https://github.com/github/codeql-cli-binaries/blob/main/LICENSE.md).
They allow using the CLI to *"perform analysis on the Open Source Codebase"*
— a codebase released under an OSI-approved license — and, when that codebase
is hosted on GitHub.com, to generate databases in CI/CD.  Analysis of any
other codebase requires a GitHub Advanced Security license, and the CLI may
not be redistributed.  Accordingly:

* this package does **not** bundle or download the CLI;
* `run` refuses to create a database or analyze unless an OSI license file is
  found at `--project`, or the operator attests with
  `--codeql-license-ack open-source` (OSI-licensed code without a detectable
  license file) or `--codeql-license-ack ghas` (covered by GHAS);
* the vendored query pack is Apache-2.0 (nasa/fprime); its dependency
  `codeql/cpp-all` and the stock `codeql/cpp-queries` pack are MIT-licensed
  (GitHub) and are fetched from the public GitHub container registry at
  analysis time (`--download`), pinned by the committed
  `codeql-pack.lock.yml` and `STOCK_QUERIES_VERSION`.

## Development

```bash
python3 -m pip install -e ".[dev]"
ruff check . && python3 -m pytest
codeql pack install codeql/fprime-queries-tests --additional-packs=src/fprime_auto_checklist/queries
codeql test run codeql/fprime-queries-tests --additional-packs=src/fprime_auto_checklist/queries   # query unit tests
tools/vendor.sh ../fprime ../fprime-actions   # refresh vendored sources; then update VENDORED.md
```

To try the tool on the bundled `tests/fixtures/Svc/Widget` component, copy
`tests/fixtures` out of this git checkout first: its `docs/hardware-run.md`
carries a placeholder commit id, which check C2 (5.3) rightly rejects inside a
real repository (the tests do this via `_copy_widget`).

Layout: `src/fprime_auto_checklist/checklist.py` (items + evidence map),
`codeql.py` (license gate, CLI driver, SARIF scoping), `clang_tidy.py`
(plugin driver, SARIF conversion), `native/` (the clang-tidy checks and their
fixture oracle `native/test/run_fixtures.py`), `runner.py` (check
orchestration), `results.py` (verdict composition), `render.py`, `cli.py`;
vendored code under `queries/` and `checks/` (see `VENDORED.md`, `NOTICE`).

## License

Apache-2.0 (see `LICENSE`, `NOTICE`).

## Stage-gated review (`--stage`, `decide`)

The checklist is filled in three passes of the development process, each driven
by a skill in `.github/skills/`:

| Stage | When | Sections due | Skill |
|---|---|---|---|
| `design` | after the SDD and FPP model are approved | 1 Requirements, 2 Design | `fprime-checklist-design` |
| `implementation` | after the code and unit tests | 1–4 | `fprime-checklist-implementation` |
| `closeout` | after system testing / run-for-record | all, plus an audit of every tool-decided row | `fprime-checklist-closeout` |

```bash
fprime-auto-checklist run --module Svc/X --analyzer clang-tidy --stage design -o checklist.md
fprime-auto-checklist decide --checklist checklist.md --item 1.4 --status YES --note "REQ-003 bounds the buffer."
fprime-auto-checklist run --module Svc/X --analyzer clang-tidy --stage implementation --previous checklist.md -o checklist.md
```

`run --stage` marks REVIEW rows of later sections *deferred* and writes the
**review queue** — the rows to decide now — to the Hand-off section: undecided
REVIEW rows of the due sections, carried decisions whose section inputs changed
(`stale`), and at close-out the tool's NO / UNCHECKED rows (`read`: open the
finding, override only when the tool is wrong — a tool YES is accepted as is).

**The Markdown is the only record.** Every Status cell carries its decision
stamp: `🟢 YES @508b1a3a39b1` (decided by the tool at that commit),
`🟢 YES @508b1a3a39b1 by review` (a row the tool left at REVIEW, decided by the
reviewer) or `🟠 NO @508b1a3a39b1 overridden by reviewer` (the reviewer replaced
the tool's verdict). `decide` rewrites the table from the Markdown — it is never
hand-edited — and a justification goes in Notes only where a reader could not
otherwise tell why: an override, or a reviewer's NO / N/A (one clause). A
reviewer's YES carries no note; a tool NO keeps the tool's own finding. On the
next `run --previous`, `by review` rows carry (flagged `STALE:` and re-queued
when the inputs their section judges changed since the stamped commit) and an
override holds while those inputs are unchanged and the tool still disagrees —
otherwise the tool's verdict stands again. `--from decisions.json` records a
batch (`[{"id", "status", "notes": [..]}]`). The evidence behind every tool
row (check records, SARIF) is written to the work dir (`checks.json`, or
`--json-output`), not beside the checklist; a pre-0.2 `checklist.json` sidecar
beside `--previous` is still read once to migrate its decisions
(`--previous-json`).

The checker performs exactly one build itself: `fprime-util generate` (when no
`compile_commands.json` exists) and `fprime-util build` of the module, which
the clang-tidy analysis needs; that build's output answers I2 (3.2). Every
other performed step — unit-test run, coverage, leak check, topology build,
hardware run, CI — is read from what the development process already produced
(`coverage/summary.txt`, `docs/hardware-run.md`, the CI status) and is left
`UNCHECKED "not done yet"` otherwise; the tool never runs them unless
`--build` is given explicitly. `--no-prepare-build` disables the one build.

## Carrying reviewer decisions forward

`run --previous <earlier-checklist.md>` reads an earlier rendering of the same
checklist. Rows stamped `by review` keep the reviewer's status and notes; rows
stamped `overridden by reviewer` keep the override while the tool still
disagrees; tool rows are always recomputed. Staleness is judged per section —
section 1 (requirements) the SDD, section 2 (design) the SDD and FPP model,
section 3 (implementation) the non-test sources, section 4 (unit testing) the
`test/ut` sources — from the per-section fingerprints in the rendered header
when both sides have them, else from a `git diff` of that section's files
between the stamped commit and HEAD. A stale review row is flagged `STALE:` and
re-queued; a stale override is dropped (the tool's verdict stands until the
reviewer overrides again).

## External References table (item 1.8)

Item 1.8 asks whether external interface or functional requirements live in
other documents (ICDs, datasheets, FDDs).  The SDD states this in a table:

```markdown
## External References
| Document | Identifier / Revision | Type | Governs |
|---|---|---|---|
| Infineon CY15B102QN datasheet | 002-26764 Rev. *D | Datasheet | command set, write-enable sequence |
```

`Type` is Datasheet / ICD / FDD / Standard / Other; a single `None` row is the
explicit waiver.  D9 copies the rows into the 1.8 note.  An SDD that only cites
a document inline (`datasheet 002-26764 Rev. *D`) still passes, with the note
"no External References table; cited inline"; an SDD with neither fails.
