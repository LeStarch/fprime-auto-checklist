// fprime-magic-numbers: floating 0, 1 and -1 are trivial values; nothing else becomes one.
typedef float F32;
typedef double F64;
typedef unsigned int U32;
void sink(F64);
#define MY_STATIC_ASSERT(cond) static_assert(cond, "")
F32 period(U32 samplesPerPeriod) {
  return 1.0f / samplesPerPeriod; // the Ref/SignalGen shape
}
void accepted(F32 x) {
  sink(0.0);
  sink(0.0f);
  sink(1.0);
  sink(1.0f);
  sink(1.0L);
  sink(1.);
  sink(1e0);
  sink(-1.0f);
  sink(-1.0);
  sink(-0.0);
  sink(0e0);
  sink(10);   // integer powers of ten keep their exemption
  sink(1000);
  sink(x * -1.0f + 1.0);
}
void reported(F32 x, U32 n) {
  sink(2.0f);  // flagged
  sink(10.0f);  // flagged
  sink(20.0);   // flagged
  sink(100.0f); // flagged
  sink(1e3f);   // flagged
  sink(-10.0);  // flagged
  sink(x / 1000.0f); // flagged
  sink(-2.0f); // flagged
  sink(0.5f);  // flagged
  sink(1.5);   // flagged
  sink(1.0001f); // flagged
  sink(-0.999);  // flagged
  sink(1.0f / 3.0f); // flagged
  static_assert(sizeof(F32) * 3 == 12, "size"); // flagged
  static_assert(1.0 < 2.5, "s"); // flagged
  static_assert(1.0f > 0.5f, "unit"); // flagged
  static_assert(-1.0 < 0.5, "negative unit"); // flagged
  static_assert(1.0 > 0.0, "only the unit"); // flagged
  switch (n) {
    case 1:
      break;
    case 17: // flagged
      break;
    default:
      break;
  }
}
