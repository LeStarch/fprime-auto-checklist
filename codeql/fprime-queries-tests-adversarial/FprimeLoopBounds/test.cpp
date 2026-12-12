typedef unsigned int U32;
struct Comp {
  U32 m_limit;
  void run(U32 n, bool c, U32 (&arr)[16]) {
    U32 i = 0;
    for (U32 a = 0; a < 8; a++) { }
    for (i = 0; i < n; i++) { }
    for (i = 0; i < n; i++) { n++; }
    while (i < 10) { if (c) { i++; } }
    while (i < 10) { i += 2; }
    while (i < 10) { i = i + 1; }
    while (i < 10) { i = i + n; }
    while (true) { if (c) { break; } }
    while (1) { if (c) { break; } }
    for (;;) { if (c) { break; } }
    while (c) { c = false; }
    while (i > 0) { i--; }
    while (i > 0) { i -= 1; }
    while (i > 0) { i = i - 1; }
    while (i != 0) { i--; }
    while (i < 10 && c) { i++; }
    for (i = 0; i < 'z'; i++) { }
    const U32 limit = 4;
    for (i = 0; i < limit; i++) { }
    for (i = 0; i < m_limit; i++) { }
    for (i = 0; i < m_limit; i++) { m_limit--; }
    for (i = 0; i < 10; ) { arr[i++] = 0; }
    for (i = 0; i < 10; i++) { if (c) { break; } }
    while (i < 10) { if (c) { continue; } i++; }
    do { i++; } while (i < 10);
    while (10 > i) { i++; }
    while (i < n) { i++; n--; }
    while (i < 10) { i++; i--; }
    for (U32 v : arr) { (void)v; }
    // @non-terminating@
    while (c) { }
    for (i = 0; i <= 10; i++) { }
    for (i = 0; i < 10; i += 0) { }
    for (i = 0; i < 10; i = i + 0) { }
    for (i = 10; i > 0; i = i - 2) { }
    for (i = 0; i < 10; i *= 2) { }
    for (U32 x = 0, y = 0; x < 10 && y < 10; x++) { y++; }
    for (i = 0; i < 10; i++) { for (U32 j = 0; j < i; j++) { } }
    while (c && i < 10) { c = false; }
    while (i < 10) { i++; if (c) { i = 0; } }
    for (i = 0; i < sizeof(arr); i++) { }
    for (i = 0; i < n + 1; i++) { }
  }
};
template <typename T> void tmpl(T n) { for (T i = 0; i < n; i++) { } while (true) { break; } }
void inst() { tmpl(3u); }

