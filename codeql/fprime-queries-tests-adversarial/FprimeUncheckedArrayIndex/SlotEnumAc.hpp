// The shape of an autocoded FPP enum, in a file named as autocode is (included inside a namespace).
struct Slot { // the shape of an autocoded FPP enum
  enum T { FIRST = 0, SECOND = 1, THIRD = 2 };
  enum { NUM_CONSTANTS = 3 };
  typedef U32 SerialType; // as autocoded: no narrower than the enum
  bool isValid() const;
  T e;
};
