// Checks that reason about the F Prime component model: constructors, command
// handlers, cyclic handlers and ground-originated data.
#include "FprimeChecks.h"

#include "clang/AST/ParentMapContext.h"
#include "clang/Analysis/CFG.h"

#include <regex>

using namespace clang::ast_matchers;

namespace clang {
namespace tidy {
namespace fprime {

namespace {

template <typename NodeT> void collect(const Stmt *S, llvm::SmallVectorImpl<const NodeT *> &Out) {
  if (!S)
    return;
  if (const auto *N = dyn_cast<NodeT>(S))
    Out.push_back(N);
  for (const Stmt *C : S->children())
    collect<NodeT>(C, Out);
}

bool containsStmt(const Stmt *Outer, const Stmt *Inner) {
  if (!Outer)
    return false;
  if (Outer == Inner)
    return true;
  for (const Stmt *C : Outer->children())
    if (containsStmt(C, Inner))
      return true;
  return false;
}

StringRef typedefName(QualType T) {
  T = T.getNonReferenceType().getLocalUnqualifiedType();
  if (const auto *TT = T->getAs<TypedefType>())
    return identName(TT->getDecl());
  return StringRef();
}

bool isCmdHandler(const CXXMethodDecl *M) {
  return M && M->getDeclName().isIdentifier() && M->getName().endswith("cmdHandler") && M->getNumParams() >= 2 &&
         typedefName(M->getParamDecl(0)->getType()) == "FwOpcodeType" &&
         typedefName(M->getParamDecl(1)->getType()) == "U32" && M->hasBody();
}

const ParmVarDecl *paramOf(const Expr *E) {
  return dyn_cast_or_null<ParmVarDecl>(accessedDecl(E->IgnoreParenImpCasts()));
}
const FieldDecl *fieldOf(const Expr *E) {
  return dyn_cast_or_null<FieldDecl>(accessedDecl(E->IgnoreParenImpCasts()));
}

} // namespace

// cpp/fprime/uninitialized-member
class UninitializedMemberCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(cxxConstructorDecl(isDefinition(), unless(isImplicit()), unless(isDeleted()), unless(isCopyConstructor()),
                                     unless(isMoveConstructor()), hasBody(stmt()))
                      .bind("ctor"),
                  this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Ctor = R.Nodes.getNodeAs<CXXConstructorDecl>("ctor");
    const CXXRecordDecl *Class = Ctor->getParent();
    if (Class->isUnion() || Ctor->isTemplateInstantiation())
      return;
    for (const FieldDecl *M : Class->fields()) {
      if (!isScalarLike(M->getType()) || M->hasInClassInitializer())
        continue;
      bool Initialised = false;
      for (const CXXCtorInitializer *Init : Ctor->inits())
        if (Init->isMemberInitializer() && Init->getMember() == M && Init->isWritten())
          Initialised = true;
      if (Initialised || writtenIn(M, Ctor, 0))
        continue;
      diag(Ctor->getLocation(), "Constructor of %0 does not initialize member %1.") << Class->getName() << M->getName();
    }
  }

private:
  static bool isScalarLike(QualType T) {
    while (const auto *Arr = T->getAsArrayTypeUnsafe())
      T = Arr->getElementType();
    return T->isArithmeticType() || T->isPointerType() || T->isEnumeralType();
  }
  static bool writtenIn(const FieldDecl *M, const FunctionDecl *F, unsigned Depth) {
    if (!F || !F->hasBody() || Depth > 4)
      return false;
    llvm::SmallVector<const MemberExpr *, 8> Accesses;
    collect<MemberExpr>(F->getBody(), Accesses);
    if (const auto *Ctor = dyn_cast<CXXConstructorDecl>(F))
      for (const CXXCtorInitializer *Init : Ctor->inits())
        collect<MemberExpr>(Init->getInit(), Accesses);
    ASTContext &Ctx = F->getASTContext();
    for (const MemberExpr *ME : Accesses) {
      if (ME->getMemberDecl() != M)
        continue;
      if (modifiedAccess(ME, Ctx))
        return true;
    }
    llvm::SmallVector<const CallExpr *, 8> Calls;
    collect<CallExpr>(F->getBody(), Calls);
    for (const CallExpr *C : Calls)
      if (const FunctionDecl *Callee = C->getDirectCallee(); Callee && Callee != F && writtenIn(M, Callee, Depth + 1))
        return true;
    return false;
  }
  // The access is modified, has its address taken, sits under an assignment, or (array) is passed to a call.
  static bool modifiedAccess(const MemberExpr *ME, ASTContext &Ctx) {
    DynTypedNode Cur = DynTypedNode::create(*ME);
    bool First = true;
    while (true) {
      const auto &Parents = Ctx.getParents(Cur);
      if (Parents.empty())
        return false;
      const Stmt *P = Parents[0].get<Stmt>();
      if (!P)
        return false;
      if (const auto *B = dyn_cast<BinaryOperator>(P)) {
        if (B->isAssignmentOp())
          return true;
      } else if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(P)) {
        if (OC->isAssignmentOp() || OC->getOperator() == OO_PlusPlus || OC->getOperator() == OO_MinusMinus)
          return true;
      } else if (const auto *U = dyn_cast<UnaryOperator>(P)) {
        if (First && (U->isIncrementDecrementOp() || U->getOpcode() == UO_AddrOf))
          return true;
      } else if (const auto *CE = dyn_cast<CXXConstructExpr>(P)) {
        if (ME->getType()->isArrayType())
          for (const Expr *Arg : CE->arguments())
            if (Arg->IgnoreParenImpCasts() == ME)
              return true;
        return false;
      } else if (const auto *C = dyn_cast<CallExpr>(P)) {
        if (ME->getType()->isArrayType())
          for (const Expr *Arg : C->arguments())
            if (Arg->IgnoreParenImpCasts() == ME)
              return true;
        // Passed by non-const reference: CodeQL's VariableAccess.isModified().
        if (const FunctionDecl *Callee = C->getDirectCallee()) {
          unsigned Off = isa<CXXOperatorCallExpr>(C) && isa<CXXMethodDecl>(Callee) ? 1 : 0;
          for (unsigned I = Off; I < C->getNumArgs(); ++I)
            if (C->getArg(I)->IgnoreParenImpCasts() == ME && I - Off < Callee->getNumParams())
              if (const auto *RT = Callee->getParamDecl(I - Off)->getType()->getAs<LValueReferenceType>();
                  RT && !RT->getPointeeType().isConstQualified())
                return true;
        }
        if (const auto *MC = dyn_cast<CXXMemberCallExpr>(C))
          if (MC->getImplicitObjectArgument()->IgnoreParenImpCasts() == ME && !MC->getMethodDecl()->isConst())
            return true;
        return false;
      } else if (const auto *AE = dyn_cast<ArraySubscriptExpr>(P)) {
        if (AE->getBase()->IgnoreParenImpCasts() != ME)
          return false;
      } else if (!isa<ImplicitCastExpr>(P) && !isa<ParenExpr>(P) && !isa<MemberExpr>(P)) {
        return false;
      }
      First = false;
      Cur = Parents[0];
    }
  }
};

// cpp/fprime/unthrottled-cyclic-event
class UnthrottledCyclicEventCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(cxxMemberCallExpr(callee(cxxMethodDecl().bind("logger")), hasAncestor(functionDecl().bind("handler")))
                      .bind("call"),
                  this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Logger = R.Nodes.getNodeAs<CXXMethodDecl>("logger");
    const auto *Handler = R.Nodes.getNodeAs<FunctionDecl>("handler");
    const auto *Call = R.Nodes.getNodeAs<CXXMemberCallExpr>("call");
    if (!Logger->getDeclName().isIdentifier() || !isCyclicHandler(Handler))
      return;
    static const std::regex EventName("log_(DIAGNOSTIC|ACTIVITY_(LO|HI)|WARNING_(LO|HI)|COMMAND|FATAL)_.*");
    std::string Name = Logger->getNameAsString();
    if (!std::regex_match(Name, EventName) || StringRef(Name).endswith("_ThrottleClear"))
      return;
    if (isThrottled(Logger) || hasThrottleField(Logger) || gatedOnState(Call, Handler, *R.Context))
      return;
    diag(Call->getExprLoc(), "Event %0 is emitted from cyclic handler %1 without throttling or a change-of-state gate.")
        << Name << Handler->getName();
  }

private:
  static bool isCyclicHandler(const FunctionDecl *F) {
    if (!F->getDeclName().isIdentifier())
      return false;
    if (isSchedInHandler(identName(F)))
      return true;
    std::string Lower = identName(F).lower();
    static const std::regex Pattern(".*sched.*_handler|run.*_handler|.*cycle.*_handler|.*tick.*_handler");
    return std::regex_match(Lower, Pattern);
  }
  static bool isThrottled(const CXXMethodDecl *Logger) {
    const FunctionDecl *Def = nullptr;
    if (!Logger->hasBody(Def) || !Def)
      return false;
    llvm::SmallVector<const MemberExpr *, 8> Accesses;
    collect<MemberExpr>(Def->getBody(), Accesses);
    return llvm::any_of(Accesses, [](const MemberExpr *ME) { return identName(ME->getMemberDecl()).endswith("Throttle"); });
  }
  // The FPP `throttle` keyword autocodes an `m_<Event>Throttle` counter into the component base.
  static bool hasThrottleField(const CXXMethodDecl *Logger) {
    static const std::regex Prefix("^log_(DIAGNOSTIC|ACTIVITY_(LO|HI)|WARNING_(LO|HI)|COMMAND|FATAL)_");
    std::string Event = std::regex_replace(Logger->getNameAsString(), Prefix, "");
    const CXXRecordDecl *RD = Logger->getParent();
    while (RD && RD->hasDefinition()) {
      for (const FieldDecl *FD : RD->fields())
        if (identName(FD).endswith("Throttle") && identName(FD).contains(Event))
          return true;
      RD = RD->getNumBases() == 1 ? RD->bases_begin()->getType()->getAsCXXRecordDecl() : nullptr;
    }
    return false;
  }
  static bool gatedOnState(const Stmt *Call, const FunctionDecl *Handler, ASTContext &Ctx) {
    DynTypedNode Cur = DynTypedNode::create(*Call);
    while (true) {
      const auto &Parents = Ctx.getParents(Cur);
      if (Parents.empty())
        return false;
      const Stmt *P = Parents[0].get<Stmt>();
      if (!P)
        return false;
      // An `if` or `switch` whose condition reads a field gates the event on component state
      // (the query's stated intent).  CodeQL's extractor misses `a && b` conditions and switch
      // expressions here; that is a CodeQL defect we deliberately do not mirror.
      const Expr *Cond = nullptr;
      if (const auto *If = dyn_cast<IfStmt>(P))
        Cond = If->getCond();
      else if (const auto *Sw = dyn_cast<SwitchStmt>(P))
        Cond = Sw->getCond();
      if (Cond && containsStmt(Cond, Call))
        Cond = nullptr;
      if (Cond) {
        llvm::SmallVector<const MemberExpr *, 4> Fields;
        collect<MemberExpr>(Cond, Fields);
        if (llvm::any_of(Fields, [](const MemberExpr *ME) { return isa<FieldDecl>(ME->getMemberDecl()); }))
          return true;
      }
      Cur = Parents[0];
    }
  }
};

