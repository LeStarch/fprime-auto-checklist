/**
 * @name Command handler missing command response
 * @description Every path through a command handler
 *              (`*_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, ...)`) must
 *              either call `cmdResponse_out` directly, or keep both `opCode`
 *              and `cmdSeq` for a deferred response: store them into member
 *              variables, or build them together into a request record that is
 *              passed on to a call or stored in a member.
 *              A handler with a path that does neither may leave the ground
 *              system waiting forever for a command completion.
 * @kind problem
 * @id cpp/fprime/command-response
 * @problem.severity warning
 * @tags correctness
 *       reliability
 */

import cpp

/** The declared type name of `p`, with any top-level `const` stripped. */
string parameterTypeName(Parameter p) {
  exists(Type t | t = p.getType() |
    result = t.getName() or result = t.(SpecifiedType).getBaseType().getName()
  )
}

/**
 * An implementation of an F Prime command handler: a member function named
 * `*cmdHandler` whose first two parameters are the opcode
 * (`FwOpcodeType`) and the command sequence number (`U32`).
 */
class CmdHandler extends MemberFunction {
  CmdHandler() {
    this.getName().regexpMatch(".*cmdHandler") and
    parameterTypeName(this.getParameter(0)) = "FwOpcodeType" and
    parameterTypeName(this.getParameter(1)) = "U32" and
    this.hasDefinition()
  }

  Parameter getOpCodeParameter() { result = this.getParameter(0) }

  Parameter getCmdSeqParameter() { result = this.getParameter(1) }
}

/** A call to the autocoded command response output port invocation function. */
class CmdResponseCall extends FunctionCall {
  CmdResponseCall() { this.getTarget().getName() = "cmdResponse_out" }
}

/**
 * Holds if `call` sends a command response with `opExpr`/`seqExpr` as opcode
 * and sequence: a `cmdResponse_out` call, or a call to a helper that forwards
 * two of its parameters to a (transitive) `cmdResponse_out` call.
 */
predicate responseCall(FunctionCall call, Expr opExpr, Expr seqExpr) {
  call instanceof CmdResponseCall and
  opExpr = call.getArgument(0) and
  seqExpr = call.getArgument(1)
  or
  exists(Function g, Parameter gOp, Parameter gSeq, FunctionCall inner |
    call.getTarget() = g and
    gOp = g.getAParameter() and
    gSeq = g.getAParameter() and
    inner.getEnclosingFunction() = g and
    responseCall(inner, gOp.getAnAccess(), gSeq.getAnAccess()) and
    opExpr = call.getArgument(gOp.getIndex()) and
    seqExpr = call.getArgument(gSeq.getIndex())
  )
}

/**
 * Holds if `node` is a call inside `h` that sends the command response
 * directly (possibly via a helper), reading both the opcode and sequence
 * parameters. The response value is not constrained: sending the wrong value
 * is a different defect than never responding at all.
 */
predicate directResponse(CmdHandler h, ControlFlowNode node) {
  exists(FunctionCall call | call = node |
    call.getEnclosingFunction() = h and
    (
      call instanceof CmdResponseCall
      or
      responseCall(call, h.getOpCodeParameter().getAnAccess(), h.getCmdSeqParameter().getAnAccess())
    )
  )
  or
  handOff(h, node)
}

/** Holds if `e` names a member of the object the enclosing function runs on (`m_x`, `this->m_x`, `this->m_rec.m_x`), not a field of a local. */
predicate thisField(Expr e) {
  e instanceof ImplicitThisFieldAccess
  or
  e.(FieldAccess).getQualifier() instanceof ThisExpr
  or
  thisField(e.(FieldAccess).getQualifier())
}

/**
 * Holds if local record `v` of `h` is given parameter `p`: `p` is an argument
 * of a member function called on `v` (a setter), or is assigned to a field of
 * `v`.
 */