// Iterator walks and constant-capped bounds.
#define FW_MIN(a, b) (((a) < (b)) ? (a) : (b))
namespace std {
template <typename T> const T& min(const T& a, const T& b) { return (b < a) ? b : a; }
}
namespace walks {
struct Entry {
  U32 value;
  bool same(const Entry& other) const { return value == other.value; }
};
} namespace Fw { using walks::Entry; struct Iter {
  const Entry* m_at;
  bool operator!=(const Iter& other) const { return m_at != other.m_at; }
  Iter& operator++() { ++m_at; return *this; }
  Iter operator++(int) { Iter old = *this; ++m_at; return old; }
  Iter& operator--() { --m_at; return *this; }
  const Entry& operator*() const { return *m_at; }
  const Entry* operator->() const { return m_at; }
};
template <class T, int N> struct ArraySet {
  Entry m_entries[8];
  U32 m_size;
  Iter begin() const { return Iter{m_entries}; }
  Iter end() const { return Iter{m_entries + m_size}; }
  U32 getSize() const { return m_size; }
  void insert(const Entry& e) { m_entries[m_size++] = e; }
  void clear() { m_size = 0; }
}; } namespace walks { using Fw::Iter; using ArraySet = Fw::ArraySet<Entry, 8>; // an F Prime fixed-capacity container
void take(ArraySet& s);
void advance(Iter& it);
enum { MAX_ITEMS = 8 };
struct WalkerBase { // stands for the autocoded base: it cannot name a member of the derived class
  void report(U32 v);
};
struct Walker : public WalkerBase {
  ArraySet m_set;
  ArraySet m_other;
  U32 m_count;
  void note(U32 v) { m_count += v; }
  void grow(const Entry& e) { m_set.insert(e); }
  void growIndirect(const Entry& e) { grow(e); }
  void hidden(const Entry& e);
  bool find(const Entry& wanted, Entry& out) const {
    for (Iter iter = this->m_set.begin(); iter != this->m_set.end(); ++iter) { // ok: the DpCatalog shape
      if ((*iter).same(wanted)) {
        out = *iter;
        return true;
      }
    }
    return false;
  }
  void dump() {
    for (auto it = this->m_set.begin(); it != this->m_set.end(); ++it) { // BAD: a non-const base function with no visible body may reach a handler that changes the container (TimeConverter's `log_...` is const: see round3)
      this->report(it->value);
    }
    for (auto it = m_set.begin(); it != m_set.end(); it++) { note(it->value + m_set.getSize()); } // ok
    for (auto it = m_set.begin(); m_set.end() != it; ++it) { m_other.insert(*it); } // BAD: a non-const call on another member object, which may hold the container
  }
  void local(ArraySet& s, const Entry& e) {
    for (Iter it = s.begin(); it != s.end(); ++it) { report((*it).value); } // BAD: `s` is a reference, report() has no visible body
    Iter it = s.begin();
    for (it = s.begin(); it != s.end(); ++it) { report(it->value); } // BAD: the same
    for (Iter j = s.begin(); j != s.end(); ++j) { s.insert(e); } // BAD: container grows
    for (Iter j = s.begin(); j != s.end(); ++j) { take(s); } // BAD: container handed out
    for (Iter j = s.begin(); j != s.end(); ++j) { advance(j); } // BAD: iterator handed out
    for (Iter j = s.begin(); j != s.end(); ++j) { --j; } // BAD: iterator stepped back
    for (Iter j = s.begin(); j != s.end(); ++j) { j = s.begin(); } // BAD: iterator reassigned
    for (Iter j = s.begin(); j != s.end(); --j) { } // BAD: not an increment
    for (Iter j = s.begin(); j != s.end();) { report(j->value); } // BAD: no increment
  }
  void bad(const Entry& e) {
    for (Iter j = m_set.begin(); j != m_other.end(); ++j) { } // BAD: end of another container
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { m_set.insert(e); } // BAD: container grows
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { this->m_set.clear(); } // BAD: container cleared
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { grow(e); } // BAD: member function grows it
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { growIndirect(e); } // BAD: transitively
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { hidden(e); } // BAD: body not visible
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { take(m_set); } // BAD: container handed out
    for (Iter j = m_set.begin(); j != m_set.end(); ++j) { Walker* w = this; w->grow(e); } // BAD: this escapes
  }
  void capped(U32 n, U32 first, U32 mask) {
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { } // ok: capped by a constant
    for (U32 i = 0; i < ((n < MAX_ITEMS) ? n : MAX_ITEMS); i += 2) { } // ok
    for (U32 i = 0; i < ((n > MAX_ITEMS) ? MAX_ITEMS : n); i++) { } // ok
    for (U32 i = 0; i < std::min<U32>(n, MAX_ITEMS); i++) { } // ok
    for (U32 i = 0; i < n % MAX_ITEMS; i++) { } // ok
    for (U32 i = 0; i < (n & 0xFU); i++) { } // ok
    for (U32 i = 0; i < first + n; i++) { } // BAD: run-time bound
    for (U32 i = first; i < first + m_count; i++) { } // BAD: the TlmPacketizer shape
    for (U32 i = 0; (i + MAX_ITEMS) <= n; i += MAX_ITEMS) { } // BAD: the WasmSequencer shape
    for (U32 i = 0; i < m_set.getSize(); i++) { } // BAD: run-time call
    for (U32 i = 0; i < FW_MIN(n, first); i++) { } // BAD: no constant cap
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { n++; } // ok: n is itself a stepped counter under the constant
    for (U32 i = 0; i < ((n < MAX_ITEMS) ? MAX_ITEMS : n); i++) { } // BAD: the greater, not the lesser
    for (U32 i = 0; i < n % first; i++) { } // BAD: run-time modulus
    for (U32 i = 0; i < (n & mask); i++) { } // BAD: run-time mask
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); ) { if (n) { i++; } } // BAD: not always stepped
  }
};
} // namespace walks

