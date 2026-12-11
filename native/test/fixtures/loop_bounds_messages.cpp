// fprime-loop-bounds: the message says what is known about the counter, not more.
typedef unsigned int U32;
struct Chan;
void ext(Chan* c);
void use(U32 v);
U32 g_n;
struct Chan {
  U32 m_t;
  void bump();
  void walk() {
    for (; m_t < 3; ++m_t) { ext(this); } // flagged: may be changed: `this` escapes to a call
    for (; m_t < 3; ++m_t) { bump(); } // flagged: may be changed: `this` escapes to a call
    for (; m_t < 3; ++m_t) { m_t = 0; } // flagged: is changed in the loop other than by its step
    for (; m_t < 3; ++m_t) { ext(this); m_t = 0; } // flagged: is changed in the loop other than by its step
    for (g_n = 0; g_n < 3; ++g_n) { use(1); } // flagged: may be changed: it is a global and the loop makes a call
    for (U32 i = 0; i < 3; ++i) { i--; } // flagged: is changed in the loop other than by its step
  }
  void plain() {
    for (; m_t < 3; ++m_t) { use(m_t); }
  }
};
