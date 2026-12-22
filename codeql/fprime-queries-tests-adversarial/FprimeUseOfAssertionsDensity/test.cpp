namespace Fw { void SwAssert(int line); }
#define FW_ASSERT(cond) ((cond) ? static_cast<void>(0) : Fw::SwAssert(__LINE__))
#define CHECK(cond) FW_ASSERT(cond)
#define ASSERT_EQ(a, b) ((a) == (b) ? static_cast<void>(0) : Fw::SwAssert(__LINE__))
typedef unsigned int U32;
typedef bool Bool;
struct Status { enum T { OK, FAIL }; };
void log_WARNING_HI_Bad(U32);
void log_ACTIVITY_LO_Fine(U32);
void sink(U32);
void noAssert(U32 x) {
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
  sink(10);
}
void exactlyTen(U32 x) {
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
}
void viaMacro(U32 x) {
  CHECK(x > 0);
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
}
void commentedOut(U32 x) {
  // FW_ASSERT(x > 0);
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
}
void inString(U32 x) {
  const char* s = "FW_ASSERT(x)";
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  (void)s;
}
void assertInLambda(U32 x) {
  auto l = [x] { FW_ASSERT(x > 0); };
  l();
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
}
void longLambdaHost(U32 x) {
  auto l = [x] {
    sink(1);
    sink(2);
    sink(3);
    sink(4);
    sink(5);
    sink(6);
    sink(7);
    sink(8);
    sink(9);
    sink(10);
  };
  l();
}
Bool returnsBoolTypedef(U32 x) {
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
  return true;
}
Status::T returnsStatus(U32 x) {
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
  return Status::OK;
}
Status returnsStatusClass(U32 x) {
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
  return Status();
}
void logsLow(U32 x) {
  log_ACTIVITY_LO_Fine(x);
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
}
void logsHigh(U32 x) {
  log_WARNING_HI_Bad(x);
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
}
void gtest(U32 x) {
  ASSERT_EQ(x, 1u);
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
}
void withStaticAssert(U32 x) {
  static_assert(sizeof(U32) == 4, "size");
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
}
template <typename T> void tmpl(T x) {
  sink(1);
  sink(2);
  sink(3);
  sink(4);
  sink(5);
  sink(6);
  sink(7);
  sink(8);
  sink(9);
  sink(10);
}
void inst() { tmpl(1u); tmpl(2); }
struct C {
  C(U32 x) {
    sink(1);
    sink(2);
    sink(3);
    sink(4);
    sink(5);
    sink(6);
    sink(7);
    sink(8);
    sink(9);
    sink(10);
  }
  ~C() {
    sink(1);
    sink(2);
    sink(3);
    sink(4);
    sink(5);
    sink(6);
    sink(7);
    sink(8);
    sink(9);
    sink(10);
  }
  void method(U32 x) {
    sink(1);
    sink(2);
    sink(3);
    sink(4);
    sink(5);
    sink(6);
    sink(7);
    sink(8);
    sink(9);
    sink(10);
  }
  virtual void virt(U32 x) {
    sink(1); sink(2); sink(3); sink(4); sink(5);
    sink(6); sink(7); sink(8); sink(9); sink(10);
  }
};
void commentsDontCount(U32 x) {
  // one
  // two
  // three
  /* four
     five
     six */
  sink(1);
  sink(2);
  sink(3);
}
void braceLines(U32 x)
{
  if (x)
  {
    sink(1);
  }
  else
  {
    sink(2);
  }
}

// --- rejecting command responses ---
namespace Fw {
struct CmdResponse {
  enum T { OK, VALIDATION_ERROR, EXECUTION_ERROR };
  CmdResponse(T value) : e(value) {}
  T e;
};
}  // namespace Fw
#define RESPOND_OK(op, seq) this->cmdResponse_out(op, seq, Fw::CmdResponse::OK)
#define RESPOND_BAD(op, seq) this->cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR)
void cmdSink(unsigned value);
struct CmdComp {
  void cmdResponse_out(unsigned opCode, unsigned cmdSeq, Fw::CmdResponse response);
  void notAResponse(unsigned opCode, unsigned cmdSeq, Fw::CmdResponse response);
  Fw::CmdResponse::T m_last;
  // Only OK through a macro: still a violation.
  void A_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    RESPOND_OK(op, seq);
  }
  // A failure response through a macro.
  void B_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    if (arg > 10) {
      RESPOND_BAD(op, seq);
      return;
    }
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    RESPOND_OK(op, seq);
  }
  // The failure constant goes to another function: no exemption.
  void C_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    if (arg > 10) {
      this->notAResponse(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
      return;
    }
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    this->cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // The failure response is sent only inside a lambda: the handler itself is not exempt.
  void D_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    auto reject = [this, op, seq] { this->cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR); };
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    reject();
    this->cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // A response held in a variable is a computed response.
  void E_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    Fw::CmdResponse response = Fw::CmdResponse::OK;
    if (arg > 10) {
      response = Fw::CmdResponse::EXECUTION_ERROR;
    }
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    this->cmdResponse_out(op, seq, response);
  }
  // OK wrapped in an explicit conversion is still only OK.
  void F_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    this->cmdResponse_out(op, seq, Fw::CmdResponse(Fw::CmdResponse::OK));
  }
  // The failure branch does not return: the response is not a binding check.
  void G_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    if (arg > 10) {
      this->cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
    }
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
  }
  // A rejecting response in a loop does not exit the function.
  void H_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    unsigned count = 0;
    while (count < 3) {
      count++;
      this->cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR);
    }
    cmdSink(count);
    cmdSink(count);
    cmdSink(count);
    cmdSink(count);
    cmdSink(count);
  }
  // Every branch ends the function right after its response: no return statement needed.
  void I_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    if (arg > 10) {
      this->cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
    } else if (arg > 5) {
      cmdSink(arg);
      this->cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR);
    } else {
      cmdSink(arg);
      cmdSink(arg);
      this->cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    }
  }
  // Work on a local copy of the argument between the response and the return.
  void J_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    const unsigned copy = arg;
    if (copy > 10) {
      this->cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
      cmdSink(copy);
      return;
    }
    cmdSink(copy);
    cmdSink(copy);
    cmdSink(copy);
    cmdSink(copy);
    this->m_last = Fw::CmdResponse::OK;
  }
  // Work in the same statement, after the response in evaluation order.
  void K_cmdHandler(unsigned op, unsigned seq, unsigned arg) {
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    cmdSink(arg);
    (this->cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR), cmdSink(arg));
  }
};
