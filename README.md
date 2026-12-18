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
   `--build` (`I2` warnings, `U4` leaks, `U5` coverage; `C1` also builds the
   deployments given with `--deployment`), `U1` with `--artifacts-dir`, `C3` when `GITHUB_TOKEN` is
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

FPP has one suppression, for item 3.12 (I3, data product priority
configurable).  It is written on the comment line above the container's
declaration (above its `@` annotation, if it has one):

```
# NOLINTNEXTLINE(fprime-dp-priority-configurable): never produced; FPP requires a container when a record is declared
@ Dummy container needed because a record is defined
product container Dummy default priority 0
```

The same rules apply: exact name, reason of 10 characters or more; here the
reason must also hold three different words of two letters or more.  It covers
only the container declared directly below.  A suppression never makes the
row YES: the tool cannot prove from text that a container is not used (a
macro, an included file or a helper elsewhere can request it), so a
suppressed container makes 3.12 a REVIEW row under rule `CL-9`, with the
suppression line and its reason quoted, for a reviewer to settle with
`decide`.  A container without a suppression, or with one that gives no
reason, is reported (NO) as before, and is reported even when another
container of the component is suppressed.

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
parameter is a pointer that must be checked before use.  On nasa/fprime the two engines agree on
~81% of findings; the residue is CodeQL's global call-graph purity analysis
(`no-boolean-side-effects`), its range analysis (`signed-overflow`),
cross-translation-unit deferred command responses, and CodeQL's reporting of
template-instantiation literals at the template's line (`magic-numbers`).  A literal that is
the whole array subscript (`a[14]`) is not a magic number; `a[n + 14]` is.
Floating 0, 1 and -1 (`0.0`, `1.0f`, `-1.0f`) are trivial values in
both engines, as integer 0 and 1 are; no other value was added, and a
literal in a `case` label or a `static_assert` is still reported.

`U4` (leak check, `--build`) builds the module's unit tests with
`fprime-util build --ut` and takes the tests from
`ctest --show-only=json-v1` in the unit-test build cache.  An executable
is identified by its resolved file path, never by a name.  *What is run*,
each file once: (a) every test CTest lists as registered in the module
directory or anywhere below it; (b) every executable
`<module path with underscores>_ut_exe` in the cache's `bin/*/` (the earlier
check's own lookup), whether it is there already or a target of the build
puts it there, and whether or not it is a registered test; (c) every listed
test, wherever it is registered, whose command runs one of the files of (b);
(d) every `register_fprime_ut` executable created in the module directory or
below that CTest does not list.  A listed test that only has the name of
another executable does not stand for it.  The run set is therefore a
superset of what the earlier lookup ran.  All of them are rebuilt and run in
this run; a leak or failure in any is NO, and one that cannot be rebuilt or
run (its command is not an executable this cache builds) is UNCHECKED.
*Whether a clean run counts*: two conditions, each of which can only turn a
YES into UNCHECKED.  First, CTest's list must be whole: a `CTestCustom.cmake`
or `CTestCustom.ctest` in the build cache or in the directory holding it, or
any `register_fprime_ut` executable in the build's record that CTest does
not list, makes the module UNCHECKED.  Second, the module must have a test
of its own: a `register_fprime_ut` target created in the module directory
itself (the target's directory in the build's record is exactly the module
directory), or a file of (b).  Nothing else counts: tests registered in
directories below are run and can give NO, but whatever those directories
are they never make a clean run count, so no reasoning about the directory
tree is involved.  A test added anywhere can only turn a YES into NO.
The tested module a unit test declares (`TESTED_MODULE`) is
not used: F Prime keeps it as a target property that neither CTest nor the
CMake file API reports.  Which targets `register_fprime_ut` created, and
where, is read from the build, not from the text of a `CMakeLists.txt`: the
check runs `cmake <cache>` with a CMake file API query and reads, for every
executable target, its directory and the commands that created it.  If that
record cannot be read the row is UNCHECKED.  Before a test is run its executable is
brought up to date in this run: `cmake --build <cache> --target <executable
path>` (a test not built yet has no command; the target of its name is built
first and the tests are listed again).  An executable left by an earlier
build is therefore never run as it is; a test that cannot be rebuilt this
way (build error, executable outside the cache, a generator that has no
target per output file, i.e. not Ninja) is UNCHECKED.  Each executable is
then run directly, in the working directory CMake registered (an
executable CTest does not list: the directory of its target, or the
executable's own, as the earlier check did).  CTest only
lists the tests and never runs them, so no CTest property (`ENVIRONMENT`,
`DISABLED`, `WILL_FAIL`, pass/fail regular expressions) reaches the result.  The environment is the current one without any
`GTEST_*` or `CTEST_*` variable and without `ASAN_OPTIONS`, `LSAN_OPTIONS`
and `UBSAN_OPTIONS`; `ASAN_OPTIONS` and `LSAN_OPTIONS` are then set to
switch LeakSanitizer on.  A leak or memory error the sanitizer reports is a
failure; a test that exits non-zero without one is a failure reported as a
test failure, not a leak.  UNCHECKED, never YES: the listing cannot be
obtained or read, there is not exactly one unit-test build cache, the cache
is not this checkout's own (its `CMakeCache.txt` names other sources or
another build directory, or the cache is a link to elsewhere), CMake cannot
configure it, a test does not say which directory registered it, the
module has no test of its own, or a test is `DISABLED`, has no command, is
registered with arguments (they can select what runs), has no working
directory, could not be rebuilt, or its executable is missing or not an
AddressSanitizer build.  valgrind is no longer used.