// cpp/fprime/assert-on-untrusted-input
class AssertOnUntrustedInputCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(functionDecl(isDefinition(), hasBody(stmt())).bind("fn"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    const SourceManager &SM = *R.SourceManager;
    if (inTestPath(SM.getFilename(SM.getExpansionLoc(Fn->getLocation()))))
      return;
    // Sources: command arguments and parameter-get results, propagated through local variables.
    std::map<const ValueDecl *, std::string> Tainted;
    // Assignments of an untainted value end the taint only where every path passes one.
    std::map<const ValueDecl *, llvm::SmallVector<const Stmt *, 4>> Kills;
    if (Fn->getDeclName().isIdentifier() && Fn->getName().endswith("_cmdHandler"))
      for (unsigned I = 2; I < Fn->getNumParams(); ++I)
        Tainted[Fn->getParamDecl(I)] = "command argument " + Fn->getParamDecl(I)->getNameAsString();
    bool Changed = true;
    while (Changed) {
      Changed = false;
      llvm::SmallVector<const VarDecl *, 8> Vars;
      collectVars(Fn->getBody(), Vars);
      for (const VarDecl *V : Vars)
        if (!Tainted.count(V) && V->getInit())
          if (auto What = valueSource(V->getInit(), Tainted)) {
            Tainted[V] = *What;
            Changed = true;
          }
      llvm::SmallVector<const BinaryOperator *, 8> Assigns;
      collect<BinaryOperator>(Fn->getBody(), Assigns);
      for (const BinaryOperator *B : Assigns) {
        if (B->getOpcode() != BO_Assign)
          continue;
        const auto *V = dyn_cast_or_null<VarDecl>(accessedDecl(B->getLHS()->IgnoreParenImpCasts()));
        if (!V || !V->isLocalVarDeclOrParm())
          continue;
        auto What = valueSource(B->getRHS(), Tainted);
        if (!What && Tainted.count(V) && !llvm::is_contained(Kills[V], B))
          Kills[V].push_back(B);
        if (What && !Tainted.count(V)) {
          Tainted[V] = *What;
          Changed = true;
        }
      }
    }
    llvm::SmallVector<const ConditionalOperator *, 8> Conds;
    collect<ConditionalOperator>(Fn->getBody(), Conds);
    std::set<unsigned> Reported;
    for (const ConditionalOperator *C : Conds) {
      SourceLocation Loc = C->getBeginLoc();
      if (!Loc.isMacroID() || !isAssertMacro(Lexer::getImmediateMacroNameForDiagnostics(Loc, SM, R.Context->getLangOpts())))
        continue;
      const Expr *Asserted = assertedCondition(C);
      if (!Asserted || enclosingFunction(C, *R.Context) != Fn)
        continue;
      auto What = sourceOf(Asserted, Tainted, Kills, Fn, *R.Context);
      if (!What)
        continue;
      SourceLocation Expansion = SM.getExpansionLoc(Loc);
      if (!Reported.insert(Expansion.getRawEncoding()).second)
        continue;
      diag(Expansion, "FW_ASSERT checks %0, which originates from the ground; validate and report instead.") << *What;
    }
  }

private:
  static void collectVars(const Stmt *S, llvm::SmallVectorImpl<const VarDecl *> &Out) {
    if (!S)
      return;
    if (const auto *DS = dyn_cast<DeclStmt>(S))
      for (const Decl *D : DS->decls())
        if (const auto *V = dyn_cast<VarDecl>(D))
          Out.push_back(V);
    for (const Stmt *C : S->children())
      collectVars(C, Out);
  }
  // The expression itself (through parentheses and casts) is a tainted access or a paramGet_* call.
  static llvm::Optional<std::string> valueSource(const Expr *E, const std::map<const ValueDecl *, std::string> &Tainted) {
    E = E->IgnoreParenImpCasts();
    if (const auto *Cast = dyn_cast<ExplicitCastExpr>(E))
      return valueSource(Cast->getSubExpr(), Tainted);
    if (const auto *U = dyn_cast<UnaryOperator>(E); U && U->getOpcode() == UO_AddrOf)
      return valueSource(U->getSubExpr(), Tainted);
    if (const ValueDecl *V = accessedDecl(E))
      if (auto It = Tainted.find(V); It != Tainted.end())
        return It->second;
    if (const auto *C = dyn_cast<CallExpr>(E))
      if (const FunctionDecl *F = C->getDirectCallee(); F && F->getDeclName().isIdentifier() && F->getName().startswith("paramGet_"))
        return std::string("parameter value from ") + F->getNameAsString();
    return llvm::None;
  }
  static llvm::Optional<std::string> sourceOf(const Expr *E, const std::map<const ValueDecl *, std::string> &Tainted,
                                              const std::map<const ValueDecl *, llvm::SmallVector<const Stmt *, 4>> &Kills,
                                              const FunctionDecl *Fn, ASTContext &Ctx) {
    llvm::SmallVector<const Expr *, 16> Exprs;
    collect<Expr>(E, Exprs);
    for (const Expr *X : Exprs) {
      if (const ValueDecl *V = accessedDecl(X))
        if (auto It = Tainted.find(V); It != Tainted.end()) {
          if (auto K = Kills.find(V); K != Kills.end() && definedOnEveryPath(K->second, X, Fn, Ctx))
            continue;
          return It->second;
        }
      if (const auto *C = dyn_cast<CallExpr>(X))
        if (const FunctionDecl *F = C->getDirectCallee(); F && F->getDeclName().isIdentifier() && F->getName().startswith("paramGet_"))
          return std::string("parameter value from ") + F->getNameAsString();
    }
    return llvm::None;
  }
};

