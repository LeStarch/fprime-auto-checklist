// fprime-command-response: opCode and cmdSeq kept in any non-local storage answer the command later.
typedef unsigned int U32;
typedef unsigned char U8;
typedef unsigned int FwOpcodeType;
namespace Fw { struct CmdResponse { enum T { OK, EXECUTION_ERROR }; }; }
struct Entry { FwOpcodeType opCode; U32 cmdSeq; U32 other; };
struct Queue { int send(const U8* data, unsigned long size); bool holds(const U8* data, unsigned long size) const; };
int memcmp_(const void* a, const void* b, unsigned long size);
int keep_(const void* a);
static Entry g_pending;
struct Comp {
  enum { SLOTS = 4 };
  Entry m_table[SLOTS]; Entry m_cur; Entry* m_next; FwOpcodeType m_ops[SLOTS]; U32 m_seqs[SLOTS]; Queue m_queue;
  struct { Entry inner; } m_outer;
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  void log_WARNING_HI_Lost(const U8* data);
  // Accepted: array slot of a member, the SeqDispatcher shape.
  void A_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx, bool block) {
    if (!block) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } else { this->m_table[idx].opCode = opCode; this->m_table[idx].cmdSeq = cmdSeq; }
  }
  // Accepted: parallel member arrays.
  void B_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { m_ops[idx] = opCode; m_seqs[idx] = cmdSeq; }
  // Accepted: struct field reached from a member, a member pointer, and a nested record.
  void C_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_cur.opCode = opCode; m_cur.cmdSeq = cmdSeq; }
  void D_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_next->opCode = opCode; m_next->cmdSeq = cmdSeq; }
  void E_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_outer.inner.opCode = opCode; m_outer.inner.cmdSeq = cmdSeq; }
  // Accepted: a local reference bound to a member slot.
  void F_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { Entry& slot = m_table[idx]; slot.opCode = opCode; slot.cmdSeq = cmdSeq; }
  // Accepted: static storage.
  void G_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { g_pending.opCode = opCode; g_pending.cmdSeq = cmdSeq; }
  // Accepted: a filled entry queued by address, the FileDownlink shape; a failed send is answered.
  void H_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    Entry entry; entry.opCode = opCode; entry.cmdSeq = cmdSeq;
    int status = m_queue.send(reinterpret_cast<U8*>(&entry), sizeof(entry));
    if (status != 0) { cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR); }
  }
  // Reported: the pair never leaves the handler.
  void N1_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry entry; entry.opCode = opCode; entry.cmdSeq = cmdSeq; } // flagged
  void N2_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { Entry table[SLOTS]; table[idx].opCode = opCode; table[idx].cmdSeq = cmdSeq; } // flagged
  void N3_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry local; Entry& slot = local; slot.opCode = opCode; slot.cmdSeq = cmdSeq; } // flagged
  // Reported: only one of the two is kept, or both go to the same place.
  void N4_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { m_table[idx].opCode = opCode; } // flagged
  void N5_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { m_table[idx].opCode = opCode; m_table[idx].opCode = cmdSeq; } // flagged
  void N6_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { m_ops[idx] = opCode; m_ops[idx + 1] = cmdSeq; } // flagged
  void N7_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry entry; entry.opCode = opCode; m_queue.send(reinterpret_cast<U8*>(&entry), sizeof(entry)); } // flagged
  // Reported: a path that keeps nothing and answers nothing.
  void N8_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx, bool block) { if (block) { m_table[idx].opCode = opCode; m_table[idx].cmdSeq = cmdSeq; } } // flagged
  void N9_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, bool ok) { Entry entry; entry.opCode = opCode; entry.cmdSeq = cmdSeq; if (ok) { m_queue.send(reinterpret_cast<U8*>(&entry), sizeof(entry)); } } // flagged
  // Reported: an event call reports the entry, it does not keep it.
  void N10_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry entry; entry.opCode = opCode; entry.cmdSeq = cmdSeq; log_WARNING_HI_Lost(reinterpret_cast<U8*>(&entry)); } // flagged
  // Reported: the address of the entry goes to something that only reads it, or to no member object.
  void N11_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; (void)memcmp_(&e, &m_cur, sizeof(e)); } // flagged
  void N12_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; (void)keep_(&e); } // flagged
  void N13_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; (void)m_queue.holds(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N14_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; Queue q; q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
};