// Review rows 2, 3, 13: the counter changed in the body, containers that are not F Prime's, caps that cap nothing.
namespace std {
template <typename T> struct vector {
  T* m_first; T* m_last;
  const T* begin() const { return m_first; }
  const T* end() const { return m_last; }
  void push_back(const T& v);
};
}
namespace review {
struct Growable { // begin()/end(), but not an F Prime container
  walks::Entry m_entries[8]; U32 m_size;
  Fw::Iter begin() const { return Fw::Iter{m_entries}; }
  Fw::Iter end() const { return Fw::Iter{m_entries + m_size}; }
};
namespace nested { namespace Fw { struct Local { walks::Entry m_e[2]; ::Fw::Iter begin() const { return ::Fw::Iter{m_e}; } ::Fw::Iter end() const { return ::Fw::Iter{m_e + 2}; } }; } } // nested::Fw is not Fw
enum { MAX_ITEMS = 8 };
void touch(U32& v);
void look(const U32& v);
void use(U32 v);
struct Pair { U32 n; };
void touchPair(Pair& p);
U32 g_count;
struct Loops {
  U32 m_i;
  walks::ArraySet m_set;
  Growable m_grow;
  void bump() { m_i = 0; }
  U32 peek() const { return m_i; }
  void counters(U32 n, Pair pair) {
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { i--; } // BAD: stepped back
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { i = 0; } // BAD: reset
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { touch(i); } // BAD: handed out by reference
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { U32* p = &i; *p = 0; } // BAD: written through a pointer
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { U32& r = i; r = 0; } // BAD: written through a reference
    U32 w = 0;
    while (w < FW_MIN(n, MAX_ITEMS)) { w++; w--; } // BAD: stepped both ways
    for (U32 i = 0; i < MAX_ITEMS; i++) { i--; } // BAD: constant bound, counter stepped back
    for (U32 i = 0; i < MAX_ITEMS; i++) { i -= 1; } // BAD
    for (U32 i = 0; i < MAX_ITEMS; i++) { i = i - 1; } // BAD
    for (U32 i = 0; i < MAX_ITEMS; i++) { touch(i); } // BAD
    for (U32 i = 0; i < MAX_ITEMS; i++) { auto f = [&i]() { i = 0; }; f(); } // BAD: written in a lambda
    U32 k = 0;
    U32* alias = &k;
    for (k = 0; k < MAX_ITEMS; k++) { *alias = 0; } // BAD: address taken before the loop
    for (m_i = 0; m_i < MAX_ITEMS; m_i++) { bump(); } // BAD: member counter, non-const member call
    for (m_i = 0; m_i < MAX_ITEMS; m_i++) { Loops* self = this; self->m_i = 0; } // BAD: this handed out
    for (g_count = 0; g_count < MAX_ITEMS; g_count++) { use(1); } // BAD: global counter, any call
    for (pair.n = 0; pair.n < MAX_ITEMS; pair.n++) { touchPair(pair); } // BAD: counter inside another object
    for (U32 i = 0; i < FW_MIN(n, MAX_ITEMS); i++) { touch(n); } // BAD: capped value handed out
    for (U32 i = MAX_ITEMS; i > 0; i--) { i++; } // BAD: stepped up while counting down
  }
  void untouched() {
    for (U32 i = 0; i < MAX_ITEMS; i++) { use(i); look(i); (void)i; i++; i += 2; } // BAD: stepped again in the body
    for (m_i = 0; m_i < MAX_ITEMS; m_i++) { use(peek()); use(this->m_i); } // ok: const member call
    for (U32 i = MAX_ITEMS; i > 0; i--) { use(i); } // ok: counts down
  }
  void containers(const std::vector<U32>& s, Growable& local) {
    for (const U32* it = s.begin(); it != s.end(); ++it) { use(*it); } // BAD: std::vector
    for (Fw::Iter it = local.begin(); it != local.end(); ++it) { use(it->value); } // BAD: not an F Prime container
    for (Fw::Iter it = m_grow.begin(); it != m_grow.end(); ++it) { use(it->value); } // BAD
    nested::Fw::Local other;
    for (::Fw::Iter it = other.begin(); it != other.end(); ++it) { use(it->value); } // BAD: nested namespace named Fw
    for (::Fw::Iter it = m_set.begin(); it != m_set.end(); ++it) { U32 v = it->value; (void)v; } // ok: Fw container
  }
  void caps(U32 n, unsigned long long big) {
    for (U32 i = 0; i < (n & ~0U); i++) { } // BAD: the mask keeps every bit
    for (U32 i = 0; i < n % 0xFFFFFFFFU; i++) { } // BAD: the modulus is the whole range
    for (U32 i = 0; i < (0xFFFFFFFFU & n); i++) { } // BAD
    for (U32 i = 0; i < (n & 0xFFFFU); i++) { } // ok: half the bits
    for (unsigned long long i = 0; i < big % 0xFFFFFFFFU; i++) { } // ok: under the 64-bit range
  }
};
} // namespace review
namespace Fw { struct Pool { walks::Entry m_e[2]; Iter begin() const { return Iter{m_e}; } Iter end() const { return Iter{m_e + 2}; } }; }
void notAContainer(const Fw::Pool& pool) {
  for (Fw::Iter it = pool.begin(); it != pool.end(); ++it) { review::use(it->value); } // BAD: in Fw, but not one of its fixed-capacity containers
}
namespace Fw { template <class T, int N> struct RedBlackTreeSet { walks::Entry m_e[N]; Iter begin() const { return Iter{m_e}; } Iter end() const { return Iter{m_e + N}; } }; }
void reopenedNamespace(const Fw::RedBlackTreeSet<U32, 4>& set) {
  for (Fw::Iter it = set.begin(); it != set.end(); ++it) { U32 v = it->value; (void)v; } // ok: a class template in a reopened Fw
}
namespace round2 {
void use(U32);
void look(const U32&);
void steps(bool c) {
  for (U32 i = 0; i < 10; i++) { i += 2; } // BAD: second step in the body
  for (U32 i = 0; i < 10; i++) { i += 0xFFFFFFFFU; } // BAD: wraps, never ends
  for (U32 i = 0; i < 10; i++) { if (c) { i++; } } // BAD: conditional extra step
  for (U32 i = 0; i < 10; i += 0xFFFFFFFFU) { use(i); } // BAD: the step wraps the counter back
  for (U32 i = 0; i < 10; i++, i++) { use(i); } // BAD: stepped twice in the increment
  U32 w = 0;
  while (w < 10) { w++; w += 3; } // BAD: stepped twice
  U32 x = 0;
  while (x < 10) { use(x); x++; if (c) { x += 1; } } // BAD: conditional extra step
  for (U32 i = 0; i < 10; i++) { use(i); look(i); (void)i; } // ok: read only
  for (U32 i = 0; i < 10; i += 2) { use(i); } // ok: constant step in the increment
  for (U32 i = 0; i < 10; i = i + 3) { use(i); } // ok
  U32 y = 0;
  while (y < 10) { use(y); y++; } // ok: the one unconditional step
  U32 z = 0;
  while (z < 10) { use(z); z += 2; } // ok
  for (U32 i = 0; i < 10;) { use(i); i++; } // ok: stepped in the body only
}
} // namespace round2
namespace round3 {
bool rng();
void use(U32);
void jumps(U32 k) {
  U32 a = 0;
  while (a < 10) { a++; again: use(a); if (rng()) { goto again; } } // BAD: a backward goto repeats the body without the condition
  for (U32 i = 0; i < 10; i++) { if (rng()) { goto out; } } // BAD: a goto in the body
  out:
  U32 b = 0;
  while (b < 10) { entry: b++; } // BAD: a label lets the body be entered from outside
  if (rng()) { goto entry; }
  U32 c = 0;
  switch (k) {
    default:
      while (c < 10) { // BAD: a case label enters the body past the condition
        case 1: c++;
      }
  }
  for (U32 i = 0; i < 10; i++) { // ok: the switch is inside the loop
    switch (k) { case 1: use(i); break; default: break; }
  }
  U32 d = 0;
  while (d < 10) { d++; } // ok
  if (rng()) { goto out; }
}
} // namespace round3
namespace round3 {
using walks::Entry;
inline void freeValue(U32 v) { (void)v; }
void freeOut(U32* out);
struct Plain { U32 m_v; void set(U32 v); U32 get() const; }; struct Helper { walks::ArraySet* m_target; void poke() { m_target->clear(); } void set(U32 v); U32 get() const; };
struct AliasBase {
  virtual void handler(const Entry& e) = 0;
  void run_out(const Entry& e) { this->handler(e); }
  void log_out(U32 v);
  U32 peek() const;
};
struct Alias : public AliasBase {
  walks::ArraySet m_map;
  walks::ArraySet* m_ptr;
  Helper m_helper;
  U32 m_count; Plain m_plain;
  void handler(const Entry& e) override { m_map.clear(); }
  void count(U32 v) { m_count += v; freeValue(v); }
  void viaAlias() { walks::ArraySet& m = m_map; m.clear(); }
  void aliases(const Entry& e, Entry& out, walks::ArraySet& ref) {
    walks::ArraySet& m = m_map;
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { m.insert(e); } // BAD: changed through a reference made before the loop
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { m_ptr->clear(); } // BAD: through a member pointer
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { m_helper.poke(); } // BAD: another member object may hold it
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { this->run_out(*it); } // BAD: base call reaches a virtual handler
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { this->handler(*it); } // BAD: virtual call
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { this->log_out(it->value); } // BAD: base function with no visible body
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { viaAlias(); } // BAD: visible callee changes it through a reference
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { freeOut(&m_count); } // BAD: free function given a non-const pointer
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { m = ref; } // BAD: whole container assigned through the reference
    for (auto it = ref.begin(); it != ref.end(); ++it) { this->log_out(it->value); } // BAD: a reference parameter may be the member
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { count(it->value + this->peek()); } // BAD: const base function with no body here
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { freeValue(it->value); out = *it; } // ok: by-value free function, record copy
    for (auto it = m_map.begin(); it != m_map.end(); ++it) { Plain h; h.set(m_plain.get()); m_count++; } // BAD: functions with no body here, on a local and on a member object
  }
};
} // namespace round3
namespace round4 {
using walks::Entry; using walks::ArraySet; using Fw::Iter;
void opaque();
void mutPtr(ArraySet* p);
inline void seen(U32 v) { (void)v; }
struct Helper { ArraySet* m_p; void poke() { m_p->insert(Entry{1}); } U32 peek() const { m_p->insert(Entry{1}); return 0; } U32 far() const; };
struct Plain { U32 m_v; void set(U32 v) { m_v = v; } void far(U32 v); U32 get() const; };
struct Links { U32 m_next[8]; void cut(); };
ArraySet g_set;
struct Comp {
  ArraySet m_map;
  ArraySet* m_alias;
  Helper m_helper;
  Plain m_plain;
  Links m_links;
  U32 m_store[8];
  U32 m_count;
  U32 cpriv() const { m_alias->insert(Entry{1}); return 0; }
  U32 unseen() const;
  U32 quiet() const { return m_count; }
  void locals() {
    ArraySet loc;
    ArraySet* p = &loc;
    ArraySet& r = loc;
    Helper h{&loc};
    for (Iter it = loc.begin(); it != loc.end(); ++it) { p->insert(*it); } // BAD: local container changed through a pointer to it
    for (Iter it = loc.begin(); it != loc.end(); ++it) { r.insert(*it); } // BAD: through a reference to it
    for (Iter it = loc.begin(); it != loc.end(); ++it) { mutPtr(p); } // BAD: callee given the pointer
    for (Iter it = loc.begin(); it != loc.end(); ++it) { h.poke(); } // BAD: helper holding its address
    for (Iter it = loc.begin(); it != loc.end(); ++it) { opaque(); } // BAD: a callee with no visible body
    for (Iter it = loc.begin(); it != loc.end(); ++it) { seen(it->value); } // ok: local container, visible clean callee
  }
  void constCalls() {
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(cpriv()); } // BAD: const function writes through a pointer member
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(m_helper.peek()); } // BAD: const function of a member object does
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(m_helper.far()); } // BAD: unseen const function of a class holding a pointer
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(unseen()); } // BAD: unseen const function of this class, which holds a pointer
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(quiet()); } // ok: visible const function that only reads
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(m_plain.get()); } // BAD: const function with no body here, even of a class holding no pointer
  }
  void opaqueCalls(ArraySet& s) {
    for (Iter it = g_set.begin(); it != g_set.end(); ++it) { opaque(); } // BAD: global container, unseen free function
    for (Iter it = s.begin(); it != s.end(); ++it) { opaque(); } // BAD: reference container, unseen free function
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { Helper h = m_helper; h.poke(); } // BAD: local copy of a helper holding a pointer
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { Plain q = m_plain; q.set(it->value); q.far(1); } // BAD: function with no body here called on a local object
  }
  void own(U32* raw, Entry& out, Plain& other) {
    // attacks of our own
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { m_store[0] = 0; } // BAD: a member array may be the container's storage
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { *raw = 0; } // BAD: write through a pointer
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { U32& x = m_store[1]; x = 0; } // BAD: write through a reference
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { m_links.cut(); } // BAD: non-const call on a member object
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { other.set(1); } // BAD: non-const call through a reference to anything
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { m_plain.m_v = 1; } // BAD: write into a member object
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { U32 (Comp::*f)() const = &Comp::cpriv; seen((this->*f)()); } // BAD: pointer to member
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { seen(__builtin_popcount(it->value)); } // BAD: a builtin
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { ArraySet* q = new ArraySet(); (void)q; } // BAD: new
    for (Iter it = m_map.begin(); it != m_map.end(); ++it) { U32 a[2] = {0, 0}; a[1] = it->value; m_count += a[1]; out = *it; } // ok: local array, scalar member, element copied out
  }
};
} // namespace round4
namespace round4caps {
typedef unsigned char U8c;
typedef unsigned long long U64c;
void use(U32);
void fits(U64c p, U32 n) {
  for (U8c i = 0; i < p % 1000; i++) { use(i); } // BAD: the counter cannot reach the cap
  for (U8c i = 0; i < (n & 0x1FF); i++) { use(i); } // BAD: mask wider than the counter
  for (U8c i = 0; i < ((n < 300) ? n : 300); i++) { use(i); } // BAD: lesser-of constant past the counter
  for (U8c i = 0; i < 300; i++) { use(i); } // BAD: constant bound the counter cannot reach
  for (U8c i = 0; i <= 255; i++) { use(i); } // BAD: always true for this counter
  for (U8c i = 0; i <= (n & 0xFF); i++) { use(i); } // BAD: may be always true
  for (U8c i = 0; i < p % 200; i++) { use(i); } // ok: the cap fits the counter
  for (U8c i = 0; i < 255; i++) { use(i); } // ok
  for (U8c i = 0; i <= 254; i++) { use(i); } // ok
  for (U32 i = 0; i < p % 1000; i++) { use(i); } // ok
}
} // namespace round4caps
namespace round5 {
using walks::Entry; using walks::ArraySet; using Fw::Iter;
struct Comp; extern Comp* g_c; extern ArraySet* g_ps; U32 freeRet();
struct W1 { W1(); };
struct W2 { W2() { g_ps->clear(); } };
struct W3 { W3(); U32 x; };
struct W4 { U32 x; ~W4(); };
struct W5 { U32 x = 0; W5() { g_ps->clear(); } };
struct W6 { U32 x; ~W6() { g_ps->clear(); } };
struct W7 { U32 x = freeRet(); };
struct W8 { W1 inner; };
struct P1 { U32 x; U32 y; };
struct P2 { U32 x; P2() : x(0) {} ~P2() { x = 1; } };
struct Comp {
  ArraySet m_set;
  U32 m_count;
  U32 constOpq() const;
  U32 constVis() const { return m_count; }
  void ctors() {
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W1 w; (void)w; } // BAD: constructor with no body here
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W2 w; (void)w; } // BAD: constructor clears through a global
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W3 w; (void)w; } // BAD: constructor with no body here
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W4 w{1}; (void)w; } // BAD: destructor with no body here
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W5 w; (void)w; } // BAD: constructor clears through a global
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W1(); } // BAD: temporary with an unseen constructor
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W6 w{1}; (void)w; } // BAD: destructor clears through a global
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W7 w; (void)w; } // BAD: default member initializer calls an unseen function
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { W8 w; (void)w; } // BAD: member with an unseen constructor
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { struct L { ~L() { g_ps->clear(); } } l; (void)l; } // BAD: local class destructor
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { P1 p{it->value, 0}; P1 q = p; m_count += q.x; } // ok: trivially constructed, copied and destroyed
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { P2 p; m_count += p.x; } // ok: constructor and destructor are here and write only the object
  }
  void opaqueConst() {
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { U32 v = constOpq(); (void)v; } // BAD: const function with no body here
    for (Iter it = m_set.begin(); it != m_set.end(); ++it) { U32 v = constVis(); (void)v; } // ok: body is here and only reads
  }
};
W1::W1() { g_c->m_set.clear(); }
} // namespace round5
namespace round5steps {
typedef unsigned char U8s;
void use(U32);
void steps(U32 p) {
  for (U8s i = 0; i < (p % 256); i += 2) { use(i); } // BAD: 254 + 2 wraps to 0 under a bound of 255
  for (U8s i = 0; i <= (p % 255); i += 2) { use(i); } // BAD: 254 + 2 wraps to 0 under a bound of 254
  for (U8s i = 0; i < 255; i += 2) { use(i); } // BAD: constant bound, 254 + 2 wraps
  for (U8s i = 0; i < (p % 256); i = i + 3) { use(i); } // BAD: step written as an assignment
  for (U8s i = 0; i < (p % 256); i++) { use(i); i += 2; } // BAD: the widest step in the loop counts
  for (U8s i = 0; i < (p % 255); i += 2) { use(i); } // ok: 253 + 2 is still a U8
  for (U8s i = 0; i <= (p % 254); i += 2) { use(i); } // ok: 253 + 2 is still a U8
  for (U8s i = 0; i < (p % 256); i++) { use(i); } // ok: step 1 reaches 255
  for (U32 i = 0; i < (p % 256); i += 2) { use(i); } // ok: U32 counter
}
} // namespace round5steps
namespace round5down {
typedef unsigned char U8d;
void use(U32);
void down(U32 p, U32 n, int s) {
  for (U32 i = 20; i >= (p % 10); i--) { use(i); } // BAD: the bound may be 0, and an unsigned counter is never under 0
  for (U32 i = 20; i >= (p & 7); i--) { use(i); } // BAD: the bound may be 0
  for (U32 i = 20; i >= n; i--) { use(i); } // BAD: nothing shows the bound is above 0
  for (U32 i = 10; i >= 0; i--) { use(i); } // BAD: always true for an unsigned counter
  for (U8d i = 10; i >= 0; i--) { use(i); } // BAD: always true for an unsigned counter
  for (U32 i = 20; i > (p % 10); i -= 2) { use(i); } // BAD: 1 - 2 wraps over a bound of 0
  for (U32 i = 20; i >= 1; i -= 2) { use(i); } // BAD: 1 - 2 wraps
  for (U32 i = 20; i > (p % 10); i--) { use(i); } // ok: stops at the bound, at 0 at the latest
  for (U32 i = 20; i > n; i--) { use(i); } // ok
  for (U32 i = 20; i >= 1; i--) { use(i); } // ok: stops at 0
  for (U32 i = 20; i >= 2; i -= 2) { use(i); } // ok: 2 - 2 is 0
  for (U32 i = 20; i > 1; i -= 2) { use(i); } // ok: 2 - 2 is 0
  for (int i = s; i >= 0; i--) { use(1); } // ok: a signed counter goes under 0
}
} // namespace round5down