predicate localRecordGiven(CmdHandler h, LocalVariable v, Parameter p) {
  v.getFunction() = h and
  p = h.getAParameter() and
  (
    exists(FunctionCall c |
      c.getQualifier() = v.getAnAccess() and
      c.getAnArgument() = p.getAnAccess() and
      not c.getTarget() instanceof Operator
    )
    or
    exists(Assignment a |
      a.getLValue().(FieldAccess).getQualifier() = v.getAnAccess() and
      a.getRValue() = p.getAnAccess()
    )
  )
}

/**
 * Holds if local record `v` of `h` is filled in after it is declared with both
 * the opcode and the sequence number: each is given to `v` by a setter or a
 * field assignment, or a request record is assigned to `v` as a whole.
 */
predicate filledLocalRecord(CmdHandler h, LocalVariable v) {
  localRecordGiven(h, v, h.getOpCodeParameter()) and
  localRecordGiven(h, v, h.getCmdSeqParameter())
  or
  exists(Assignment a | a.getLValue() = v.getAnAccess() and requestValue(h, a.getRValue()))
  or
  exists(FunctionCall c |
    c.getTarget().hasName("operator=") and
    c.getQualifier() = v.getAnAccess() and
    requestValue(h, c.getArgument(0))
  )
}

/**
 * Holds if `e`, as a whole, is a request record holding both the opcode and
 * the sequence number of `h`: a record built from the two parameters
 * (constructor or braces), a record built around such a record, or a local
 * variable initialized with one or filled in with both (as when a record is
 * populated before it is sent to a state machine as signal data). A field
 * read from a record is not.
 */
predicate requestValue(CmdHandler h, Expr e) {
  e.getEnclosingFunction() = h and
  (
    exists(ConstructorCall c | c = e |
      c.getAnArgument() = h.getOpCodeParameter().getAnAccess() and
      c.getAnArgument() = h.getCmdSeqParameter().getAnAccess()
      or
      requestValue(h, c.getAnArgument())
    )
    or
    exists(ClassAggregateLiteral l | l = e |
      l.getAFieldExpr(_) = h.getOpCodeParameter().getAnAccess() and
      l.getAFieldExpr(_) = h.getCmdSeqParameter().getAnAccess()
      or
      requestValue(h, l.getAFieldExpr(_))
    )
    or
    exists(LocalVariable v | e = v.getAnAccess() |
      requestValue(h, v.getInitializer().getExpr()) or filledLocalRecord(h, v)
    )
  )
}

/**
 * Holds if `node` hands a request record on: the record is an argument of a
 * call (not an event or telemetry call, not an operator), or it is assigned to
 * a member. The hand-off is the call or the assignment, not the construction,
 * so a record sent on one branch only does not cover the other branch.
 */
predicate handOff(CmdHandler h, ControlFlowNode node) {
  exists(Call c | c = node |
    not c instanceof ConstructorCall and
    requestValue(h, c.getAnArgument()) and
    not c.(FunctionCall).getTarget().getName().regexpMatch("(log_|tlmWrite_).*") and
    not c.(FunctionCall).getTarget() instanceof Operator
  )
  or
  exists(Assignment a | a = node | thisField(a.getLValue()) and requestValue(h, a.getRValue()))
  or
  exists(FunctionCall c | c = node |
    c.getTarget().hasName("operator=") and
    thisField(c.getQualifier()) and
    requestValue(h, c.getArgument(0))
  )
}

/**
 * Holds if `node` stores `valueExpr` into member variable `f`: a direct
 * assignment, or a call to a helper that assigns one of its parameters to `f`.
 */
predicate fieldStore(ControlFlowNode node, Expr valueExpr, Field f) {
  exists(Assignment a | a = node |
    a.getRValue() = valueExpr and
    thisField(a.getLValue()) and
    a.getLValue().(FieldAccess).getTarget() = f
  )
  or
  exists(FunctionCall call, Function g, Parameter gP | call = node |
    call.getTarget() = g and
    gP = g.getAParameter() and
    exists(ControlFlowNode inner |
      inner.(Expr).getEnclosingFunction() = g and
      fieldStore(inner, gP.getAnAccess(), f)
    ) and
    valueExpr = call.getArgument(gP.getIndex())
  )
}