`U5` (coverage) reads the `coverage/summary.txt` that
`fprime-util check --coverage` writes.  When the run exits 0 without writing
one (gcov or gcovr failed), or a summary counts no lines, the row is
UNCHECKED "coverage not measured" with what the coverage tools reported; it
is never 0%.  A summary left by an earlier run is removed before the run.

`basic-int-types` (clang-tidy) treats an `auto` variable as on main: it is
judged by the type the compiler deduces, which keeps the typedef when the
initializer as a whole has it (`auto fuel = this->fuelGet()` with a `U64
fuelGet`).  No rule of the tool's own is added for `auto`; the fixture
`native/test/fixtures/basic_int_auto.cpp` records what is accepted and what
is reported (`auto x = 1`, a raw call, a promotion, `sizeof`, arithmetic on a
typedef operand, `(fuelParam == 0) ? 1 : fuelParam`).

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
when the inputs their section judges changed, or the previous checklist has
no fingerprint to show they did not) and an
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
section 3 (implementation) the FPP model and the non-test sources, section 4
(unit testing) the FPP model and the `test/ut` sources (the review rows of
both read the model: 3.12, 3.33, 3.38, 4.3) — from the per-section
fingerprints in the rendered header. A previous checklist with no fingerprint
line, without the section in it, or with fingerprints an older version of the
tool wrote (the format is part of the hash, so they match nothing) makes
every carried review decision `STALE:`; git is not asked instead, because a
commit comparison does not see uncommitted work. A row the previous checklist
already shows `STALE:` keeps that note on every later run, whatever the
fingerprints say, until `decide` records a new decision for it. A stale review row is flagged `STALE:` and
re-queued; a stale override is dropped (the tool's verdict stands until the
reviewer overrides again), and the row keeps an `Override dropped:` note
naming the dropped decision on every later run until `decide` overrides it
again.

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

## Added to a topology and run on hardware (items 5.2 and 5.3)

C1 (5.2) and C2 (5.3) take their CI evidence from a list checked in with the
tool, `src/fprime_auto_checklist/data/ci_deployments.json`.  The tool reads no
workflow, shell script or CMake file.  Each entry names a deployment that
nasa/fprime CI builds: its repository, the nasa/fprime workflow files that
build it, the FPP files holding its topology, the qualified name of the
deployment topology (`topology`), the branch the workflow checks out, the
events that start the workflow (`trigger`), and `hardware: true` when a job of
that workflow runs the deployment on a hardware runner (`runs_on` records what
the workflow says).  The list is maintained by hand when the workflows change.

The list applies only to a module inside an F Prime checkout: the nearest
directory above the module that holds all of `.git`, `cmake/FPrime.cmake` and
the `Fw/Types` directory.  A module anywhere else gets no evidence from the
list, and the note says why (5.2 UNCHECKED, 5.3 decided by the record alone).

For each entry the tool walks the one topology the entry names, and only that
one: its `instance` statements, and the subtopologies it names with `import`
or `instance`, transitively (read from the F Prime checkout that holds the
module, e.g. `Svc/Subtopologies`).  Another topology in the same file is not
read.  It looks for an instance whose type is the module's component.  Types
are compared by fully-qualified name, so `A.Foo` is never taken for `B.Foo`.
A component's `state machine instance` is not a component instance.

