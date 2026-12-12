// Control-flow guard checks (division, indexing, parameters, loops, overflow).
#include "FprimeChecks.h"

#include "clang/Analysis/Analyses/Dominators.h"
#include "clang/Analysis/CFG.h"

#include "clang/AST/ParentMapContext.h"
#include "clang/AST/RecursiveASTVisitor.h"

using namespace clang::ast_matchers;

namespace clang {
namespace tidy {
namespace fprime {

namespace {

bool constNonZeroInit(const ValueDecl *V, ASTContext &Ctx) {
  const auto *VD = dyn_cast<VarDecl>(V);
  if (!VD || !VD->getType().isConstQualified() || !VD->getAnyInitializer())
    return false;
  Expr::EvalResult Result;
  if (!VD->getAnyInitializer()->EvaluateAsRValue(Result, Ctx))
    return false;
  if (Result.Val.isInt())
    return Result.Val.getInt() != 0;
  if (Result.Val.isFloat())
    return !Result.Val.getFloat().isZero();
  return false;
}

StringRef pathOf(const Stmt *S, const SourceManager &SM) { return SM.getFilename(SM.getExpansionLoc(S->getBeginLoc())); }

// Collects every expression of a kind within a statement.
template <typename NodeT> void collect(const Stmt *S, llvm::SmallVectorImpl<const NodeT *> &Out) {
  if (!S)
    return;
  if (const auto *N = dyn_cast<NodeT>(S))
    Out.push_back(N);
  for (const Stmt *C : S->children())
    collect<NodeT>(C, Out);
}


// The loop can be entered, or part of its body repeated, without its condition being tested:
// it holds a label or a `goto`, or a `case` of a `switch` that encloses it.  What the condition
// says about a counter then does not hold for every pass.
bool jumpsPastCondition(const Stmt *Loop) {
  llvm::SmallVector<const LabelStmt *, 2> Labels;
  llvm::SmallVector<const GotoStmt *, 2> Gotos;
  llvm::SmallVector<const IndirectGotoStmt *, 2> Computed;
  llvm::SmallVector<const SwitchCase *, 8> Cases;
  llvm::SmallVector<const SwitchStmt *, 4> Switches;
  collect<LabelStmt>(Loop, Labels);
  collect<GotoStmt>(Loop, Gotos);
  collect<IndirectGotoStmt>(Loop, Computed);
  if (!Labels.empty() || !Gotos.empty() || !Computed.empty())
    return true;
  collect<SwitchCase>(Loop, Cases);
  collect<SwitchStmt>(Loop, Switches);
  llvm::SmallPtrSet<const SwitchCase *, 8> Inner;
  for (const SwitchStmt *Sw : Switches)
    for (const SwitchCase *SC = Sw->getSwitchCaseList(); SC; SC = SC->getNextSwitchCase())
      Inner.insert(SC);
  for (const SwitchCase *SC : Cases)
    if (!Inner.count(SC))
      return true;
  return false;
}
} // namespace

// cpp/fprime/division-guard (integer) and cpp/fprime/float-division-guard
class DivisionGuardCheckBase : public ClangTidyCheck {
public:
  DivisionGuardCheckBase(StringRef Name, ClangTidyContext *Ctx, bool Floating) : ClangTidyCheck(Name, Ctx), Floating(Floating) {}
  void registerMatchers(MatchFinder *F) override {
    auto Ops = Floating ? hasAnyOperatorName("/", "/=") : hasAnyOperatorName("/", "%", "/=", "%=");
    F->addMatcher(binaryOperator(Ops, hasAncestor(functionDecl().bind("fn"))).bind("op"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Op = R.Nodes.getNodeAs<BinaryOperator>("op");
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    if (Op->isInstantiationDependent())
      return; // judged in the instantiations
    const Expr *Divisor = Op->getRHS();
    bool IsFloat = Divisor->getType()->isFloatingType() || Op->getLHS()->getType()->isFloatingType();
    if (IsFloat != Floating)
      return;
    const ValueDecl *V = accessedDecl(Divisor->IgnoreParenCasts());
    if (!V || isConstantValue(Divisor, *R.Context) || constNonZeroInit(V, *R.Context))
      return;
    if (guardedBefore(V, Op, Fn, *R.Context, /*Strict=*/Floating))
      return;
    if (Floating)
      diag(Op->getOperatorLoc(),
           "The floating-point divisor %0 is not checked against zero (or a minimum magnitude) before this division.")
          << V->getName();
    else
      diag(Op->getOperatorLoc(), "The divisor %0 is not checked against zero before this %1 operation.")
          << V->getName() << Op->getOpcodeStr();
  }

private:
  bool Floating;
};
class DivisionGuardCheck : public DivisionGuardCheckBase {
public:
  DivisionGuardCheck(StringRef N, ClangTidyContext *C) : DivisionGuardCheckBase(N, C, false) {}
};
class FloatDivisionGuardCheck : public DivisionGuardCheckBase {
public:
  FloatDivisionGuardCheck(StringRef N, ClangTidyContext *C) : DivisionGuardCheckBase(N, C, true) {}
};

// cpp/fprime/unchecked-array-index
class UncheckedArrayIndexCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(arraySubscriptExpr(hasAncestor(functionDecl().bind("fn"))).bind("ae"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *AE = R.Nodes.getNodeAs<ArraySubscriptExpr>("ae");
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    if (inTestPath(pathOf(AE, *R.SourceManager)))
      return;
    const Expr *Idx = AE->getIdx();
    if (Idx->isInstantiationDependent())
      return; // judged in the instantiations; CodeQL also reports on the uninstantiated template
    const ValueDecl *V = accessedDecl(Idx->IgnoreParenCasts());
    if (!V || isa<ParmVarDecl>(V) || isConstantValue(Idx, *R.Context))
      return;
    if (AE->getBase()->IgnoreParenImpCasts()->getType()->isPointerType() &&
        !AE->getBase()->IgnoreParenImpCasts()->getType()->isArrayType())
      return;
    // A member, a global or a reference names storage that a call or a write through another
    // name can change, so its check counts only when nothing runs between it and the access.
    // A local or by-value variable is changed only by name.
    const auto *Var = dyn_cast<VarDecl>(V);
    const bool Shared = !Var || !Var->hasLocalStorage() || Var->getType()->isReferenceType();
    ASTContext &Ctx = *R.Context;
    auto Quiet = [&](const Expr *Guard) { return quietBetween(Guard, AE, Fn, Ctx); };
    if (guardedBefore(V, AE, Fn, Ctx, /*Strict=*/true, /*IndexReadsGuard=*/false,
                      Shared ? llvm::function_ref<bool(const Expr *)>(Quiet) : nullptr))
      return;
    if (validEnumIndex(AE, Fn, *R.Context) || checkedSource(V, AE, Fn, *R.Context) || loopBounded(V, AE, Fn, *R.Context))
      return;
    diag(AE->getBeginLoc(), "Index %0 is not checked against the array bounds before this access.") << V->getName();
  }

private:
  // A value named through one variable: the variable itself (`x`) or a field of it (`x.f`).
  struct Path {
    const VarDecl *Root = nullptr;
    const FieldDecl *Field = nullptr;
    explicit operator bool() const { return Root != nullptr; }
    bool operator==(const Path &O) const { return Root == O.Root && Field == O.Field; }
  };
  static Path pathOfValue(const Expr *E) {
    E = E ? E->IgnoreParenCasts() : nullptr;
    Path P;
    if (const auto *DRE = dyn_cast_or_null<DeclRefExpr>(E)) {
      P.Root = dyn_cast<VarDecl>(DRE->getDecl());
    } else if (const auto *ME = dyn_cast_or_null<MemberExpr>(E)) {
      const auto *Base = dyn_cast<DeclRefExpr>(ME->getBase()->IgnoreParenImpCasts());
      const auto *Field = dyn_cast<FieldDecl>(ME->getMemberDecl());
      if (Base && Field && !ME->isArrow()) {
        P.Root = dyn_cast<VarDecl>(Base->getDecl());
        P.Field = Field;
      }
    }
    if (P.Root && !P.Root->hasLocalStorage())
      P.Root = nullptr;
    return P;
  }
  static const Stmt *parentStmt(const Stmt *S, ASTContext &Ctx) {
    const auto &Parents = Ctx.getParents(*S);
    return Parents.empty() ? nullptr : Parents[0].get<Stmt>();
  }
  // The use of a reference: the nearest ancestor that is not a parenthesis or a no-op conversion.
  static const Stmt *useOf(const Stmt *S, ASTContext &Ctx) {
    const Stmt *P = parentStmt(S, Ctx);
    while (P) {
      const auto *IC = dyn_cast<ImplicitCastExpr>(P);
      if (!isa<ParenExpr>(P) && !(IC && (IC->getCastKind() == CK_NoOp || IC->getCastKind() == CK_UncheckedDerivedToBase)))
        break;
      P = parentStmt(P, Ctx);
    }
    return P;
  }
  static bool isValueRead(const Stmt *Use) {
    const auto *IC = dyn_cast_or_null<ImplicitCastExpr>(Use);
    return IC && IC->getCastKind() == CK_LValueToRValue;
  }
  // Nothing in the function can change `Root` after it is initialized: it is const, or every
  // mention of it reads its value, reads a field of it, or calls a const member function on it.
  // `Borrowed` is set for a const reference parameter.  It names the caller's argument, which
  // may be a member or a global (`f(this->m_mode)`), so the function can change it without
  // naming it: the caller of neverWritten must also see that nothing runs between the check
  // and the use (see quietBetween).
  static bool neverWritten(const VarDecl *Root, const FunctionDecl *Fn, ASTContext &Ctx, bool &Borrowed) {
    // A reference names storage something else can change (`const T& x = this->m_x;` and then
    // `this->m_x = ...`).
    if (Root->getType()->isReferenceType()) {
      Borrowed = true;
      return isa<ParmVarDecl>(Root) && Root->getType().getNonReferenceType().isConstQualified();
    }
    if (Root->getType().isConstQualified())
      return true;
    llvm::SmallVector<const DeclRefExpr *, 16> Refs;
    collect<DeclRefExpr>(Fn->getBody(), Refs);
    for (const DeclRefExpr *Ref : Refs) {
      if (Ref->getDecl() != Root)
        continue;
      const Stmt *Use = useOf(Ref, Ctx);
      if (isValueRead(Use))
        continue;
      const auto *ME = dyn_cast_or_null<MemberExpr>(Use);
      if (!ME)
        return false;
      const Stmt *MemberUse = useOf(ME, Ctx);
      if (isa<FieldDecl>(ME->getMemberDecl()) && isValueRead(MemberUse))
        continue;
      const auto *Call = dyn_cast_or_null<CXXMemberCallExpr>(MemberUse);
      if (Call && Call->getCallee()->IgnoreParens() == ME && Call->getMethodDecl() && Call->getMethodDecl()->isConst())
        continue;
      return false;
    }
    return true;
  }
  // No call and no write to anything stands between the check `From` and the use `To`: in
  // source order after the statement of the check and before the use, and, when the use is
  // in a loop the check is outside of, anywhere in that loop.  What the check's own macro
  // expands to (FW_ASSERT's call to the assert handler) is part of the check.
  static bool inside(const Stmt *S, const Stmt *Root, ASTContext &Ctx) {
    for (const Stmt *P = parentStmt(S, Ctx); P; P = parentStmt(P, Ctx))
      if (P == Root)
        return true;
    return false;
  }
  static bool quietBetween(const Stmt *From, const Stmt *To, const FunctionDecl *Fn, ASTContext &Ctx) {
    const SourceManager &SM = Ctx.getSourceManager();
    const SourceLocation Start = SM.getExpansionLoc(From->getBeginLoc());
    SourceLocation End = SM.getExpansionLoc(To->getBeginLoc());
    bool WholeLoop = false;
    for (const Stmt *P = parentStmt(To, Ctx); P; P = parentStmt(P, Ctx)) {
      if (isa<LambdaExpr>(P))
        return false;
      if (!(isa<ForStmt>(P) || isa<WhileStmt>(P) || isa<DoStmt>(P) || isa<CXXForRangeStmt>(P)))
        continue;
      bool Holds = false;
      for (const Stmt *Q = parentStmt(From, Ctx); Q && !Holds; Q = parentStmt(Q, Ctx))
        Holds = Q == P;
      // A check in the loop's own condition or step is not made again before each use.
      if (!Holds || !SM.isBeforeInTranslationUnit(Start, End)) {
        End = SM.getExpansionLoc(P->getEndLoc());
        WholeLoop = true;
      }
    }
    if (!SM.isBeforeInTranslationUnit(Start, End))
      return false;
    llvm::SmallVector<const Stmt *, 64> Nodes;
    collect<Stmt>(Fn->getBody(), Nodes);
    for (const Stmt *N : Nodes) {
      const auto *B = dyn_cast<BinaryOperator>(N);
      const auto *U = dyn_cast<UnaryOperator>(N);
      if (!(isa<CallExpr>(N) || isa<CXXConstructExpr>(N) || isa<CXXNewExpr>(N) || isa<CXXDeleteExpr>(N) || isa<LambdaExpr>(N) ||
            isa<GotoStmt>(N) || isa<LabelStmt>(N) || isa<CoroutineSuspendExpr>(N) || (B && B->isAssignmentOp()) ||
            (U && U->isIncrementDecrementOp())))
        continue;
      if (isa<GotoStmt>(N) || isa<LabelStmt>(N))
        return false;
      // What the access is an operand of (`r += arr[x]`, `use(arr[x])`) runs after it.
      if (inside(To, N, Ctx))
        continue;
      // The step of a `for` whose condition is the check runs before the check is made again.
      bool Step = false;
      for (const Stmt *P = parentStmt(To, Ctx); P && !Step; P = parentStmt(P, Ctx))
        if (const auto *F = dyn_cast<ForStmt>(P))
          Step = F->getCond() && F->getInc() && (From == F->getCond() || inside(From, F->getCond(), Ctx)) &&
                 (N == F->getInc() || inside(N, F->getInc(), Ctx)) && inside(To, F->getBody(), Ctx);
      if (Step)
        continue;
      // FW_ASSERT's own call to the assert handler, written in the macro's body.
      const SourceLocation Raw = N->getBeginLoc();
      if (isa<CallExpr>(N) && Raw.isMacroID() && SM.isMacroBodyExpansion(Raw) &&
          Lexer::getImmediateMacroName(Raw, SM, Ctx.getLangOpts()) == "FW_ASSERT")
        continue;
      const SourceLocation At = SM.getExpansionLoc(N->getBeginLoc());
      if (SM.isBeforeInTranslationUnit(Start, At) && (SM.isBeforeInTranslationUnit(At, End) || (WholeLoop && At == End)))
        return false;
    }
    return true;
  }
  // Every condition evaluated in S: if/loop/?: conditions and the operands of && and ||.
  static void conditions(const Stmt *S, llvm::SmallVectorImpl<const Expr *> &Out) {
    if (!S || isa<LambdaExpr>(S))
      return;
    const Expr *Cond = nullptr;
    if (const auto *I = dyn_cast<IfStmt>(S))
      Cond = I->getCond();
    else if (const auto *W = dyn_cast<WhileStmt>(S))
      Cond = W->getCond();
    else if (const auto *D = dyn_cast<DoStmt>(S))
      Cond = D->getCond();
    else if (const auto *F = dyn_cast<ForStmt>(S))
      Cond = F->getCond();
    else if (const auto *C = dyn_cast<ConditionalOperator>(S))
      Cond = C->getCond();
    if (Cond)
      Out.push_back(Cond);
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && B->isLogicalOp()) {
      Out.push_back(B->getLHS());
      Out.push_back(B->getRHS());
    }
    for (const Stmt *C : S->children())
      conditions(C, Out);
  }
  static bool arraySize(const ArraySubscriptExpr *AE, ASTContext &Ctx, llvm::APInt &Size) {
    const auto *AT = Ctx.getAsConstantArrayType(AE->getBase()->IgnoreParenImpCasts()->getType());
    if (!AT)
      return false;
    Size = AT->getSize();
    return true;
  }

  // Cond is what an FW_ASSERT asserts: execution continues past it only when it is true.
  static bool asserted(const Expr *Cond, ASTContext &Ctx) {
    const auto *CO = dyn_cast_or_null<ConditionalOperator>(useOf(Cond, Ctx));
    if (!CO || CO->getCond()->IgnoreParenImpCasts() != Cond->IgnoreParenImpCasts())
      return false;
    // The `?` must be FW_ASSERT's own, written in the macro's body.  A `?:` written in the
    // macro's argument (`FW_ASSERT(x.isValid() ? false : true)`) asserts something else.
    const SourceManager &SM = Ctx.getSourceManager();
    SourceLocation Q = CO->getQuestionLoc();
    return Q.isMacroID() && SM.isMacroBodyExpansion(Q) && Lexer::getImmediateMacroName(Q, SM, Ctx.getLangOpts()) == "FW_ASSERT";
  }

  // (a) `arr[x.e]` where `x` is an FPP enum object asserted valid: `FW_ASSERT(x.isValid())`
  // comes before the access on every path, `x` cannot change, and every constant of the enum is a
  // position of the array (so an array sized by NUM_CONSTANTS holds them all when the enum
  // counts from 0; an enum with larger explicit values is not accepted).
  static bool validEnumIndex(const ArraySubscriptExpr *AE, const FunctionDecl *Fn, ASTContext &Ctx) {
    Path Index = pathOfValue(AE->getIdx());
    llvm::APInt Size;
    if (!Index || !Index.Field || !arraySize(AE, Ctx, Size))
      return false;
    const auto *ET = Index.Field->getType()->getAs<EnumType>();
    if (!ET || ET->getDecl()->enumerators().empty())
      return false;
    // The shape FPP generates: field `e` of the class's own nested enum `T`, and a
    // `NUM_CONSTANTS` enumerator in the same class.  Any other struct with an enum field and
    // an `isValid()` of its own says nothing about the field's range.
    const RecordDecl *Owner = Index.Field->getParent();
    if (!Index.Field->getIdentifier() || Index.Field->getName() != "e" || !ET->getDecl()->getIdentifier() ||
        ET->getDecl()->getName() != "T" || ET->getDecl()->getDeclContext() != Owner)
      return false;
    // FPP shape alone can be hand-written with any `isValid()`.  The class must be autocode:
    // declared in a file named `...Ac.hpp` (the file itself, not a name a `#line` gives it).
    const SourceManager &SM = Ctx.getSourceManager();
    if (!SM.getFilename(SM.getSpellingLoc(Owner->getLocation())).endswith("Ac.hpp"))
      return false;
    bool Counted = false;
    for (const Decl *D : Owner->decls())
      if (const auto *ED = dyn_cast<EnumDecl>(D))
        for (const EnumConstantDecl *K : ED->enumerators())
          Counted |= K->getIdentifier() && K->getName() == "NUM_CONSTANTS";
    if (!Counted)
      return false;
    for (const EnumConstantDecl *K : ET->getDecl()->enumerators())
      if (K->getInitVal().isNegative() || K->getInitVal().getExtValue() >= static_cast<int64_t>(Size.getLimitedValue(INT64_MAX)))
        return false;
    bool Borrowed = false;
    if (!neverWritten(Index.Root, Fn, Ctx, Borrowed))
      return false;
    llvm::SmallVector<const Expr *, 16> Conds;
    conditions(Fn->getBody(), Conds);
    for (const Expr *Cond : Conds) {
      const auto *Call = dyn_cast<CXXMemberCallExpr>(Cond->IgnoreParenImpCasts());
      if (!Call || !Call->getMethodDecl() || !Call->getMethodDecl()->getIdentifier() || Call->getMethodDecl()->getName() != "isValid" ||
          Call->getNumArgs() != 0 || Call->getMethodDecl()->getParent() != Index.Field->getParent())
        continue;
      Path Object = pathOfValue(Call->getImplicitObjectArgument());
      if (Object && !Object.Field && Object.Root == Index.Root && asserted(Cond, Ctx) && dominatesUse(Cond, AE, Fn, Ctx) &&
          (!Borrowed || quietBetween(Cond, AE, Fn, Ctx)))
        return true;
    }
    return false;
  }

  // (b) `arr[v]` where the local `v` is only ever a cast or copy of a value that a range check
  // holds inside the array before the copy (`FW_ASSERT(x.e < N); v = T(x.e); arr[v]`), and
  // neither `v` nor the checked value can change.  The check must prove the range:
  //   - it compares the value with a compile-time constant that is a position of the array
  //     (`x < K` with K <= size, `x <= K` with K < size, or mirrored);
  //   - it is made on the value itself, in a type that neither narrows it nor lets a negative
  //     value pass;
  //   - it holds where the copy is made: it is what an FW_ASSERT asserts, or the copy is only
  //     reached along the branch on which it is true (`if (x < K) { ... }`,
  //     `if (x >= K) { return; }`);
  //   - the copy's type holds every value the check lets through.
  static bool checkedSource(const ValueDecl *V, const ArraySubscriptExpr *AE, const FunctionDecl *Fn, ASTContext &Ctx) {
    const auto *Local = dyn_cast<VarDecl>(V);
    llvm::APInt Size;
    if (!Local || !Local->isLocalVarDecl() || !Local->getInit() || Local->getType()->isReferenceType() || !arraySize(AE, Ctx, Size))
      return false;
    Path Source = pathOfValue(Local->getInit());
    bool Borrowed = false, Unused = false;
    if (!Source || Source.Root == Local || !neverWritten(Local, Fn, Ctx, Unused) || !neverWritten(Source.Root, Fn, Ctx, Borrowed))
      return false;
    const Stmt *Copy = nullptr; // the declaration statement of `v`
    llvm::SmallVector<const DeclStmt *, 16> Decls;
    collect<DeclStmt>(Fn->getBody(), Decls);
    for (const DeclStmt *DS : Decls)
      if (llvm::is_contained(DS->decls(), Local))
        Copy = DS;
    if (!Copy)
      return false;
    int64_t Limit = static_cast<int64_t>(Size.getLimitedValue(INT64_MAX)); // positions are 0 .. Limit - 1
    llvm::SmallVector<const Expr *, 16> Conds;
    conditions(Fn->getBody(), Conds);
    for (const Expr *Cond : Conds) {
      const auto *Rel = dyn_cast<BinaryOperator>(Cond->IgnoreParenImpCasts());
      int64_t Most = 0;
      bool WhenTrue = true;
      if (!Rel || !upperBound(Rel, Source, Ctx, Most, WhenTrue) || Most >= Limit || !holds(Local->getInit(), Local->getType(), Most, Ctx))
        continue;
      if (Borrowed && !quietBetween(Cond, Copy, Fn, Ctx))
        continue;
      if (WhenTrue && asserted(Cond, Ctx) && dominatesUse(Cond, Copy, Fn, Ctx))
        return true;
      if (reachedOnlyWhen(Cond, WhenTrue, Copy, Fn, Ctx))
        return true;
    }
    return false;
  }
  static QualType integerOf(QualType T) {
    if (const auto *ET = T->getAs<EnumType>())
      return ET->getDecl()->getIntegerType();
    return T;
  }
  // `Rel` compares the value at `Source` with a constant so that, when it is true (WhenTrue) or
  // false, the value is in 0 .. Most.
  static bool upperBound(const BinaryOperator *Rel, const Path &Source, ASTContext &Ctx, int64_t &Most, bool &WhenTrue) {
    if (!Rel->isRelationalOp())
      return false;
    bool OnLeft = pathOfValue(Rel->getLHS()) == Source;
    if (!OnLeft && !(pathOfValue(Rel->getRHS()) == Source))
      return false;
    const Expr *Value = OnLeft ? Rel->getLHS() : Rel->getRHS();
    const Expr *Constant = OnLeft ? Rel->getRHS() : Rel->getLHS();
    Expr::EvalResult K;
    if (Constant->isValueDependent() || !Constant->EvaluateAsInt(K, Ctx) || K.Val.getInt().isNegative() || K.Val.getInt().getActiveBits() > 31)
      return false;
    BinaryOperatorKind Op = Rel->getOpcode(); // as `value Op K`
    if (!OnLeft)
      Op = Op == BO_LT ? BO_GT : Op == BO_GT ? BO_LT : Op == BO_LE ? BO_GE : BO_LE;
    WhenTrue = Op == BO_LT || Op == BO_LE;
    Most = K.Val.getInt().getExtValue() - ((Op == BO_LT || Op == BO_GE) ? 1 : 0);
    if (Most < 0)
      return false;
    // The comparison is made on the value itself: no conversion on the way narrows it, and a
    // negative value cannot pass (the value is unsigned, or it is compared as unsigned).
    QualType Compared = integerOf(Value->getType());
    const Expr *E = Value;
    QualType Narrowest = Compared;
    while (true) {
      E = E->IgnoreParens();
      const auto *Cast = dyn_cast<CastExpr>(E);
      if (!Cast)
        break;
      QualType T = integerOf(Cast->getType());
      if (!T->isIntegerType())
        return false;
      if (Ctx.getIntWidth(T) < Ctx.getIntWidth(Narrowest))
        Narrowest = T;
      E = Cast->getSubExpr();
    }
    QualType Origin = integerOf(E->getType());
    if (!Origin->isIntegerType() || !Compared->isIntegerType() || Ctx.getIntWidth(Narrowest) < Ctx.getIntWidth(Origin))
      return false;
    return Origin->isUnsignedIntegerType() || Compared->isUnsignedIntegerType();
  }
  // Every type the value passes through from `Init` to a variable of type `Final` holds 0 .. Most.
  static bool holds(const Expr *Init, QualType Final, int64_t Most, ASTContext &Ctx) {
    unsigned Needed = llvm::APInt(64, static_cast<uint64_t>(Most)).getActiveBits();
    const auto Fits = [&](QualType T) {
      T = integerOf(T.getNonReferenceType());
      return T->isIntegerType() && Ctx.getIntWidth(T) - (T->isSignedIntegerType() ? 1 : 0) >= Needed;
    };
    if (!Fits(Final))
      return false;
    for (const Expr *E = Init;;) {
      E = E->IgnoreParens();
      const auto *Cast = dyn_cast<CastExpr>(E);
      if (!Cast)
        return true;
      if (!Fits(Cast->getType()))
        return false;
      E = Cast->getSubExpr();
    }
  }
  // `Use` is reached only along the branch on which `Cond` is true (or false): the branch
  // target is entered from the condition alone and comes before `Use` on every path.
  static bool reachedOnlyWhen(const Expr *Cond, bool WhenTrue, const Stmt *Use, const FunctionDecl *Fn, ASTContext &Ctx) {
    CFG::BuildOptions Options;
    Options.setAllAlwaysAdd();
    std::unique_ptr<CFG> G = CFG::buildCFG(Fn, Fn->getBody(), &Ctx, Options);
    if (!G)
      return false;
    const CFGBlock *UseBlock = blockOfOrParent(*G, Use, Ctx, nullptr);
    if (!UseBlock)
      return false;
    CFGDominatorTreeImpl<false> Dom;
    Dom.buildDominatorTree(G.get());
    for (const CFGBlock *B : *G) {
      const Stmt *Term = B->getTerminatorCondition(false);
      const auto *TermExpr = dyn_cast_or_null<Expr>(Term);
      if (!TermExpr || TermExpr->IgnoreParenImpCasts() != Cond->IgnoreParenImpCasts() || B->succ_size() != 2)
        continue;
      const CFGBlock *Target = (B->succ_begin() + (WhenTrue ? 0 : 1))->getReachableBlock();
      if (!Target || Target->pred_size() != 1)
        continue;
      if (Target == UseBlock || Dom.dominates(Target, UseBlock))
        return true;
    }
    return false;
  }

  // (c) `arr[n]` after a loop that holds `n` under a constant: `n` starts at a constant, is
  // changed nowhere but by `++`/`+= 1` in that loop (not in a loop nested in it), and the loop
  // condition requires `n < B` (or `n <= B`) before every pass, so `n` never exceeds B - 1 plus
  // the number of increments in one pass; that must be a position of the array.  A loop holding
  // a label, a `goto` or a `case` of an enclosing `switch` proves nothing: a pass can then start,
  // or repeat a step, without the condition.
  static bool loopBounded(const ValueDecl *V, const ArraySubscriptExpr *AE, const FunctionDecl *Fn, ASTContext &Ctx) {
    const auto *N = dyn_cast<VarDecl>(V);
    llvm::APInt Size;
    Expr::EvalResult Start;
    if (!N || !N->isLocalVarDecl() || N->getType()->isReferenceType() || !N->getType()->isIntegerType() || !N->getInit() ||
        N->getInit()->isValueDependent() || !N->getInit()->EvaluateAsInt(Start, Ctx) || !arraySize(AE, Ctx, Size))
      return false;
    int64_t Limit = static_cast<int64_t>(Size.getLimitedValue(INT64_MAX)); // positions are 0 .. Limit - 1
    if (Start.Val.getInt().isNegative() || Start.Val.getInt().getExtValue() >= Limit)
      return false;
    llvm::SmallVector<const Stmt *, 8> Loops;
    collectLoops(Fn->getBody(), Loops);
    const SourceManager &SM = Ctx.getSourceManager();
    for (const Stmt *Loop : Loops) {
      if (!SM.isBeforeInTranslationUnit(Loop->getEndLoc(), AE->getBeginLoc()))
        continue; // the access must follow the loop
      const Expr *Cond = isa<ForStmt>(Loop) ? cast<ForStmt>(Loop)->getCond() : cast<WhileStmt>(Loop)->getCond();
      int64_t Most = 0; // the largest value `n` can have when a pass starts
      if (!Cond || !heldUnder(Cond, N, Ctx, Most) || jumpsPastCondition(Loop))
        continue;
      // Every mention of `n` in the function is a read, or an increment by one in this loop.
      llvm::SmallVector<const DeclRefExpr *, 16> Refs;
      collect<DeclRefExpr>(Fn->getBody(), Refs);
      int64_t Steps = 0;
      bool Sound = true;
      for (const DeclRefExpr *Ref : Refs) {
        if (Ref->getDecl() != N)
          continue;
        const Stmt *Use = useOf(Ref, Ctx);
        if (isValueRead(Use))
          continue;
        bool Step = false;
        if (const auto *U = dyn_cast_or_null<UnaryOperator>(Use))
          Step = U->isIncrementOp();
        Expr::EvalResult By;
        if (const auto *B = dyn_cast_or_null<BinaryOperator>(Use))
          Step = B->getOpcode() == BO_AddAssign && B->getLHS()->IgnoreParens() == Ref && B->getRHS()->EvaluateAsInt(By, Ctx) &&
                 By.Val.getInt() == 1;
        if (!Step || !directlyIn(Use, Loop, Ctx)) {
          Sound = false;
          break;
        }
        ++Steps;
      }
      if (Sound && Most + Steps < Limit)
        return true;
    }
    return false;
  }
  static void collectLoops(const Stmt *S, llvm::SmallVectorImpl<const Stmt *> &Out) {
    if (!S || isa<LambdaExpr>(S))
      return;
    if (isa<ForStmt>(S) || isa<WhileStmt>(S))
      Out.push_back(S);
    for (const Stmt *C : S->children())
      collectLoops(C, Out);
  }
  // Cond is a chain of `&&` one of whose operands is `n < B` / `n <= B` (or mirrored) with B constant.
  static bool heldUnder(const Expr *Cond, const VarDecl *N, ASTContext &Ctx, int64_t &Most) {
    Cond = Cond->IgnoreParenImpCasts();
    const auto *B = dyn_cast<BinaryOperator>(Cond);
    if (!B)
      return false;
    if (B->getOpcode() == BO_LAnd)
      return heldUnder(B->getLHS(), N, Ctx, Most) || heldUnder(B->getRHS(), N, Ctx, Most);
    if (!B->isRelationalOp())
      return false;
    bool Less = B->getOpcode() == BO_LT || B->getOpcode() == BO_LE;
    const Expr *Lesser = (Less ? B->getLHS() : B->getRHS())->IgnoreParenImpCasts();
    const Expr *Greater = Less ? B->getRHS() : B->getLHS();
    const auto *DRE = dyn_cast<DeclRefExpr>(Lesser);
    Expr::EvalResult Bound;
    if (!DRE || DRE->getDecl() != N || Greater->isValueDependent() || !Greater->EvaluateAsInt(Bound, Ctx))
      return false;
    if (Bound.Val.getInt().isNegative() || Bound.Val.getInt().getActiveBits() > 31)
      return false;
    bool Strict = B->getOpcode() == BO_LT || B->getOpcode() == BO_GT;
    Most = Bound.Val.getInt().getExtValue() - (Strict ? 1 : 0);
    return true;
  }
  // S is part of Loop and of no loop or lambda nested in it.
  static bool directlyIn(const Stmt *S, const Stmt *Loop, ASTContext &Ctx) {
    for (const Stmt *P = parentStmt(S, Ctx); P; P = parentStmt(P, Ctx)) {
      if (P == Loop)
        return true;
      if (isa<ForStmt>(P) || isa<WhileStmt>(P) || isa<DoStmt>(P) || isa<CXXForRangeStmt>(P) || isa<LambdaExpr>(P))
        return false;
    }
    return false;
  }
};

// cpp/fprime/signed-overflow
class SignedOverflowCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(binaryOperator(hasAnyOperatorName("+", "-", "*"), hasAncestor(functionDecl().bind("fn"))).bind("op"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Op = R.Nodes.getNodeAs<BinaryOperator>("op");
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    if (Op->isInstantiationDependent() || inTestPath(pathOf(Op, *R.SourceManager)))
      return;
    QualType T = fullyConvertedType(Op, *R.Context);
    if (!T->isSignedIntegerType() || T->isEnumeralType())
      return;
    const Expr *L = Op->getLHS()->IgnoreParenImpCasts();
    const Expr *Rr = Op->getRHS()->IgnoreParenImpCasts();
    if (isa<IntegerLiteral>(L) || isa<IntegerLiteral>(Rr) || isa<CharacterLiteral>(L) || isa<CharacterLiteral>(Rr))
      return;
    // Range-analysis shortcut: the operation can only overflow when some operand is unbounded.
    uint64_t Width = R.Context->getTypeSize(Op->getType());
    bool LB = bounded(L, Width, Op->getOpcode() == BO_Mul, *R.Context, Fn);
    bool RB = bounded(Rr, Width, Op->getOpcode() == BO_Mul, *R.Context, Fn);
    if (LB && RB)
      return;
    if (operandGuarded(L, Op, Fn, *R.Context) || operandGuarded(Rr, Op, Fn, *R.Context))
      return;
    diag(Op->getOperatorLoc(), "Signed %0 %1 may overflow; its operands are not range-checked beforehand.")
        << T.getUnqualifiedType().getAsString() << Op->getOpcodeStr();
  }

private:
  // Mirrors what CodeQL's range analysis can bound: literals, enumerators and sizeof (but not
  // const variables), values promoted or cast from a narrower type, conditionals and arithmetic
  // of bounded operands.
  // CodeQL judges signedness on the fully converted expression (e.g. `i64 += u32 + i32`).
  static QualType fullyConvertedType(const Expr *E, ASTContext &Ctx) {
    QualType T = E->getType();
    const Stmt *Cur = E;
    while (true) {
      const auto &Parents = Ctx.getParents(*Cur);
      if (Parents.empty())
        break;
      const auto *P = Parents[0].get<Stmt>();
      if (!P || !(isa<ImplicitCastExpr>(P) || isa<ParenExpr>(P)))
        break;
      T = cast<Expr>(P)->getType();
      Cur = P;
    }
    return T;
  }
  // A local whose only definition is a constant initialiser has a known range in CodeQL's SSA.
  static bool constantLocal(const ValueDecl *V, const FunctionDecl *Fn, ASTContext &Ctx) {
    const auto *VD = dyn_cast_or_null<VarDecl>(V);
    if (!VD || !VD->isLocalVarDecl() || isa<ParmVarDecl>(VD) || !VD->getInit() || !isConstantValue(VD->getInit(), Ctx))
      return false;
    return !writtenAnywhere(Fn->getBody(), VD);
  }
  static bool writtenAnywhere(const Stmt *S, const ValueDecl *V) {
    if (!S)
      return false;
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && B->isAssignmentOp() && accessedDecl(B->getLHS()->IgnoreParenImpCasts()) == V)
      return true;
    if (const auto *U = dyn_cast<UnaryOperator>(S); U && (U->isIncrementDecrementOp() || U->getOpcode() == UO_AddrOf) &&
                                                   accessedDecl(U->getSubExpr()->IgnoreParenImpCasts()) == V)
      return true;
    for (const Stmt *C : S->children())
      if (writtenAnywhere(C, V))
        return true;
    return false;
  }
  static bool bounded(const Expr *E, uint64_t Width, bool Mul, ASTContext &Ctx, const FunctionDecl *Fn) {
    E = E->IgnoreParenImpCasts();
    if (isa<IntegerLiteral>(E) || isa<CharacterLiteral>(E) || isa<CXXBoolLiteralExpr>(E) ||
        isa<UnaryExprOrTypeTraitExpr>(E))
      return true;
    if (const auto *DRE = dyn_cast<DeclRefExpr>(E))
      if (isa<EnumConstantDecl>(DRE->getDecl()) || constantLocal(DRE->getDecl(), Fn, Ctx))
        return true;
    if (const auto *C = dyn_cast<ConditionalOperator>(E))
      return bounded(C->getTrueExpr(), Width, Mul, Ctx, Fn) && bounded(C->getFalseExpr(), Width, Mul, Ctx, Fn);
    if (const auto *B = dyn_cast<BinaryOperator>(E))
      if (B->getOpcode() == BO_Add || B->getOpcode() == BO_Sub || B->getOpcode() == BO_Mul)
        return bounded(B->getLHS(), Width, Mul, Ctx, Fn) && bounded(B->getRHS(), Width, Mul, Ctx, Fn);
    if (Mul)
      return false; // CodeQL's range analysis does not bound products of variables
    if (const auto *Cast = dyn_cast<ExplicitCastExpr>(E))
      if (!Cast->getSubExpr()->getType()->isPointerType())
        return bounded(Cast->getSubExpr(), Width, Mul, Ctx, Fn) ||
               Ctx.getTypeSize(Cast->getSubExpr()->getType()) < Width;
    return E->getType()->isIntegerType() && Ctx.getTypeSize(E->getType()) < Width;
  }
  static bool operandGuarded(const Expr *Operand, const Stmt *Use, const FunctionDecl *Fn, ASTContext &Ctx) {
    const ValueDecl *V = accessedDecl(Operand);
    return V && guardedBefore(V, Use, Fn, Ctx);
  }
};

// cpp/fprime/checking-parameter-values
class CheckingParameterValuesCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(functionDecl(isDefinition(), hasBody(stmt())).bind("fn"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    if (!isa<CXXMethodDecl>(Fn) && (Fn->getStorageClass() == SC_Static || !Fn->isExternallyVisible()))
      return;
    for (const ParmVarDecl *P : Fn->parameters()) {
      bool Pointer = P->getType()->isPointerType();
      bool Integer = P->getType()->isIntegerType() && !P->getType()->isBooleanType() && !P->getType()->isEnumeralType();
      if (!Pointer && !Integer)
        continue;
      llvm::SmallVector<std::pair<const Expr *, const Stmt *>, 8> Uses;
      unsafeUses(Fn->getBody(), P, Pointer, Uses);
      for (auto [Access, Use] : Uses) {
        if (isCheckingAccess(P, Access, Fn, *R.Context))
          continue;
        if (guardedBefore(P, Use, Fn, *R.Context, /*Strict=*/true))
          continue;
        if (reassignedBefore(P, Use, Fn, *R.Context))
          continue;
        diag(Access->getBeginLoc(),
             "Parameter %0 is %1 without first being checked (e.g. with FW_ASSERT or a condition).")
            << P->getName() << (Pointer ? "dereferenced" : "used as an array index or divisor");
      }
    }
  }

private:
  static const Expr *accessOf(const Expr *E, const ParmVarDecl *P) {
    const Expr *Inner = E->IgnoreParenCasts();
    return accessedDecl(Inner) == P ? Inner : nullptr;
  }
  // An assignment or ++/-- of the parameter that dominates the use ends CodeQL's uncheckedFlow.
  static bool reassignedBefore(const ParmVarDecl *P, const Stmt *Use, const FunctionDecl *Fn, ASTContext &Ctx) {
    llvm::SmallVector<const Stmt *, 4> Defs;
    collectDefs(Fn->getBody(), P, Defs);
    return definedOnEveryPath(Defs, Use, Fn, Ctx);
  }
  static void collectDefs(const Stmt *S, const ParmVarDecl *P, llvm::SmallVectorImpl<const Stmt *> &Out) {
    if (!S || isa<LambdaExpr>(S))
      return;
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && B->isAssignmentOp() && accessedDecl(B->getLHS()->IgnoreParenImpCasts()) == P)
      Out.push_back(B);
    if (const auto *U = dyn_cast<UnaryOperator>(S); U && U->isIncrementDecrementOp() && accessedDecl(U->getSubExpr()->IgnoreParenImpCasts()) == P)
      Out.push_back(U);
    for (const Stmt *C : S->children())
      collectDefs(C, P, Out);
  }
  static void unsafeUses(const Stmt *S, const ParmVarDecl *P, bool Pointer,
                         llvm::SmallVectorImpl<std::pair<const Expr *, const Stmt *>> &Out) {
    if (!S || isa<LambdaExpr>(S))
      return;
    if (Pointer) {
      if (const auto *U = dyn_cast<UnaryOperator>(S); U && U->getOpcode() == UO_Deref) {
        if (const Expr *A = accessOf(U->getSubExpr(), P))
          Out.push_back({A, U});
      } else if (const auto *AE = dyn_cast<ArraySubscriptExpr>(S)) {
        if (const Expr *A = accessOf(AE->getBase(), P))
          Out.push_back({A, AE});
      } else if (const auto *ME = dyn_cast<MemberExpr>(S); ME && ME->isArrow()) {
        if (const Expr *A = accessOf(ME->getBase(), P))
          Out.push_back({A, ME});
      } else if (const auto *B = dyn_cast<BinaryOperator>(S);
                 B && (B->getOpcode() == BO_Add || B->getOpcode() == BO_Sub) &&
                 (B->getType()->isPointerType() || B->getLHS()->getType()->isPointerType())) {
        // p + n, p - n and the pointer difference p - q are all pointer arithmetic on p.
        if (const Expr *A = accessOf(B->getLHS(), P))
          Out.push_back({A, B});
        if (const Expr *A = accessOf(B->getRHS(), P))
          Out.push_back({A, B});
      }
    } else {
      if (const auto *AE = dyn_cast<ArraySubscriptExpr>(S)) {
        if (const Expr *A = accessOf(AE->getIdx(), P))
          Out.push_back({A, AE});
      } else if (const auto *B = dyn_cast<BinaryOperator>(S);
                 B && (B->getOpcode() == BO_Div || B->getOpcode() == BO_Rem)) {
        if (const Expr *A = accessOf(B->getRHS(), P))
          Out.push_back({A, B});
      }
    }
    for (const Stmt *C : S->children())
      unsafeUses(C, P, Pointer, Out);
  }
};

// cpp/fprime/checking-return-values
class CheckingReturnValuesCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(callExpr(callee(functionDecl(unless(returns(voidType()))).bind("callee")),
                           hasAncestor(functionDecl().bind("fn")))
                      .bind("call"),
                  this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Call = R.Nodes.getNodeAs<CallExpr>("call");
    const auto *Callee = R.Nodes.getNodeAs<FunctionDecl>("callee");
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    if (Call->isInstantiationDependent() || Callee->getType()->isDependentType() || Callee->getReturnType()->isVoidType())
      return;
    if (whitelisted(Callee))
      return;
    const Stmt *Parent = parentStmt(Call, *R.Context);
    std::string Name = Callee->getNameAsString();
    if (inVoidContext(Call, Parent, *R.Context)) {
      diag(Call->getBeginLoc(), "The return value of non-void function %0 is not checked.") << Name;
      return;
    }
    const VarDecl *Stored = storedInto(Call, Parent);
    if (Stored && !isa<ParmVarDecl>(Stored) && !Stored->getType()->isReferenceType() && !Stored->isConstexpr() &&
        !usedBeforeRedefinition(Stored, Parent, Fn, *R.Context))
      diag(Call->getBeginLoc(), "%0's return value is stored but not checked.") << Name;
  }

private:
  static bool whitelisted(const FunctionDecl *F) {
    if (F->getDeclName().isIdentifier())
      return identName(F).startswith("__builtin_");
    if (F->isOverloadedOperator()) {
      switch (F->getOverloadedOperator()) {
      case OO_Equal: case OO_PlusEqual: case OO_MinusEqual: case OO_StarEqual: case OO_SlashEqual:
      case OO_PercentEqual: case OO_AmpEqual: case OO_PipeEqual: case OO_CaretEqual: case OO_LessLessEqual:
      case OO_GreaterGreaterEqual: case OO_PlusPlus: case OO_MinusMinus:
        return true;
      default:
        return false;
      }
    }
    return false;
  }
  static const Stmt *parentStmt(const Stmt *S, ASTContext &Ctx) {
    const Stmt *Cur = S;
    while (true) {
      const auto &Parents = Ctx.getParents(*Cur);
      if (Parents.empty())
        return nullptr;
      const Stmt *P = Parents[0].get<Stmt>();
      if (!P)
        return nullptr;
      if (isa<ExprWithCleanups>(P) || isa<ConstantExpr>(P) || isa<MaterializeTemporaryExpr>(P) ||
          isa<CXXBindTemporaryExpr>(P)) {
        Cur = P;
        continue;
      }
      return P;
    }
  }
  static bool inVoidContext(const CallExpr *Call, const Stmt *Parent, ASTContext &Ctx) {
    if (!Parent)
      return false;
    if (isa<CompoundStmt>(Parent) || isa<CaseStmt>(Parent) || isa<DefaultStmt>(Parent) || isa<LabelStmt>(Parent))
      return true;
    if (const auto *For = dyn_cast<ForStmt>(Parent))
      return For->getInit() == Call || For->getInc() == Call || containsDirect(For->getInit(), Call) ||
             containsDirect(For->getInc(), Call);
    if (const auto *If = dyn_cast<IfStmt>(Parent))
      return If->getThen() == Call || If->getElse() == Call;
    if (const auto *W = dyn_cast<WhileStmt>(Parent))
      return W->getBody() == Call;
    if (const auto *D = dyn_cast<DoStmt>(Parent))
      return D->getBody() == Call;
    if (const auto *B = dyn_cast<BinaryOperator>(Parent))
      return B->getOpcode() == BO_Comma && B->getLHS() == Call;
    return false;
  }
  static bool containsDirect(const Stmt *S, const Stmt *Target) {
    if (!S)
      return false;
    if (const auto *E = dyn_cast<Expr>(S))
      return E->IgnoreParenImpCasts() == Target;
    return false;
  }
  static const VarDecl *storedInto(const CallExpr *Call, const Stmt *Parent) {
    if (!Parent)
      return nullptr;
    if (const auto *B = dyn_cast<BinaryOperator>(Parent); B && B->getOpcode() == BO_Assign) {
      if (B->getRHS()->IgnoreParenImpCasts() == Call)
        if (const auto *DRE = dyn_cast<DeclRefExpr>(B->getLHS()->IgnoreParenImpCasts()))
          if (const auto *VD = dyn_cast<VarDecl>(DRE->getDecl()); VD && VD->isLocalVarDeclOrParm())
            return VD;
      return nullptr;
    }
    if (const auto *DS = dyn_cast<DeclStmt>(Parent))
      for (const Decl *D : DS->decls())
        if (const auto *VD = dyn_cast<VarDecl>(D); VD && VD->getInit() && VD->getInit()->IgnoreParenImpCasts() == Call &&
                                                   VD->isLocalVarDecl())
          return VD;
    // Initialisers are wrapped in implicit casts: look through them.
    return nullptr;
  }
  static bool usedBeforeRedefinition(const VarDecl *V, const Stmt *Def, const FunctionDecl *Fn, ASTContext &Ctx) {
    CFG::BuildOptions BuildOpts;
    BuildOpts.setAllAlwaysAdd();
    std::unique_ptr<CFG> G = CFG::buildCFG(Fn, Fn->getBody(), &Ctx, BuildOpts);
    if (!G)
      return true;
    unsigned DefIndex = 0;
    const CFGBlock *DefBlock = blockOfOrParent(*G, Def, Ctx, &DefIndex);
    if (!DefBlock)
      return true;
    std::set<const CFGBlock *> Visited;
    llvm::SmallVector<std::pair<const CFGBlock *, unsigned>, 16> Work;
    Work.push_back({DefBlock, DefIndex + 1});
    while (!Work.empty()) {
      auto [B, From] = Work.pop_back_val();
      bool Redefined = false;
      for (unsigned I = From; I < B->size() && !Redefined; ++I) {
        auto CS = (*B)[I].getAs<CFGStmt>();
        if (!CS)
          continue;
        const auto *DRE = dyn_cast<DeclRefExpr>(CS->getStmt());
        if (!DRE || DRE->getDecl() != V)
          continue;
        const auto &Parents = Ctx.getParents(*DRE);
        const auto *PB = Parents.empty() ? nullptr : Parents[0].get<BinaryOperator>();
        if (PB && PB->getOpcode() == BO_Assign && PB->getLHS() == DRE)
          Redefined = true; // overwritten without being read
        else
          return true;
      }
      if (Redefined)
        continue;
      for (const CFGBlock *Succ : B->succs())
        if (Succ && Visited.insert(Succ).second)
          Work.push_back({Succ, 0});
    }
    return false;
  }
  static bool readLater(const VarDecl *V, const Stmt *Def, const Stmt *Body, const SourceManager &SM) {
    llvm::SmallVector<const DeclRefExpr *, 8> Refs;
    collect<DeclRefExpr>(Body, Refs);
    SourceLocation DefLoc = SM.getExpansionLoc(Def->getBeginLoc());
    for (const DeclRefExpr *Ref : Refs)
      if (Ref->getDecl() == V && SM.isBeforeInTranslationUnit(DefLoc, SM.getExpansionLoc(Ref->getBeginLoc())))
        return true;
    return false;
  }
};

// cpp/fprime/loop-bounds
class LoopBoundsCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(stmt(anyOf(forStmt(), whileStmt(), doStmt())).bind("loop"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Loop = R.Nodes.getNodeAs<Stmt>("loop");
    const Expr *Cond = nullptr;
    const Stmt *Body = nullptr;
    const Expr *Inc = nullptr;
    if (const auto *F = dyn_cast<ForStmt>(Loop)) {
      Cond = F->getCond();
      Body = F->getBody();
      Inc = F->getInc();
    } else if (const auto *W = dyn_cast<WhileStmt>(Loop)) {
      Cond = W->getCond();
      Body = W->getBody();
    } else if (const auto *D = dyn_cast<DoStmt>(Loop)) {
      Cond = D->getCond();
      Body = D->getBody();
    }
    if (markedNonTerminating(Loop, *R.SourceManager, R.Context->getLangOpts()))
      return;
    if (Cond && (Cond->isInstantiationDependent() || isConstantValue(Cond, *R.Context)))
      return;
    if (const auto *F = dyn_cast<ForStmt>(Loop); F && iteratorWalk(F))
      return;
    const FunctionDecl *Fn = enclosingFunction(Loop, *R.Context);
    const Scope Where{Loop, Fn ? Fn->getBody() : nullptr, R.Context};
    llvm::SmallVector<const BinaryOperator *, 4> Rels;
    collect<BinaryOperator>(Cond, Rels);
    bool AnyBound = false;
    llvm::SmallVector<std::pair<const ValueDecl *, bool>, 4> Counters; // (var, upper?)
    for (const BinaryOperator *Rel : Rels) {
      if (!Rel->isRelationalOp())
        continue;
      bool LessOnLeft = Rel->getOpcode() == BO_LT || Rel->getOpcode() == BO_LE;
      const Expr *Lesser = (LessOnLeft ? Rel->getLHS() : Rel->getRHS())->IgnoreParenImpCasts();
      const Expr *Greater = (LessOnLeft ? Rel->getRHS() : Rel->getLHS())->IgnoreParenImpCasts();
      bool OrEqual = Rel->getOpcode() == BO_LE || Rel->getOpcode() == BO_GE;
      if (const ValueDecl *V = accessedDecl(Lesser); V && validBound(Greater, Where) && reaches(V, Greater, OrEqual, Loop, *R.Context)) {
        AnyBound = true;
        Counters.push_back({V, true});
      }
      if (const ValueDecl *V = accessedDecl(Greater); V && validBound(Lesser, Where) && descends(V, Lesser, OrEqual, Loop, *R.Context)) {
        AnyBound = true;
        Counters.push_back({V, false});
      }
    }
    if (!AnyBound) {
      diag(Loop->getBeginLoc(), "This loop does not have a fixed bound.");
      return;
    }
    if (jumpsPastCondition(Loop)) {
      diag(Loop->getBeginLoc(), "This loop holds a label, a goto or a case of an enclosing switch, so a pass can start or "
                                "repeat without its condition: its bound is not shown to hold.");
      return;
    }
    bool Safe = false;
    llvm::SmallVector<std::pair<const ValueDecl *, bool>, 4> Unsafe;
    llvm::SmallVector<const ValueDecl *, 4> Changed, Uppers;
    for (auto [V, Upper] : Counters) {
      if (Upper)
        Uppers.push_back(V);
      if (!alwaysStepped(V, Upper, Body, Inc, *R.Context))
        Unsafe.push_back({V, Upper});
      else if (!onlySteppedIn(V, Upper, Where))
        Changed.push_back(V);
      else
        Safe = true;
    }
    if (Safe)
      return;
    for (const ValueDecl *V : Changed) {
      // Nothing that names the counter changes it: it is only within reach of a call.
      if (!onlySteppedIn(V, llvm::is_contained(Uppers, V), Where, true))
        diag(Loop->getBeginLoc(), "The loop counter %0 is changed in the loop other than by its step.") << V->getName();
      else if (isa<FieldDecl>(V))
        diag(Loop->getBeginLoc(), "The loop counter %0 may be changed: `this` escapes to a call.") << V->getName();
      else
        diag(Loop->getBeginLoc(), "The loop counter %0 may be changed: it is a global and the loop makes a call.") << V->getName();
    }
    if (!Changed.empty())
      return; // the other candidates are the operands of the bound, not counters
    for (auto [V, Upper] : Unsafe)
      diag(Loop->getBeginLoc(), "The loop counter %0 is not always %1 in the loop body.")
          << V->getName() << (Upper ? "incremented" : "decremented");
  }

private:
  static bool markedNonTerminating(const Stmt *Loop, const SourceManager &SM, const LangOptions &LO) {
    SourceLocation Begin = SM.getExpansionLoc(Loop->getBeginLoc());
    FileID FID = SM.getFileID(Begin);
    unsigned Line = SM.getSpellingLineNumber(Begin);
    if (Line < 2)
      return false;
    SourceLocation From = SM.translateLineCol(FID, Line > 3 ? Line - 3 : 1, 1);
    if (From.isInvalid())
      return false;
    StringRef Text = Lexer::getSourceText(CharSourceRange::getCharRange(From, Begin), SM, LO);
    // CodeQL's getCommentedElement(): the comment must be the last thing before the loop.
    size_t Pos = Text.rfind("@non-terminating@");
    if (Pos == StringRef::npos)
      return false;
    StringRef Tail = Text.substr(Pos);
    size_t End = Tail.find("*/");
    if (End != StringRef::npos)
      Tail = Tail.substr(End + 2);
    else
      Tail = Tail.substr(Tail.find('\n') == StringRef::npos ? Tail.size() : Tail.find('\n'));
    return Tail.trim().empty();
  }
  // ---- iterator walks: `for (it = c.begin(); it != c.end(); ++it)` ----
  // The walk visits each element of `c` once, so it is bounded by the container, provided the
  // body leaves both the iterator and the container alone.
  static const Expr *strip(const Expr *E) {
    while (E) {
      const Expr *N = E->IgnoreParenImpCasts()->IgnoreImplicit();
      if (const auto *C = dyn_cast<CXXConstructExpr>(N); C && C->getNumArgs() == 1 && C->getConstructor()->isCopyOrMoveConstructor())
        N = C->getArg(0);
      if (N == E)
        break;
      E = N;
    }
    return E;
  }
  // The container a `begin()`/`end()` call is made on: a local, a parameter, or a member of `this`.
  static const ValueDecl *containerOf(const Expr *E, std::initializer_list<StringRef> Names) {
    const auto *Call = dyn_cast_or_null<CXXMemberCallExpr>(strip(E));
    if (!Call || !Call->getMethodDecl() || !Call->getMethodDecl()->getIdentifier() || Call->getNumArgs() != 0 ||
        !llvm::is_contained(Names, Call->getMethodDecl()->getName()))
      return nullptr;
    return container(Call->getImplicitObjectArgument());
  }
  static const ValueDecl *container(const Expr *E) {
    E = E ? E->IgnoreParenImpCasts() : nullptr;
    if (const auto *DRE = dyn_cast_or_null<DeclRefExpr>(E))
      return isa<VarDecl>(DRE->getDecl()) ? DRE->getDecl() : nullptr;
    if (const auto *ME = dyn_cast_or_null<MemberExpr>(E))
      return isa<FieldDecl>(ME->getMemberDecl()) && isa<CXXThisExpr>(ME->getBase()->IgnoreParenImpCasts()) ? ME->getMemberDecl() : nullptr;
    return nullptr;
  }
  // One of the F Prime fixed-capacity containers (`Fw/DataStructures`): its capacity is fixed
  // when it is built, so a walk over it is bounded.  Any other type with `begin()`/`end()`
  // (`std::vector`, a project's own class, another class in `Fw`) can hold any number of elements.
  static bool fixedCapacity(QualType T) {
    const CXXRecordDecl *RD = T.getNonReferenceType()->getAsCXXRecordDecl();
    if (!RD || !RD->getIdentifier())
      return false;
    const auto *NS = dyn_cast<NamespaceDecl>(RD->getDeclContext()); // directly in `::Fw`
    if (!NS || !NS->getIdentifier() || NS->getName() != "Fw" || !NS->getParent()->getRedeclContext()->isTranslationUnit())
      return false;
    static const char *const Known[] = {"ArrayMap",        "ArraySet",        "ExternalArrayMap",        "ExternalArraySet",
                                        "RedBlackTreeMap", "RedBlackTreeSet", "ExternalRedBlackTreeMap", "ExternalRedBlackTreeSet",
                                        "MapBase",         "SetBase"};
    return llvm::is_contained(Known, RD->getName());
  }
  static bool refersTo(const Expr *E, const ValueDecl *V) {
    const auto *DRE = dyn_cast_or_null<DeclRefExpr>(strip(E));
    return DRE && DRE->getDecl() == V;
  }
  static bool iteratorWalk(const ForStmt *F) {
    if (!F->getInit() || !F->getCond() || !F->getInc() || !F->getBody())
      return false;
    // init: `T it = c.begin()` or `it = c.begin()`
    const ValueDecl *It = nullptr;
    const ValueDecl *C = nullptr;
    const Stmt *Init = F->getInit();
    if (const auto *E = dyn_cast<Expr>(Init))
      Init = E->IgnoreParenImpCasts()->IgnoreImplicit();
    if (const auto *DS = dyn_cast<DeclStmt>(Init)) {
      const auto *V = DS->isSingleDecl() ? dyn_cast<VarDecl>(DS->getSingleDecl()) : nullptr;
      if (!V || !V->getInit() || V->getType()->isReferenceType())
        return false;
      It = V;
      C = containerOf(V->getInit(), {"begin", "cbegin"});
    } else if (const auto *B = dyn_cast<BinaryOperator>(Init); B && B->getOpcode() == BO_Assign) {
      It = dyn_cast_or_null<VarDecl>(accessedDecl(B->getLHS()->IgnoreParenImpCasts()));
      C = containerOf(B->getRHS(), {"begin", "cbegin"});
    } else if (const auto *O = dyn_cast<CXXOperatorCallExpr>(Init); O && O->getOperator() == OO_Equal && O->getNumArgs() == 2) {
      It = dyn_cast_or_null<VarDecl>(accessedDecl(O->getArg(0)->IgnoreParenImpCasts()));
      C = containerOf(O->getArg(1), {"begin", "cbegin"});
    }
    const auto *ItVar = dyn_cast_or_null<VarDecl>(It);
    if (!ItVar || !C || !ItVar->hasLocalStorage() || !fixedCapacity(C->getType()))
      return false;
    // condition: `it != c.end()` on the same container
    const Expr *L = nullptr, *Rhs = nullptr;
    const Expr *Cond = F->getCond()->IgnoreParenImpCasts()->IgnoreImplicit();
    if (const auto *B = dyn_cast<BinaryOperator>(Cond); B && B->getOpcode() == BO_NE) {
      L = B->getLHS();
      Rhs = B->getRHS();
    } else if (const auto *O = dyn_cast<CXXOperatorCallExpr>(Cond); O && O->getOperator() == OO_ExclaimEqual && O->getNumArgs() == 2) {
      L = O->getArg(0);
      Rhs = O->getArg(1);
    } else {
      return false;
    }
    if (!(refersTo(L, It) && containerOf(Rhs, {"end", "cend"}) == C) && !(refersTo(Rhs, It) && containerOf(L, {"end", "cend"}) == C))
      return false;
    // increment: `++it` or `it++`
    const Expr *Inc = F->getInc()->IgnoreParenImpCasts()->IgnoreImplicit();
    if (const auto *U = dyn_cast<UnaryOperator>(Inc)) {
      if (!U->isIncrementOp() || !refersTo(U->getSubExpr(), It))
        return false;
    } else if (const auto *O = dyn_cast<CXXOperatorCallExpr>(Inc)) {
      if (O->getOperator() != OO_PlusPlus || !refersTo(O->getArg(0), It))
        return false;
    } else {
      return false;
    }
    Walk W;
    W.It = It;
    W.C = C;
    W.Held = canon(C->getType().getNonReferenceType()->getAsCXXRecordDecl());
    W.Iter = canon(ItVar->getType()->getAsCXXRecordDecl());
    if (!W.Held)
      return false;
    if (const auto *Spec = dyn_cast<ClassTemplateSpecializationDecl>(W.Held))
      for (const TemplateArgument &A : Spec->getTemplateArgs().asArray())
        if (A.getKind() == TemplateArgument::Type)
          if (const CXXRecordDecl *RD = canon(A.getAsType()->getAsCXXRecordDecl()))
            W.Elems.insert(RD);
    if (W.Iter)
      for (const CXXMethodDecl *M : W.Iter->methods())
        if (M->getOverloadedOperator() == OO_Star || M->getOverloadedOperator() == OO_Arrow) {
          QualType T = M->getReturnType();
          if (T->isReferenceType() || T->isPointerType())
            T = T->getPointeeType();
          if (const CXXRecordDecl *RD = canon(T->getAsCXXRecordDecl()); RD && !W.Elems.count(RD))
            W.Entry.insert(RD);
        }
    return clean(F->getBody(), W, Component, 0);
  }
  // ---- what the body of a walk may hold ----
  // The body is accepted only if every statement in it is of a kind listed here and is shown
  // unable to change the container; anything else refuses the walk.  The container is taken
  // to be reachable by any pointer, reference or callee, whatever its storage.
  struct Walk {
    const ValueDecl *It = nullptr;
    const ValueDecl *C = nullptr;
    const CXXRecordDecl *Held = nullptr;                // the container's class
    const CXXRecordDecl *Iter = nullptr;                // the iterator's class
    llvm::SmallPtrSet<const CXXRecordDecl *, 4> Entry;  // what `*it` / `it->` give, if not an element
    llvm::SmallPtrSet<const CXXRecordDecl *, 4> Elems;  // the container's element, key and value classes
    llvm::SmallSet<std::pair<const FunctionDecl *, unsigned>, 8> Seen;
  };
  // What a function body's `this` is: the object the walk runs in, an object the body may write
  // (its writes stay inside an object shown not to be the container), or neither.
  enum Self { Component, Own, Other };
  static const CXXRecordDecl *canon(const CXXRecordDecl *RD) {
    return RD && RD->hasDefinition() ? RD->getDefinition()->getCanonicalDecl() : nullptr;
  }
  static bool related(const CXXRecordDecl *A, const CXXRecordDecl *B) {
    A = canon(A);
    B = canon(B);
    return A && B && (A == B || A->isDerivedFrom(B) || B->isDerivedFrom(A));
  }
  // A class of the container library whose const member functions are trusted unseen: the
  // container (and its bases), its iterator, and the entry the iterator gives.
  static bool library(const CXXRecordDecl *P, const Walk &W) {
    P = canon(P);
    if (!P || W.Elems.count(P))
      return false;
    if (related(P, W.Held) || P == W.Iter)
      return true;
    for (const CXXRecordDecl *E : W.Entry)
      if (E == P || E->isDerivedFrom(P))
        return true;
    return false;
  }
  // An object of type T holds nothing through which code could reach another object: no
  // pointer, reference, member pointer or function pointer, no `mutable` member, in itself, its
  // bases or its member objects.  A member that is the container is allowed only where the
  // caller says so (a const function cannot change it).
  static bool sealed(QualType T, const Walk &W, bool MayHold, unsigned Depth = 0) {
    T = T.getCanonicalType();
    while (const auto *A = dyn_cast<ArrayType>(T.getTypePtr()))
      T = A->getElementType().getCanonicalType();
    if (T->isDependentType())
      return false;
    if (T->isArithmeticType() || T->isEnumeralType())
      return true;
    const CXXRecordDecl *RD = canon(T->getAsCXXRecordDecl());
    if (!RD || Depth > 8 || RD->isUnion() || RD->isLambda())
      return false;
    if (related(RD, W.Held))
      return MayHold;
    for (const CXXBaseSpecifier &B : RD->bases())
      if (!sealed(B.getType(), W, MayHold, Depth + 1))
        return false;
    for (const FieldDecl *F : RD->fields())
      if (F->isMutable() || !sealed(F->getType(), W, MayHold, Depth + 1))
        return false;
    return true;
  }
  // A type whose implicit special member functions run no code this check has not read: an
  // arithmetic or enumeration type, or a class with no user-declared constructor, destructor or
  // assignment and no default member initializer, made only of such types.
  static bool plainType(QualType T, unsigned Depth = 0) {
    T = T.getCanonicalType();
    while (const auto *A = dyn_cast<ArrayType>(T.getTypePtr()))
      T = A->getElementType().getCanonicalType();
    if (T->isArithmeticType() || T->isEnumeralType())
      return true;
    const CXXRecordDecl *RD = T->getAsCXXRecordDecl();
    RD = RD ? RD->getDefinition() : nullptr;
    if (!RD || Depth > 8 || RD->isUnion() || RD->isLambda() || RD->isPolymorphic() || RD->hasUserDeclaredConstructor() ||
        RD->hasUserDeclaredDestructor() || RD->hasUserDeclaredCopyAssignment() || RD->hasUserDeclaredMoveAssignment() ||
        RD->hasInClassInitializer())
      return false;
    return memberwise(RD, Depth);
  }
  static bool memberwise(const CXXRecordDecl *RD, unsigned Depth = 0) {
    for (const CXXBaseSpecifier &B : RD->bases())
      if (!plainType(B.getType(), Depth + 1))
        return false;
    for (const FieldDecl *F : RD->fields())
      if (!plainType(F->getType(), Depth + 1))
        return false;
    return true;
  }
  // A special member function (constructor, destructor, assignment) the body may run: trivial,
  // implicit over plain members, or written out in this translation unit and itself accepted.
  static bool special(const CXXMethodDecl *M, Walk &W, unsigned Depth) {
    if (!M || M->isDeleted() || M->isVirtual())
      return false;
    if (M->isTrivial())
      return true;
    if (M->isImplicit() || M->isDefaulted())
      return !M->getParent()->hasInClassInitializer() && !M->getParent()->isPolymorphic() && memberwise(M->getParent());
    return followed(M, W, Own, Depth);
  }
  // Destroying an object of type T runs only code the body may run.
  static bool destroyed(QualType T, Walk &W, unsigned Depth) {
    T = T.getNonReferenceType().getCanonicalType();
    while (const auto *A = dyn_cast<ArrayType>(T.getTypePtr()))
      T = A->getElementType().getCanonicalType();
    const CXXRecordDecl *RD = T->getAsCXXRecordDecl();
    RD = RD ? RD->getDefinition() : nullptr;
    if (!RD)
      return !T->isRecordType() && !T->isDependentType();
    if (RD->hasTrivialDestructor())
      return true;
    if (const CXXDestructorDecl *D = RD->getDestructor(); D && !D->isImplicit() && !D->isDefaulted())
      return special(D, W, Depth) && memberwise(RD);
    return !RD->isPolymorphic() && memberwise(RD);
  }
  // No parameter gives the callee something to write through.
  static bool takesNothingToWrite(const FunctionDecl *F) {
    if (F->isVariadic())
      return false;
    for (const ParmVarDecl *P : F->parameters()) {
      QualType T = P->getType();
      if (T->isDependentType() || T->isMemberPointerType() || T->isFunctionPointerType())
        return false;
      if ((T->isReferenceType() || T->isPointerType()) && !T->getPointeeType().isConstQualified() && !T->isRValueReferenceType())
        return false;
      if ((T->isReferenceType() || T->isPointerType()) && (T->getPointeeType()->isPointerType() || T->getPointeeType()->isFunctionType()))
        return false;
    }
    return true;
  }
  // Storage the body may write: a local object named directly (not a reference), an element of a
  // local array, a member of such an object; a scalar member of `this`; anything in `this` when
  // the body's object is one it may write.
  static bool ownStorage(const Expr *E, const Walk &W, Self Me) {
    E = E->IgnoreParens();
    if (const auto *DRE = dyn_cast<DeclRefExpr>(E)) {
      const auto *V = dyn_cast<VarDecl>(DRE->getDecl());
      return V && V->hasLocalStorage() && !V->getType()->isReferenceType() && V != W.It && V != W.C;
    }
    if (const auto *ME = dyn_cast<MemberExpr>(E)) {
      const auto *F = dyn_cast<FieldDecl>(ME->getMemberDecl());
      if (!F || F == W.C || F->getType()->isReferenceType() || related(F->getType()->getAsCXXRecordDecl(), W.Held))
        return false;
      const Expr *Base = ME->getBase()->IgnoreParenImpCasts();
      if (isa<CXXThisExpr>(Base))
        return Me == Own || (Me == Component && (F->getType()->isArithmeticType() || F->getType()->isEnumeralType()));
      return !ME->isArrow() && ownStorage(ME->getBase(), W, Me);
    }
    if (const auto *AS = dyn_cast<ArraySubscriptExpr>(E)) {
      const Expr *Base = AS->getBase()->IgnoreParenImpCasts();
      return Base->getType()->isArrayType() && ownStorage(Base, W, Me);
    }
    return false;
  }
  static bool followed(const FunctionDecl *F, Walk &W, Self Me, unsigned Depth) {
    const FunctionDecl *Def = nullptr;
    if (Depth > 4 || !F->hasBody(Def) || Def->isDependentContext())
      return false;
    if (!W.Seen.insert({Def, static_cast<unsigned>(Me)}).second)
      return true;
    if (const auto *Ctor = dyn_cast<CXXConstructorDecl>(Def))
      for (const CXXCtorInitializer *I : Ctor->inits())
        if (!clean(I->getInit(), W, Own, Depth + 1))
          return false;
    return clean(Def->getBody(), W, Me, Depth + 1);
  }
  // A call that cannot change the container:
  //  - a const member function of the container library (see library);
  //  - a function whose body is visible and is itself accepted: a free or static function, a
  //    non-virtual const member function, a non-virtual member function of the walk's own object;
  //  - a non-virtual const member function with no visible body, of a sealed class;
  //  - a non-virtual member function called on storage the body may write, or on an object
  //    of the container's element class, when that class is sealed and does not hold the container.
  // No callee may be given something to write through, and none may be virtual, a builtin, or
  // reached through a pointer to function.
  static bool harmlessCall(const CallExpr *Call, Walk &W, Self Me, unsigned Depth) {
    if (Call->isTypeDependent() || Call->isValueDependent())
      return false;
    const FunctionDecl *F = Call->getDirectCallee();
    if (!F || F->getBuiltinID() != 0 || !takesNothingToWrite(F))
      return false;
    const auto *M = dyn_cast<CXXMethodDecl>(F);
    if (!M || M->isStatic())
      return followed(F, W, Other, Depth);
    const Expr *Obj = nullptr;
    if (const auto *MC = dyn_cast<CXXMemberCallExpr>(Call))
      Obj = MC->getImplicitObjectArgument();
    else if (isa<CXXOperatorCallExpr>(Call) && Call->getNumArgs() > 0)
      Obj = Call->getArg(0);
    if (!Obj)
      return false;
    if (M->isConst() && library(M->getParent(), W))
      return true;
    if (M->isVirtual())
      return false;
    Obj = Obj->IgnoreParenImpCasts();
    const bool OnThis = isa<CXXThisExpr>(Obj);
    const bool Visible = M->hasBody() && !(M->isImplicit() || M->isDefaulted());
    if (M->isConst()) // one with no body here may write the container through a global
      return Visible && followed(M, W, OnThis ? (Me == Own ? Other : Me) : Other, Depth);
    if (OnThis && Me == Component)
      return Visible && followed(M, W, Component, Depth);
    QualType T = OnThis ? QualType(M->getParent()->getTypeForDecl(), 0) : Obj->getType();
    if (OnThis ? Me != Own : !(ownStorage(Obj, W, Me) || W.Elems.count(canon(T->getAsCXXRecordDecl()))))
      return false;
    if (!T->getAsCXXRecordDecl() || !sealed(T, W, false))
      return false;
    if (M->isImplicit() || M->isDefaulted())
      return special(M, W, Depth);
    return Visible && followed(M, W, Own, Depth);
  }
  // Nothing in S can change the iterator or the container.  S is accepted only if it is one of
  // the statements and expressions listed here; the iterator is only dereferenced, the container
  // is only the object of the library's const calls, `this` is not handed out, every write is to
  // storage the body may write (see ownStorage) and every call is harmless (see harmlessCall).
  static bool clean(const Stmt *S, Walk &W, Self Me, unsigned Depth) {
    if (!S)
      return true;
    const auto Rest = [&](const Stmt *Parent, const Stmt *Skip = nullptr, const Stmt *Skip2 = nullptr) {
      for (const Stmt *Child : Parent->children())
        if (Child != Skip && Child != Skip2 && !clean(Child, W, Me, Depth))
          return false;
      return true;
    };
    if (const auto *DS = dyn_cast<DeclStmt>(S)) {
      for (const Decl *D : DS->decls()) {
        const auto *V = dyn_cast<VarDecl>(D);
        if (!V || !V->hasLocalStorage() || isa<DecompositionDecl>(V) || !destroyed(V->getType(), W, Depth))
          return false;
      }
      return Rest(S);
    }
    if (isa<CompoundStmt>(S) || isa<IfStmt>(S) || isa<ForStmt>(S) || isa<WhileStmt>(S) || isa<DoStmt>(S) || isa<ReturnStmt>(S) ||
        isa<BreakStmt>(S) || isa<ContinueStmt>(S) || isa<NullStmt>(S) || isa<SwitchStmt>(S) || isa<SwitchCase>(S))
      return Rest(S);
    const auto *E = dyn_cast<Expr>(S);
    if (!E || E->isTypeDependent() || E->isValueDependent())
      return false;
    if (isa<IntegerLiteral>(E) || isa<FloatingLiteral>(E) || isa<CharacterLiteral>(E) || isa<StringLiteral>(E) ||
        isa<CXXBoolLiteralExpr>(E) || isa<CXXNullPtrLiteralExpr>(E) || isa<UnaryExprOrTypeTraitExpr>(E) ||
        isa<ImplicitValueInitExpr>(E) || isa<CXXScalarValueInitExpr>(E))
      return true;
    if (const auto *DRE = dyn_cast<DeclRefExpr>(E)) {
      const ValueDecl *D = DRE->getDecl();
      return D != W.It && D != W.C && (isa<VarDecl>(D) || isa<EnumConstantDecl>(D)) && !isa<DecompositionDecl>(D);
    }
    if (const auto *Call = dyn_cast<CallExpr>(E)) {
      if (!harmlessCall(Call, W, Me, Depth))
        return false;
      const Expr *Obj = nullptr;
      if (const auto *MC = dyn_cast<CXXMemberCallExpr>(Call))
        Obj = MC->getImplicitObjectArgument();
      else if (const auto *O = dyn_cast<CXXOperatorCallExpr>(Call); O && isa<CXXMethodDecl>(O->getDirectCallee()) && O->getNumArgs() > 0)
        Obj = O->getArg(0);
      // the object of an accepted call: `this`, the iterator (`*it`, `it->`) and the container
      // (`c.size()`) are not read further
      const auto *M = dyn_cast<CXXMethodDecl>(Call->getDirectCallee());
      const Stmt *Skip = nullptr;
      if (Obj && M && (isa<CXXThisExpr>(Obj->IgnoreParenImpCasts()) ||
                       (M->isConst() && library(M->getParent(), W) && (refersTo(Obj, W.It) || container(Obj) == W.C))))
        Skip = Obj;
      if (isa<CXXMemberCallExpr>(Call)) {
        // the callee is a MemberExpr holding the object
        if (!Skip && !clean(Obj, W, Me, Depth))
          return false;
        return Rest(Call, Call->getCallee());
      }
      return Rest(Call, Call->getCallee(), Skip);
    }
    if (const auto *Ctor = dyn_cast<CXXConstructExpr>(E))
      return takesNothingToWrite(Ctor->getConstructor()) && sealed(Ctor->getType(), W, true) &&
             special(Ctor->getConstructor(), W, Depth) && destroyed(Ctor->getType(), W, Depth) && Rest(E);
    if (const auto *DI = dyn_cast<CXXDefaultInitExpr>(E))
      return clean(DI->getExpr(), W, Me, Depth);
    if (const auto *DA = dyn_cast<CXXDefaultArgExpr>(E))
      return clean(DA->getExpr(), W, Me, Depth);
    if (isa<CXXBindTemporaryExpr>(E) || isa<InitListExpr>(E) || isa<MaterializeTemporaryExpr>(E))
      return destroyed(E->getType(), W, Depth) && Rest(E);
    if (const auto *U = dyn_cast<UnaryOperator>(E)) {
      if (W.It && U->getOpcode() == UO_Deref && refersTo(U->getSubExpr(), W.It))
        return true;
      if (U->isIncrementDecrementOp() && !ownStorage(U->getSubExpr(), W, Me))
        return false;
      return Rest(E);
    }
    if (const auto *B = dyn_cast<BinaryOperator>(E)) {
      if (B->isPtrMemOp() || (B->isAssignmentOp() && !ownStorage(B->getLHS(), W, Me)))
        return false;
      return Rest(E);
    }
    if (const auto *ME = dyn_cast<MemberExpr>(E)) {
      if (W.It && ME->isArrow() && refersTo(ME->getBase(), W.It))
        return isa<FieldDecl>(ME->getMemberDecl());
      if (ME->getMemberDecl() == W.C || !isa<FieldDecl>(ME->getMemberDecl()))
        return false;
      if (isa<CXXThisExpr>(ME->getBase()->IgnoreParenImpCasts()))
        return true; // `this->m_x`: `this` is not handed out
      return Rest(E);
    }
    if (const auto *Cast = dyn_cast<CastExpr>(E)) {
      if (isa<CXXReinterpretCastExpr>(E) || isa<CXXConstCastExpr>(E) || isa<CXXDynamicCastExpr>(E) || Cast->getCastKind() == CK_BitCast ||
          Cast->getCastKind() == CK_IntegralToPointer || Cast->getCastKind() == CK_UserDefinedConversion)
        return Cast->getCastKind() == CK_UserDefinedConversion && Rest(E);
      return Rest(E);
    }
    if (isa<ParenExpr>(E) || isa<ConditionalOperator>(E) || isa<ArraySubscriptExpr>(E) || isa<MaterializeTemporaryExpr>(E) ||
        isa<ExprWithCleanups>(E) || isa<CXXBindTemporaryExpr>(E) || isa<CXXDefaultArgExpr>(E) || isa<CXXDefaultInitExpr>(E) ||
        isa<InitListExpr>(E) || isa<ConstantExpr>(E) || isa<SubstNonTypeTemplateParmExpr>(E))
      return Rest(E);
    return false; // `this` handed out, a lambda, new/delete, goto, a label, try/throw, anything else
  }

  // ---- constant-capped bounds ----
  static bool sameOperand(const Expr *A, const Expr *B, ASTContext &Ctx) {
    A = A->IgnoreParenImpCasts();
    B = B->IgnoreParenImpCasts();
    Expr::EvalResult RA, RB;
    if (!A->isValueDependent() && !B->isValueDependent() && A->EvaluateAsInt(RA, Ctx) && B->EvaluateAsInt(RB, Ctx))
      return llvm::APSInt::isSameValue(RA.Val.getInt(), RB.Val.getInt());
    const ValueDecl *VA = accessedDecl(A);
    return VA && VA == accessedDecl(B);
  }
  // ---- what a loop does to a variable ----
  struct Scope {
    const Stmt *Loop;
    const Stmt *Function; // body of the enclosing function, or null
    ASTContext *Ctx;
  };
  enum Use { Read, Write, Escape };
  // How the reference `Ref` to a variable is used, from the expression around it.  Anything
  // that is not plainly a read or a direct write lets the variable be changed out of sight:
  // its address taken, bound to a reference, handed to a call.
  static Use useOf(const Expr *Ref, const Stmt *&Writer, ASTContext &Ctx) {
    DynTypedNode Cur = DynTypedNode::create(*Ref);
    while (true) {
      const auto &Parents = Ctx.getParents(Cur);
      if (Parents.empty())
        return Escape;
      const Stmt *P = Parents[0].get<Stmt>();
      if (!P)
        return Escape; // initialiser of a declaration: a reference bound to the variable
      // `c ? v : w` with both arms variables is itself the variable: its use decides.
      if (isa<ParenExpr>(P) || isa<ConditionalOperator>(P)) {
        Cur = Parents[0];
        continue;
      }
      const Stmt *Child = Cur.get<Stmt>();
      if (const auto *IC = dyn_cast<ImplicitCastExpr>(P)) {
        if (IC->getCastKind() == CK_LValueToRValue)
          return Read;
        if (IC->getCastKind() == CK_NoOp && IC->getType().isConstQualified())
          return Read; // bound to a `const T&`: nothing can be written through it
        return Escape;
      }
      if (const auto *CE = dyn_cast<ExplicitCastExpr>(P))
        return CE->getCastKind() == CK_ToVoid || CE->getCastKind() == CK_LValueToRValue ? Read : Escape;
      if (isa<UnaryExprOrTypeTraitExpr>(P))
        return Read;
      if (const auto *U = dyn_cast<UnaryOperator>(P)) {
        Writer = U;
        return U->isIncrementDecrementOp() ? Write : Escape;
      }
      if (const auto *B = dyn_cast<BinaryOperator>(P)) {
        Writer = B;
        return B->isAssignmentOp() && B->getLHS() == Child ? Write : Escape;
      }
      if (const auto *E = dyn_cast<Expr>(P); E && (E->isTypeDependent() || E->isValueDependent()))
        return Read; // uninstantiated template: the use cannot be told
      return Escape;
    }
  }
  // V is only read in S; with Step, steps of the counter in its direction are allowed too.
  // With Named, only uses that name V count: what could reach it unseen (a call on `this`,
  // `this` handed out, any call for a global) is left out.
  static bool untouchedIn(const Stmt *S, const ValueDecl *V, const bool *Upper, bool WritesAllowed, ASTContext &Ctx, bool Named = false) {
    if (!S)
      return true;
    if (const auto *E = dyn_cast<Expr>(S); E && accessedDecl(E) == V) {
      // A member of some other object (`s.n`): that object can be changed as a whole.
      if (const auto *ME = dyn_cast<MemberExpr>(E); ME && !isa<CXXThisExpr>(ME->getBase()->IgnoreParenImpCasts()))
        return false;
      const Stmt *Writer = nullptr;
      Use U = useOf(E, Writer, Ctx);
      if (U == Escape)
        return false;
      if (U == Write && !WritesAllowed && !(Upper && isStep(Writer, V, *Upper, Ctx)))
        return false;
      return true;
    }
    if (Named) {
    } else if (isa<FieldDecl>(V)) {
      // The object holding the member is reached through `this`: a non-const member function
      // called on it, or `this` handed out, can change the member.
      if (const auto *Call = dyn_cast<CXXMemberCallExpr>(S);
          Call && Call->getMethodDecl() && !Call->getMethodDecl()->isConst() && Call->getImplicitObjectArgument() &&
          isa<CXXThisExpr>(Call->getImplicitObjectArgument()->IgnoreParenImpCasts()))
        return false;
      if (const auto *This = dyn_cast<CXXThisExpr>(S)) {
        const auto &Parents = Ctx.getParents(*This);
        const Stmt *P = Parents.empty() ? nullptr : Parents[0].get<Stmt>();
        while (P && (isa<ParenExpr>(P) || isa<ImplicitCastExpr>(P))) {
          const auto &Up = Ctx.getParents(*P);
          P = Up.empty() ? nullptr : Up[0].get<Stmt>();
        }
        if (!P || !(isa<MemberExpr>(P) || isa<CXXMemberCallExpr>(P)))
          return false;
      }
    } else if (const auto *Var = dyn_cast<VarDecl>(V); (!Var || !Var->hasLocalStorage()) && isa<CallExpr>(S)) {
      return false; // a global: any call can change it
    }
    for (const Stmt *C : S->children())
      if (!untouchedIn(C, V, Upper, WritesAllowed, Ctx, Named))
        return false;
    return true;
  }
  // Nothing in the function lets V be changed out of sight (address taken, reference bound).
  static bool neverEscapes(const ValueDecl *V, const Scope &W, bool Named = false) {
    return !W.Function || untouchedIn(W.Function, V, nullptr, true, *W.Ctx, Named);
  }
  // Nothing in the loop changes V, by any means.
  static bool unchangedIn(const ValueDecl *V, const Scope &W) {
    return neverEscapes(V, W) && untouchedIn(W.Loop, V, nullptr, false, *W.Ctx);
  }
  // The loop changes the counter V only by its one step: the for-increment when that steps it,
  // else the unconditional top-level body statement `alwaysStepped` found.  Any other write,
  // a second step in the body included (`i += 2` can skip the bound or wrap), is a change.
  // The for-init is the counter's start, not a change.
  static bool onlySteppedIn(const ValueDecl *V, bool Upper, const Scope &W, bool Named = false) {
    if (!neverEscapes(V, W, Named))
      return false;
    ASTContext &Ctx = *W.Ctx;
    const Stmt *Init = nullptr, *Body = nullptr;
    const Expr *Inc = nullptr;
    if (const auto *F = dyn_cast<ForStmt>(W.Loop)) {
      Init = F->getInit();
      Inc = F->getInc();
      Body = F->getBody();
    } else if (const auto *Wh = dyn_cast<WhileStmt>(W.Loop)) {
      Body = Wh->getBody();
    } else if (const auto *D = dyn_cast<DoStmt>(W.Loop)) {
      Body = D->getBody();
    }
    const Stmt *Holder = nullptr;
    if (Inc && (isStep(Inc->IgnoreParenImpCasts(), V, Upper, Ctx) || stepInCommaList(Inc, V, Upper, Ctx))) {
      Holder = Inc;
    } else if (const auto *CS = dyn_cast_or_null<CompoundStmt>(Body)) {
      for (const Stmt *S : CS->body())
        if (isa<Expr>(S) && containsStep(S, V, Upper, Ctx)) {
          Holder = S;
          break;
        }
    } else if (Body && isa<Expr>(Body) && containsStep(Body, V, Upper, Ctx)) {
      Holder = Body;
    }
    if (!Holder || countSteps(Holder, V, Upper, Ctx) != 1)
      return false;
    return onlyHolderSteps(W.Loop, Init, Body, Holder, V, Upper, Ctx, Named);
  }
  static bool onlyHolderSteps(const Stmt *S, const Stmt *Init, const Stmt *Body, const Stmt *Holder, const ValueDecl *V, bool Upper,
                              ASTContext &Ctx, bool Named) {
    for (const Stmt *C : S->children()) {
      if (!C || C == Init)
        continue;
      if (C == Holder) {
        if (!untouchedIn(C, V, &Upper, false, Ctx, Named))
          return false;
      } else if (C == Body && isa<CompoundStmt>(C)) {
        if (!onlyHolderSteps(C, Init, Body, Holder, V, Upper, Ctx, Named))
          return false;
      } else if (!untouchedIn(C, V, nullptr, false, Ctx, Named)) {
        return false;
      }
    }
    return true;
  }
  static unsigned countSteps(const Stmt *S, const ValueDecl *V, bool Upper, ASTContext &Ctx) {
    if (!S || isa<LambdaExpr>(S))
      return 0;
    unsigned N = isStep(S, V, Upper, Ctx) ? 1 : 0;
    for (const Stmt *C : S->children())
      N += countSteps(C, V, Upper, Ctx);
    return N;
  }
  // A value that cannot change while the loop runs: a constant, or a variable the loop leaves alone.
  static bool stable(const Expr *E, const Scope &W) {
    E = E->IgnoreParenImpCasts();
    if (isConstantValue(E, *W.Ctx))
      return true;
    const ValueDecl *V = accessedDecl(E);
    if (const auto *ME = dyn_cast<MemberExpr>(E); ME && !isa<CXXThisExpr>(ME->getBase()->IgnoreParenImpCasts()))
      return false;
    return V && (V->getType().isConstQualified() || unchangedIn(V, W));
  }
  // The constant K really caps a value of type T: it leaves out part of T's range.
  // (`n % 0xFFFFFFFFU` and `n & ~0U` on a U32 cap nothing.)
  static bool caps(const llvm::APSInt &K, QualType T, ASTContext &Ctx) {
    return !K.isNegative() && K.getActiveBits() < Ctx.getIntWidth(T);
  }
  // A run-time value held under a compile-time constant: the lesser of a stable value and a
  // constant (`FW_MIN(n, MAX)`, `(n < MAX) ? n : MAX`, `std::min(n, MAX)`), a remainder
  // (`n % MAX`) or a mask (`n & MASK`) by a constant.
  static bool constantCapped(const Expr *E, const Scope &W) {
    ASTContext &Ctx = *W.Ctx;
    E = E->IgnoreParenImpCasts();
    if (const auto *CO = dyn_cast<ConditionalOperator>(E)) {
      const auto *Rel = dyn_cast<BinaryOperator>(CO->getCond()->IgnoreParenImpCasts());
      if (!Rel || !Rel->isRelationalOp())
        return false;
      bool Less = Rel->getOpcode() == BO_LT || Rel->getOpcode() == BO_LE;
      const Expr *Lesser = Less ? Rel->getLHS() : Rel->getRHS();
      const Expr *Greater = Less ? Rel->getRHS() : Rel->getLHS();
      const Expr *T = CO->getTrueExpr(), *F = CO->getFalseExpr();
      if (!sameOperand(T, Lesser, Ctx) || !sameOperand(F, Greater, Ctx))
        return false;
      return (isConstantValue(T->IgnoreParenImpCasts(), Ctx) && stable(F, W)) ||
             (isConstantValue(F->IgnoreParenImpCasts(), Ctx) && stable(T, W));
    }
    if (const auto *B = dyn_cast<BinaryOperator>(E)) {
      Expr::EvalResult K;
      const auto Capped = [&](const Expr *Constant, const Expr *Value) {
        return !Constant->isValueDependent() && Constant->EvaluateAsInt(K, Ctx) && K.Val.getInt() > 0 &&
               caps(K.Val.getInt(), Value->getType(), Ctx) && stable(Value, W);
      };
      if (B->getOpcode() == BO_Rem && B->getLHS()->getType()->isUnsignedIntegerType())
        return Capped(B->getRHS(), B->getLHS());
      if (B->getOpcode() == BO_And)
        return Capped(B->getRHS(), B->getLHS()) || Capped(B->getLHS(), B->getRHS());
      return false;
    }
    if (const auto *Call = dyn_cast<CallExpr>(E)) {
      const FunctionDecl *Callee = Call->getDirectCallee();
      if (!Callee || !Callee->isInStdNamespace() || !Callee->getIdentifier() || Callee->getName() != "min" || Call->getNumArgs() != 2)
        return false;
      const Expr *A = Call->getArg(0)->IgnoreParenImpCasts()->IgnoreImplicit(), *B = Call->getArg(1)->IgnoreParenImpCasts()->IgnoreImplicit();
      return (isConstantValue(A, Ctx) && stable(B, W)) || (isConstantValue(B, Ctx) && stable(A, W));
    }
    return false;
  }

  // The largest value the bound E can take, when a constant gives one: the constant itself,
  // `K - 1` for `n % K`, `K` for `n & K` and for the lesser of `n` and `K`.
  static bool most(const Expr *E, ASTContext &Ctx, llvm::APSInt &Out) {
    E = E->IgnoreParenImpCasts();
    Expr::EvalResult K;
    const auto Constant = [&](const Expr *C) {
      if (C->isValueDependent() || !C->getType()->isIntegralOrEnumerationType() || !C->EvaluateAsInt(K, Ctx))
        return false;
      Out = K.Val.getInt();
      return true;
    };
    if (Constant(E))
      return true;
    if (const auto *CO = dyn_cast<ConditionalOperator>(E))
      return Constant(CO->getTrueExpr()) || Constant(CO->getFalseExpr());
    if (const auto *B = dyn_cast<BinaryOperator>(E)) {
      if (B->getOpcode() == BO_Rem && Constant(B->getRHS())) {
        --Out;
        return true;
      }
      return B->getOpcode() == BO_And && (Constant(B->getRHS()) || Constant(B->getLHS()));
    }
    if (const auto *Call = dyn_cast<CallExpr>(E); Call && Call->getNumArgs() == 2)
      return Constant(Call->getArg(0)->IgnoreImplicit()) || Constant(Call->getArg(1)->IgnoreImplicit());
    return false;
  }
  // The largest constant step of V written in the loop (`i++` is 1, `i += 2` is 2), in the
  // direction asked for.
  static void widestStep(const Stmt *S, const ValueDecl *V, bool Upper, ASTContext &Ctx, llvm::APInt &Step) {
    if (!S)
      return;
    const auto Take = [&](const Expr *K) {
      Expr::EvalResult Res;
      if (K && !K->isValueDependent() && K->EvaluateAsInt(Res, Ctx) && !Res.Val.getInt().isNegative()) {
        llvm::APInt Wide = Res.Val.getInt().zext(128);
        if (Wide.ugt(Step))
          Step = Wide;
      }
    };
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && accessedDecl(B->getLHS()->IgnoreParenImpCasts()) == V) {
      if (B->getOpcode() == (Upper ? BO_AddAssign : BO_SubAssign))
        Take(B->getRHS());
      const auto *Inner = dyn_cast<BinaryOperator>(B->getRHS()->IgnoreParenImpCasts());
      if (B->getOpcode() == BO_Assign && Inner && Inner->getOpcode() == (Upper ? BO_Add : BO_Sub)) {
        Take(Inner->getRHS()->IgnoreParenImpCasts());
        Take(Inner->getLHS()->IgnoreParenImpCasts());
      }
    }
    for (const Stmt *C : S->children())
      widestStep(C, V, Upper, Ctx, Step);
  }
  static bool wrappingCounter(QualType T) { return T->isIntegerType() && !T->isEnumeralType() && !T->isBooleanType(); }
  // The integer counter V, counting up by its step, gets past the bound without wrapping: the
  // largest value a constant lets the bound take, plus the step, is one V's type holds.
  // `U8 i; i < p % 1000` never ends (i wraps at 255); nor does `U8 i; i < p % 256; i += 2`
  // (254 + 2 wraps to 0 under a bound of 255).
  static bool reaches(const ValueDecl *V, const Expr *Bound, bool OrEqual, const Stmt *Loop, ASTContext &Ctx) {
    llvm::APSInt Most;
    QualType T = V->getType().getNonReferenceType();
    if (!wrappingCounter(T) || !most(Bound, Ctx, Most))
      return true;
    if (Most.isNegative())
      return true;
    llvm::APInt Step(128, 1);
    widestStep(Loop, V, true, Ctx, Step);
    const llvm::APInt Top = llvm::APSInt::getMaxValue(Ctx.getIntWidth(T), T->isUnsignedIntegerType()).zext(128);
    // The last value under `i < K` is K - 1, so the step must land at or under the top from
    // there: K - 1 + step <= top.  Under `i <= K` it is K: K + step <= top.
    llvm::APInt Last = Most.zext(128) + Step;
    if (!OrEqual)
      Last -= 1;
    return Last.ule(Top);
  }
  // The unsigned counter V, counting down by its step, gets under the bound without wrapping
  // past zero: `i > L` needs L + 1 >= step, `i >= L` needs L >= step, for the least value L
  // the bound is proven to take.  `for (U32 i = 20; i >= p % 10; i--)` never ends when the
  // bound is 0.  Only a constant has a proven least value; anything else may be 0.
  static bool descends(const ValueDecl *V, const Expr *Bound, bool OrEqual, const Stmt *Loop, ASTContext &Ctx) {
    QualType T = V->getType().getNonReferenceType();
    if (!wrappingCounter(T) || !T->isUnsignedIntegerType())
      return true;
    llvm::APInt Step(128, 1);
    widestStep(Loop, V, false, Ctx, Step);
    llvm::APInt Least(128, 0);
    Expr::EvalResult K;
    Bound = Bound->IgnoreParenImpCasts();
    if (!Bound->isValueDependent() && Bound->getType()->isIntegralOrEnumerationType() && Bound->EvaluateAsInt(K, Ctx)) {
      if (K.Val.getInt().isNegative())
        return false;
      Least = K.Val.getInt().zext(128);
    }
    return (OrEqual ? Least : Least + 1).uge(Step);
  }

