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
  // The saved pair is read back to answer the command.
  void answer(U32 idx) { cmdResponse_out(m_table[idx].opCode, m_table[idx].cmdSeq, Fw::CmdResponse::OK); cmdResponse_out(m_ops[idx], m_seqs[idx], Fw::CmdResponse::OK); cmdResponse_out(g_pending.opCode, g_pending.cmdSeq, Fw::CmdResponse::OK); }
  // Reported: saved, then overwritten at once.
  void N15_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_cur.opCode = opCode; m_cur.cmdSeq = cmdSeq; m_cur.opCode = 0; m_cur.cmdSeq = 0; } // flagged
  void N16_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 idx) { m_ops[idx] = opCode; m_seqs[idx] = cmdSeq; m_seqs[idx] = 0; } // flagged
  // Accepted: cleared first, then saved.
  void I_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_cur.opCode = 0; m_cur.cmdSeq = 0; m_cur.opCode = opCode; m_cur.cmdSeq = cmdSeq; }
  // Accepted: the pair is cleared only on an error branch that responds (Svc/CmdSequencer CS_RUN).
  bool m_bad; bool failed() const { return m_bad; }
  void J_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    m_cur.opCode = opCode; m_cur.cmdSeq = cmdSeq;
    if (failed()) { m_cur.opCode = 0; m_cur.cmdSeq = 0; cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR); return; }
  }
  // Reported: saved in a branch, then always cleared.
  void N18_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { if (failed()) { m_cur.opCode = opCode; m_cur.cmdSeq = cmdSeq; } m_cur.opCode = 0; m_cur.cmdSeq = 0; } // flagged
};

// Accepted: the class has a method defined elsewhere (Svc/FpySequencer responds from another
// file), so the reader of the saved pair may be there.
struct Split {
  void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse::T response);
  void later();
  void A_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_savedOp = opCode; m_savedSeq = cmdSeq; }
  FwOpcodeType m_savedOp; U32 m_savedSeq;
};

// Reported: every method of the class is defined here and none reads the saved pair.
struct Base { void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse::T response); };
class Whole : public Base {
 public:
  void N17_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_deadOp = opCode; m_deadSeq = cmdSeq; } // flagged
  // Accepted: the same class reads this pair back.
  void K_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_liveOp = opCode; m_liveSeq = cmdSeq; }
  void done() { cmdResponse_out(m_liveOp, m_liveSeq, Fw::CmdResponse::OK); }
 private:
  FwOpcodeType m_deadOp; U32 m_deadSeq;
  FwOpcodeType m_liveOp; U32 m_liveSeq;
};

// Review round 2, row 1: by address, only a member whose method takes an entry in keeps the record.
struct Crc { void update(const U8* data, unsigned long size); };
struct Fifo { void stats(const U8* data, unsigned long size); int enqueue(const U8* data, unsigned long size); void pushBack(const U8* data); };
struct Readers {
  void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse::T response);
  Crc m_crc; Fifo m_fifo;
  void N19_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; m_crc.update(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N20_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; m_fifo.stats(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void L_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; (void)m_fifo.enqueue(reinterpret_cast<U8*>(&e), sizeof(e)); }
  void M_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry e; e.opCode = opCode; e.cmdSeq = cmdSeq; m_fifo.pushBack(reinterpret_cast<U8*>(&e)); }
};

