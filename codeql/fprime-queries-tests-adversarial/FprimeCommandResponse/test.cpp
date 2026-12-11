typedef unsigned int U32;
typedef unsigned int FwOpcodeType;
namespace Fw { struct CmdResponse { enum T { OK, EXECUTION_ERROR, VALIDATION_ERROR }; }; }
void sink(U32); void swAssert();
#define FW_ASSERT(cond) ((cond) ? (void)0 : swAssert())
struct Comp {
  FwOpcodeType m_op; U32 m_seq; FwOpcodeType m_op2; U32 m_seq2; U32 m_other; bool m_busy;
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  void respondOk(FwOpcodeType op, U32 seq) { cmdResponse_out(op, seq, Fw::CmdResponse::OK); }
  void respondSwapped(U32 seq, FwOpcodeType op) { cmdResponse_out(op, seq, Fw::CmdResponse::OK); }
  void respondNested(FwOpcodeType op, U32 seq) { respondOk(op, seq); }
  void respondWrong(FwOpcodeType op, U32 seq) { cmdResponse_out(op, 0, Fw::CmdResponse::OK); }
  void respondMember() { cmdResponse_out(m_op, m_seq, Fw::CmdResponse::OK); }
  void respondMember2() { cmdResponse_out(m_op2, m_seq2, Fw::CmdResponse::OK); }
  void store(FwOpcodeType op, U32 seq) { m_op2 = op; m_seq2 = seq; }
  void A_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); }
  void B_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { sink(1); }
  void C_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { if (arg) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } }
  void D_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { if (arg) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); return; } cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR); }
  void E_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { respondOk(opCode, cmdSeq); }
  void F_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { respondSwapped(cmdSeq, opCode); }
  void G_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { respondNested(opCode, cmdSeq); }
  void H_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { respondWrong(opCode, cmdSeq); }
  void I_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_op = opCode; m_seq = cmdSeq; }
  void J_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_op = opCode; }
  void K_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_op = opCode; m_other = cmdSeq; }
  void L_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { store(opCode, cmdSeq); }
  void M_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { if (arg) { m_op = opCode; m_seq = cmdSeq; } else { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } }
  void N_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { switch (arg) { case 0: cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); break; case 1: cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); break; } }
  void O_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { switch (arg) { case 0: cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); break; default: cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); break; } }
  void P_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { for (U32 i = 0; i < arg; i++) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } }
  void Q_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { while (true) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); break; } }
  void R_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { auto l = [this, opCode, cmdSeq] { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); }; l(); }
  void S_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { if (m_busy) { return; } cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); }
  void T_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_busy ? cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK) : sink(1); }
  void U_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { cmdResponse_out(0, cmdSeq, Fw::CmdResponse::OK); }
  void V_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { FwOpcodeType o = opCode; U32 s = cmdSeq; cmdResponse_out(o, s, Fw::CmdResponse::OK); }
  void W_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { this->m_op = opCode; this->m_seq = cmdSeq; }
  void X_cmdHandler(U32 opCode, U32 cmdSeq) { sink(1); }
  void notHandler(FwOpcodeType opCode, U32 cmdSeq) { sink(1); }
  void Y_cmdHandler(FwOpcodeType opCode, U32 cmdSeq);
  void Z_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { do { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } while (0); }
  void AA_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_seq = cmdSeq; m_op = opCode; }
  void AB_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_op = opCode; m_seq = cmdSeq; cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); }
  void AC_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, bool arg) { if (arg) { m_op = opCode; } m_seq = cmdSeq; }
  void AD_cmdHandler(const FwOpcodeType opCode, const U32 cmdSeq) { sink(1); }
  void AE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { external(opCode, cmdSeq); }
  void AF_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { external(opCode, 0); }
  void AG_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Req r(opCode, cmdSeq); send(r); }
  void AH_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { send(Req(opCode, cmdSeq)); }
  void AI_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { external(opCode, opCode); }
  void AJ_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { drop(opCode, cmdSeq); }
  void AK_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, bool arg) { if (arg) { external(opCode, cmdSeq); } }
  void AL_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { external(opCode, 1); external(2, cmdSeq); }
  void AM_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { switch (arg) { case 0: cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); break; default: FW_ASSERT(false); } }
  void AN_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { if (arg) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } else { FW_ASSERT(0); } }
  void AO_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { if (arg) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } else { FW_ASSERT(arg); } }
  void AP_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 arg) { FW_ASSERT(arg < 3); }
  struct Req { Req(FwOpcodeType op, U32 seq); };
  void send(const Req& r);
  void external(FwOpcodeType op, U32 seq);
  void drop(FwOpcodeType op, U32 seq) { sink(1); }
  struct Pair { Pair(FwOpcodeType o, U32 s); bool operator==(const Pair& other) const; void touch(); FwOpcodeType m_o; U32 m_s; };
  struct Outer { Outer(const Pair& p); void noop(); Pair m_p; };
  struct Agg { FwOpcodeType m_o; U32 m_s; };
  void queueP(const Pair& p); void queue2(const Outer& o); void sinkv(const char* f, ...); void log_ACTIVITY_HI_Got(const Pair& p);
  Pair makePair(FwOpcodeType o, U32 s);
  Pair m_rec; Agg m_agg;