  // Constant, const variable, variable the loop leaves alone, or a constant-capped value.
  static bool validBound(const Expr *E, const Scope &W) {
    if (isa<CharacterLiteral>(E))
      return false;
    if (isConstantValue(E, *W.Ctx))
      return true;
    if (constantCapped(E, W))
      return true;
    const ValueDecl *V = accessedDecl(E);
    if (!V)
      return false;
    if (V->getType().isConstQualified())
      return true;
    return !writtenIn(W.Loop, V);
  }
  static bool writtenIn(const Stmt *S, const ValueDecl *V) {
    if (!S)
      return false;
    if (const auto *B = dyn_cast<BinaryOperator>(S); B && B->isAssignmentOp() && accessedDecl(B->getLHS()->IgnoreParenImpCasts()) == V)
      return true;
    if (const auto *U = dyn_cast<UnaryOperator>(S); U && U->isIncrementDecrementOp() && accessedDecl(U->getSubExpr()->IgnoreParenImpCasts()) == V)
      return true;
    for (const Stmt *C : S->children())
      if (writtenIn(C, V))
        return true;
    return false;
  }
  // A positive constant under half the counter's range: `i += 0xFFFFFFFFU` on a U32 wraps and
  // steps the counter back.
  static bool forwardStep(const Expr::EvalResult &Res, const ValueDecl *V, ASTContext &Ctx) {
    const llvm::APSInt &Step = Res.Val.getInt();
    return Step > 0 && V->getType()->isIntegerType() && Step.getActiveBits() < Ctx.getIntWidth(V->getType());
  }
  static bool isStep(const Stmt *S, const ValueDecl *V, bool Upper, ASTContext &Ctx) {
    if (!S)
      return false;
    if (const auto *U = dyn_cast<UnaryOperator>(S))
      return (Upper ? U->isIncrementOp() : U->isDecrementOp()) && accessedDecl(U->getSubExpr()->IgnoreParenImpCasts()) == V;
    if (const auto *B = dyn_cast<BinaryOperator>(S)) {
      if (accessedDecl(B->getLHS()->IgnoreParenImpCasts()) != V)
        return false;
      Expr::EvalResult Res;
      if (B->getOpcode() == (Upper ? BO_AddAssign : BO_SubAssign))
        return B->getRHS()->EvaluateAsInt(Res, Ctx) && forwardStep(Res, V, Ctx);
      if (B->getOpcode() == BO_Assign) {
        const auto *Inner = dyn_cast<BinaryOperator>(B->getRHS()->IgnoreParenImpCasts());
        if (!Inner || Inner->getOpcode() != (Upper ? BO_Add : BO_Sub))
          return false;
        const Expr *L = Inner->getLHS()->IgnoreParenImpCasts(), *Rr = Inner->getRHS()->IgnoreParenImpCasts();
        if (Upper)
          return (accessedDecl(L) == V && Rr->EvaluateAsInt(Res, Ctx) && forwardStep(Res, V, Ctx)) ||
                 (accessedDecl(Rr) == V && L->EvaluateAsInt(Res, Ctx) && forwardStep(Res, V, Ctx));
        return accessedDecl(L) == V && Rr->EvaluateAsInt(Res, Ctx) && forwardStep(Res, V, Ctx);
      }
    }
    return false;
  }
  static bool hasContinue(const Stmt *S) {
    if (!S)
      return false;
    if (isa<ContinueStmt>(S))
      return true;
    if (isa<ForStmt>(S) || isa<WhileStmt>(S) || isa<DoStmt>(S) || isa<CXXForRangeStmt>(S))
      return false; // continue inside a nested loop targets that loop
    for (const Stmt *C : S->children())
      if (hasContinue(C))
        return true;
    return false;
  }
  // The counter is stepped on every path around the loop: in the for-increment, or by an
  // unconditional top-level body statement that no `continue` can skip.
  static bool alwaysStepped(const ValueDecl *V, bool Upper, const Stmt *Body, const Expr *Inc, ASTContext &Ctx) {
    if (Inc && (isStep(Inc->IgnoreParenImpCasts(), V, Upper, Ctx) || stepInCommaList(Inc, V, Upper, Ctx)))
      return true;
    llvm::SmallVector<const Stmt *, 16> Stmts;
    if (const auto *CS = dyn_cast_or_null<CompoundStmt>(Body))
      Stmts.append(CS->body_begin(), CS->body_end());
    else if (Body)
      Stmts.push_back(Body);
    for (size_t I = 0; I < Stmts.size(); ++I) {
      const Stmt *S = Stmts[I];
      if (const auto *E = dyn_cast<Expr>(S); E && containsStep(E, V, Upper, Ctx)) {
        for (size_t J = 0; J < I; ++J)
          if (hasContinue(Stmts[J]))
            return false;
        return true;
      }
    }
    return false;
  }
  static bool containsStep(const Stmt *S, const ValueDecl *V, bool Upper, ASTContext &Ctx) {
    if (!S || isa<LambdaExpr>(S))
      return false;
    if (isStep(S, V, Upper, Ctx))
      return true;
    for (const Stmt *C : S->children())
      if (containsStep(C, V, Upper, Ctx))
        return true;
    return false;
  }
  static bool stepInCommaList(const Expr *E, const ValueDecl *V, bool Upper, ASTContext &Ctx) {
    if (const auto *B = dyn_cast<BinaryOperator>(E->IgnoreParenImpCasts()); B && B->getOpcode() == BO_Comma)
      return stepInCommaList(B->getLHS(), V, Upper, Ctx) || stepInCommaList(B->getRHS(), V, Upper, Ctx);
    return isStep(E->IgnoreParenImpCasts(), V, Upper, Ctx);
  }
};

