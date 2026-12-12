typedef unsigned int U32;
namespace Fw { void SwAssert(int); }
#define FW_ASSERT(cond, ...) ((cond) ? static_cast<void>(0) : Fw::SwAssert(__LINE__))
enum { SLOT = 2 };
struct Obj { U32 x; };
struct Holder {
  U32 m_arr[8];
  U32 m_idx;
  U32 member() {
    U32 r = m_arr[m_idx];
    if (m_idx < 8) { r += m_arr[m_idx]; }
    return r;
  }
};
U32 cases(U32 param, U32* p, bool c, U32 (&ref)[4]) {
  U32 arr[8];
  U32 grid[2][2];
  Obj objs[3];
  U32 i = param;
  U32 r = arr[i];
  r += arr[param];
  r += p[i];
  r += ref[i];
  if (i < 8) { r += arr[i]; }
  if (c) { if (i < 8) { r += arr[i]; } }
  r += arr[i];
  FW_ASSERT(i < 8);
  r += arr[i];
  U32 j = param;
  r += arr[j + 1];
  r += arr[(U32)j];
  r += arr[static_cast<unsigned char>(j)];
  r += arr[SLOT];
  const U32 k = 3;
  r += arr[k];
  for (U32 n = 0; n < 8; n++) { r += arr[n]; }
  U32 m = 0;
  while (true) { r += arr[m]; if (m < 7) { break; } }
  U32 a = param, b = param;
  r += grid[a][b];
  r += objs[a].x;
  U32& alias = a;
  if (a < 3) { r += objs[alias].x; }
  U32 d = param;
  r += arr[d--];
  U32 e = param;
  r += arr[e];
  if (e < 8) { r += arr[e]; }
  r += arr[e];
  U32 g = param;
  switch (g) { case 1: r += arr[g]; break; default: break; }
  U32 h = param;
  r += (h < 8) ? arr[h] : 0;
  auto l = [&arr, h] { return arr[h]; };
  r += l();
  return r;
}
template <typename T, unsigned N> T tmpl(T (&a)[N], U32 idx) { return a[idx]; }
U32 inst(U32 (&a)[4]) { U32 i = 1; return tmpl(a, i); }
U32 afterCheck(U32 param) {
  U32 arr[4];
  U32 i = param;
  U32 r = arr[i];
  if (i < 4) { r += arr[i]; }
  return r;
}