#define MY_CHECK(cond) ((cond) ? (void)0 : swAssert())
  void BA_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Pair p(opCode, cmdSeq); if (!m_busy) { queueP(p); } } // flagged: sent on one branch only
  void BB_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_other = Pair(opCode, cmdSeq).m_o; } // flagged: one field read from the record
  void BC_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Pair p(opCode, cmdSeq); m_other = p.m_o; } // flagged: one field read from the record
  void BD_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { sinkv("%u", Pair(opCode, cmdSeq).m_o); } // flagged: a field is printed
  void BE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { if (Pair(opCode, cmdSeq) == m_rec) { return; } } // flagged: compared, not sent
  void BF_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Outer(Pair(opCode, cmdSeq)).noop(); } // flagged: built, never sent
  void BG_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { MY_CHECK(0); } // flagged: not FW_ASSERT
  void BH_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Outer o(Pair(opCode, cmdSeq)); (void)o; } // flagged: dropped
  void BI_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { (void)Outer(Pair(opCode, cmdSeq)); } // flagged: dropped
  void BJ_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { log_ACTIVITY_HI_Got(Outer(Pair(opCode, cmdSeq)).m_p); } // flagged: event only
  void BK_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Outer o(Pair(opCode, cmdSeq)); queue2(o); } // ok: wrapped record sent
  void BL_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { queueP(Pair(static_cast<FwOpcodeType>(opCode), cmdSeq)); } // ok: cast argument
  void BM_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Pair p(0, 0); p.m_o = opCode; p.m_s = cmdSeq; } // flagged: fields of a local that is dropped
  void BN_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Agg a{opCode, cmdSeq}; m_agg = a; } // ok: aggregate stored in a member
  void BO_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { queueP(makePair(opCode, cmdSeq)); } // flagged: a factory's effect is unknown
  void BP_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Pair p(opCode, cmdSeq); Pair q = p; queueP(q); } // ok: copy sent
  void BQ_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_rec = Pair(opCode, cmdSeq); } // ok: record stored in a member
  void BR_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { if (m_busy) { queueP(Pair(opCode, cmdSeq)); } else { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } } // ok
  void BS_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_rec.m_o = opCode; this->m_rec.m_s = cmdSeq; } // ok: fields of a member record
  void BT_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Pair p(opCode, cmdSeq); p.touch(); } // flagged: method on the record, not sent
#define MY_ASSERT(cond) FW_ASSERT(cond)
  void BU_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { if (m_busy) { MY_ASSERT(0); return; } cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } // ok: expands to FW_ASSERT
  struct Sig { Sig(); void set_o(FwOpcodeType o); void set_s(U32 s); void set(FwOpcodeType o, U32 s); FwOpcodeType m_o; U32 m_s; };
  void sm_sendSignal_go(const Sig& s); void sm_sendSignal_stop(); void log_WARNING_LO_Sig(const Sig& s); Sig m_sig;
  void CA_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); s.set_s(cmdSeq); sm_sendSignal_go(s); } // ok: filled by setters, sent to the state machine
  void CB_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set(static_cast<FwOpcodeType>(opCode), cmdSeq); this->sm_sendSignal_go(s); } // ok: one setter, cast argument
  void CC_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); s.set_s(cmdSeq); Sig t; sm_sendSignal_go(t); } // flagged: another record is sent
  void CD_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); s.set_o(cmdSeq); sm_sendSignal_go(s); } // ok: both given (which setter is not judged)
  void CE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); s.set_s(cmdSeq); log_WARNING_LO_Sig(s); } // flagged: event only
  void CF_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); s.set_s(cmdSeq); sm_sendSignal_stop(); } // flagged: signal without the record
  void CG_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.m_o = opCode; s.set_s(cmdSeq); if (m_busy) { sm_sendSignal_go(s); return; } sm_sendSignal_go(s); } // ok: field and setter, sent on both paths
  void CH_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); m_sig.set_s(cmdSeq); sm_sendSignal_go(s); } // flagged: cmdSeq went to another record
  void CI_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode); s.set_s(cmdSeq); Sig t = s; sm_sendSignal_go(t); } // ok: copy of the filled record sent
  void CJ_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Pair p(0, 0); p = Pair(opCode, cmdSeq); queueP(p); } // ok: record assigned to a local, sent
  void CK_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Sig s; s.set_o(opCode + 1); s.set_s(cmdSeq); sm_sendSignal_go(s); } // flagged: not the opcode itself
};