FPP is read with the FPP parser itself, not by pattern: `fpp-syntax -a` (with
`-e` for a file that has an `include`) is run on every file and its syntax
tree is walked.  `fpp-syntax` must be on `PATH` or beside the Python
interpreter, and must be the version the F Prime checkout pins
(`fprime-fpp==<version>` in its `requirements.txt`; installing that file
provides it).  When it is missing, is another version, the checkout pins none
or two different ones,
or a file does not parse, no deployment is decided: the item is UNCHECKED,
never YES or NO, and the note says why.  The walk knows a fixed set of tree
nodes.  At module level: modules, components, component instances,
topologies, and the definitions that cannot name an instance or topology
(constants, types, ports, interfaces, state machines, `locate`, `system`).  In a
topology: `instance`, `import`, `implements`, connection graphs, telemetry
packet sets and topology ports.  Any other node at module level in any file
read (for example `module template` or `expand`) leaves every deployment read
from those checkouts undecided; any other node in a topology walked leaves
that deployment undecided.

Names are resolved by FPP's rule.  Topologies and component instances are one
group of names: `instance X` and `import X` both look `X` up among the two, in
the innermost enclosing module first, then outward.  The first module that
defines the first part of the name decides, whichever kind it is, and the rest
of a qualified name is looked up inside it with no way back out (a name with a leading dot is looked up from the top
only); a component
type is resolved the same way among components.  A module reopened in another
file is the same module.  `include "file"` is replaced by the file's text
where it stands (path relative to the including file, nested includes too), so
what it defines takes the scope of the include.  A `.fppi` file is never read on its own.  Only a
`.fppi` may be included: an `include` of any other file (a `.fpp` too) leaves
every deployment read from those checkouts undecided, because the tool cannot
tell whether that file is a source of the build as well.  `locate` specifiers define
nothing and are ignored.  A subtopology that no
listed deployment names gives nothing.

A deployment is decided when everything it names can be read.  It is
undecided, and so can only leave the item UNCHECKED, when the named topology
is not in the listed file or is defined twice; when a subtopology or instance
it names, or the component type of an instance, cannot be resolved (not
defined in a file read); when a file
anywhere in the checkouts read does not parse, includes a file that cannot be
read, or holds a node the reader does not know; or when a name is defined more than once and the
definitions disagree.  A name defined more than once is
evaluated once per definition: every definition uses the component, credit;
none does, no credit, decided; some do, undecided, never a credit.

A project's configuration override is the exception.  When an external project
registers `<name>.fpp` under `CONFIGURATION_OVERRIDES` of
`register_fprime_config`, its build copies that file over the configuration
file of the same name, so the replaced file is not read for a deployment built
with it: `CdhCoreTlmConfig.fpp` overridden to make `CdhCore.tlmSend` a
`Svc.TlmPacketizer` credits TlmPacketizer and not TlmChan.  This applies only
when it is certain that the deployment's build registers the override:

- the build is the `CMakeLists.txt` nearest above the deployment's topology
  files that includes `FPrime.cmake`;
- the override is registered outside any `if`, loop, function, macro or block,
  in a CMake file that build enters through `include`, `add_subdirectory` or
  `add_fprime_subdirectory` calls that are themselves outside any of these;
- every path on the way and the override itself are written as
  `${CMAKE_CURRENT_LIST_DIR}/<path>`, and no override of the project is written
  otherwise (a variable may hold a second override of the same name);
- it is the only override of that name in the checkout, and exactly one
  configuration module, of the project or of the framework, supplies the name.

Otherwise both files stay read and the name is undecided as above.  An override
a library registers is not followed, since the build adds libraries from
`settings.ini`.

Every `.fpp` file below a checkout is read, hidden directories included,
whether or not the build uses it; a file the build takes from outside the
checkouts is not.  Only `.git`, the directories `fprime-util` generates
(`build-fprime-*`, `build-artifacts`) and the `lib/python*/site-packages` of a
Python virtual environment (`pyvenv.cfg` with a `home =` line and `bin/python`
beside `lib`, such as `fprime-venv`) are skipped, and those only when git
tracks no file in them (`git ls-files` in the repository or submodule that
holds the directory is empty): what is in them is then build output, produced
from the sources already read, and reading the copies would define every name
twice.  A directory of such a name with a tracked file is read like any other.
Every git call the tool makes runs without the `GIT_*` variables of the
caller's environment (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE`, ...), so
git answers for the directory it is asked about.
When git cannot be asked, every deployment read from that checkout is
undecided.  A file is known by its real path: one reached both through an
`include` and as a source (through a symbolic link, say) leaves the
deployments undecided.