// FPP enum validity, checked values reaching the index through a copy, loop-held indexes.
namespace proven {
typedef unsigned char U8;
#include "SlotEnumAc.hpp" // struct Slot: the shape of an autocoded FPP enum, in a file named as autocode is
//
//
//
//
//
//
struct Sparse { // explicit values: valid does not mean below NUM_CONSTANTS
  enum T { LOW = 1, HIGH = 40 };
  enum { NUM_CONSTANTS = 2 };
  bool isValid() const;
  T e;
};
enum LocalSlot { LOCAL_A, LOCAL_B, LOCAL_C };
U32 hash(U32 id);
void change(Slot& slot);
void touch(U32& value);
struct Db {
  U32 m_db[Slot::NUM_CONSTANTS];
  U32 m_small[2];
  U32 m_sparse[Sparse::NUM_CONSTANTS];
  U32 m_slots[16];
  U32 get(const Slot& entry, const Slot& other) {
    FW_ASSERT(entry.isValid(), entry.e);
    U32 r = this->m_db[entry.e]; // ok: the PolyDb shape
    r += m_db[other.e]; // BAD: another object was asserted
    r += m_small[entry.e]; // BAD: the array does not hold every constant
    return r;
  }
  U32 unasserted(const Slot& entry) {
    U32 r = m_db[entry.e]; // BAD: never asserted
    return r;
  }
  U32 late(const Slot& entry) {
    U32 r = m_db[entry.e]; // BAD: asserted after the access
    FW_ASSERT(entry.isValid());
    return r;
  }
  U32 oneBranch(const Slot& entry, bool c) {
    if (c) { FW_ASSERT(entry.isValid()); }
    return m_db[entry.e]; // BAD: asserted on one path only
  }
  U32 sparse(const Sparse& entry) {
    FW_ASSERT(entry.isValid());
    return m_sparse[entry.e]; // BAD: a valid constant is 40
  }
  U32 changed(Slot entry) {
    FW_ASSERT(entry.isValid());
    change(entry);
    return m_db[entry.e]; // BAD: changed after the assertion
  }
  U32 byValue(Slot entry) {
    FW_ASSERT(entry.isValid());
    return m_db[entry.e]; // ok: a copy nothing changes
  }
  U32 onlyTested(const Slot& entry) {
    if (entry.isValid()) { m_db[0] = 1; }
    return m_db[entry.e]; // BAD: tested, not asserted
  }
  U32 negated(const Slot& entry) {
    FW_ASSERT(!entry.isValid());
    return m_db[entry.e]; // BAD: asserted invalid
  }
  U32 copied(const Slot& id) {
    FW_ASSERT(static_cast<Slot::SerialType>(id.e) < Slot::NUM_CONSTANTS, id.e);
    U8 slot = LocalSlot(id.e);
    U32 r = m_db[slot]; // ok: the Version shape
    const U32 again = static_cast<U32>(slot);
    r += m_db[again]; // BAD: a copy of a copy is not followed
    return r;
  }
  U32 copiedLocal(U32 param) {
    U32 raw = param;
    if (raw >= 3) { return 0; }
    U32 slot = static_cast<U8>(raw);
    return m_db[slot]; // ok: range check on the value copied
  }
  U32 copiedBad(const Slot& id, U32 param) {
    U8 early = static_cast<U8>(id.e);
    FW_ASSERT(id.e < Slot::NUM_CONSTANTS);
    U32 r = m_db[early]; // BAD: copied before the check
    U8 reassigned = static_cast<U8>(id.e);
    reassigned = static_cast<U8>(param);
    r += m_db[reassigned]; // BAD: reassigned after the copy
    U8 stepped = static_cast<U8>(id.e);
    stepped++;
    r += m_db[stepped]; // BAD: changed after the copy
    U8 handed = static_cast<U8>(id.e);
    touch(r);
    U32 wide = id.e;
    touch(wide);
    r += m_db[wide]; // BAD: handed out by reference
    U8 sum = static_cast<U8>(id.e + 1);
    r += m_db[sum]; // BAD: arithmetic, not a copy
    U32 raw = param;
    U32 local = raw;
    if (raw < 3) { raw = param; }
    r += m_db[local]; // BAD: the checked value is reassigned
    U32 equal = param;
    FW_ASSERT(equal != 9);
    U32 fromEqual = equal;
    r += m_db[fromEqual]; // BAD: not a range check
    return r + handed;
  }
  U32 hashed(U32 id) {
    U32 index = hash(id);
    return m_slots[index]; // BAD: a callee's return range is not trusted (the TlmChan shape)
  }
};
void held(const char* base, U32 len, bool c) {
  char name[8];
  U32 n = 0;
  for (U32 i = 0; i < len && n < static_cast<U32>(sizeof(name) - 1); i++) {
    name[n++] = base[i];
  }
  name[n] = '\0'; // ok: the WasmSequencer shape
  // Below, the bound is the right operand of && so that no condition reading the index comes
  // before the access on every path (a condition that does is accepted by the older rule).
  char full[8];
  U32 f = 0;
  for (U32 i = 0; i < len && f < sizeof(full); i++) { full[f++] = base[i]; }
  full[f] = '\0'; // BAD: f can be 8
  char twice[8];
  U32 t = 0;
  for (U32 i = 0; i < len && t < sizeof(twice) - 1; i++) { twice[t++] = 'a'; if (c) { t++; } }
  twice[t] = '\0'; // BAD: two increments in one pass
  char two[8];
  U32 w = 0;
  for (U32 i = 0; i < len && w < sizeof(two) - 2; i++) { two[w++] = 'a'; if (c) { w++; } }
  two[w] = '\0'; // ok: at most 5 + 2
  char runtime[8];
  U32 r = 0;
  for (U32 i = 0; i < len && r < len; i++) { r++; }
  runtime[r] = '\0'; // BAD: run-time bound
  char after[8];
  U32 a = 0;
  for (U32 i = 0; i < len && a < sizeof(after) - 1; i++) { a++; }
  a += len;
  after[a] = '\0'; // BAD: changed after the loop
  char nested[8];
  U32 m = 0;
  for (U32 i = 0; i < len && m < sizeof(nested) - 1; i++) { for (U32 k = 0; k < len; k++) { m++; } }
  nested[m] = '\0'; // BAD: stepped in a nested loop
  char handed[8];
  U32 h = 0;
  for (U32 i = 0; i < len && h < sizeof(handed) - 1; i++) { touch(h); }
  handed[h] = '\0'; // BAD: handed out by reference
  char before[8];
  U32 b = 0;
  before[b] = 'a'; // BAD: before the loop
  for (U32 i = 0; i < len && b < sizeof(before) - 1; i++) { b++; }
  char started[8];
  U32 s = len;
  for (U32 i = 0; i < len && s < sizeof(started) - 1; i++) { s++; }
  started[s] = '\0'; // BAD: starts at a run-time value
  char inclusive[8];
  U32 q = 0;
  for (U32 i = 0; i < len && q <= sizeof(inclusive) - 2; i++) { q++; }
  inclusive[q] = '\0'; // ok: at most 7
}
} // namespace proven

