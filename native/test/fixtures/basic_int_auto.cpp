// fprime-basic-int-types: `auto` is judged by the declared type of its initializer.
typedef unsigned long U64;
typedef unsigned int U32;
typedef unsigned char U8;
typedef int I32;
struct Comp {
  U64 m_fuel;
  U64 paramGet_FUEL();
  unsigned long rawGet();
  void accepted(U32 n, U8 small, bool flag) {
    const auto fuelParam = this->paramGet_FUEL();
    const auto fuel = (fuelParam == 0) ? 1 : fuelParam; // the WasmSequencer shape
    auto twice = fuelParam * 2;
    auto sum = fuelParam + m_fuel;
    auto negated = -static_cast<I32>(n);
    auto pick = flag ? n : 0U;
    const auto& ref = m_fuel;
    auto cast = static_cast<U32>(small);
    (void)fuel; (void)twice; (void)sum; (void)negated; (void)pick; (void)ref; (void)cast;
  }
  void reported(U32 n, U8 small, bool flag) {
    auto literal = 1; // flagged
    auto raw = this->rawGet(); // flagged
    auto rawPick = flag ? 1UL : this->rawGet(); // flagged
    auto promoted = small + 1; // flagged
    auto promotedPair = small + small; // flagged
    auto widened = flag ? n : 1UL; // flagged
    auto compared = (n < 2) + 0; // flagged
    auto size = sizeof(n); // flagged
    unsigned long spelled = m_fuel; // flagged
    (void)literal; (void)raw; (void)rawPick; (void)promoted; (void)promotedPair; (void)widened; (void)compared; (void)size; (void)spelled;
  }
};
