typedef unsigned int U32;
typedef unsigned int FwOpcodeType;

namespace Fw {
struct CmdResponse {
  enum T { OK, VALIDATION_ERROR, EXECUTION_ERROR };
  CmdResponse(T value) : e(value) {}
  T e;
};
}  // namespace Fw

#define RESPOND(op, seq, r) this->cmdResponse_out((op), (seq), (r))
#define REJECT_IF(cond, op, seq)                                  \
  if (cond) {                                                     \
    this->cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR); \
  }

void sink(U32 value);

class Comp {
 public:
  void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse response);
  FwOpcodeType m_op;
  U32 m_seq;

  // Macro-wrapped responses, the second on the path of the first.
  void A_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      RESPOND(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
    }
    RESPOND(op, seq, Fw::CmdResponse::OK);
  }
  // The guard itself comes from a macro.
  void B_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    REJECT_IF(arg > 10, op, seq)
    this->cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // Parenthesised arguments still name the parameters.
  void C_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      cmdResponse_out((op), (seq), Fw::CmdResponse::VALIDATION_ERROR);
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // goto skips the second response.
  void D_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
      goto done;
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  done:
    sink(arg);
  }
  // goto jumps back above a response.
  void E_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
  again:
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    if (arg > 10) {
      arg--;
      goto again;
    }
  }
  // do { } while (false) with break is a single pass.
  void F_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    do {
      if (arg > 10) {
        cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
        break;
      }
      cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    } while (false);
  }
  // break leaves the loop but not the function.
  void G_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    for (U32 i = 0; i < arg; i++) {
      if (i == 3) {
        cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR);
        break;
      }
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // continue returns to the loop head and reaches the same response again.
  void H_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    while (arg > 0) {
      arg--;
      if (arg == 3) {
        cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR);
        continue;
      }
      sink(arg);
    }
  }
  // Responses in both arms of a conditional expression are exclusive.
  void I_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    (arg > 10) ? cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR)
               : cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // Comma operator: both run.
  void J_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    (cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR), cmdResponse_out(op, seq, Fw::CmdResponse::OK));
    sink(arg);
  }
  // A response inside a lambda belongs to the lambda.
  void K_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    auto reject = [this, op, seq] { cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR); };
    if (arg > 10) {
      reject();
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // The first response answers a stored command.
  void L_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      cmdResponse_out(m_op, m_seq, Fw::CmdResponse::EXECUTION_ERROR);
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // Copies of the parameters are not tracked.
  void M_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    const FwOpcodeType savedOp = op;
    if (arg > 10) {
      cmdResponse_out(savedOp, seq, Fw::CmdResponse::EXECUTION_ERROR);
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // Swapped parameters name a different command.
  void N_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      cmdResponse_out(seq, op, Fw::CmdResponse::EXECUTION_ERROR);
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // A helper that is not a handler is checked the same way.
  void helper(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // switch: default falls out to a trailing response.
  void O_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    switch (arg) {
      case 0:
        sink(arg);
        break;
      case 1:
        cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR);
        return;
      default:
        cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
        break;
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
  // else-if chain, one response per arm.
  void P_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    if (arg > 10) {
      cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
    } else if (arg > 5) {
      cmdResponse_out(op, seq, Fw::CmdResponse::EXECUTION_ERROR);
    } else {
      cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    }
  }
  // Three in a row: the second and the third are each reported once.
  void Q_cmdHandler(FwOpcodeType op, U32 seq, U32 arg) {
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
    sink(arg);
  }
};

// A free function with the same shape.
struct Other {
  void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse response);
};
void freeHelper(Other& other, FwOpcodeType op, U32 seq, U32 arg) {
  if (arg > 10) {
    other.cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
  }
  other.cmdResponse_out(op, seq, Fw::CmdResponse::OK);
}

// A template is analysed through its instantiation only.
template <typename T>
struct Templated {
  void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse response);
  void T_cmdHandler(FwOpcodeType op, U32 seq, T arg) {
    if (arg > 10) {
      cmdResponse_out(op, seq, Fw::CmdResponse::VALIDATION_ERROR);
    }
    cmdResponse_out(op, seq, Fw::CmdResponse::OK);
  }
};
void instantiate(Templated<U32>& t) {
  t.T_cmdHandler(0, 0, 1);
}