// cpp/fprime/command-response
class CommandResponseCheck : public ClangTidyCheck {
  struct ClassModel;

public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(functionDecl(isDefinition(), hasBody(stmt())).bind("fn"), this);
  }
  // Collect every function definition; handlers are judged once the whole TU is known, since
  // response forwarders and deferred-response readers may live in other classes.
  void check(const MatchFinder::MatchResult &R) override {
    Ctx = R.Context;
    Defs.push_back(R.Nodes.getNodeAs<FunctionDecl>("fn"));
  }
  void onEndOfTranslationUnit() override {
    if (!Ctx)
      return;
    ClassModel Model = buildModel(Defs);
    for (const FunctionDecl *F : Defs)
      if (const auto *H = dyn_cast<CXXMethodDecl>(F); H && isCmdHandler(H))
        judge(H, Model, *Ctx);
    Defs.clear();
    Ctx = nullptr;
  }

private:
  llvm::SmallVector<const FunctionDecl *, 64> Defs;
  ASTContext *Ctx = nullptr;

  void judge(const CXXMethodDecl *H, const ClassModel &Model, ASTContext &Context) {
    const ParmVarDecl *OpParam = H->getParamDecl(0), *SeqParam = H->getParamDecl(1);
    // Fields this handler saves opCode and cmdSeq into.  The saved pair answers the command later.
    std::set<const ValueDecl *> DeferredOp, DeferredSeq;
    llvm::SmallVector<const Stmt *, 8> Nodes;
    collect<Stmt>(H->getBody(), Nodes);
    for (const Stmt *N : Nodes) {
      if (const ValueDecl *F = storedField(N, OpParam, Model))
        DeferredOp.insert(F);
      if (const ValueDecl *F = storedField(N, SeqParam, Model))
        DeferredSeq.insert(F);
    }
    // A saved value answers the command only if it survives the handler and something reads it:
    // a member the handler overwrites after saving, or that no function reads, keeps nothing.
    for (auto *Set : {&DeferredOp, &DeferredSeq})
      for (auto It = Set->begin(); It != Set->end();)
        It = (overwrittenAfterSave(H, *It, Set == &DeferredOp ? OpParam : SeqParam, Model, Context) || !readSomewhere(*It)) ? Set->erase(It)
                                                                                                                         : std::next(It);
    // The pair needs two members: one member cannot hold both values.
    bool Distinct = false;
    for (const ValueDecl *FOp : DeferredOp)
      for (const ValueDecl *FSeq : DeferredSeq)
        Distinct |= FOp != FSeq;
    if (!Distinct) {
      DeferredOp.clear();
      DeferredSeq.clear();
    }
    auto IsAction = [&](const Stmt *S, bool Op) {
      if (const auto *C = dyn_cast<CallExpr>(S))
        if (isDirectResponse(C, OpParam, SeqParam, Model))
          return true;
      if (handsOff(S, OpParam, SeqParam))
        return true;
      const auto &Fields = Op ? DeferredOp : DeferredSeq;
      for (const ValueDecl *F : Fields)
        if (storesParamToField(S, Op ? OpParam : SeqParam, F, Model))
          return true;
      return false;
    };
    if (pathWithoutAction(H, Context, [&](const Stmt *S) { return IsAction(S, true); }) ||
        pathWithoutAction(H, Context, [&](const Stmt *S) { return IsAction(S, false); }))
      diag(H->getLocation(), "Command handler %0 has a path that neither calls cmdResponse_out nor saves opCode and cmdSeq into "
                             "member variables or a request for a deferred response.")
          << H->getName();
  }

  struct ClassModel {
    // Functions forwarding (opCode, cmdSeq) parameters to cmdResponse_out: param indices.
    std::map<const FunctionDecl *, std::set<std::pair<unsigned, unsigned>>> Forwarders;
    // Functions storing a parameter into a field: (param index, field).
    std::map<const FunctionDecl *, std::set<std::pair<unsigned, const ValueDecl *>>> Storers;
    std::set<std::pair<const ValueDecl *, const ValueDecl *>> DeferredReads;
  };

  static bool isCmdResponseOut(const CallExpr *C) {
    const FunctionDecl *F = C->getDirectCallee();
    return F && F->getDeclName().isIdentifier() && F->getName() == "cmdResponse_out" && C->getNumArgs() >= 2;
  }

  // (opExpr, seqExpr) pairs for which this call is a response call.
  static llvm::SmallVector<std::pair<const Expr *, const Expr *>, 2> responseArgs(const CallExpr *C, const ClassModel &M) {
    llvm::SmallVector<std::pair<const Expr *, const Expr *>, 2> Out;
    if (isCmdResponseOut(C))
      Out.push_back({C->getArg(0), C->getArg(1)});
    if (const FunctionDecl *F = C->getDirectCallee())
      if (auto It = M.Forwarders.find(F->getCanonicalDecl()); It != M.Forwarders.end())
        for (auto [OpIdx, SeqIdx] : It->second)
          if (OpIdx < C->getNumArgs() && SeqIdx < C->getNumArgs())
            Out.push_back({C->getArg(OpIdx), C->getArg(SeqIdx)});
    return Out;
  }

  static bool isDirectResponse(const CallExpr *C, const ParmVarDecl *Op, const ParmVarDecl *Seq, const ClassModel &M) {
    if (isCmdResponseOut(C))
      return true;
    for (auto [OpE, SeqE] : responseArgs(C, M))
      if (paramOf(OpE) == Op && paramOf(SeqE) == Seq)
        return true;
    return false;
  }

  // Does H, after saving parameter P to storage F, always assign F something else?  Only an
  // assignment that is a statement of a block enclosing the save counts: one in a branch of its
  // own (an error path that clears the pair and responds) leaves the save standing elsewhere.
  static bool overwrittenAfterSave(const CXXMethodDecl *H, const ValueDecl *F, const ParmVarDecl *P, const ClassModel &M, ASTContext &Context) {
    const SourceManager &SM = Context.getSourceManager();
    llvm::SmallVector<const Stmt *, 32> Nodes;
    collect<Stmt>(H->getBody(), Nodes);
    for (const Stmt *N : Nodes) {
      const auto *B = dyn_cast<BinaryOperator>(N);
      bool Overwrites = B && B->isAssignmentOp() && thisField(B->getLHS()) == F;
      // The record holding F assigned as a whole (`slot = Entry();`, `m_table[0] = Entry();`,
      // through a reference too) wipes F, unless the new value carries the parameter.
      const Expr *Whole = nullptr, *Value = nullptr;
      if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(N); OC && OC->getOperator() == OO_Equal && OC->getNumArgs() == 2) {
        Whole = OC->getArg(0);
        Value = OC->getArg(1);
      } else if (B && B->getOpcode() == BO_Assign) {
        Whole = B->getLHS();
        Value = B->getRHS();
      }
      // The record handed to a call that can write it wipes F too: its address or a non-const
      // reference as an argument (`memset(&slot, 0, sizeof(slot))`, `reset(slot)`), or a
      // non-const member function called on it (`slot.clear()`).
      llvm::SmallVector<const Expr *, 4> Wholes;
      if (Whole && !mentions(Value, P))
        Wholes.push_back(Whole);
      if (const auto *Call = dyn_cast<CallExpr>(N); Call && !isa<CXXOperatorCallExpr>(Call) && !mentions(Call, P)) {
        if (const auto *MC = dyn_cast<CXXMemberCallExpr>(Call); MC && MC->getMethodDecl() && !MC->getMethodDecl()->isConst())
          Wholes.push_back(MC->getImplicitObjectArgument());
        const FunctionDecl *Callee = Call->getDirectCallee();
        for (unsigned I = 0; I < Call->getNumArgs(); ++I) {
          const Expr *Arg = Call->getArg(I)->IgnoreParenCasts();
          if (const auto *U = dyn_cast<UnaryOperator>(Arg); U && U->getOpcode() == UO_AddrOf) {
            if (!Call->getArg(I)->getType()->getPointeeType().isConstQualified())
              Wholes.push_back(U->getSubExpr());
          } else if (Callee && I < Callee->getNumParams()) {
            QualType T = Callee->getParamDecl(I)->getType();
            if (T->isLValueReferenceType() && !T->getPointeeType().isConstQualified())
              Wholes.push_back(Arg);
          }
        }
      }
      if (const auto *Field = dyn_cast<FieldDecl>(F))
        for (const Expr *W : Wholes)
          if (const auto *RD = thisField(W) ? W->IgnoreParenImpCasts()->getType()->getAsRecordDecl() : nullptr)
            Overwrites |= RD->getCanonicalDecl() == Field->getParent()->getCanonicalDecl();
      if (!Overwrites || storesParamToField(N, P, F, M))
        continue;
      auto Parents = Context.getParents(*N);
      while (!Parents.empty() && (Parents[0].get<ExprWithCleanups>() || Parents[0].get<CastExpr>() || Parents[0].get<ParenExpr>()))
        Parents = Context.getParents(Parents[0]);
      const auto *Block = Parents.empty() ? nullptr : Parents[0].get<CompoundStmt>();
      if (!Block)
        continue;
      llvm::SmallVector<const Stmt *, 32> Inside;
      collect<Stmt>(Block, Inside);
      bool SaveBefore = false, SaveAfter = false;
      for (const Stmt *S : Inside)
        if (storesParamToField(S, P, F, M))
          (SM.isBeforeInTranslationUnit(SM.getExpansionLoc(S->getBeginLoc()), SM.getExpansionLoc(N->getBeginLoc())) ? SaveBefore : SaveAfter) = true;
      if (SaveBefore && !SaveAfter)
        return true;
    }
    return false;
  }
  static bool mentions(const Stmt *S, const ParmVarDecl *P) {
    if (!S)
      return false;
    if (const auto *R = dyn_cast<DeclRefExpr>(S); R && R->getDecl() == P)
      return true;
    for (const Stmt *C : S->children())
      if (mentions(C, P))
        return true;
    return false;
  }
  // Is storage F read by a function of the translation unit (anything but the target of a plain
  // assignment)?  Only asked of a member of a class whose methods are all defined here; the
  // reader of any other storage may be in a translation unit this check does not see.
  bool readSomewhere(const ValueDecl *F) const {
    const auto *FD = dyn_cast<FieldDecl>(F);
    const auto *RD = FD ? dyn_cast<CXXRecordDecl>(FD->getParent()) : nullptr;
    if (!RD || FD->getAccess() == AS_public)
      return true;
    for (const CXXMethodDecl *Method : RD->methods())
      if (!Method->isImplicit() && !Method->isDeleted() && !Method->isDefaulted() && !Method->isPure() && !Method->hasBody())
        return true;
    if (RD->hasFriends())
      return true;
    for (const FunctionDecl *G : Defs) {
      llvm::SmallVector<const Expr *, 64> Exprs;
      collect<Expr>(G->getBody(), Exprs);
      std::set<const Expr *> Targets;
      for (const Expr *E : Exprs)
        if (const auto *B = dyn_cast<BinaryOperator>(E); B && B->getOpcode() == BO_Assign)
          Targets.insert(B->getLHS()->IgnoreParenImpCasts());
      for (const Expr *E : Exprs)
        if (isa<MemberExpr>(E) && accessedDecl(E) == F && !Targets.count(E))
          return true;
    }
    return false;
  }
  // Event and telemetry calls report a value; they do not keep it for a later response.
  static bool isReportingCall(const CallExpr *C) {
    const FunctionDecl *F = C->getDirectCallee();
    return F && F->getDeclName().isIdentifier() && (F->getName().startswith("log_") || F->getName().startswith("tlmWrite_"));
  }
  // E without parentheses, casts and the temporaries the compiler wraps around a value.
  static const Expr *peel(const Expr *E) {
    for (const Expr *Prev = nullptr; E != Prev;) {
      Prev = E;
      E = E->IgnoreImplicit()->IgnoreParenCasts();
    }
    return E;
  }
  // The declaration naming the non-local storage E designates, else null: a member of the
  // function's own object (`m_x`, `this->m_rec.m_x`), an element of or a member reached from
  // such storage (`m_slots[i]`, `m_slots[i].m_op`, `m_ptr->m_op`), a variable with static
  // storage, or the same through a local reference bound to it.  A local, or a field or an
  // element of a local, is not.  For an element the declaration is that of the array.
  static const ValueDecl *thisField(const Expr *E, unsigned Depth = 0) {
    if (!E || Depth > 8)
      return nullptr;
    E = E->IgnoreParenImpCasts();
    if (const auto *ME = dyn_cast<MemberExpr>(E)) {
      const Expr *Base = ME->getBase()->IgnoreParenImpCasts();
      if (!isa<CXXThisExpr>(Base) && !thisField(Base, Depth + 1))
        return nullptr;
      return dyn_cast<FieldDecl>(ME->getMemberDecl());
    }
    if (const auto *AS = dyn_cast<ArraySubscriptExpr>(E))
      return thisField(AS->getBase(), Depth + 1);
    if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(E))
      return OC->getOperator() == OO_Subscript && OC->getNumArgs() == 2 ? thisField(OC->getArg(0), Depth + 1) : nullptr;
    if (const auto *R = dyn_cast<DeclRefExpr>(E))
      if (const auto *V = dyn_cast<VarDecl>(R->getDecl())) {
        if (V->hasGlobalStorage() && !V->getType()->isReferenceType())
          return V;
        if (V->getType()->isReferenceType() && !isa<ParmVarDecl>(V) && !V->getType().getNonReferenceType().isConstQualified())
          return thisField(V->getInit(), Depth + 1);
      }
    return nullptr;
  }
  // Is local record V filled in after its declaration with both opCode and cmdSeq: each is an
  // argument of a member function called on V (a setter) or is assigned to a field of V, or a
  // request record is assigned to V as a whole?  This is how a record is populated before it is
  // sent to a state machine as signal data.
  static bool isFilledLocal(const VarDecl *V, const ParmVarDecl *Op, const ParmVarDecl *Seq, unsigned Depth) {
    const auto *Fn = dyn_cast<FunctionDecl>(V->getDeclContext());
    if (!Fn || !Fn->hasBody())
      return false;
    auto IsV = [&](const Expr *E) {
      const auto *R = dyn_cast<DeclRefExpr>(peel(E));
      return R && R->getDecl() == V;
    };
    bool HasOp = false, HasSeq = false;
    auto Give = [&](const Expr *Value) {
      const auto *P = dyn_cast_or_null<ParmVarDecl>(accessedDecl(peel(Value)));
      HasOp |= P == Op;
      HasSeq |= P == Seq;
    };
    llvm::SmallVector<const Stmt *, 32> Nodes;
    collect<Stmt>(Fn->getBody(), Nodes);
    for (const Stmt *N : Nodes) {
      if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(N)) {
        if (OC->getOperator() == OO_Equal && OC->getNumArgs() == 2 && IsV(OC->getArg(0)) && isRequest(OC->getArg(1), Op, Seq, Depth + 1))
          return true;
      } else if (const auto *MC = dyn_cast<CXXMemberCallExpr>(N)) {
        if (MC->getImplicitObjectArgument() && IsV(MC->getImplicitObjectArgument()))
          for (const Expr *A : MC->arguments())
            Give(A);
      } else if (const auto *B = dyn_cast<BinaryOperator>(N); B && B->getOpcode() == BO_Assign) {
        if (IsV(B->getLHS()) && isRequest(B->getRHS(), Op, Seq, Depth + 1))
          return true;
        if (const auto *ME = dyn_cast<MemberExpr>(B->getLHS()->IgnoreParenImpCasts()); ME && IsV(ME->getBase()))
          Give(B->getRHS());
      }
    }
    return HasOp && HasSeq;
  }
  // Is E, as a whole, a request record holding both opCode and cmdSeq: a record built from the
  // two parameters (constructor or braces), a record built around such a record, or a local
  // variable initialized with one or filled in with both?  A field read from a record
  // (`Request(...).m_op`) is not.
  static bool isRequest(const Expr *E, const ParmVarDecl *Op, const ParmVarDecl *Seq, unsigned Depth = 0) {
    if (!E || Depth > 8)
      return false;
    E = peel(E);
    auto Built = [&](llvm::iterator_range<Stmt::const_child_iterator> Parts) {
      bool HasOp = false, HasSeq = false, Wraps = false;
      for (const Stmt *Part : Parts)
        if (const auto *A = dyn_cast_or_null<Expr>(Part)) {
          const auto *P = dyn_cast_or_null<ParmVarDecl>(accessedDecl(peel(A)));
          HasOp |= P == Op;
          HasSeq |= P == Seq;
          Wraps |= isRequest(A, Op, Seq, Depth + 1);
        }
      return (HasOp && HasSeq) || Wraps;
    };
    if (const auto *C = dyn_cast<CXXConstructExpr>(E))
      return Built(C->children());
    if (const auto *IL = dyn_cast<InitListExpr>(E))
      return IL->getType()->isRecordType() && Built(IL->children());
    if (const auto *R = dyn_cast<DeclRefExpr>(E))
      if (const auto *V = dyn_cast<VarDecl>(R->getDecl()); V && !isa<ParmVarDecl>(V) && V->hasLocalStorage())
        return isRequest(V->getInit(), Op, Seq, Depth + 1) || isFilledLocal(V, Op, Seq, Depth);
    return false;
  }
  // Statement S hands a request record on: it is an argument of a call (not an event or
  // telemetry call, not an operator; by address only to a member object that can keep it), or
  // it is assigned to a member.  The hand-off is the call
  // or the assignment, not the construction, so a record sent on one branch only does not
  // cover the other branch.
  static bool keeperName(const CXXMethodDecl *M) {
    if (!M->getIdentifier())
      return false;
    std::string Name = M->getName().lower();
    for (const char *Prefix : {"send", "enqueue", "push", "put", "insert", "emplace"})
      if (StringRef(Name).startswith(Prefix))
        return true;
    return false;
  }
  static bool handsOff(const Stmt *S, const ParmVarDecl *Op, const ParmVarDecl *Seq) {
    if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(S))
      return OC->getOperator() == OO_Equal && OC->getNumArgs() == 2 && thisField(OC->getArg(0)) &&
             isRequest(OC->getArg(1), Op, Seq);
    if (const auto *C = dyn_cast<CallExpr>(S)) {
      if (isReportingCall(C))
        return false;
      // A record handed over by address (`m_queue.send(reinterpret_cast<U8*>(&entry), sizeof(entry))`)
      // is kept only by something that can keep it: a non-const member function, named as one
      // that takes an entry in (`send`, `enqueue`, `push`, `put`, `insert`, `emplace`), of an
      // object in non-local storage.  Any other call given the address (a comparison, a
      // checksum `update`, a `stats`) may just read the record.
      const auto *MC = dyn_cast<CXXMemberCallExpr>(C);
      bool Keeps = MC && MC->getMethodDecl() && !MC->getMethodDecl()->isConst() && keeperName(MC->getMethodDecl()) &&
                   thisField(MC->getImplicitObjectArgument());
      for (const Expr *A : C->arguments()) {
        const Expr *E = peel(A);
        if (const auto *U = dyn_cast<UnaryOperator>(E); U && U->getOpcode() == UO_AddrOf) {
          if (Keeps && isRequest(U->getSubExpr(), Op, Seq))
            return true;
        } else if (isRequest(A, Op, Seq)) {
          return true;
        }
      }
      return false;
    }
    if (const auto *B = dyn_cast<BinaryOperator>(S))
      return B->getOpcode() == BO_Assign && thisField(B->getLHS()) && isRequest(B->getRHS(), Op, Seq);
    return false;
  }

  // The field that statement S stores parameter P into (directly or through a storer call), else null.
  static const ValueDecl *storedField(const Stmt *S, const ParmVarDecl *P, const ClassModel &M) {
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && B->getOpcode() == BO_Assign)
      return paramOf(B->getRHS()) == P ? thisField(B->getLHS()) : nullptr;
    if (const auto *C = dyn_cast<CallExpr>(S))
      if (const FunctionDecl *Callee = C->getDirectCallee())
        if (auto It = M.Storers.find(Callee->getCanonicalDecl()); It != M.Storers.end())
          for (auto [Idx, Field] : It->second)
            if (Idx < C->getNumArgs() && paramOf(C->getArg(Idx)) == P)
              return Field;
    return nullptr;
  }
  static bool storesParamToField(const Stmt *S, const ParmVarDecl *P, const ValueDecl *F, const ClassModel &M) {
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && B->getOpcode() == BO_Assign)
      return thisField(B->getLHS()) == F && paramOf(B->getRHS()) == P;
    if (const auto *C = dyn_cast<CallExpr>(S))
      if (const FunctionDecl *Callee = C->getDirectCallee())
        if (auto It = M.Storers.find(Callee->getCanonicalDecl()); It != M.Storers.end())
          for (auto [Idx, Field] : It->second)
            if (Field == F && Idx < C->getNumArgs() && paramOf(C->getArg(Idx)) == P)
              return true;
    return false;
  }

  static ClassModel buildModel(llvm::ArrayRef<const FunctionDecl *> Defs) {
    ClassModel M;
    bool Changed = true;
    while (Changed) {
      Changed = false;
      for (const FunctionDecl *G : Defs) {
        llvm::SmallVector<const CallExpr *, 16> Calls;
        collect<CallExpr>(G->getBody(), Calls);
        for (const CallExpr *C : Calls)
          for (auto [OpE, SeqE] : responseArgs(C, M)) {
            const ParmVarDecl *POp = paramOf(OpE), *PSeq = paramOf(SeqE);
            if (POp && PSeq && POp->getDeclContext() == G && PSeq->getDeclContext() == G)
              Changed |= M.Forwarders[G->getCanonicalDecl()].insert({POp->getFunctionScopeIndex(), PSeq->getFunctionScopeIndex()}).second;
          }
        llvm::SmallVector<const Stmt *, 32> Nodes;
        collect<Stmt>(G->getBody(), Nodes);
        for (const Stmt *N : Nodes)
          for (const ParmVarDecl *P : G->parameters())
            if (const ValueDecl *F = storedField(N, P, M))
              Changed |= M.Storers[G->getCanonicalDecl()].insert({P->getFunctionScopeIndex(), F}).second;
      }
    }
    for (const FunctionDecl *G : Defs) {
      llvm::SmallVector<const CallExpr *, 16> Calls;
      collect<CallExpr>(G->getBody(), Calls);
      for (const CallExpr *C : Calls)
        for (auto [OpE, SeqE] : responseArgs(C, M))
          if (const FieldDecl *FOp = fieldOf(OpE))
            if (const FieldDecl *FSeq = fieldOf(SeqE))
              M.DeferredReads.insert({FOp, FSeq});
    }
    return M;
  }

  // FW_ASSERT(false, ...) / FW_ASSERT(0, ...): the unreachable-code idiom.  Execution does not
  // continue past it, so a path through it owes no command response.
  static bool isUnreachableAssert(const Stmt *S, ASTContext &Ctx) {
    const auto *C = dyn_cast<ConditionalOperator>(S);
    if (!C || !C->getBeginLoc().isMacroID() || !isa<CallExpr>(C->getFalseExpr()->IgnoreParenCasts()))
      return false;
    // Only FW_ASSERT, or a macro that expands to it: another macro of the same shape need not stop execution.
    const SourceManager &SM = Ctx.getSourceManager();
    bool IsFwAssert = false;
    for (SourceLocation Loc = C->getBeginLoc(); Loc.isMacroID(); Loc = SM.getImmediateMacroCallerLoc(Loc))
      if (!SM.isMacroArgExpansion(Loc))
        IsFwAssert |= Lexer::getImmediateMacroName(Loc, SM, Ctx.getLangOpts()) == "FW_ASSERT";
    if (!IsFwAssert)
      return false;
    const Expr *Cond = C->getCond()->IgnoreParenImpCasts();
    if (const auto *B = dyn_cast<CXXBoolLiteralExpr>(Cond))
      return !B->getValue();
    if (const auto *I = dyn_cast<IntegerLiteral>(Cond))
      return I->getValue() == 0;
    return false;
  }

  // Is there a path from entry to exit along which no element satisfies IsAction?
  template <typename Pred> static bool pathWithoutAction(const FunctionDecl *H, ASTContext &Ctx, Pred IsAction) {
    CFG::BuildOptions Options;
    Options.setAllAlwaysAdd();
    std::unique_ptr<CFG> G = CFG::buildCFG(H, H->getBody(), &Ctx, Options);
    if (!G)
      return false;
    std::set<const CFGBlock *> Visited;
    llvm::SmallVector<const CFGBlock *, 16> Work{&G->getEntry()};
    while (!Work.empty()) {
      const CFGBlock *B = Work.pop_back_val();
      if (!Visited.insert(B).second)
        continue;
      if (B == &G->getExit())
        return true;
      bool Acted = false;
      for (const CFGElement &E : *B)
        if (auto CS = E.getAs<CFGStmt>(); CS && (IsAction(CS->getStmt()) || isUnreachableAssert(CS->getStmt(), Ctx)))
          Acted = true;
      if (Acted)
        continue;
      for (const CFGBlock *Succ : B->succs())
        if (Succ)
          Work.push_back(Succ);
    }
    return false;
  }
};

void registerModelChecks(ClangTidyCheckFactories &F) {
  F.registerCheck<UninitializedMemberCheck>("fprime-uninitialized-member");
  F.registerCheck<UnthrottledCyclicEventCheck>("fprime-unthrottled-cyclic-event");
  F.registerCheck<AssertOnUntrustedInputCheck>("fprime-assert-on-untrusted-input");
  F.registerCheck<CommandResponseCheck>("fprime-command-response");
}

} // namespace fprime
} // namespace tidy
} // namespace clang
