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
    auto member = m_fuel;
    auto both = flag ? fuelParam : m_fuel;
    auto nested = flag ? (flag ? fuelParam : m_fuel) : this->paramGet_FUEL();
    const auto& ref = m_fuel;
    auto cast = static_cast<U32>(small);
    // As on main: the compiler itself gives these expressions the typedef, nothing is inferred.
    auto negated = -fuelParam;
    auto pick = flag ? fuelParam : 0UL;
    (void)negated; (void)pick;
    (void)member; (void)both; (void)nested; (void)ref; (void)cast; (void)n;
  }
  void reported(U32 n, U8 small, bool flag) {
    const auto fuelParam = this->paramGet_FUEL();
    auto literal = 1; // flagged
    auto raw = this->rawGet(); // flagged
    auto rawPick = flag ? 1UL : this->rawGet(); // flagged
    auto promoted = small + 1; // flagged
    auto promotedPair = small + small; // flagged
    auto widened = flag ? n : 1UL; // flagged
    auto compared = (n < 2) + 0; // flagged
    auto size = sizeof(n); // flagged
    unsigned long spelled = m_fuel; // flagged
    // Round 13: nothing is inferred from an operand; only the whole initializer's own type counts.
    auto scaled = this->paramGet_FUEL() * sizeof(n); // flagged
    auto twice = fuelParam * 2; // flagged
    auto sum = fuelParam + m_fuel; // flagged
    auto oneArm = (fuelParam == 0) ? 1 : fuelParam; // flagged
    (void)literal; (void)raw; (void)rawPick; (void)promoted; (void)promotedPair; (void)widened; (void)compared; (void)size; (void)spelled;
    (void)scaled; (void)twice; (void)sum; (void)oneArm;
  }
};