/**
 * Holds if `node`, inside `h`, stores parameter `p` into member variable `f`
 * of the handler's component class (directly or via a base class).
 */
predicate memberStore(CmdHandler h, Parameter p, Field f, ControlFlowNode node) {
  node.getControlFlowScope() = h and
  fieldStore(node, p.getAnAccess(), f)
}

/**
 * Holds if `h` contains stores of its opcode parameter into `fOp` and its
 * sequence parameter into `fSeq`: the deferred command response pattern. The
 * call that later reads them is not required, since it commonly lives in
 * another translation unit.
 */
predicate deferredPair(CmdHandler h, Field fOp, Field fSeq) {
  memberStore(h, h.getOpCodeParameter(), fOp, _) and
  memberStore(h, h.getCmdSeqParameter(), fSeq, _) and
  fOp != fSeq
}

/** Holds if `node` stores the opcode parameter of `h` for a deferred response. */
predicate deferredOpCodeStore(CmdHandler h, ControlFlowNode node) {
  exists(Field fOp | deferredPair(h, fOp, _) and memberStore(h, h.getOpCodeParameter(), fOp, node))
}

/** Holds if `node` stores the sequence parameter of `h` for a deferred response. */
predicate deferredCmdSeqStore(CmdHandler h, ControlFlowNode node) {
  exists(Field fSeq | deferredPair(h, _, fSeq) and memberStore(h, h.getCmdSeqParameter(), fSeq, node))
}

/**
 * Holds if `node` is `FW_ASSERT(false, ...)` or `FW_ASSERT(0, ...)`: the
 * unreachable-code idiom (only that macro: another of the same shape need not stop execution). Execution does not continue past it, so a path
 * through it owes no command response.
 */
predicate unreachableAssert(ControlFlowNode node) {
  exists(ConditionalExpr c | c = node |
    exists(MacroInvocation mi | mi.getMacroName() = "FW_ASSERT" and mi.getAnExpandedElement() = c) and
    c.getCondition().(Literal).getValue() = "0" and
    c.getElse() instanceof Call
  )
}

/**
 * Control-flow nodes of `h` reachable from its entry without passing through
 * a direct `cmdResponse_out` call or a deferred-response store of the opcode
 * parameter.
 */
predicate flowMissingOpCodeAction(CmdHandler h, ControlFlowNode n) {
  n = h.getBlock()
  or
  exists(ControlFlowNode mid |
    flowMissingOpCodeAction(h, mid) and
    not directResponse(h, mid) and
    not unreachableAssert(mid) and
    not deferredOpCodeStore(h, mid) and
    n = mid.getASuccessor()
  )
}

/**
 * Control-flow nodes of `h` reachable from its entry without passing through
 * a direct `cmdResponse_out` call or a deferred-response store of the
 * sequence parameter.
 */
predicate flowMissingCmdSeqAction(CmdHandler h, ControlFlowNode n) {
  n = h.getBlock()
  or
  exists(ControlFlowNode mid |
    flowMissingCmdSeqAction(h, mid) and
    not directResponse(h, mid) and
    not unreachableAssert(mid) and
    not deferredCmdSeqStore(h, mid) and
    n = mid.getASuccessor()
  )
}

/**
 * Holds if some path through `h` reaches the function exit without a direct
 * `cmdResponse_out` call and without completing a deferred response (a path
 * satisfies the deferred pattern only if it stores both the opcode and the
 * sequence number into member variables that a `cmdResponse_out` call reads).
 */
predicate hasUnrespondedPath(CmdHandler h) {
  flowMissingOpCodeAction(h, h) or
  flowMissingCmdSeqAction(h, h)
}

from CmdHandler h
where hasUnrespondedPath(h)
select h,
  "Command handler " + h.getName() +
    " has a path that neither calls cmdResponse_out nor saves opCode and cmdSeq" +
    " into member variables or a request for a deferred response."
