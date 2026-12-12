// Helpers shared by the fprime-* checks.
#include "FprimeChecks.h"

#include "clang/AST/ParentMapContext.h"
#include "clang/AST/RecursiveASTVisitor.h"
#include "clang/Analysis/Analyses/Dominators.h"
#include "clang/Analysis/CFG.h"
#include "llvm/ADT/DenseMap.h"
#include "llvm/ADT/SmallVector.h"

#include <regex>

namespace clang {
namespace tidy {
namespace fprime {

bool isIsrName(llvm::StringRef Name) {
  static const std::regex Pattern("(^|.*_)isr(_.*|$)|.*interrupt_?handler.*|(^|.*_)irq(_.*|$)");
  return std::regex_match(Name.lower(), Pattern);
}

bool isIsrFunction(const FunctionDecl *F) {
  if (!F)
    return false;
  if (F->getDeclName().isIdentifier() && isIsrName(F->getName()))
    return true;
  for (const Attr *A : F->attrs()) {
    if (llvm::StringRef(A->getSpelling()) == "interrupt")
      return true;
  }
  // Sema drops the attribute on targets where it is ill-formed (x86 without a pointer
  // parameter); CodeQL still records it, so fall back to the declaration's spelling.
  const SourceManager &SM = F->getASTContext().getSourceManager();
  SourceLocation End = F->hasBody() ? F->getBody()->getBeginLoc() : F->getEndLoc();
  if (F->getBeginLoc().isValid() && End.isValid() && SM.isWrittenInSameFile(F->getBeginLoc(), End)) {
    llvm::StringRef Text = Lexer::getSourceText(CharSourceRange::getCharRange(F->getBeginLoc(), End), SM,
                                                F->getASTContext().getLangOpts());
    static const std::regex Attr("__attribute__\\s*\\(\\(\\s*(__)?interrupt(__)?\\b|\\[\\[\\s*(gnu::)?interrupt\\b");
    if (std::regex_search(Text.begin(), Text.end(), Attr))
      return true;
  }
  return false;
}

bool inTestPath(llvm::StringRef Path) { return Path.contains("/test/") || Path.contains("/ut/"); }

const Expr *assertedCondition(const Expr *MacroExpr) {
  const Expr *E = MacroExpr ? MacroExpr->IgnoreParenImpCasts() : nullptr;
  if (const auto *Cond = dyn_cast_or_null<ConditionalOperator>(E))
    return Cond->getCond()->IgnoreParenImpCasts();
  return nullptr;
}

std::string sourceText(const Expr *E, const ASTContext &Ctx) {
  if (!E)
    return "";
  CharSourceRange Range = CharSourceRange::getTokenRange(E->getSourceRange());
  return Lexer::getSourceText(Range, Ctx.getSourceManager(), Ctx.getLangOpts()).str();
}

bool fromSource(SourceLocation Loc, const SourceManager &SM) {
  if (Loc.isInvalid())
    return false;
  SourceLocation Spelling = SM.getExpansionLoc(Loc);
  return !SM.isInSystemHeader(Spelling);
}

namespace {

// Collects every access to V that is part of a condition or an asserted expression
// (CodeQL's checkingAccess): the guard node is the access itself.
class GuardCollector : public RecursiveASTVisitor<GuardCollector> {
public:
  explicit GuardCollector(const ValueDecl *V, bool IndexReadsGuard = true) : V(V), IndexReadsGuard(IndexReadsGuard) {}

  llvm::SmallVector<const Expr *, 8> Guards;

