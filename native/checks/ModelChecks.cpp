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
    std::set<const Stmt *> PairedOp, PairedSeq;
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
        It = (overwrittenAfterSave(H, *It, Set == &DeferredOp ? OpParam : SeqParam, OpParam, SeqParam, Model, Context) || !readSomewhere(*It)) ? Set->erase(It)
                                                                                                                         : std::next(It);
    // The two values must go to one record: saved by the same statement, or into the same
    // object expression with nothing between the two saves that could make it name another
    // object (see sameRecord).  A save with no such partner keeps half a pair.
    {
      std::set<const Stmt *> OpSaves, SeqSaves;
      for (const Stmt *N : Nodes) {
        if (const ValueDecl *F = storedField(N, OpParam, Model); F && DeferredOp.count(F))
          OpSaves.insert(N);
        if (const ValueDecl *F = storedField(N, SeqParam, Model); F && DeferredSeq.count(F))
          SeqSaves.insert(N);
      }
      for (const Stmt *O : OpSaves)
        for (const Stmt *S : SeqSaves)
          if (sameRecord(O, S, H, Context)) {
            PairedOp.insert(O);
            PairedSeq.insert(S);
          }
      for (auto *Set : {&DeferredOp, &DeferredSeq})
        for (auto It = Set->begin(); It != Set->end();) {
          bool Paired = false;
          for (const Stmt *N : Set == &DeferredOp ? PairedOp : PairedSeq)
            Paired |= storesParamToField(N, Set == &DeferredOp ? OpParam : SeqParam, *It, Model);
          It = Paired ? std::next(It) : Set->erase(It);
        }
    }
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
      if (!(Op ? PairedOp : PairedSeq).count(S))
        return false;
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

  // The object a save statement stores into: the base of the assigned field (`m_slots[i]` of
  // `m_slots[i].op = opCode`, `this` of `m_opCode = opCode`), or the object a storing method
  // is called on.  Null for any other save.
  static const Expr *recordOf(const Stmt *Save) {
    if (const auto *B = dyn_cast<BinaryOperator>(Save)) {
      const auto *ME = dyn_cast<MemberExpr>(B->getLHS()->IgnoreParenImpCasts());
      return ME && isa<FieldDecl>(ME->getMemberDecl()) ? ME->getBase() : nullptr;
    }
    if (const auto *MC = dyn_cast<CXXMemberCallExpr>(Save))
      return MC->getImplicitObjectArgument();
    return nullptr;
  }
  // A and B are the same expression, written only with names, fields, `this`, subscripts,
  // `*`, integer literals and arithmetic: evaluating it changes nothing, and it names the
  // same object both times as long as nothing in it is written in between.  The names in it
  // go to `Named`.
  static bool sameObject(const Expr *A, const Expr *B, llvm::SmallPtrSetImpl<const ValueDecl *> &Named) {
    A = A->IgnoreParenImpCasts();
    B = B->IgnoreParenImpCasts();
    if (A->getStmtClass() != B->getStmtClass() || A->getType().isVolatileQualified())
      return false;
    if (isa<CXXThisExpr>(A))
      return true;
    if (const auto *RA = dyn_cast<DeclRefExpr>(A)) {
      Named.insert(RA->getDecl());
      return isa<VarDecl>(RA->getDecl()) && RA->getDecl() == cast<DeclRefExpr>(B)->getDecl();
    }
    if (const auto *MA = dyn_cast<MemberExpr>(A)) {
      const auto *MB = cast<MemberExpr>(B);
      Named.insert(MA->getMemberDecl());
      return isa<FieldDecl>(MA->getMemberDecl()) && MA->getMemberDecl() == MB->getMemberDecl() && sameObject(MA->getBase(), MB->getBase(), Named);
    }
    if (const auto *SA = dyn_cast<ArraySubscriptExpr>(A)) {
      const auto *SB = cast<ArraySubscriptExpr>(B);
      return sameObject(SA->getBase(), SB->getBase(), Named) && sameObject(SA->getIdx(), SB->getIdx(), Named);
    }
    if (const auto *LA = dyn_cast<IntegerLiteral>(A))
      return llvm::APInt::isSameValue(LA->getValue(), cast<IntegerLiteral>(B)->getValue());
    if (const auto *UA = dyn_cast<UnaryOperator>(A)) {
      const auto *UB = cast<UnaryOperator>(B);
      return UA->getOpcode() == UO_Deref && UB->getOpcode() == UO_Deref && sameObject(UA->getSubExpr(), UB->getSubExpr(), Named);
    }
    if (const auto *BA = dyn_cast<BinaryOperator>(A)) {
      const auto *BB = cast<BinaryOperator>(B);
      return (BA->isAdditiveOp() || BA->isMultiplicativeOp()) && BA->getOpcode() == BB->getOpcode() &&
             sameObject(BA->getLHS(), BB->getLHS(), Named) && sameObject(BA->getRHS(), BB->getRHS(), Named);
    }
    return false;
  }
  // Do the saves OpSave and SeqSave put the two values into one record?  Yes when they are
  // one statement, or both store into the same object expression (sameObject) and, unless
  // that object is the component itself, nothing between them in the handler could change
  // what the expression names: no call, no construction, and no write other than to a local
  // variable the expression does not mention.
  static bool sameRecord(const Stmt *OpSave, const Stmt *SeqSave, const CXXMethodDecl *H, ASTContext &Context) {
    if (OpSave == SeqSave)
      return true;
    const Expr *OpObject = recordOf(OpSave), *SeqObject = recordOf(SeqSave);
    llvm::SmallPtrSet<const ValueDecl *, 8> Named;
    if (!OpObject || !SeqObject || !sameObject(OpObject, SeqObject, Named))
      return false;
    if (isa<CXXThisExpr>(OpObject->IgnoreParenImpCasts()))
      return true;
    const SourceManager &SM = Context.getSourceManager();
    SourceLocation First = SM.getExpansionLoc(OpSave->getBeginLoc()), Last = SM.getExpansionLoc(SeqSave->getBeginLoc());
    if (SM.isBeforeInTranslationUnit(Last, First))
      std::swap(First, Last);
    llvm::SmallVector<const Stmt *, 32> Nodes;
    collect<Stmt>(H->getBody(), Nodes);
    for (const Stmt *N : Nodes) {
      if (N == OpSave || N == SeqSave)
        continue;
      const SourceLocation At = SM.getExpansionLoc(N->getBeginLoc());
      if (SM.isBeforeInTranslationUnit(At, First) || !SM.isBeforeInTranslationUnit(At, Last))
        continue;
      if (isa<CallExpr>(N) || isa<CXXConstructExpr>(N) || isa<CXXNewExpr>(N) || isa<CXXDeleteExpr>(N) || isa<LambdaExpr>(N))
        return false;
      const Expr *Target = nullptr;
      if (const auto *B = dyn_cast<BinaryOperator>(N); B && B->isAssignmentOp())
        Target = B->getLHS();
      if (const auto *U = dyn_cast<UnaryOperator>(N); U && U->isIncrementDecrementOp())
        Target = U->getSubExpr();
      if (!Target)
        continue;
      const auto *R = dyn_cast<DeclRefExpr>(Target->IgnoreParenImpCasts());
      const auto *V = R ? dyn_cast<VarDecl>(R->getDecl()) : nullptr;
      if (!V || !V->hasLocalStorage() || V->getType()->isReferenceType() || Named.count(V))
        return false;
    }
    return true;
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

  // Does H, after saving parameter P to storage F, do anything that may change what it saved?
  // After the first save, anywhere in the function, each of these refuses the save:
  //  - a write to, a non-const member function called on, or a non-const pointer or reference
  //    passed of the saved storage, an object holding it (the record, the array, the whole table)
  //    or a part of it;
  //  - the same on storage this check cannot name (through a pointer, a reference it cannot
  //    resolve, a returned reference) whose type could hold the saved value;
  //  - a non-const member function of the handler's own class that does any of this, or whose
  //    body is not visible.
  // Two things keep the save: the statement that follows in the same block saves the parameter
  // again, or the block answers the command itself (an error path that clears the pair and
  // responds).
  using Chain = llvm::SmallVector<const ValueDecl *, 4>;
  // The declarations naming non-local storage E from its root to its leaf (see thisField).
  // Exact is cleared when the path goes through a pointer or a reference member: such a path
  // does not say which object is reached.
  static bool chainOf(const Expr *E, Chain &Out, bool &Exact, unsigned Depth = 0) {
    if (!E || Depth > 8)
      return false;
    E = E->IgnoreParenImpCasts();
    if (const auto *ME = dyn_cast<MemberExpr>(E)) {
      const Expr *Base = ME->getBase()->IgnoreParenImpCasts();
      const auto *F = dyn_cast<FieldDecl>(ME->getMemberDecl());
      if (!F)
        return false;
      if (!isa<CXXThisExpr>(Base)) {
        if (!chainOf(Base, Out, Exact, Depth + 1))
          return false;
        Exact &= !ME->isArrow();
      }
      Exact &= !F->getType()->isReferenceType();
      Out.push_back(F);
      return true;
    }
    if (const auto *AS = dyn_cast<ArraySubscriptExpr>(E)) {
      Exact &= AS->getBase()->IgnoreParenImpCasts()->getType()->isArrayType();
      return chainOf(AS->getBase(), Out, Exact, Depth + 1);
    }
    if (const auto *U = dyn_cast<UnaryOperator>(E); U && U->getOpcode() == UO_Deref) {
      Exact = false;
      return chainOf(U->getSubExpr(), Out, Exact, Depth + 1);
    }
    if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(E))
      return OC->getOperator() == OO_Subscript && OC->getNumArgs() == 2 && chainOf(OC->getArg(0), Out, Exact, Depth + 1);
    if (const auto *R = dyn_cast<DeclRefExpr>(E))
      if (const auto *V = dyn_cast<VarDecl>(R->getDecl())) {
        if (V->hasGlobalStorage() && !V->getType()->isReferenceType()) {
          Out.push_back(V);
          return true;
        }
        if (V->getType()->isReferenceType() && !isa<ParmVarDecl>(V) && V->hasLocalStorage())
          return chainOf(V->getInit(), Out, Exact, Depth + 1);
      }
    return false;
  }
  // E names a local object itself: a local variable that is not a reference, an element or a member of one.
  static bool localObject(const Expr *E) {
    E = E->IgnoreParenImpCasts();
    if (const auto *R = dyn_cast<DeclRefExpr>(E)) {
      const auto *V = dyn_cast<VarDecl>(R->getDecl());
      return V && V->hasLocalStorage() && !V->getType()->isReferenceType();
    }
    if (const auto *ME = dyn_cast<MemberExpr>(E))
      return !ME->isArrow() && isa<FieldDecl>(ME->getMemberDecl()) && !ME->getMemberDecl()->getType()->isReferenceType() &&
             localObject(ME->getBase());
    if (const auto *AS = dyn_cast<ArraySubscriptExpr>(E))
      return AS->getBase()->IgnoreParenImpCasts()->getType()->isArrayType() && localObject(AS->getBase());
    return false;
  }
  static bool holds(QualType T, const RecordDecl *Parent, unsigned Depth = 0) {
    T = T.getCanonicalType();
    while (const auto *A = dyn_cast<ArrayType>(T.getTypePtr()))
      T = A->getElementType().getCanonicalType();
    const RecordDecl *RD = T->getAsRecordDecl();
    if (!RD || !RD->getDefinition() || Depth > 6)
      return RD != nullptr; // a record this check cannot look into may hold anything
    RD = RD->getDefinition();
    if (Parent && RD->getCanonicalDecl() == Parent->getCanonicalDecl())
      return true;
    if (const auto *CRD = dyn_cast<CXXRecordDecl>(RD))
      for (const CXXBaseSpecifier &B : CRD->bases())
        if (holds(B.getType(), Parent, Depth + 1))
          return true;
    for (const FieldDecl *Fd : RD->fields())
      if (holds(Fd->getType(), Parent, Depth + 1))
        return true;
    return false;
  }
  // An object of type T that this check cannot name could be, or could hold, storage F.
  static bool typeMayHold(QualType T, const ValueDecl *F) {
    T = T.getCanonicalType().getUnqualifiedType();
    while (const auto *A = dyn_cast<ArrayType>(T.getTypePtr()))
      T = A->getElementType().getCanonicalType().getUnqualifiedType();
    if (T->isVoidType() || T->isAnyCharacterType() || T->isDependentType())
      return true;
    QualType FT = F->getType().getCanonicalType().getUnqualifiedType();
    while (const auto *A = dyn_cast<ArrayType>(FT.getTypePtr()))
      FT = A->getElementType().getCanonicalType().getUnqualifiedType();
    if (T == FT)
      return true;
    const auto *Field = dyn_cast<FieldDecl>(F);
    return T->isRecordType() && holds(T, Field ? Field->getParent() : nullptr);
  }
  // Writing object L may change what was saved in F (Saves: the storage each save names).
  static bool mayChange(const Expr *L, const ValueDecl *F, llvm::ArrayRef<std::pair<Chain, bool>> Saves) {
    // A scalar member other than F is not F, whatever object it is reached through.
    if (const auto *ME = dyn_cast<MemberExpr>(L->IgnoreParenImpCasts()))
      if (const auto *G = dyn_cast<FieldDecl>(ME->getMemberDecl());
          G && isa<FieldDecl>(F) && G != F && G->getType()->isScalarType() && !G->getParent()->isUnion() && !cast<FieldDecl>(F)->getParent()->isUnion())
        return false;
    Chain T;
    bool Exact = true;
    if (chainOf(L, T, Exact) && Exact) {
      for (const auto &[S, SExact] : Saves) {
        if (!SExact) {
          if (llvm::is_contained(T, F) || typeMayHold(L->getType(), F))
            return true;
          continue;
        }
        size_t N = std::min(S.size(), T.size());
        if (std::equal(S.begin(), S.begin() + N, T.begin()))
          return true; // the same storage, an object holding it, or a part of it
      }
      return false;
    }
    if (localObject(L))
      return false;
    return typeMayHold(L->getType(), F);
  }
  // The objects statement N may write: the target of an assignment or a step, the object of a
  // non-const member function, what a non-const pointer or reference argument designates.
  static void written(const Stmt *N, llvm::SmallVectorImpl<std::pair<const Expr *, QualType>> &Out) {
    auto Add = [&](const Expr *E) { Out.push_back({E, E->getType()}); };
    if (const auto *B = dyn_cast<BinaryOperator>(N); B && B->isAssignmentOp())
      Add(B->getLHS());
    if (const auto *U = dyn_cast<UnaryOperator>(N); U && U->isIncrementDecrementOp())
      Add(U->getSubExpr());
    const auto *Call = dyn_cast<CallExpr>(N);
    if (!Call)
      return;
    const FunctionDecl *Callee = Call->getDirectCallee();
    const auto *M = dyn_cast_or_null<CXXMethodDecl>(Callee);
    unsigned First = 0;
    if (const auto *MC = dyn_cast<CXXMemberCallExpr>(Call)) {
      if (const Expr *Obj = MC->getImplicitObjectArgument(); Obj && !(M && (M->isConst() || M->isStatic())) &&
                                                               !isa<CXXThisExpr>(Obj->IgnoreParenImpCasts())) {
        if (Obj->getType()->isPointerType())
          Out.push_back({nullptr, Obj->getType()->getPointeeType()}), (void)0;
        else
          Add(Obj);
        if (Obj->getType()->isPointerType())
          Out.back().first = Obj; // judged by what it points to
      }
    } else if (isa<CXXOperatorCallExpr>(Call) && M && !M->isStatic()) {
      First = 1;
      if (!M->isConst() && Call->getNumArgs() > 0)
        Add(Call->getArg(0));
    }
    for (unsigned I = First; I < Call->getNumArgs(); ++I) {
      const Expr *Arg = Call->getArg(I);
      unsigned PI = I - First;
      QualType PT = Callee && PI < Callee->getNumParams() ? Callee->getParamDecl(PI)->getType() : Arg->getType();
      if (PT->isLValueReferenceType()) {
        if (!PT->getPointeeType().isConstQualified())
          Add(Arg);
        continue;
      }
      if (!Arg->getType()->isPointerType() || (PT->isPointerType() && PT->getPointeeType().isConstQualified()))
        continue;
      const Expr *E = peel(Arg);
      if (const auto *U = dyn_cast<UnaryOperator>(E); U && U->getOpcode() == UO_AddrOf)
        Add(U->getSubExpr()); // `&slot`
      else if (E->getType()->isArrayType())
        Add(E); // `m_table`
      else
        Out.push_back({E, E->getType()->isPointerType() ? E->getType()->getPointeeType() : E->getType()}); // a pointer value
    }
  }
  static bool changes(const Stmt *N, const ValueDecl *F, llvm::ArrayRef<std::pair<Chain, bool>> Saves) {
    llvm::SmallVector<std::pair<const Expr *, QualType>, 4> Objects;
    written(N, Objects);
    for (const auto &[E, T] : Objects) {
      if (E && E->getType().getCanonicalType() == T.getCanonicalType()) {
        if (mayChange(E, F, Saves))
          return true;
      } else if (typeMayHold(T, F)) {
        return true; // through a pointer: only the type says what may be reached
      }
    }
    return false;
  }
  // A non-const member function of the handler's own class called on `this`: null if N is not one.
  static const CXXMethodDecl *ownCall(const Stmt *N, const CXXRecordDecl *Class) {
    const auto *MC = dyn_cast<CXXMemberCallExpr>(N);
    const CXXMethodDecl *M = MC ? MC->getMethodDecl() : nullptr;
    if (!M || M->isConst() || M->isStatic() || !MC->getImplicitObjectArgument() ||
        !isa<CXXThisExpr>(MC->getImplicitObjectArgument()->IgnoreParenImpCasts()))
      return nullptr;
    return M->getParent()->getCanonicalDecl() == Class->getCanonicalDecl() ? M : nullptr;
  }
  static bool changedIn(const Stmt *Body, const ValueDecl *F, llvm::ArrayRef<std::pair<Chain, bool>> Saves, const CXXRecordDecl *Class,
                        llvm::SmallPtrSet<const FunctionDecl *, 8> &Seen, unsigned Depth, bool Slot) {
    llvm::SmallVector<const Stmt *, 32> Nodes;
    collect<Stmt>(Body, Nodes);
    for (const Stmt *N : Nodes)
      if (changes(N, F, Saves) || (ownCall(N, Class) ? changedByOwnCall(N, F, Saves, Class, Seen, Depth, Slot) : Slot && runsUnreadCode(N, F, Seen, Depth)))
        return true;
    return false;
  }
  // The function may change a saved F, or cannot be read: it has no body in this translation
  // unit, is virtual or a builtin, or its body writes, by any route, an object that could be
  // or hold F, or runs such a function.  Inside a callee the saved storage has no name, so
  // only the type of what is written says whether it is reached.
  static bool unreadOrWrites(const FunctionDecl *Callee, const ValueDecl *F, llvm::SmallPtrSet<const FunctionDecl *, 8> &Seen, unsigned Depth) {
    if (!Callee)
      return true;
    if (Callee->isTrivial())
      return false; // a trivial constructor, destructor or copy runs no code
    const FunctionDecl *Def = nullptr;
    const auto *M = dyn_cast<CXXMethodDecl>(Callee);
    if (Depth > 4 || Callee->getBuiltinID() != 0 || (M && M->isVirtual()) || !Callee->hasBody(Def) || Def->isDependentContext())
      return true;
    if (!Seen.insert(Def).second)
      return false;
    const std::pair<Chain, bool> Unnamed[] = {{Chain(), false}};
    llvm::SmallVector<const Stmt *, 32> Nodes;
    collect<Stmt>(Def->getBody(), Nodes);
    if (const auto *Ctor = dyn_cast<CXXConstructorDecl>(Def))
      for (const CXXCtorInitializer *Init : Ctor->inits())
        collect<Stmt>(Init->getInit(), Nodes);
    for (const Stmt *N : Nodes)
      if (changes(N, F, Unnamed) || runsUnreadCode(N, F, Seen, Depth + 1))
        return true;
    if (const auto *Dtor = dyn_cast<CXXDestructorDecl>(Def))
      return leavesUnread(QualType(Dtor->getParent()->getTypeForDecl(), 0), F, Seen, Depth + 1, false);
    return false;
  }
  // Destroying an object of type T runs a destructor that may change F or cannot be read.
  static bool leavesUnread(QualType T, const ValueDecl *F, llvm::SmallPtrSet<const FunctionDecl *, 8> &Seen, unsigned Depth, bool Self = true) {
    T = T.getNonReferenceType().getCanonicalType();
    while (const auto *A = dyn_cast<ArrayType>(T.getTypePtr()))
      T = A->getElementType().getCanonicalType();
    const CXXRecordDecl *RD = T->getAsCXXRecordDecl();
    RD = RD ? RD->getDefinition() : nullptr;
    if (!RD)
      return T->isRecordType() || T->isDependentType();
    if (RD->hasTrivialDestructor())
      return false;
    if (Depth > 6)
      return true;
    if (Self)
      if (const CXXDestructorDecl *D = RD->getDestructor(); D && !D->isImplicit() && !D->isDefaulted())
        return unreadOrWrites(D, F, Seen, Depth);
    for (const CXXBaseSpecifier &B : RD->bases())
      if (leavesUnread(B.getType(), F, Seen, Depth + 1))
        return true;
    for (const FieldDecl *Fd : RD->fields())
      if (leavesUnread(Fd->getType(), F, Seen, Depth + 1))
        return true;
    return false;
  }
  // Statement N runs code, other than a call on `this` followed by changedByOwnCall, that may
  // change a saved F or cannot be read: a call, a constructor, the destructor of a local or a
  // temporary.
  static bool runsUnreadCode(const Stmt *N, const ValueDecl *F, llvm::SmallPtrSet<const FunctionDecl *, 8> &Seen, unsigned Depth) {
    if (const auto *Call = dyn_cast<CallExpr>(N)) {
      if (isa<CXXPseudoDestructorExpr>(Call->getCallee()->IgnoreParenImpCasts()))
        return false;
      return unreadOrWrites(Call->getDirectCallee(), F, Seen, Depth);
    }
    if (const auto *Ctor = dyn_cast<CXXConstructExpr>(N))
      return unreadOrWrites(Ctor->getConstructor(), F, Seen, Depth) || leavesUnread(Ctor->getType(), F, Seen, Depth);
    if (const auto *DS = dyn_cast<DeclStmt>(N)) {
      for (const Decl *D : DS->decls())
        if (const auto *V = dyn_cast<VarDecl>(D); V && leavesUnread(V->getType(), F, Seen, Depth))
          return true;
      return false;
    }
    if (isa<CXXNewExpr>(N) || isa<CXXDeleteExpr>(N) || isa<LambdaExpr>(N))
      return true;
    if (isa<CXXBindTemporaryExpr>(N) || isa<MaterializeTemporaryExpr>(N))
      return leavesUnread(cast<Expr>(N)->getType(), F, Seen, Depth);
    return false;
  }
  static bool changedByOwnCall(const Stmt *N, const ValueDecl *F, llvm::ArrayRef<std::pair<Chain, bool>> Saves, const CXXRecordDecl *Class,
                               llvm::SmallPtrSet<const FunctionDecl *, 8> &Seen, unsigned Depth, bool Slot) {
    const CXXMethodDecl *M = ownCall(N, Class);
    if (!M)
      return false;
    const FunctionDecl *Def = nullptr;
    if (Depth > 3 || M->isVirtual() || !M->hasBody(Def))
      return true;
    return Seen.insert(Def).second && changedIn(Def->getBody(), F, Saves, Class, Seen, Depth + 1, Slot);
  }
  static bool overwrittenAfterSave(const CXXMethodDecl *H, const ValueDecl *F, const ParmVarDecl *P, const ParmVarDecl *Op,
                                   const ParmVarDecl *Seq, const ClassModel &M, ASTContext &Context) {
    const SourceManager &SM = Context.getSourceManager();
    llvm::SmallVector<const Stmt *, 32> Nodes;
    collect<Stmt>(H->getBody(), Nodes);
    llvm::SmallVector<std::pair<Chain, bool>, 4> Saves;
    // Calls after the save are read (and refused when they cannot be) for a save into a slot.
    // A save into a member of the component itself is judged as before: by the writes in the
    // handler and in the component's own non-const functions.
    bool Slot = false;
    SourceLocation First;
    for (const Stmt *N : Nodes) {
      if (!storesParamToField(N, P, F, M))
        continue;
      Chain S;
      bool Exact = true;
      const auto *B = dyn_cast<BinaryOperator>(N);
      if (!B || !chainOf(B->getLHS(), S, Exact))
        Exact = false; // saved by a callee: where is not known here
      Saves.push_back({S, Exact});
      // `m_opCode = opCode`: a member of the component itself, not a slot of a table or record
      const auto *Own = B ? dyn_cast<MemberExpr>(B->getLHS()->IgnoreParenImpCasts()) : nullptr;
      Slot |= !(Own && isa<CXXThisExpr>(Own->getBase()->IgnoreParenImpCasts()) && !Own->getType()->isReferenceType());
      SourceLocation At = SM.getExpansionLoc(N->getBeginLoc());
      if (First.isInvalid() || SM.isBeforeInTranslationUnit(At, First))
        First = At;
    }
    if (Saves.empty())
      return false;
    for (const Stmt *N : Nodes) {
      if (storesParamToField(N, P, F, M) || !SM.isBeforeInTranslationUnit(First, SM.getExpansionLoc(N->getBeginLoc())))
        continue;
      // a record built from the parameter and assigned as a whole saves it again
      if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(N); OC && OC->getOperator() == OO_Equal && OC->getNumArgs() == 2 &&
                                                                 isRequest(OC->getArg(1), Op, Seq))
        continue;
      if (const auto *B = dyn_cast<BinaryOperator>(N); B && B->getOpcode() == BO_Assign && isRequest(B->getRHS(), Op, Seq))
        continue;
      llvm::SmallPtrSet<const FunctionDecl *, 8> Seen;
      if (const auto *C = dyn_cast<CallExpr>(N); C && isDirectResponse(C, Op, Seq, M))
        continue;
      if (!changes(N, F, Saves) &&
          !(ownCall(N, H->getParent()) ? changedByOwnCall(N, F, Saves, H->getParent(), Seen, 0, Slot) : Slot && runsUnreadCode(N, F, Seen, 0)))
        continue;
      // the block this happens in
      const Stmt *Inner = N;
      const CompoundStmt *Block = nullptr;
      for (auto Parents = Context.getParents(*N); !Parents.empty(); Parents = Context.getParents(Parents[0])) {
        if ((Block = Parents[0].get<CompoundStmt>()))
          break;
        Inner = Parents[0].get<Stmt>();
        if (!Inner)
          break;
      }
      if (!Block || !Inner)
        return true;
      bool After = false, Kept = false;
      for (const Stmt *Child : Block->body()) {
        llvm::SmallVector<const Stmt *, 8> Inside;
        if (isa<Expr>(Child))
          collect<Stmt>(Child, Inside);
        for (const Stmt *S : Inside) {
          if (const auto *C = dyn_cast<CallExpr>(S); C && isDirectResponse(C, Op, Seq, M))
            Kept = true; // the block answers the command
          if (After && storesParamToField(S, P, F, M))
            Kept = true; // saved again, unconditionally
        }
        After |= Child == Inner;
      }
      if (!Kept)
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
  // Does local record V hold both opCode and cmdSeq where Use names it?  A narrow reading of
  // the function, in source order up to Use; anything else done with V before Use refuses:
  //  - V is built from the two parameters, or a record so built is assigned to it as a whole;
  //  - each parameter is assigned to its own field of V (`V.f = opCode;`), or is an argument of
  //    a non-const member function called on V (a setter);
  //  - other fields of V may be assigned, and V may be read (a value read, a const member
  //    function, `sizeof`, a copy).
  // A fill counts only as a statement of a block that encloses Use, so it is always executed
  // first.  A later assignment of anything else to a filled field, a whole assignment of
  // anything else, a non-const member function given neither parameter, the address of V or a
  // reference to it, an increment, a union, a `goto`, a label, or a loop that repeats Use
  // without declaring V anew, all refuse.
  static bool filledBefore(const VarDecl *V, const Expr *Use, const ParmVarDecl *Op, const ParmVarDecl *Seq, unsigned Depth) {
    ASTContext &Context = V->getASTContext();
    const SourceManager &SM = Context.getSourceManager();
    const auto *Fn = dyn_cast<FunctionDecl>(V->getDeclContext());
    const RecordDecl *RD = V->getType()->getAsRecordDecl();
    if (!Fn || !Fn->hasBody() || !RD || RD->isUnion() || V->getType()->isReferenceType() || Depth > 8)
      return false;
    auto Loc = [&](const Stmt *S) { return SM.getExpansionLoc(S->getBeginLoc()); };
    // the statements enclosing Use, out to the function body
    llvm::SmallPtrSet<const Stmt *, 16> Around;
    bool Reached = false;
    for (auto Parents = Context.getParents(*Use); !Parents.empty(); Parents = Context.getParents(Parents[0])) {
      const Stmt *S = Parents[0].get<Stmt>();
      if (!S && Parents[0].get<VarDecl>())
        continue; // an initializer
      if (!S)
        break;
      Around.insert(S);
      if (isa<ForStmt>(S) || isa<WhileStmt>(S) || isa<DoStmt>(S) || isa<CXXForRangeStmt>(S))
        if (!SM.isBeforeInTranslationUnit(Loc(S), SM.getExpansionLoc(V->getLocation())) ||
            !SM.isBeforeInTranslationUnit(SM.getExpansionLoc(V->getLocation()), SM.getExpansionLoc(S->getEndLoc())))
          return false; // the loop repeats Use with the same V
      if (isa<LambdaExpr>(S))
        return false;
      if (S == Fn->getBody()) {
        Reached = true;
        break;
      }
    }
    if (!Reached)
      return false;
    auto Always = [&](const Stmt *N) {
      auto Parents = Context.getParents(*N);
      while (!Parents.empty() && Parents[0].get<ExprWithCleanups>())
        Parents = Context.getParents(Parents[0]);
      const auto *Block = Parents.empty() ? nullptr : Parents[0].get<CompoundStmt>();
      if (!Block || !Around.count(Block))
        return false;
      auto Up = Context.getParents(*Block);
      return Up.empty() || !Up[0].get<SwitchStmt>();
    };
    // E is V itself, or the field of V it names directly.
    auto Ref = [&](const Expr *E) -> const DeclRefExpr * {
      const auto *R = dyn_cast<DeclRefExpr>(E->IgnoreParens());
      return R && R->getDecl() == V ? R : nullptr;
    };
    auto Top = [&](const Expr *E, const DeclRefExpr *&R, bool &Direct) -> const FieldDecl * {
      const FieldDecl *F = nullptr;
      Direct = true;
      for (E = E->IgnoreParens();; E = E->IgnoreParens()) {
        if (const auto *ME = dyn_cast<MemberExpr>(E)) {
          if (ME->isArrow() || !(F = dyn_cast<FieldDecl>(ME->getMemberDecl())) || F->getType()->isReferenceType())
            return nullptr;
          if ((R = Ref(ME->getBase())))
            return F;
          Direct = false;
          E = ME->getBase();
        } else if (const auto *AS = dyn_cast<ArraySubscriptExpr>(E)) {
          const auto *Decay = dyn_cast<ImplicitCastExpr>(AS->getBase());
          if (!Decay || Decay->getCastKind() != CK_ArrayToPointerDecay)
            return nullptr;
          Direct = false;
          E = Decay->getSubExpr();
        } else {
          return nullptr;
        }
      }
    };
    auto ParamOf = [&](const Expr *E) { return dyn_cast_or_null<ParmVarDecl>(accessedDecl(peel(E))); };
    llvm::SmallVector<const Stmt *, 64> Nodes;
    collect<Stmt>(Fn->getBody(), Nodes);
    llvm::SmallPtrSet<const DeclRefExpr *, 16> Understood;
    const FieldDecl *OpField = nullptr, *SeqField = nullptr;
    bool SetOp = false, SetSeq = false;
    bool Whole = V->getInit() && isRequest(V->getInit(), Op, Seq, Depth + 1);
    auto Wipe = [&] {
      Whole = SetOp = SetSeq = false;
      OpField = SeqField = nullptr;
    };
    for (const Stmt *N : Nodes) {
      if (isa<GotoStmt>(N) || isa<IndirectGotoStmt>(N) || isa<LabelStmt>(N))
        return false;
      if (N == Use || !SM.isBeforeInTranslationUnit(Loc(N), SM.getExpansionLoc(Use->getBeginLoc())))
        continue;
      const Expr *Target = nullptr, *Value = nullptr;
      if (const auto *OC = dyn_cast<CXXOperatorCallExpr>(N); OC && OC->getOperator() == OO_Equal && OC->getNumArgs() == 2) {
        Target = OC->getArg(0);
        Value = OC->getArg(1);
      } else if (const auto *B = dyn_cast<BinaryOperator>(N); B && B->getOpcode() == BO_Assign) {
        Target = B->getLHS();
        Value = B->getRHS();
      }
      if (Target) {
        if (const DeclRefExpr *R = Ref(Target)) { // V = ...
          Understood.insert(R);
          Wipe();
          Whole = Always(N) && isRequest(Value, Op, Seq, Depth + 1);
          continue;
        }
        const DeclRefExpr *R = nullptr;
        bool Direct = false;
        if (const FieldDecl *F = Top(Target, R, Direct)) { // V.f = ...
          Understood.insert(R);
          const ParmVarDecl *P = Direct && Always(N) ? ParamOf(Value) : nullptr;
          if (Whole)
            Wipe(); // which fields the built record keeps the pair in is not known
          if (OpField == F)
            OpField = nullptr;
          if (SeqField == F)
            SeqField = nullptr;
          if (P == Op)
            OpField = F;
          else if (P == Seq)
            SeqField = F;
          continue;
        }
      }
      if (const auto *MC = dyn_cast<CXXMemberCallExpr>(N); MC && MC->getImplicitObjectArgument() && MC->getMethodDecl() &&
                                                           !MC->getMethodDecl()->isConst()) {
        if (const DeclRefExpr *R = Ref(MC->getImplicitObjectArgument())) { // V.set(...)
          Understood.insert(R);
          bool GivesOp = false, GivesSeq = false;
          for (const Expr *A : MC->arguments()) {
            GivesOp |= ParamOf(A) == Op;
            GivesSeq |= ParamOf(A) == Seq;
          }
          if (!Always(N) || (!GivesOp && !GivesSeq))
            Wipe();
          SetOp |= GivesOp && Always(N);
          SetSeq |= GivesSeq && Always(N);
          continue;
        }
      }
    }
    // every other mention of V before Use must only read it
    for (const Stmt *N : Nodes) {
      const auto *R = dyn_cast<DeclRefExpr>(N);
      if (!R || R->getDecl() != V || R == Use || Understood.count(R) ||
          !SM.isBeforeInTranslationUnit(Loc(R), SM.getExpansionLoc(Use->getBeginLoc())))
        continue;
      // a mention in the other branch of an `if` is never executed before Use
      bool OtherBranch = false;
      const Stmt *Below = R;
      for (auto Up = Context.getParents(*R); !Up.empty(); Up = Context.getParents(Up[0])) {
        const Stmt *S = Up[0].get<Stmt>();
        if (!S && Up[0].get<VarDecl>())
          continue;
        if (!S)
          break;
        if (Around.count(S)) {
          const auto *If = dyn_cast<IfStmt>(S);
          OtherBranch = If && ((Below == If->getThen() && Around.count(If->getElse())) || (Below == If->getElse() && Around.count(If->getThen())));
          break;
        }
        Below = S;
      }
      if (OtherBranch)
        continue;
      const Stmt *Inner = R;
      const Stmt *Outer = nullptr;
      for (auto Parents = Context.getParents(*Inner); !Parents.empty(); Parents = Context.getParents(*Inner)) {
        Outer = Parents[0].get<Stmt>();
        if (!Outer)
          break;
        const auto *ME = dyn_cast<MemberExpr>(Outer);
        const auto *Cast = dyn_cast<ImplicitCastExpr>(Outer);
        if (isa<ParenExpr>(Outer) || (ME && !ME->isArrow() && isa<FieldDecl>(ME->getMemberDecl())) ||
            (Cast && (Cast->getCastKind() == CK_NoOp || Cast->getCastKind() == CK_UncheckedDerivedToBase || Cast->getCastKind() == CK_DerivedToBase))) {
          Inner = Outer;
          continue;
        }
        break;
      }
      bool Reads = false;
      if (const auto *Cast = dyn_cast_or_null<ImplicitCastExpr>(Outer))
        Reads = Cast->getCastKind() == CK_LValueToRValue;
      else if (isa_and_nonnull<UnaryExprOrTypeTraitExpr>(Outer))
        Reads = true;
      else if (const auto *Bound = dyn_cast_or_null<MemberExpr>(Outer)) {
        const auto *M = dyn_cast<CXXMethodDecl>(Bound->getMemberDecl());
        Reads = M && M->isConst() && !Bound->isArrow();
      }
      else if (const auto *MC = dyn_cast_or_null<CXXMemberCallExpr>(Outer))
        Reads = MC->getImplicitObjectArgument() == Inner && MC->getMethodDecl() && MC->getMethodDecl()->isConst();
      else if (const auto *OC = dyn_cast_or_null<CXXOperatorCallExpr>(Outer)) {
        const auto *M = dyn_cast_or_null<CXXMethodDecl>(OC->getDirectCallee());
        Reads = M && M->isConst() && OC->getNumArgs() > 0 && OC->getArg(0) == Inner;
      } else if (const auto *CE = dyn_cast_or_null<CXXConstructExpr>(Outer))
        Reads = CE->getConstructor()->isCopyConstructor() && CE->getNumArgs() == 1;
      // an argument bound to a reference to const
      if (const auto *Call = dyn_cast_or_null<CallExpr>(Outer); Call && !Reads)
        if (const FunctionDecl *Callee = Call->getDirectCallee()) {
          unsigned Skip = isa<CXXOperatorCallExpr>(Call) && isa<CXXMethodDecl>(Callee) ? 1 : 0;
          for (unsigned I = Skip; I < Call->getNumArgs() && I - Skip < Callee->getNumParams(); ++I) {
            QualType PT = Callee->getParamDecl(I - Skip)->getType();
            Reads |= Call->getArg(I) == Inner && PT->isLValueReferenceType() && PT->getPointeeType().isConstQualified();
          }
        }
      if (!Reads)
        return false;
    }
    if (Whole)
      return true;
    if (OpField && SeqField && OpField == SeqField)
      return false;
    return (OpField || SetOp) && (SeqField || SetSeq);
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
        return filledBefore(V, R, Op, Seq, Depth);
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
      for (unsigned I = 0; I < C->getNumArgs(); ++I) {
        const Expr *A = C->getArg(I);
        const Expr *E = peel(A);
        if (const auto *U = dyn_cast<UnaryOperator>(E); U && U->getOpcode() == UO_AddrOf) {
          // a size that follows the address must be that of the whole record
          bool Sized = true;
          if (I + 1 < C->getNumArgs() && C->getArg(I + 1)->getType()->isIntegralOrEnumerationType()) {
            const auto *Size = dyn_cast<UnaryExprOrTypeTraitExpr>(peel(C->getArg(I + 1)));
            Sized = Size && Size->getKind() == UETT_SizeOf &&
                    Size->getTypeOfArgument().getCanonicalType().getUnqualifiedType() ==
                        U->getSubExpr()->getType().getCanonicalType().getUnqualifiedType();
          }
          if (Keeps && Sized && isRequest(U->getSubExpr(), Op, Seq))
            return true;
        } else if (isRequest(A, Op, Seq)) {
          // given by non-const reference the record may be changed, not kept
          const FunctionDecl *Callee = C->getDirectCallee();
          unsigned PI = isa<CXXOperatorCallExpr>(C) && isa_and_nonnull<CXXMethodDecl>(Callee) ? I - 1 : I;
          QualType PT = Callee && PI < Callee->getNumParams() ? Callee->getParamDecl(PI)->getType() : QualType();
          if (PT.isNull() || (PT->isLValueReferenceType() && !PT->getPointeeType().isConstQualified()))
            continue;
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