A deployment of nasa/fprime is read from the checkout that holds the module.
A deployment of an external project is read from a local checkout,
`<dir>/<repository name>`, where `<dir>` is `--ci-projects`, else
`$FPRIME_AUTO_CHECKLIST_PROJECTS`, else `~/.cache/fprime-auto-checklist/projects`.
The tool does not clone.  A project with no checkout gives no evidence, and
the note names it.  Check the projects out with their submodules
(`git clone --recurse-submodules`): library submodules are read, since a
deployment may import their subtopologies, and when one that is needed is not
checked out the deployment is undecided and the note names the missing paths.
A copy of F Prime inside a project (any directory holding
`cmake/FPrime.cmake` and `Fw/Types`) is not read: framework definitions come
from the checkout that holds the module.

- **5.2** is YES when any listed deployment instantiates the component; the
  evidence names the instance, the deployment and the workflow, and says so
  when that workflow does not run on pull requests.  It is NO when
  every listed deployment is decided and none does, and UNCHECKED when none
  does but at least one is undecided or could not be read.
- **5.3** is decided by the hardware-run record `docs/hardware-run.md` when the
  module has one, exactly as before.  With no record, it is YES when a listed
  `hardware: true` deployment instantiates the component (the note names the
  deployment, workflow and platform), and NO otherwise, as before.

Not checked: every `.fpp` file of a checkout is read, whether or not the build
uses it, so an instance definition in an unused file counts; the tool does not
verify that the workflow still exists or
passed (item 5.4 reads the CI status).

## Running in CI (`--evidence`, `evidence`, `scan`, `summary`)

In CI the tool does not build or test anything itself. The jobs that already build, test and run
the code each write small **evidence records**, and the checklist is decided from them.

**1. Jobs write evidence** (JSON Lines, one record per fact, appended to `--output`):

```bash
fprime-auto-checklist evidence build      --build-cache build-fprime-automatic-native --status success -o ev/build.jsonl
fprime-auto-checklist evidence unit-tests --build-cache build-fprime-automatic-native-ut \
                                          --junit ctest-results.xml -o ev/ut.jsonl
fprime-auto-checklist evidence coverage   -o ev/coverage.jsonl
fprime-auto-checklist evidence deployment --name Ref --platform Linux --status success --topology Ref.Ref \
                                          --topology-file TestDeploymentsProject/Ref/Top/topology.fpp -o ev/ref.jsonl
fprime-auto-checklist evidence hardware   --name LedBlinker --platform raspberrypi --status success -o ev/hw.jsonl
```

| Record | Decides | Passes when |
|---|---|---|
| `build` | 3.2 (I2) | every unit of the directory was compiled with warnings on (`-Wall`/`-Wextra`) and `-Werror`, with no `-w` or `-Wno-error`, and the build succeeded |
| `autocode` | 2.17 (D6) | the build succeeded and its cache holds auto-coded sources (`*Ac.cpp`) generated from the directory's FPP; written by `evidence build` |
| `unit-test` | 4.1 (U1) | every test the directory registered ran and is in the job's CTest report |
| `leak` | 4.4 (U4) | those tests passed, built with AddressSanitizer, on Linux, registered without arguments or result-changing CTest properties, with no `ASAN_OPTIONS`/`LSAN_OPTIONS` set in the job; a LeakSanitizer report in any test's output fails it |
| `coverage` | 4.5 (U5) | line coverage meets `--coverage-threshold` (the job only measures) |
| `dependencies` | 3.1 (I1) | the directory's `CMakeLists.txt` lists every module its sources include, judged with the build cache (which names what the FPP model adds); written by `evidence build`, for the directories that build compiled. A dependency linked through another declared one counts as listed. Replaces a local failure found without a build cache; one found with a cache stands, and a failing record of any job decides |
| `ut-dependencies` | 4.2 (U3) | the same for the unit-test sources; written by `evidence unit-tests` |
| `deployment` | 5.2 (C1) | a built topology instantiates the component, directly or through subtopologies |
| `hardware` | 5.3 (C2) | a deployment of that name and platform that instantiates the component was built (no failed build of the pair) and ran on hardware |

With `--evidence-complete` (the run-for-record) a row no job reported is NO, not UNCHECKED: 2.17 and
5.2 as above, and 4.1, 4.4 and 4.5 for a directory with unit tests or C++ sources of its own (N/A for
one with neither). Files of a module registered in a directory below belong to that module, here and
in the two dependency checks.

Every static-analysis finding carries a `severity` (`error`, `medium`, `low`) from the SARIF level of
its rule: a clang-tidy check has the `@problem.severity` of the CodeQL query it mirrors (`error`,
`warning`, `recommendation`), `cpp/uninitialized-local` is `error`, and the suppression-format rule,
which has no query, is `medium`.

Each record carries the full commit id and the workflow, job and run that wrote it; the checklist
row quotes them. `--status` takes `pass`/`fail` or a GitHub step outcome and has no default: pass
`${{ steps.<id>.outcome }}`. Run `evidence unit-tests` in the job that ran the tests, with the same
`env`: the sanitizer options it checks are those of its own environment.