  bool VisitIfStmt(IfStmt *S) { return addIfReads(S->getCond()); }
  bool VisitWhileStmt(WhileStmt *S) { return addIfReads(S->getCond()); }
  bool VisitDoStmt(DoStmt *S) { return addIfReads(S->getCond()); }
  bool VisitForStmt(ForStmt *S) { return addIfReads(S->getCond()); }
  bool VisitConditionalOperator(ConditionalOperator *S) {
    return addIfReads(S->getCond());
  }
  bool VisitBinaryOperator(BinaryOperator *B) {
    // Short-circuit operands are conditions of their own.
    if (B->isLogicalOp()) {
      addIfReads(B->getLHS());
      addIfReads(B->getRHS());
    }
    return true;
  }

private:
  bool addIfReads(const Expr *Cond) {
    if (Cond)
      collectReads(Cond);
    return true;
  }
  void collectReads(const Stmt *S) {
    if (const auto *E = dyn_cast<Expr>(S))
      if (accessedDecl(E) == V && !llvm::is_contained(Guards, E))
        Guards.push_back(E);
    // `arr[v]` in a condition tests the element, not `v`: it is a use of the index, not a check of it.
    const auto *AS = dyn_cast<ArraySubscriptExpr>(S);
    const Stmt *Skip = !IndexReadsGuard && AS && accessedDecl(AS->getIdx()->IgnoreParenCasts()) == V ? AS->getIdx() : nullptr;
    for (const Stmt *Child : S->children())
      if (Child && Child != Skip)
        collectReads(Child);
  }
  const ValueDecl *V;
  bool IndexReadsGuard;
};


const CFGBlock *blockOf(const CFG &G, const Stmt *S, unsigned *Index) {
  for (const CFGBlock *B : G) {
    unsigned I = 0;
    for (const CFGElement &E : *B) {
      if (auto CS = E.getAs<CFGStmt>()) {
        if (CS->getStmt() == S) {
          if (Index)
            *Index = I;
          return B;
        }
      }
      ++I;
    }
    if (B->getTerminatorStmt() == S || B->getTerminatorCondition(false) == S) {
      if (Index)
        *Index = B->size();
      return B;
    }
  }
  return nullptr;
}

} // namespace

const CFGBlock *blockOfOrParent(const CFG &G, const Stmt *S, ASTContext &Ctx, unsigned *Index) {
  DynTypedNode Cur = DynTypedNode::create(*S);
  while (true) {
    if (const Stmt *CurStmt = Cur.get<Stmt>())
      if (const CFGBlock *B = blockOf(G, CurStmt, Index))
        return B;
    const auto &Parents = Ctx.getParents(Cur);
    if (Parents.empty())
      return nullptr;
    Cur = Parents[0]; // walks through VarDecl initialisers as well as statements
  }
}

namespace {

} // namespace

const ValueDecl *accessedDecl(const Expr *E) {
  if (!E)
    return nullptr;
  if (const auto *DRE = dyn_cast<DeclRefExpr>(E))
    return DRE->getDecl();
  if (const auto *ME = dyn_cast<MemberExpr>(E))
    return ME->getMemberDecl();
  return nullptr;
}

const FunctionDecl *enclosingFunction(const Stmt *S, ASTContext &Ctx) {
  DynTypedNode Cur = DynTypedNode::create(*S);
  while (true) {
    const auto &Parents = Ctx.getParents(Cur);
    if (Parents.empty())
      return nullptr;
    if (const auto *F = Parents[0].get<FunctionDecl>())
      return F;
    Cur = Parents[0];
  }
}

bool isConstantValue(const Expr *E, ASTContext &Ctx) {
  if (!E || E->isValueDependent())
    return false;
  Expr::EvalResult Result;
  return E->EvaluateAsRValue(Result, Ctx) && (Result.Val.isInt() || Result.Val.isFloat());
}

bool isCheckingAccess(const ValueDecl *V, const Expr *Access, const FunctionDecl *F, ASTContext &Ctx) {
  if (!F || !F->hasBody())
    return false;
  GuardCollector Collector(V);
  Collector.TraverseStmt(F->getBody());
  return llvm::is_contained(Collector.Guards, Access);
}

bool guardedBefore(const ValueDecl *V, const Stmt *Use, const FunctionDecl *F, ASTContext &Ctx, bool Strict, bool IndexReadsGuard,
                   llvm::function_ref<bool(const Expr *)> Accept) {
  if (!V || !Use || !F || !F->hasBody())
    return false;
  GuardCollector Collector(V, IndexReadsGuard);
  Collector.TraverseStmt(F->getBody());
  if (Collector.Guards.empty())
    return false;
  CFG::BuildOptions Options;
  Options.setAllAlwaysAdd();
  std::unique_ptr<CFG> G = CFG::buildCFG(F, F->getBody(), &Ctx, Options);
  if (!G)
    return false;
  unsigned UseIndex = 0;
  const CFGBlock *UseBlock = blockOfOrParent(*G, Use, Ctx, &UseIndex);
  if (!UseBlock)
    return false;
  CFGDominatorTreeImpl<false> Dom;
  Dom.buildDominatorTree(G.get());
  for (const Expr *Guard : Collector.Guards) {
    unsigned GuardIndex = 0;
    const CFGBlock *GuardBlock = blockOfOrParent(*G, Guard, Ctx, &GuardIndex);
    if (!GuardBlock || (Accept && !Accept(Guard)))
      continue;
    if (GuardBlock == UseBlock) {
      if (!Strict || GuardIndex < UseIndex)
        return true;
      continue;
    }
    if (Dom.dominates(GuardBlock, UseBlock))
      return true;
    if (!Strict) {
      // Same CodeQL basic block: a chain of unique-successor/unique-predecessor edges from
      // the use's block reaches the guard's block (e.g. do-while body -> condition).
      const CFGBlock *B = UseBlock;
      while (B->succ_size() == 1 && B != GuardBlock) {
        const CFGBlock *N = *B->succ_begin();
        if (!N || N->pred_size() != 1)
          break;
        B = N;
      }
      if (B == GuardBlock)
        return true;
    }
  }
  return false;
}


bool dominatesUse(const Expr *Guard, const Stmt *Use, const FunctionDecl *F, ASTContext &Ctx) {
  if (!Guard || !Use || !F || !F->hasBody())
    return false;
  CFG::BuildOptions Options;
  Options.setAllAlwaysAdd();
  std::unique_ptr<CFG> G = CFG::buildCFG(F, F->getBody(), &Ctx, Options);
  if (!G)
    return false;
  unsigned UseIndex = 0, GuardIndex = 0;
  const CFGBlock *UseBlock = blockOfOrParent(*G, Use, Ctx, &UseIndex);
  const CFGBlock *GuardBlock = blockOfOrParent(*G, Guard, Ctx, &GuardIndex);
  if (!UseBlock || !GuardBlock)
    return false;
  if (GuardBlock == UseBlock)
    return GuardIndex < UseIndex;
  CFGDominatorTreeImpl<false> Dom;
  Dom.buildDominatorTree(G.get());
  return Dom.dominates(GuardBlock, UseBlock);
}

bool definedOnEveryPath(llvm::ArrayRef<const Stmt *> Defs, const Stmt *Use, const FunctionDecl *F, ASTContext &Ctx) {
  if (Defs.empty() || !F || !F->getBody())
    return false;
  CFG::BuildOptions BuildOpts;
  BuildOpts.setAllAlwaysAdd();
  std::unique_ptr<CFG> G = CFG::buildCFG(F, F->getBody(), &Ctx, BuildOpts);
  if (!G)
    return false;
  unsigned UseIndex = 0;
  const CFGBlock *UseBlock = blockOfOrParent(*G, Use, Ctx, &UseIndex);
  if (!UseBlock)
    return false;
  // First definition in each block, by element index.
  llvm::DenseMap<const CFGBlock *, unsigned> FirstDef;
  for (const Stmt *D : Defs) {
    unsigned Index = 0;
    if (const CFGBlock *B = blockOfOrParent(*G, D, Ctx, &Index)) {
      auto It = FirstDef.find(B);
      if (It == FirstDef.end() || Index < It->second)
        FirstDef[B] = Index;
    }
  }
  // Can the use be reached from the entry without executing a definition first?
  llvm::SmallPtrSet<const CFGBlock *, 32> Visited;
  llvm::SmallVector<const CFGBlock *, 32> Work{&G->getEntry()};
  while (!Work.empty()) {
    const CFGBlock *B = Work.pop_back_val();
    if (!Visited.insert(B).second)
      continue;
    auto Def = FirstDef.find(B);
    if (B == UseBlock && (Def == FirstDef.end() || UseIndex <= Def->second))
      return false;
    if (Def != FirstDef.end())
      continue; // every path through this block is redefined before leaving it
    for (const CFGBlock *Succ : B->succs())
      if (Succ)
        Work.push_back(Succ);
  }
  return true;
}

} // namespace fprime
} // namespace tidy
} // namespace clang