// Review round 2, row 9: a pair saved through a reference to a member slot, then the slot wiped.
struct Table {
  void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse::T response);
  bool m_bad; bool failed() const { return m_bad; }
  Entry m_table[4]; Entry m_one;
  void N21_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry& slot = m_table[0]; slot.opCode = opCode; slot.cmdSeq = cmdSeq; slot = Entry(); } // flagged
  void N22_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; m_one = Entry(); } // flagged
  void N23_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry& slot = m_table[0]; slot.opCode = opCode; slot.cmdSeq = cmdSeq; slot.opCode = 0; } // flagged
  void O_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry& slot = m_table[0]; slot = Entry(); slot.opCode = opCode; slot.cmdSeq = cmdSeq; }
  void P_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry& slot = m_table[0]; slot.opCode = opCode; slot.cmdSeq = cmdSeq; if (failed()) { slot = Entry(); cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } }
  void Q_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Entry& slot = m_table[0]; slot.opCode = opCode; slot.cmdSeq = cmdSeq; }
};
// Round 3: a record saved to, then wiped by memset or by a call that may change it.
void* memset(void* dest, int value, unsigned long size);
struct Rec { FwOpcodeType opCode; U32 cmdSeq; void clear(); U32 age() const { return cmdSeq; } U32 far() const; };
void reset_(Rec& r);
inline void inspect_(const Rec& r) { (void)r; }
void inspectFar_(const Rec& r);
struct Wiped {
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  Rec m_table[4]; Rec m_one;
  void N24_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { Rec& s = m_table[i]; s.opCode = opCode; s.cmdSeq = cmdSeq; memset(&s, 0, sizeof(s)); } // flagged
  void N25_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { Rec& s = m_table[i]; s.opCode = opCode; s.cmdSeq = cmdSeq; s.clear(); } // flagged
  void N26_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; memset(&m_one, 0, sizeof(m_one)); } // flagged
  void N27_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; reset_(m_one); } // flagged
  void N28_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; this->m_one.clear(); } // flagged
  // Accepted: cleared before the save, read only, or wiped on a path that answers.
  void R_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { Rec& s = m_table[i]; memset(&s, 0, sizeof(s)); s.clear(); s.opCode = opCode; s.cmdSeq = cmdSeq; }
  void S_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; inspect_(m_one); (void)m_one.age(); }
  void T_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; if (m_one.age() > 3) { m_one.clear(); cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } }
  // Refused though safe: a function with no body here is called after the save.
  void N75_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; inspectFar_(m_one); } // flagged
  void N76_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_one.opCode = opCode; m_one.cmdSeq = cmdSeq; (void)m_one.far(); } // flagged
};
// Round 4, row 4: after the save, anything that may change the record, its array or an element refuses.
struct Pair { FwOpcodeType opCode; U32 cmdSeq; void clear(); };
void wipeAll(Pair* table, U32 count);
void wipeOps(FwOpcodeType* ops);
inline void look(const Pair* table, U32 count) { (void)table; (void)count; }
static Pair g_tab[4];
struct Slots {
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  bool m_bad; bool failed() const { return m_bad; }
  Pair m_tab[4]; FwOpcodeType m_ops[4]; U32 m_seqs[4]; U32 m_count; Pair* m_ptr; Pair m_other;
  void wipeMine() { m_tab[0].clear(); }
  void quiet() { m_count++; }
  void far();
  Pair& slot(U32 i) { return m_tab[i]; }
  void N29_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; memset(m_tab, 0, sizeof(m_tab)); } // flagged
  void N30_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; memset(&m_tab, 0, sizeof(m_tab)); } // flagged
  void N31_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { g_tab[i].opCode = opCode; g_tab[i].cmdSeq = cmdSeq; memset(g_tab, 0, sizeof(g_tab)); } // flagged
  void N32_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { Pair& s = m_tab[i]; s.opCode = opCode; s.cmdSeq = cmdSeq; memset(m_tab, 0, sizeof(m_tab)); } // flagged
  void N33_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; for (U32 k = 0; k < 4; k++) { m_tab[k].clear(); } } // flagged
  void N34_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; wipeAll(m_tab, 4); } // flagged
  void N35_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_ops[i] = opCode; m_seqs[i] = cmdSeq; memset(m_ops, 0, sizeof(m_ops)); } // flagged
  void N36_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_ops[i] = opCode; m_seqs[i] = cmdSeq; for (U32 k = 0; k < 4; k++) { m_seqs[k] = 0; } } // flagged
  void N37_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_ops[i] = opCode; m_seqs[i] = cmdSeq; wipeOps(m_ops); } // flagged
  void N38_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; if (failed()) { { m_tab[i].cmdSeq = 0; } } } // flagged
  // attacks of our own
  void N39_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; wipeMine(); } // flagged
  void N40_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; far(); } // flagged
  void N41_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; Pair* p = m_tab; p->cmdSeq = 0; } // flagged
  void N42_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; slot(i).clear(); } // flagged
  void N43_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; *this = Slots(); } // flagged
  void N44_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_ptr->opCode = opCode; m_ptr->cmdSeq = cmdSeq; m_other.clear(); } // flagged
  void N45_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; m_tab[i].cmdSeq++; } // flagged
  // Accepted: nothing after the save can change it, or the block that wipes it answers.
  void U_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { memset(m_tab, 0, sizeof(m_tab)); m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; look(m_tab, 4); quiet(); m_count = i; }
  void V_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_ops[i] = opCode; m_seqs[i] = cmdSeq; if (failed()) { wipeAll(m_tab, 4); m_ops[i] = 0; cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK); } }
  void W_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; Pair local; local.opCode = 0; m_other.cmdSeq = 0; }
  // Refused though safe: a function with no body here is called after the save.
  void N77_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; Pair local; local.clear(); } // flagged
  void N78_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; m_other.clear(); } // flagged
};
// Round 4, row 5: a local record handed off must hold both values at the hand-off, whole.
struct Item { FwOpcodeType opCode; U32 cmdSeq; U32 other; void clear(); void set(FwOpcodeType op, U32 seq); U32 age() const; };
struct Box { int send(const U8* data, unsigned long size); void put(Item item); };
void scrub(Item& item);
struct Sender {
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  bool m_bad; bool failed() const { return m_bad; }
  Box m_q;
  void N46_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; memset(&e, 0, sizeof(e)); m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N47_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; e.clear(); m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N48_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; e.cmdSeq = 0; m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N49_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); e.opCode = opCode; e.cmdSeq = cmdSeq; } // flagged
  void N50_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; m_q.send(reinterpret_cast<U8*>(&e), 1); } // flagged
  // attacks of our own
  void N51_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; if (failed()) { e.opCode = opCode; e.cmdSeq = cmdSeq; } m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N52_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; Item& r = e; r.cmdSeq = 0; m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N53_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; scrub(e); m_q.put(e); } // flagged
  void N54_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.opCode = cmdSeq; m_q.send(reinterpret_cast<U8*>(&e), sizeof(e)); } // flagged
  void N55_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; e.cmdSeq++; m_q.put(e); } // flagged
  void N56_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; for (U32 k = 0; k < 2; k++) { m_q.put(e); e.cmdSeq = 0; } } // flagged
  void N57_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.opCode = opCode; e.cmdSeq = cmdSeq; m_q.send(reinterpret_cast<U8*>(&e), sizeof(U8)); } // flagged
  void N58_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e{opCode, cmdSeq, 0}; e = Item(); m_q.put(e); } // flagged
  // Refused though safe: the address of the record is taken before the hand-off.
  void N59_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; memset(&e, 0, sizeof(e)); e.opCode = opCode; e.cmdSeq = cmdSeq; m_q.put(e); } // flagged
  // Accepted: filled, then sent whole; other fields and reads do not matter.
  void X_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.clear(); e.opCode = opCode; e.cmdSeq = cmdSeq; e.other = e.age(); if (failed()) { m_q.send(reinterpret_cast<U8*>(&e), static_cast<unsigned long>(sizeof(e))); } else { m_q.put(e); } e.cmdSeq = 0; }
  void Y_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e; e.set(opCode, cmdSeq); m_q.send(reinterpret_cast<U8*>(&e), sizeof(Item)); }
  void Z_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Item e{opCode, cmdSeq, 0}; m_q.put(e); }
};

