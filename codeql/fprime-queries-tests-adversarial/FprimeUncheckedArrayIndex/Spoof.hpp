// Hand-written, with a line directive that claims an autocode file name.
#line 1 "SpoofEnumAc.hpp"
struct Spoof {
  enum T { A, B, C };
  enum { NUM_CONSTANTS = 3 };
  bool isValid() const { return true; }
  T e;
};