A record speaks about the module whose directory it names. A `test/` directory below a module
counts for that module's unit-test, leak and coverage rows, never for its build; a nested module
never speaks for its parent.

**2. The checklist reads them:** `run --evidence ev/ --sha <commit>` (default: `HEAD`).

- A check with no record stays UNCHECKED. Missing evidence is never a YES.
- Only records of exactly that commit are used.
- In the run-for-record (`--evidence-complete`, or `--evidence-deployment NAME` for each
  deployment build it must have) the builds have run, so what none reported is NO: 5.2 for a
  component no deployment instantiates (a named deployment that did not report is named in the
  row), and 2.17 for an FPP model no build reported auto-code for.  Without either flag (a pull
  request, a local run) 5.2 stays UNCHECKED.  2.17 is decided alike there once any build has
  reported auto-code: NO for a directory whose own build passed and reported none, UNCHECKED while
  its build has not reported; the local `fpp-check` alone is a YES only with no auto-code
  evidence at all.
- Human evidence is kept. `docs/hardware-run.md`, `decide` decisions, overrides and audits
  (`--previous`) work as without `--evidence`. When a local result and CI disagree the row is NO
  and quotes both.
- With `--evidence`, the built-in list of CI-built deployments is not consulted for 5.2/5.3: only
  a deployment that was built (and run) by a job counts. Without `--evidence` nothing changes.

**3. Static analysis for the whole project:** `scan` runs the clang-tidy plugin once over every
translation unit and writes one SARIF file, which `run --sarif` and `summary --sarif` scope to each
module. A component with a translation unit the scan could not parse is UNCHECKED on the analysis
rows, not YES. One with no translation unit of its own (headers only) is judged from its headers
when fully analysed translation units read every file of the component, headers and sources
(those under `test/` aside);
otherwise, and when it has none in the scan at all, it is UNCHECKED too.

Where CodeQL also runs, its findings can be fed in for a named list of rules, those where it is
known to see more than clang-tidy:

```bash
fprime-auto-checklist scan -o checklist.sarif --markdown scan.md \
    --feed-sarif codeql-results/ --feed-rule cpp/fprime/jpl-c/no-boolean-side-effects
```

A finding both engines report appears once; a finding suppressed in source with a reason is not
re-opened by the other engine; each result of a fed rule is marked
`properties.engines`: `both`, `clang-tidy-only` or `codeql-only`. `merge-sarif` does the same for
a scan that already ran.

Scans of the same checkout made on several platforms (Linux and macOS, say) are joined with
`union-sarif --sarif linux.sarif --sarif macos.sarif -o checklist.sarif`. A finding of either scan
counts, and appears once; a directory only one platform builds is covered by that platform's
scan; a translation unit that failed to analyse on any platform leaves its component unchecked.
A scan that cannot be read fails the command.

**4. Pull requests get a summary, the nightly gets the record.** `summary` reads the checklist
JSON of every module plus the evidence and writes a Markdown report with only:

- rows that stopped being YES (to NO, UNCHECKED, REVIEW, or gone) or turned NO to YES against the
  published checklists of the base branch (`--baseline`; not for a component that has none), in
  the components the changed files can reach;
- NO rows of the components whose files the pull request changes (`--changed-files`);
- components whose line coverage dropped by more than `--coverage-drop` points (default 1), among
  the components the changed files can reach.

The changed files reach the components that own one and every component built with one of those:
`dependencies` and `ut-dependencies` records name the module directories each links
(`modules`), followed transitively.  A component with a failed build or test is reached as well,
since the records may not name all it uses.  A changed file outside
every component (`cmake/`, `requirements.txt`) reaches all of them, except documentation
(`docs/`, `.md`, `.rst`, `LICENSE*`), `.github/` and top-level
dot-files, which reach none.  A row that differs anywhere else is not the pull request's
doing: it is left out of the report, printed as a workflow warning and returned as
`unrelated_rows` in `--json-output`.  Row 3.37 is decided from `--sarif` (the scans of every
platform joined), which can add findings to the result of the job that filled the checklist.

`--expect-no-change` exits 4 if the report would list any row, in any component: run on a
commit's own artifacts against the record of that commit, it checks that the record and the
summary decide alike.

Evidence is used for a checklist only when it is of the commit that checklist was filled at.

`summary` executes nothing from the pull request: it only reads JSON, so it can run in the
privileged job that posts the comment. The nightly run-for-record runs `run --previous
docs/checklist.md --evidence ...` per module and publishes the result.