// cpp/fprime/unguarded-unsigned-subtraction
class UnguardedUnsignedSubtractionCheck : public ClangTidyCheck {
public:
  using ClangTidyCheck::ClangTidyCheck;
  void registerMatchers(MatchFinder *F) override {
    F->addMatcher(binaryOperator(hasOperatorName("-"), hasAncestor(functionDecl().bind("fn"))).bind("sub"), this);
  }
  void check(const MatchFinder::MatchResult &R) override {
    const auto *Sub = R.Nodes.getNodeAs<BinaryOperator>("sub");
    const auto *Fn = R.Nodes.getNodeAs<FunctionDecl>("fn");
    if (!Sub->getType()->isUnsignedIntegerType())
      return;
    Expr::EvalResult K;
    if (!Sub->getRHS()->EvaluateAsInt(K, *R.Context))
      return;
    llvm::SmallVector<const CallExpr *, 4> Calls;
    collect<CallExpr>(Sub->getLHS(), Calls);
    const CallExpr *Minuend = nullptr;
    for (const CallExpr *C : Calls)
      if (isSizeAccessor(C)) {
        Minuend = C;
        break;
      }
    if (!Minuend)
      return;
    double KVal = K.Val.getInt().getSExtValue();
    if (hasCheck(Minuend, KVal, Fn, *R.Context))
      return;
    diag(Sub->getBeginLoc(),
         "Unsigned subtraction from %0() with no check that it is at least the subtracted constant; this underflows "
         "instead of going negative when the size is too small.")
        << identName(Minuend->getDirectCallee());
  }

private:
  static bool isSizeAccessor(const CallExpr *C) {
    const FunctionDecl *F = C->getDirectCallee();
    if (!F || !F->getDeclName().isIdentifier())
      return false;
    static const char *Names[] = {"getSize", "getBuffLength", "getDataSize", "getBuffCapacity",
                                  "getDeserializeSizeLeft", "getSerializeSizeLeft"};
    return llvm::is_contained(Names, identName(F));
  }
  static const Decl *receiver(const CallExpr *C) {
    const auto *MC = dyn_cast<CXXMemberCallExpr>(C);
    if (!MC)
      return nullptr;
    const Expr *Obj = MC->getImplicitObjectArgument()->IgnoreParenImpCasts();
    if (isa<CXXThisExpr>(Obj))
      return MC->getMethodDecl()->getParent();
    return accessedDecl(Obj);
  }
  static bool sameReceiver(const CallExpr *A, const CallExpr *B) {
    const Decl *RA = receiver(A), *RB = receiver(B);
    if (RA && RB)
      return RA == RB;
    return !RA && !RB;
  }
  static bool readsSameSize(const Expr *Read, const CallExpr *Minuend) {
    const CallExpr *Acc = dyn_cast<CallExpr>(Read);
    if (!Acc)
      if (const auto *DRE = dyn_cast<DeclRefExpr>(Read))
        if (const auto *VD = dyn_cast<VarDecl>(DRE->getDecl()); VD && VD->isLocalVarDecl() && VD->getInit())
          Acc = dyn_cast<CallExpr>(VD->getInit()->IgnoreParenImpCasts());
    if (!Acc || !isSizeAccessor(Acc))
      return false;
    return identName(Acc->getDirectCallee()) == identName(Minuend->getDirectCallee()) && !identName(Acc->getDirectCallee()).empty() && sameReceiver(Acc, Minuend);
  }
  static bool hasCheck(const CallExpr *Minuend, double K, const FunctionDecl *Fn, ASTContext &Ctx) {
    llvm::SmallVector<const BinaryOperator *, 16> Ops;
    collect<BinaryOperator>(Fn->getBody(), Ops);
    for (const BinaryOperator *Rel : Ops) {
      if (!Rel->isRelationalOp())
        continue;
      for (int Side = 0; Side < 2; ++Side) {
        const Expr *SizeSide = Side ? Rel->getRHS() : Rel->getLHS();
        const Expr *Bound = Side ? Rel->getLHS() : Rel->getRHS();
        llvm::SmallVector<const Expr *, 8> Reads;
        collect<Expr>(SizeSide, Reads);
        bool ReadsSize = llvm::any_of(Reads, [&](const Expr *E) { return readsSameSize(E, Minuend); });
        if (!ReadsSize)
          continue;
        Expr::EvalResult BV;
        if (!Bound->EvaluateAsInt(BV, Ctx) || BV.Val.getInt().getSExtValue() >= K - 1.0)
          return true;
      }
    }
    return false;
  }
};

void registerGuardChecks(ClangTidyCheckFactories &F) {
  F.registerCheck<DivisionGuardCheck>("fprime-division-guard");
  F.registerCheck<FloatDivisionGuardCheck>("fprime-float-division-guard");
  F.registerCheck<UncheckedArrayIndexCheck>("fprime-unchecked-array-index");
  F.registerCheck<SignedOverflowCheck>("fprime-signed-overflow");
  F.registerCheck<CheckingParameterValuesCheck>("fprime-checking-parameter-values");
  F.registerCheck<CheckingReturnValuesCheck>("fprime-checking-return-values");
  F.registerCheck<LoopBoundsCheck>("fprime-loop-bounds");
  F.registerCheck<UnguardedUnsignedSubtractionCheck>("fprime-unguarded-unsigned-subtraction");
}

} // namespace fprime
} // namespace tidy
} // namespace clang