// Review rows 4 and 5: the check must prove the range, on the path to the copy, on storage nothing else names.
namespace review {
using proven::Slot;
using proven::U8;
typedef int I32;
typedef signed char I8;
struct Db {
  U32 m_db[Slot::NUM_CONSTANTS];
  U32 m_big[300];
  Slot m_slot;
  U32 m_raw;
  U32 wrongWay(U32 p) {
    U32 raw = p;
    FW_ASSERT(raw > 100);
    U32 slot = raw;
    return m_db[slot]; // BAD: asserted above, not below
  }
  U32 offByOne(U32 p) {
    U32 raw = p;
    FW_ASSERT(raw <= 3);
    U32 slot = raw;
    return m_db[slot]; // BAD: 3 is past the end
  }
  U32 otherBranch(U32 p) {
    U32 raw = p;
    if (raw < 3) { return 0; } else { U32 slot = raw; return m_db[slot]; } // BAD: copied where the check is false
  }
  U32 tooLarge(U32 p) {
    U32 raw = p;
    FW_ASSERT(raw < 1000);
    U32 slot = raw;
    return m_db[slot]; // BAD: the limit is not the array's
  }
  U32 otherValue(U32 p, U32 other) {
    U32 raw = p;
    FW_ASSERT(other < raw);
    U32 slot = raw;
    return m_db[slot]; // BAD: a lower limit, and not a constant
  }
  U32 emptyIf(U32 p) {
    U32 raw = p;
    if (raw < 3) { }
    U32 slot = raw;
    return m_db[slot]; // BAD: the check guards nothing
  }
  U32 runtimeLimit(U32 p, U32 limit) {
    U32 raw = p;
    FW_ASSERT(raw < limit);
    U32 slot = raw;
    return m_db[slot]; // BAD: run-time limit
  }
  U32 negative(I32 p) {
    I32 raw = p;
    FW_ASSERT(raw < 3);
    I32 slot = raw;
    return m_db[slot]; // BAD: a negative value passes the check
  }
  U32 narrowedCheck(U32 p) {
    U32 raw = p;
    FW_ASSERT(static_cast<U8>(raw) < 3);
    U32 slot = raw;
    return m_db[slot]; // BAD: 256 passes the narrowed check
  }
  U32 narrowedCopy(U32 p) {
    U32 raw = p;
    FW_ASSERT(raw < 300);
    I8 slot = static_cast<I8>(raw);
    return m_big[slot]; // BAD: 200 becomes negative in the copy
  }
  U32 orElse(U32 p, bool c) {
    U32 raw = p;
    if (raw < 3 || c) { U32 slot = raw; return m_db[slot]; } // BAD: reached when the check is false
    return 0;
  }
  U32 notAsserted(U32 p) {
    U32 raw = p;
    FW_ASSERT((raw < 3) ? false : true);
    U32 slot = raw;
    return m_db[slot]; // BAD: asserts the opposite
  }
  U32 assertedInvalid(const Slot& entry) {
    FW_ASSERT(entry.isValid() ? false : true);
    return m_db[entry.e]; // BAD: asserted invalid
  }
  U32 assertedEither(const Slot& entry, bool c) {
    FW_ASSERT(c ? entry.isValid() : true);
    return m_db[entry.e]; // BAD: not asserted when c is false
  }
  U32 aliasedEnum(const Slot& bad) {
    const Slot& entry = this->m_slot;
    FW_ASSERT(entry.isValid());
    this->m_slot = bad;
    return m_db[entry.e]; // BAD: the member behind the reference changed
  }
  U32 aliasedValue(U32 v) {
    const U32& raw = this->m_raw;
    FW_ASSERT(raw < 3);
    this->m_raw = v;
    U32 slot = raw;
    return m_db[slot]; // BAD: the member behind the reference changed
  }
  U32 aliasedLocal(U32 v) {
    U32 store = v;
    const U32& raw = store;
    FW_ASSERT(raw < 3);
    store = 9;
    U32 slot = raw;
    return m_db[slot]; // BAD: a local reference is not followed
  }
  U32 proven(U32 p, I32 q, const Slot& id) {
    U32 raw = p;
    FW_ASSERT(raw < 3);
    U32 a = raw;
    U32 r = m_db[a]; // ok: asserted below the size
    U32 second = p;
    FW_ASSERT(3 > second);
    U8 b = static_cast<U8>(second);
    r += m_db[b]; // ok: mirrored
    U32 third = p;
    FW_ASSERT(third <= 2);
    U32 c = third;
    r += m_db[c]; // ok: inclusive limit inside the array
    I32 fourth = q;
    FW_ASSERT(static_cast<U32>(fourth) < 3);
    U32 d = static_cast<U32>(fourth);
    r += m_db[d]; // ok: compared as unsigned, a negative value fails
    U32 fifth = p;
    if (fifth < 3) { U32 e = fifth; r += m_db[e]; } // ok: copied where the check is true
    U32 sixth = p;
    if (sixth < 3 && r > 0) { U32 f = sixth; r += m_db[f]; } // ok
    FW_ASSERT(static_cast<Slot::SerialType>(id.e) < Slot::NUM_CONSTANTS, id.e);
    U8 g = static_cast<U8>(id.e);
    r += m_db[g]; // ok: const reference parameter
    return r;
  }
};
} // namespace review
// Review row 10: an index used inside a condition is a use, not a check.
namespace conditions {
struct Chan {
  U32 m_flat[8];
  U32 doHash(U32 id) const;
  U32 inIf(U32 id) {
    U32 index = this->doHash(id);
    if (m_flat[index]) { // BAD: the condition reads the element
      return m_flat[index]; // BAD
    }
    return 0;
  }
  U32 inWhile(U32 id) {
    U32 index = this->doHash(id);
    U32 r = 0;
    while (m_flat[index] != 0) { r++; break; } // BAD
    return r;
  }
  U32 inTernary(U32 id) {
    U32 index = this->doHash(id);
    return m_flat[index] ? 1 : 0; // BAD
  }
  U32 inAnd(U32 id, bool c) {
    U32 index = this->doHash(id);
    if (c && m_flat[index]) { return 1; } // BAD
    return 0;
  }
  U32 checked(U32 id) {
    U32 index = this->doHash(id);
    if (index < 8 && m_flat[index]) { // ok: checked first
      return m_flat[index]; // ok
    }
    U32 other = this->doHash(id);
    FW_ASSERT(other < 8);
    if (m_flat[other]) { return 1; } // ok: asserted
    return 0;
  }
};
} // namespace conditions
namespace round2 {
struct Msg { // not an FPP enum: isValid() says nothing about `kind`
  enum Kind { K0, K1, K2 };
  Kind kind;
  U32 crc;
  bool isValid() const { return crc == 7; }
};
struct NoCount { // field `e` of nested `T`, but no NUM_CONSTANTS
  enum T { A, B, C };
  T e;
  bool isValid() const;
};
struct Outer { enum T { A, B, C }; };
struct Borrowed { // `e` is another class's enum
  enum { NUM_CONSTANTS = 3 };
  Outer::T e;
  bool isValid() const;
};
#include "FppEnumAc.hpp" // struct Fpp: the generated shape
//
//
//
//
//
struct Db {
  U32 m_arr[3];
  U32 msg(const Msg& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.kind]; // BAD: any struct with an enum field
  }
  U32 noCount(const NoCount& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.e]; // BAD: no NUM_CONSTANTS
  }
  U32 borrowed(const Borrowed& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.e]; // BAD: not the class's own enum
  }
  U32 fpp(const Fpp& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.e]; // ok: FPP enum shape
  }
};
} // namespace round2
namespace round3 {
bool rng();
const U32 N = 4;
struct Jumps {
  U32 m_n[4];
  U32 backward() {
    U32 n = 0;
    while (rng() && (n < N - 2)) { n++; again: n++; if (rng()) { goto again; } }
    return m_n[n]; // BAD: the goto repeats the step without the condition
  }
  U32 label() {
    U32 n = 0;
    while (rng() && (n < N - 1)) { again: n++; }
    if (rng() && n < 100) { goto again; }
    return m_n[n]; // BAD: the loop body is entered from outside
  }
  U32 duff(U32 k) {
    U32 n = 0;
    switch (k) {
      default:
        while (rng() && (n < N - 1)) {
          case 1: n++;
        }
    }
    return m_n[n]; // BAD: a case label enters the loop body past the condition
  }
  U32 plain() {
    U32 n = 0;
    while (rng() && (n < N - 1)) { n++; }
    return m_n[n]; // ok: one step under the condition
  }
  U32 switchInside(U32 k) {
    U32 n = 0;
    while (rng() && (n < N - 1)) {
      switch (k) { case 1: n++; break; default: break; }
    }
    return m_n[n]; // ok: the switch is inside the loop; it can only skip the step
  }
};
} // namespace round3
namespace round4 {
using proven::Slot;
class Fake { // hand-written in the FPP shape: nothing says isValid() means in range
 public:
  enum T { A, B, C };
  enum { NUM_CONSTANTS = 3 };
  bool isValid() const { return true; }
  T e;
};
#include "Spoof.hpp" // struct Spoof: the same, under a `#line` directive naming an Ac.hpp file
struct Mine : public Slot { bool isValid() const { return true; } }; // hides the generated isValid()
struct Db {
  U32 m_arr[3];
  Slot m_slots[2];
  U32 fake(const Fake& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.e]; // BAD: the class is not autocode
  }
  U32 spoof(const Spoof& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.e]; // BAD: the file is not named Ac.hpp, whatever `#line` says
  }
  U32 mine(const Mine& m) {
    FW_ASSERT(m.isValid());
    return m_arr[m.e]; // BAD: the isValid() asserted is not the generated one
  }
  U32 aliased(Slot& s) {
    Slot& r = s;
    FW_ASSERT(s.isValid());
    r.e = static_cast<Slot::T>(7);
    return m_arr[s.e]; // BAD: changed through a reference after the assertion
  }
  U32 other(U32 i, U32 j) {
    FW_ASSERT(m_slots[j].isValid());
    return m_arr[m_slots[i].e]; // BAD: another element was asserted
  }
  U32 real(const Slot& s) {
    FW_ASSERT(s.isValid());
    return m_arr[s.e]; // ok: autocoded enum asserted valid
  }
};
} // namespace round4
namespace round4loops { // attacks of our own on the loop-held index
bool rng();
struct Db {
  U32 m_n[4];
  U32 lambda() {
    U32 n = 0;
    while (rng() && (n < 3)) {
      auto f = [&]() { n++; };
      f();
      f();
      f();
    }
    return m_n[n]; // BAD: the one written step runs three times a pass
  }
  U32 doWhile() {
    U32 n = 3;
    do {
      n++;
    } while (rng() && (n < 3));
    return m_n[n]; // BAD: the first pass is not guarded by the condition
  }
  U32 either() {
    U32 n = 0;
    while (rng() || (n < 3)) {
      n++;
    }
    return m_n[n]; // not reported (main and CodeQL neither): the base rule takes any comparison of the index in a condition as its check; the loop proof refuses `||`
  }
  U32 inCondition() {
    U32 n = 0;
    while ((n++ < 3) && rng()) {
      n++;
    }
    return m_n[n]; // not reported (main and CodeQL neither): same base rule; the loop proof refuses a step in the condition
  }
  U32 negated() {
    U32 n = 0;
    while (rng() && !(n < 3)) {
      n++;
    }
    return m_n[n]; // BAD: the bound is negated
  }
  U32 plain() {
    U32 n = 0;
    while (rng() && (n < 3)) {
      n++;
    }
    return m_n[n]; // ok: at most 3
  }
};
} // namespace round4loops
// Review round 6, row 3: a const reference parameter, a member and a global name storage the
// function can change without naming it.  Their check counts only when no call and no write
// to anything stands between it and the access.  A local or a by-value parameter is changed
// only by name.
namespace round6 {
#include "FppEnumAc.hpp"
U32 raw();
extern U32 g_idx;
struct Comp {
  U32 m_tab[Fpp::NUM_CONSTANTS];
  U32 m_four[4];
  Fpp m_mode;
  U32 m_idx;
  void refresh(); // may rewrite m_mode and m_idx
  void setMode(const Fpp& m) { m_mode = m; }
  U32 a1(const Fpp& mode) { // called as a1(this->m_mode)
    FW_ASSERT(mode.isValid());
    this->m_mode.e = static_cast<Fpp::T>(raw());
    return m_tab[mode.e]; // BAD: a write between; the reference may name m_mode
  }
  U32 opaqueCall(const Fpp& mode) {
    FW_ASSERT(mode.isValid());
    this->refresh();
    return m_tab[mode.e]; // BAD: a call between
  }
  U32 setter(const Fpp& mode, const Fpp& next) {
    FW_ASSERT(mode.isValid());
    this->setMode(next);
    return m_tab[mode.e]; // BAD: a call between
  }
  U32 otherWrite(const Fpp& mode) {
    FW_ASSERT(mode.isValid());
    m_idx = 0;
    return m_tab[mode.e]; // BAD: a write to anything between refuses
  }
  U32 assertWithCall(const Fpp& mode) {
    FW_ASSERT(mode.isValid());
    FW_ASSERT(raw() < 4);
    return m_tab[mode.e]; // BAD: the second assert's condition calls
  }
  U32 inLoop(const Fpp& mode) {
    U32 r = 0;
    FW_ASSERT(mode.isValid());
    for (U32 k = 0; k < 2; k++) {
      r += m_tab[mode.e]; // BAD: the loop runs a call after this access and comes back
      this->refresh();
    }
    return r;
  }
  U32 nothingBetween(const Fpp& mode) {
    FW_ASSERT(mode.isValid());
    return m_tab[mode.e]; // ok: nothing between
  }
  U32 assertBetween(const Fpp& mode, U32 n) {
    FW_ASSERT(mode.isValid());
    FW_ASSERT(n < 4, static_cast<int>(n));
    return m_tab[mode.e] + n; // ok: a plain assert between runs nothing unless it fails
  }
  U32 byValue(Fpp mode) {
    FW_ASSERT(mode.isValid());
    this->refresh();
    return m_tab[mode.e]; // ok: a by-value parameter is this function's own
  }
  U32 local() {
    const Fpp mode = m_mode;
    FW_ASSERT(mode.isValid());
    this->refresh();
    return m_tab[mode.e]; // ok: a local copy
  }
  U32 copyOfReference(const U32& idx) {
    FW_ASSERT(idx < 4);
    this->refresh();
    const U32 v = idx;
    return m_four[v]; // BAD: a call between the check and the copy
  }
  U32 copyOfReferenceQuiet(const U32& idx) {
    FW_ASSERT(idx < 4);
    const U32 v = idx;
    return m_four[v]; // ok: nothing between
  }
  U32 memberThenCall() {
    FW_ASSERT(this->m_idx < 4);
    this->refresh();
    return m_four[this->m_idx]; // not reported, as on main: a check of a member, global or reference is taken as still holding
  }
  U32 memberThenWrite() {
    FW_ASSERT(m_idx < 4);
    m_idx = raw();
    return m_four[m_idx]; // not reported, as on main: a check of a member, global or reference is taken as still holding
  }
  U32 memberQuiet() {
    FW_ASSERT(m_idx < 4);
    return m_four[m_idx]; // ok: nothing between
  }
  U32 memberIf() {
    if (m_idx < 4) {
      return m_four[m_idx]; // ok: nothing between
    }
    return 0;
  }
  U32 memberIfCall() {
    if (m_idx < 4) {
      this->refresh();
      return m_four[m_idx]; // not reported, as on main: a check of a member, global or reference is taken as still holding
    }
    return 0;
  }
  U32 memberLoop() {
    U32 r = 0;
    for (m_idx = 0; m_idx < 4; m_idx++) {
      r += m_four[m_idx]; // ok: checked again each pass, nothing between
    }
    return r;
  }
  U32 memberLoopCall() {
    U32 r = 0;
    for (m_idx = 0; m_idx < 4; m_idx++) {
      this->refresh();
      r += m_four[m_idx]; // not reported, as on main: a check of a member, global or reference is taken as still holding
    }
    return r;
  }
  U32 global() {
    FW_ASSERT(g_idx < 4);
    this->refresh();
    return m_four[g_idx]; // not reported, as on main: a check of a member, global or reference is taken as still holding
  }
  U32 localThenCall() {
    U32 i = raw();
    FW_ASSERT(i < 4);
    this->refresh();
    return m_four[i]; // ok: a local is changed only by name
  }
  U32 localReference() {
    U32& i = m_idx;
    FW_ASSERT(i < 4);
    this->refresh();
    return m_four[i]; // not reported, as on main: a check of a member, global or reference is taken as still holding
  }
  U32 referenceParameter(const U32& idx) {
    FW_ASSERT(idx < 4);
    this->refresh();
    return m_four[idx]; // not reported (main and CodeQL neither): a parameter used as the index itself is never judged
  }
};
} // namespace round6