// A call after the save must be one whose body is here and writes no record of the saved kind.
struct Calls; extern Calls* g_calls; void freeOpaque_(); void freeWipes_(); inline void freeClean_(U32 v) { (void)v; }
struct Stranger { void go(); void goConst() const; U32 m_n; void count() { m_n++; } };
struct Guard { Guard(); ~Guard(); };
struct Scrub { ~Scrub() { g_calls = nullptr; freeWipes_(); } };
struct Calls {
  Pair m_tab[4]; Pair* m_p; Calls* m_self; Stranger m_o; U32 m_count;
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  void wipeAll() { for (U32 k = 0; k < 4; k++) { m_tab[k] = Pair(); } }
  void constVis() const { m_p->opCode = 0; m_p->cmdSeq = 0; }
  void constVisSelf() const { m_self->wipeAll(); }
  void constVisGlobal() const { g_calls->wipeAll(); }
  void constCast() const { const_cast<Calls*>(this)->wipeAll(); }
  void constOpaque() const;
  static void statVis() { g_calls->wipeAll(); }
  static void statOpaque();
  U32 constReads() const { return m_tab[0].cmdSeq + m_count; }
  void bump() { m_count++; freeClean_(m_count); }
  void N60_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; constVis(); } // flagged
  void N61_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; constVisSelf(); } // flagged
  void N62_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; constVisGlobal(); } // flagged
  void N63_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; constCast(); } // flagged
  void N64_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; constOpaque(); } // flagged
  void N65_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; freeOpaque_(); } // flagged
  void N66_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; freeWipes_(); } // flagged
  void N67_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; statVis(); } // flagged
  void N68_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; statOpaque(); } // flagged
  void N69_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; m_o.go(); } // flagged
  void N70_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; m_o.goConst(); } // flagged
  // attacks of our own: constructor, destructor, a lambda, a function pointer
  void N71_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; Guard g; (void)g; } // flagged
  void N72_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; Scrub s; (void)s; } // flagged
  void N73_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; auto f = [this]() { wipeAll(); }; f(); } // flagged
  void N74_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; void (*f)() = freeWipes_; f(); } // flagged
  // Accepted: the bodies are here and write no Pair.
  void V_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 i) { m_tab[i].opCode = opCode; m_tab[i].cmdSeq = cmdSeq; m_count += constReads(); bump(); freeClean_(i); m_o.count(); }
};
void freeWipes_() { g_calls->wipeAll(); }
// Round 5, row 5 applies to a slot.  A pair saved into members of the component itself (the
// CmdSequencer shape) is judged by the writes in the handler and in the component's own
// non-const functions; other calls after the save are not read.
bool loadFar_(U32 file);
struct Other5 { void run(); };
struct Own5 {
  void cmdResponse_out(FwOpcodeType op, U32 seq, Fw::CmdResponse::T r);
  FwOpcodeType m_opCode; U32 m_cmdSeq; U32 m_count; Other5 m_other;
  void forget() { m_opCode = 0; m_cmdSeq = 0; }
  void bump() { m_count++; }
  void unseen();
  // Accepted
  void A_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 file) { m_cmdSeq = cmdSeq; m_opCode = opCode; if (!loadFar_(file)) { m_count++; } m_other.run(); bump(); }
  // Reported: the handler, or a function of the component, writes the saved member.
  void N79_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_cmdSeq = cmdSeq; m_opCode = opCode; m_cmdSeq = 0; } // flagged
  void N80_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_cmdSeq = cmdSeq; m_opCode = opCode; forget(); } // flagged
  void N81_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { m_cmdSeq = cmdSeq; m_opCode = opCode; unseen(); } // flagged
};
