# lit-agent-studio — Agent Spec (Precursors → Ground Truth → Law Side)

## Context

lit-agent-studio is a workflow studio for litigators. Instead of one long chat, the
work of building a case is broken into small, composable **agent blocks**. Each agent
is a single-purpose worker: it has a fixed task, can call tools (one can search the
web), runs a loop until its task is done, and **cannot spawn sub-agents**. Agents pass
**typed data artifacts** to one another (named in `CAPS` below).

This document specifies the **full pipeline** — precursors, the **ground-truth** stage,
the **law side** (through the second human checkpoint), and the **drafting** block. It is
written for an engineer with **no legal background**; unavoidable legal terms are decoded
per agent.

### Where the precursors sit in the whole pipeline

```
PRECURSORS (this doc)
  Normalizer → Counsel-Query → Annexurization → Graph Builder →
  Party Profile → Relevant-Law Finder → Timeline → Gap & Confidence
        │
        ▼
COUNSEL GATE 1  (human checkpoint: lawyer reviews time/cause/claim views +
                 the narrowed 2-3 laws; prayer + alignment locked in precursor)
        │
        ▼
GROUND TRUTH    contradiction → suppressed-fact → disproving
                (the operative bit: harden the graph into verified ground truth
                 before any law work)
        │
        ▼
LAW SIDE        applicability conditions → critical questions of law →
                precedent find → precedent apply → grounds → arguments
        │
        ▼
COUNSEL GATE 2  (human checkpoint: confirm questions of law, precedents, grounds/args)
        │
        ▼
DRAFTING        Standards Loader → Builder → Expander → Stylus → Audit×3
                → final counsel review
```

### Design rules that hold across every agent

1. **Two-mode reconstruction + confidence propagation.** A fact read directly from a
   document is high-confidence; a fact inferred from conduct/patterns carries a
   confidence flag that travels with it downstream.
2. **Preserve, never resolve.** When two parties describe the same event differently,
   both versions are kept side by side. The precursors do not pick a winner.
3. **No silent inference.** Every field is either backed by evidence or flagged in the
   gap report.
4. **No legal adjudication here.** Which law wins, what is admissible, what to argue —
   all deferred to later stages.
5. **Domain-neutral graph.** The graph schema is an open registry of source-types and
   relation-types. A contract dispute and a property dispute (sale deeds, inheritance,
   land acquisition, grant/SC-ST transfer restrictions) use the same skeleton with more
   node varieties — agents never hardcode a dispute type.

### Data artifacts (the wiring)

| Artifact | Produced by | Consumed by |
|---|---|---|
| `NormalizedDocs` | Normalizer | Annexurization |
| `CounselFacts`, `AlignmentSeed` | Counsel-Query | gap-raisers / Graph Builder |
| `AnnexureSet` (incl. stand-alone items) | Annexurization | Graph Builder, Timeline, Gap & Confidence, draft |
| `DisputeGraph` | Graph Builder | Party Profile, Relevant-Law Finder, Timeline, Gap & Confidence, law+drafting |
| `PartyProfiles` | Party Profile | Relevant-Law Finder, Gap & Confidence, law side |
| `RelevantActs`, `OverrideFlags` | Relevant-Law Finder | Counsel Gate 1, law side |
| `Timeline` | Timeline | Counsel Gate 1, Gap & Confidence, law side |
| `GapReport` | Gap & Confidence | Counsel Gate 1, all later stages, triggers Counsel-Query |
| `ContradictionSet` | Contradiction Finder | Disproving, Applicability Mapper, Arguments Builder |
| `SuppressedFactSet` | Suppressed-Fact Finder | counsel (deploy/hold), Arguments Builder |
| `RebuttalSet` | Disproving | Arguments Builder |
| `ApplicabilityMap` | Applicability Mapper | Critical-QoL Framer, Grounds Builder |
| `QuestionsOfLaw` | Critical-QoL Framer | Precedent Finder, Grounds Builder, Counsel Gate 2 |
| `CandidatePrecedents` | Precedent Finder | Precedent Applier |
| `AppliedPrecedents` | Precedent Applier | Grounds Builder, Arguments Builder, Counsel Gate 2 |
| `Grounds` | Grounds Builder | Arguments Builder, drafting, Counsel Gate 2 |
| `Arguments` | Arguments Builder | drafting, Counsel Gate 2 |
| `StandardsFrame` | Standards Loader | Builder, Expander, Audit-Applicability |
| `NarrativeSpine` | Builder | Expander, Audit |
| `ExpandedDraft` | Expander | Stylus, Audit |
| `StyledDraft` | Stylus | counsel, Audit×3 |
| `ConsistencyReport` / `ProvenanceReport` / `ApplicabilityReport` | Audit×3 | counsel, Expander/Stylus (fixes) |

> **Reuse note:** Counsel-Query stays open the whole run; Normalizer, Annexurization,
> Graph Builder, Timeline, and Gap & Confidence re-run incrementally whenever new
> material arrives.
> **Fact representation** (time / cause / claim views) is **not an agent** — it is UI
> projection over `DisputeGraph` + `Timeline`. The "issue-wise" view is the first move
> of the law side, not a precursor.

---

## 1. Normalizer

- **One-line job:** Turn every uploaded file into clean, machine-readable text with a map of which text came from which page.
- **What goes in:** the raw uploaded files (PDFs, scans, images, emails).
- **What it does:** reads each file page by page; runs OCR (text recognition) on scans and images; cleans the text; records a page map so any sentence can be traced to its source page; tags each file's type and a quality score. Re-runs OCR on low-confidence pages.
- **What comes out:** `NormalizedDocs` — clean text + page map + file-type guess + quality score, per file.
- **Why we need it:** everything downstream reads text, not pixels. Sloppy here = garbage inherited everywhere.
- **Who uses the output:** Annexurization, and indirectly everything after.
- **Where the agent is reused:** re-runs on any newly added file.
- **Tools & loop:** file_read, OCR, language-detect. Loop: per file → per page → extract & clean → retry low-confidence pages → stop when all files done.
- **Legal terms decoded:** none.

## 2. Counsel-Query

- **One-line job:** Ask the lawyer the questions only they can answer, and capture who is on which side of the fight.
- **What goes in:** gaps flagged by other agents; direct chat with the lawyer.
- **What it does:** figures out what's missing or uncertain, asks the lawyer targeted questions, folds answers back. Up front it specifically captures **party alignment** — who is adverse to whom, who's a co-party, whose interests clash.
- **What comes out:** `CounselFacts` (answers folded in) + `AlignmentSeed` (who-vs-whom map).
- **Why we need it:** documents never tell the whole story; the lawyer holds context no file has. The system can't reason about contradictions until it knows who's against whom.
- **Who uses the output:** `AlignmentSeed` → Graph Builder; `CounselFacts` → any agent that hit a gap.
- **Where the agent is reused:** stays open the entire run — any agent can trigger it to fill a gap.
- **Tools & loop:** read-gaps, ask-counsel, write-to-case. Loop: while open high-value gaps & lawyer responding → ask most valuable question → ingest answer → stop when no high-value gaps remain or lawyer defers.
- **Legal terms decoded:** *counsel* = the lawyer using the system; *party* = a person/company in the dispute; *adverse* = on the opposing side.

## 3. Annexurization

- **One-line job:** Split the big pile of documents into individual labeled documents, tag what each one is, and mark the ones that carry legal weight on their own.
- **What goes in:** `NormalizedDocs` from Normalizer.
- **What it does:** reads the whole file-base in an overlapping sliding-window pass (so a document isn't cut in half at a page boundary), detects document boundaries, labels each (Document A, B, C…), classifies each (invoice / deed / court order / email…), and flags stand-alone legal items plus their status.
- **What comes out:** `AnnexureSet` — labeled, classified document units, with the stand-alone-items list folded in.
- **Why we need it:** nothing downstream can reason over a 3,000-page blob; agents need addressable, typed units to point at. Some documents also matter on their own and would get lost in the pile.
- **Who uses the output:** Graph Builder, Timeline, Gap & Confidence, and the final draft (citations point back to these labels).
- **Where the agent is reused:** re-runs incrementally when Counsel-Query or new uploads add documents.
- **Tools & loop:** doc_read, classify. Loop: slide window across file-base → detect boundary → emit labeled+classified unit → mark stand-alone items → repeat until corpus consumed.
- **Legal terms decoded:** *annexure* = a labeled document attached to a court filing; *stand-alone legal item* = something like a guarantee or title deed whose legal effect doesn't depend on the rest; *deed* = a formal signed document transferring rights (e.g., a property sale).

## 4. Graph Builder

- **One-line job:** Read every document and build one connected map of who owes what to whom, what happened, and what each fact is based on.
- **What goes in:** `AnnexureSet` + `AlignmentSeed`.
- **What it does:** slides a window across all documents and extracts structured pieces — the people/companies, their rights/duties/liabilities, the events, and the source documents behind each. Stitches them into a single graph: removes duplicates, recognizes when two documents mention the same person or event (coreference), and **keeps competing versions side by side**. Tags cause→effect links and which claim each fact supports; colors the map by the alignment seed so the lawyer can see what's affected by whom. Every node records its source document and a confidence score.
- **What comes out:** `DisputeGraph` — nodes (parties, rights/duties/liabilities, events, source documents) + edges (incl. cause→effect and claim links), competing versions preserved, confidence on each.
- **Why we need it:** this is the ground truth. Every later decision reads from this map. The time/cause/claim views the lawyer sees are lenses on this one graph.
- **Who uses the output:** Party Profile, Relevant-Law Finder, Timeline, Gap & Confidence, and the entire law + drafting stages.
- **Where the agent is reused:** re-runs/extends when new documents arrive.
- **Tools & loop:** doc_read, graph read/write, similarity-match. Loop: window → extract pieces (with source + confidence + cause/claim tags) → merge into graph (dedup, link same entities, keep competing versions, apply alignment color) → repeat merge passes until no new merges.
- **Legal terms decoded:** *right/duty/liability* = who is entitled to something, who must do something, who's exposed if something goes wrong; *competing characterization* = two sides describing the same event differently (e.g., "advance payment" vs "part payment") — both kept.

## 5. Party Profile

- **One-line job:** Build a profile of each person/company — what kind of legal entity they are, their official status, and whether the signer could actually bind them.
- **What goes in:** `DisputeGraph` + `CounselFacts` + the documents.
- **What it does:** for each party, determines its type (individual, company, partnership, government body, etc.), any official registration status that changes the rules, and whether the signer had authority to commit them. Flags missing authority evidence.
- **What comes out:** `PartyProfiles` — type, status, signing authority, special status, per party.
- **Why we need it:** *who* a party is changes which laws apply and what's required to enforce against them. A contract signed without authority can be worthless, and that ripples through everything.
- **Who uses the output:** Relevant-Law Finder (party type drives which laws apply), Gap & Confidence, and the law/argument stages.
- **Where the agent is reused:** updates when new party info arrives.
- **Tools & loop:** graph_read, doc_read. (No websearch.) Loop: per party → gather type/status/authority → flag gaps → next → stop when all profiled.
- **Legal terms decoded:** *legal capacity* = what kind of entity someone is in law (person vs company vs government), which changes the rules they fall under; *signatory authority* = whether the signer was allowed to commit the organization; *special statutory status* = an official registration (e.g., small-business or land-grant status) that switches on extra legal protections.

## 6. Relevant-Law Finder

- **One-line job:** Figure out which laws actually govern this dispute and narrow it to the 2-3 that matter most.
- **What goes in:** `DisputeGraph` (what happened) + `PartyProfiles` (who's involved).
- **What it does:** based on parties and actual transactions, searches the web for candidate laws, reads relevant statute text, scores each for how directly it governs this matter, and **deliberately narrows to ~2-3 acts** — relevance is the only filter. Within those acts, flags provisions that override whatever the parties privately agreed (conflicts that later become legal questions).
- **What comes out:** `RelevantActs` (the 2-3 governing laws) + `OverrideFlags` (overriding provisions, conflicts marked).
- **Why we need it:** applying a dozen laws makes the final ask to the court muddy and weak. Narrowing to 2-3 keeps the case sharp.
- **Who uses the output:** the lawyer at the goal-setting checkpoint (sharp laws → sharp goal); and the later law stage, which goes deep *inside* these acts.
- **Where the agent is reused:** re-runs if the facts shift materially.
- **Tools & loop:** **websearch** (the only precursor that uses it), fetch, graph_read. Loop: build candidate-law queries from parties + transactions → search → read statute → score relevance → keep narrowing → stop at ~2-3 acts → flag overriding provisions.
- **Legal terms decoded:** *act / statute* = a written law passed by the legislature; *provision / section* = a specific numbered rule inside an act; *override* = a law that wins even if the parties agreed otherwise; *prayer* = the specific outcome the lawyer asks the court for (kept sharp by narrowing the laws).

## 7. Timeline

- **One-line job:** Put every event in the dispute in chronological order, each tied back to its source document.
- **What goes in:** `DisputeGraph`.
- **What it does:** takes every event, works out its date (stated, or estimated with a confidence score), and lays them out in order. Each event is colored by what it represents (a duty performed, a duty broken, a right given up, or a new duty created), keeps competing versions, flags undatable events, and notes stretches where the record goes silent while duties were active.
- **What comes out:** `Timeline` — ordered, source-anchored, color-coded events with confidence.
- **Why we need it:** sequence is decisive (who acted first, whether a deadline passed). Also one of the lenses the lawyer reviews at the checkpoint.
- **Who uses the output:** the lawyer's review checkpoint; Gap & Confidence; the law/argument stages.
- **Where the agent is reused:** updates when the graph changes.
- **Tools & loop:** graph read/write. Loop: per event → resolve date (stated or inferred+confidence) → insert in order → color it → keep competing versions → flag undatable → stop when all placed.
- **Legal terms decoded:** *performance* = doing what you were obligated to do; *breach* = failing to; *waiver* = giving up a right, often by conduct.

## 8. Gap & Confidence

- **One-line job:** Produce an honest internal report of everything the system is missing or unsure about.
- **What goes in:** all structures above (`DisputeGraph`, `Timeline`, `PartyProfiles`, `AnnexureSet`, `RelevantActs`).
- **What it does:** scans every field across every structure. Evidence-backed = fine; otherwise flag it. Scores how shaky each inferred fact is; lists unresolved conflicts between accounts, referenced-but-missing documents, missing signing-authority evidence, and silent time periods.
- **What comes out:** `GapReport` — missing items, low-confidence inferences, unresolved conflicts, listed explicitly.
- **Why we need it:** final quality is capped by fact quality. A confident conclusion on a shaky fact is worse than none. Every later stage must know where the ground is soft; a legal question built on a gap gets flagged.
- **Who uses the output:** the lawyer's review checkpoint; every later stage (treat flagged facts as things-to-prove); and it triggers Counsel-Query to go ask the lawyer.
- **Where the agent is reused:** re-runs after any update so the report stays current.
- **Tools & loop:** graph_read. Loop: per field across all structures → evidenced? else flag → score inferred fields → collect conflicts & silences → compile report → stop when scan complete.
- **Legal terms decoded:** *inference* = a fact the system concluded rather than read directly; *cause of action* = the set of facts that gives someone the right to sue.

---

## Counsel Gate 1 (end of precursors)

The run pauses. The lawyer reviews the time / cause / claim views (UI projections over
`DisputeGraph` + `Timeline`), the `RelevantActs`, and the `GapReport`. Two things are
**locked in the precursor stage**: **party alignment** (captured early by Counsel-Query)
and the **prayer** — the goal/relief to pursue — set here by the lawyer. The prayer seeds
everything downstream.

---

# Ground Truth stage (the operative bit)

> Runs after Gate 1, **before** any law work. These three harden the `DisputeGraph` into
> **verified ground truth** — the rule is: *before questions of law, we need ground truth.*
> They run in **study mode** now (so counsel can review at the gate) and **re-run in draft
> mode** later to feed the written arguments.

## 9. Contradiction Finder

- **One-line job:** Find every place the documents — or the two sides' accounts — disagree, and lay the conflicts out side by side.
- **What goes in:** `DisputeGraph` (which already keeps competing versions) + `AlignmentSeed`.
- **What it does:** scans the graph for the same event/fact described differently, for one side's own documents contradicting each other, and for clashes between opposing parties; records each conflict with both versions, their source documents, and which side each comes from.
- **What comes out:** `ContradictionSet` — a list of conflicts, each with the competing versions, sources, and side.
- **Why we need it:** contradictions are leverage — they show where the opponent's story breaks, and where our own record needs shoring up before we rely on it.
- **Who uses the output:** Disproving, Applicability Mapper (a clashing fact is marked "contested"), Arguments Builder, the counsel gate.
- **Where the agent is reused:** study mode now; re-runs in draft mode to feed written arguments.
- **Tools & loop:** graph_read. Loop: per fact/event with more than one version → compare → classify the conflict → record → next.
- **Legal terms decoded:** none.

## 10. Suppressed-Fact Finder

- **One-line job:** Find facts that one side left out or buried that should be on the table.
- **What goes in:** `DisputeGraph` + `Timeline` (the silent stretches) + `GapReport` + `AlignmentSeed`.
- **What it does:** looks for facts the record implies but a party's account omits, documents referenced but never produced, and timeline silences during periods when duties were active; flags both facts the opponent omitted and facts our own side may be obliged to disclose.
- **What comes out:** `SuppressedFactSet` — omitted/withheld facts, who left them out, the evidence pointing to them, and a confidence score.
- **Why we need it:** a buried fact can decide a case; surfacing the opponent's omissions is leverage, and knowing our own disclosure duties avoids landmines later.
- **Who uses the output:** counsel (a strategic call — deploy a suppressed fact or hold it), Arguments Builder, the gate.
- **Where the agent is reused:** study + draft modes.
- **Tools & loop:** graph_read. Loop: per active duty/period → check whether the record is complete → flag omissions/gaps → next.
- **Legal terms decoded:** *suppression* = leaving out a material fact; *disclosure* = the duty to put certain facts before the court.

## 11. Disproving

- **One-line job:** For each claim the other side makes, work out how to knock it down using our ground truth.
- **What goes in:** `DisputeGraph` + `ContradictionSet` + `AlignmentSeed`.
- **What it does:** takes each adverse claim and searches our ground truth for what defeats it — a contradicting document, a missing precondition, an innocent alternative explanation — and rates how strong each rebuttal is.
- **What comes out:** `RebuttalSet` — per adverse claim, the rebuttal basis and its strength.
- **Why we need it:** winning isn't only telling our story; it's defeating theirs. This pre-builds the demolition so the arguments stage isn't starting cold.
- **Who uses the output:** Arguments Builder (the anticipated-rebuttal slot), counsel gate.
- **Where the agent is reused:** study + draft modes.
- **Tools & loop:** graph_read. Loop: per adverse claim → search ground truth for a rebuttal → rate strength → next.
- **Legal terms decoded:** *rebut* = to defeat or contradict a claim with evidence or argument; *adverse claim* = something the opposing side asserts.

---

# Law side (after ground truth, ends at Counsel Gate 2)

## 12. Applicability Mapper

- **One-line job:** For each of the 2-3 governing laws, break each relevant rule into the boxes that must be ticked, and check our facts against each box.
- **What goes in:** `RelevantActs` + `OverrideFlags` (using the statute text Relevant-Law Finder already pulled — **no new web search**) + the verified `DisputeGraph` (incl. `ContradictionSet`) + `PartyProfiles` + `GapReport`.
- **What it does:** for each candidate section, separates the **gateway preconditions** (things that must be true just to use the law at all — time limit not expired, the right court, the right kind of party) from the **ingredients** (the individual elements the law requires), then marks each one against our facts: met / unmet / contested / gap.
- **What comes out:** `ApplicabilityMap` — per section: its preconditions + ingredients, each tagged with status and the facts behind it.
- **Why we need it:** this is the skeleton the legal argument hangs on; you can't claim a law applies until every box is accounted for, and the unmet/contested boxes are exactly where the case gets fought.
- **Who uses the output:** Critical-QoL Framer (contested/unmet boxes become candidate questions), Grounds Builder.
- **Where the agent is reused:** re-runs if facts or the law set change.
- **Tools & loop:** graph_read, statute_text_read (reuses already-fetched text — no websearch). Loop: per section → split into preconditions + ingredients → map each to facts → tag status → next.
- **Legal terms decoded:** *precondition* = a gateway requirement before a law can even be used (e.g., the case isn't too old); *ingredient/element* = one specific thing a law requires to be proven; *limitation* = the legal deadline to bring a case; *standing* = whether this person is entitled to bring this case.

## 13. Critical-QoL Framer

- **One-line job:** Out of all the boxes that aren't cleanly ticked, pick only the few that actually decide the case, and turn them into formal legal questions.
- **What goes in:** `ApplicabilityMap` + the prayer (the goal).
- **What it does:** every unmet/contested box is technically a question, but most don't affect the outcome. This agent ranks them by whether resolving them swings the result toward the prayer, keeps only the make-or-break ones, and writes each as a formal question of law tied to the box it tests, the facts in play, and why it's decisive.
- **What comes out:** `QuestionsOfLaw` — the pruned set of critical questions, each linked to its ingredient, facts, and bearing on the prayer.
- **Why we need it:** the intelligent bottleneck. Chasing every possible question buries the case; the skill is isolating the handful that win or lose it.
- **Who uses the output:** Precedent Finder (research is scoped to these), Grounds Builder, the counsel gate.
- **Where the agent is reused:** re-runs if the applicability map or prayer changes.
- **Tools & loop:** graph_read. Loop: per unmet/contested box → score outcome-impact toward prayer → keep if critical, drop if not → frame survivors as formal questions.
- **Legal terms decoded:** *question of law* = a disputed legal point a court must decide for the case to resolve; *outcome-determinative* = a point that actually changes who wins.

## 14. Precedent Finder

- **One-line job:** For each critical question, go find past court judgments that bear on it.
- **What goes in:** `QuestionsOfLaw` + `RelevantActs`.
- **What it does:** for each question, searches case law, retrieves candidate judgments, and shortlists the ones genuinely on point (right law, right issue, binding or persuasive court).
- **What comes out:** `CandidatePrecedents` — per question, a shortlist of judgments with citations.
- **Why we need it:** legal arguments are won with authority; you need the judgments that have already answered (or touched) your question.
- **Who uses the output:** Precedent Applier.
- **Where the agent is reused:** re-runs when questions change.
- **Tools & loop:** **websearch**, fetch. Loop: per question → search → retrieve → shortlist on-point judgments → next.
- **Legal terms decoded:** *precedent* = a past court decision used as authority; *binding* = a decision a lower court must follow; *persuasive* = one a court may follow but isn't bound by; *citation* = the reference that identifies a judgment.

## 15. Precedent Applier

- **One-line job:** For each shortlisted judgment, work out the conditions under which it applies, then check whether our facts actually meet them.
- **What goes in:** `CandidatePrecedents` + the verified `DisputeGraph` + `QuestionsOfLaw`.
- **What it does:** for each judgment, extracts its core holding, builds a checklist of *when that holding applies* (the facts/conditions the judgment turned on), and tests our ground truth against that checklist — deciding whether the precedent supports us, can be distinguished (its conditions don't match our facts), or is adverse. Attaches the result to the question it answers.
- **What comes out:** `AppliedPrecedents` — per question: supporting / distinguishable / adverse judgments, each with the apply-or-not reasoning.
- **Why we need it:** a judgment only helps if our facts fit the conditions it laid down; this converts a pile of cases into "this one works for us, here's why."
- **Who uses the output:** Grounds Builder, Arguments Builder, counsel gate.
- **Where the agent is reused:** re-runs when precedents or facts change.
- **Tools & loop:** graph_read. Loop: per judgment → extract holding → build applies-when checklist → test our ground truth against it → classify (support/distinguish/adverse) → attach to question.
- **Legal terms decoded:** *holding/ratio* = the core legal rule a judgment establishes; *distinguish* = to show a past judgment doesn't apply because the facts differ; *adverse* = a judgment that works against us.

## 16. Grounds Builder

- **One-line job:** Turn each answered legal question into the formal legal bases that justify the goal.
- **What goes in:** `QuestionsOfLaw` + `AppliedPrecedents` + `ApplicabilityMap`.
- **What it does:** for each resolved question, states the ground — the legal reason the court should grant the prayer — backed by the satisfied ingredients and supporting precedents.
- **What comes out:** `Grounds` — the structured list of legal bases for the relief.
- **Why we need it:** grounds are the backbone of pleadings like a writ; they're a distinct deliverable from the running argument and are structured/drafted differently. (This is why grounds and arguments are separate agents.)
- **Who uses the output:** Arguments Builder, the drafting stage, counsel gate.
- **Where the agent is reused:** re-runs as questions/precedents settle.
- **Tools & loop:** graph_read. Loop: per resolved question → state the ground + its support → next.
- **Legal terms decoded:** *ground* = a formal legal reason advanced to obtain relief; *relief/prayer* = what's asked of the court; *writ* = a specific kind of court petition (e.g., against a government body).

## 17. Arguments Builder

- **One-line job:** For each ground, build the full written argument — the facts, the authorities, and how we'll defeat the other side's response.
- **What goes in:** `Grounds` + the verified `DisputeGraph` + `AppliedPrecedents` + `RebuttalSet`.
- **What it does:** for each ground, assembles the persuasive argument: the supporting facts, the authorities that back it, and the anticipated rebuttal (from Disproving) with our answer to it.
- **What comes out:** `Arguments` — per ground, a complete argument with facts, authorities, and pre-empted rebuttals.
- **Why we need it:** this is the written-arguments deliverable (e.g., a flowchart of submissions), a different shape from the grounds list — hence a separate agent.
- **Who uses the output:** the drafting stage, counsel gate.
- **Where the agent is reused:** re-runs as grounds/precedents/rebuttals settle.
- **Tools & loop:** graph_read. Loop: per ground → gather facts + authorities → attach anticipated rebuttal + answer → next.
- **Legal terms decoded:** *authority* = a law or judgment cited in support; *rebuttal* = the opponent's likely counter, and our answer to it.

---

## Counsel Gate 2 (end of law side)

The run pauses again. The lawyer confirms the `QuestionsOfLaw`, the `AppliedPrecedents`,
and the `Grounds` / `Arguments`. On confirmation, the run proceeds to drafting.

---

# Drafting block (after Counsel Gate 2)

> Turns the built materials into a finished document of a specific type. This is **controlled
> generation constrained to what we already built** — no new claims, everything anchored to
> ground truth / grounds / precedents — while controlling narrative, consistency, density, and
> sharpness (the core friction the studio exists to remove).

## 18. Standards Loader

- **One-line job:** Load the rulebook for this exact kind of case — the standards, strategy, and hard constraints that govern how the document must be built.
- **What goes in:** the proceeding type (from prayer + `RelevantActs` + counsel) + `DisputeGraph` context.
- **What it does:** identifies the proceeding (writ / BNSS §528 / partition / commercial suit / etc.) and loads its frame: the argumentative bar that type demands, the strategic north-stars, and the binding constraints — e.g., a commercial suit requires *exhaustivity up front* because you can't produce facts/docs later.
- **What comes out:** `StandardsFrame` — standards + north-stars + constraints for this matter.
- **Why we need it:** the same facts are drafted completely differently per proceeding; loading the right frame first is what stops a writ being argued like a plaint. Case-type handling lives here.
- **Who uses the output:** Builder, Expander, Audit-Applicability.
- **Where the agent is reused:** re-loads if the proceeding type changes.
- **Tools & loop:** rules-registry read + websearch (current jurisprudence per type), graph_read. Loop: identify proceeding → fetch its bar/strategy/constraints → assemble frame.
- **Legal terms decoded:** *writ petition* = petition (often against the state) for a constitutional remedy, high threshold; *BNSS §528* = the High Court's inherent power to prevent abuse of process (the new criminal code's version of old CrPC §482); *partition suit* = suit to divide jointly-held property; *commercial suit* = business dispute on a fast track where everything must go on record early.

## 19. Builder (narrative + spine)

- **One-line job:** Build the document's backbone — the ordered beats, each carrying one deliberate message, with the exact facts/grounds/authorities pinned to it.
- **What goes in:** `StandardsFrame` + `Grounds` + `Arguments` + verified ground truth (`DisputeGraph`, `ContradictionSet`, `RebuttalSet`) + `AppliedPrecedents` + `Timeline` + prayer.
- **What it does:** sets the narrative arc and controlling message to the loaded standard, lays out an ordered spine (one node per beat), binds supporting facts/grounds/authorities to each node, fills remaining factual actualities, and checks the coverage the frame demands (e.g., exhaustivity).
- **What comes out:** `NarrativeSpine` — ordered nodes, each with its single message + bound material.
- **Why we need it:** writing without a spine drifts and repeats; the spine guarantees one deliberate message per fact and is the contract the Expander must obey.
- **Who uses the output:** Expander, Audit.
- **Where the agent is reused:** rebuilds if grounds/standards change.
- **Tools & loop:** graph_read. Loop: set arc + message → per beat → create node, bind material, assign its single message → order → check coverage vs frame.
- **Legal terms decoded:** *prayer* = relief asked of the court; *ground* = a formal legal reason for that relief.

## 20. Expander

- **One-line job:** Walk the spine node by node and write the actual prose, keeping each new passage consistent with everything already written.
- **What goes in:** `NarrativeSpine` + the fact agents' **draft-mode** outputs + `StandardsFrame` + its own prior expanded passages.
- **What it does:** for each node in order, writes the prose for that beat using only the bound material; before writing, it reads the facts it already expanded so terminology, sequencing, and claims stay consistent (scopes each expansion against prior writing). If a node lacks support, it flags back instead of inventing.
- **What comes out:** `ExpandedDraft` — the full prose draft, node by node.
- **Why we need it:** expanding nodes in isolation creates contradictions and repetition across a long document; threading prior expansions is the consistency mechanism.
- **Who uses the output:** Stylus, Audit.
- **Where the agent is reused:** re-runs on changed nodes; triggers the fact agents' draft mode.
- **Tools & loop:** graph_read, draft-fact read. Loop: per spine node (in order) → read prior expanded facts → write this node consistent with them + bound material → flag unsupported → next.
- **Legal terms decoded:** none.

## 21. Stylus

- **One-line job:** Re-write a draft to hit the tone, density, and sharpness the lawyer asks for, without changing what it says.
- **What goes in:** `ExpandedDraft` + a batch of user instructions (tone / density / sharpness / length).
- **What it does:** redoes the draft to match the lawyer's inputs — tightening, sharpening, adjusting register — while preserving every assertion and citation. Re-runnable as the lawyer iterates.
- **What comes out:** `StyledDraft`.
- **Why we need it:** this is the core friction the studio exists to remove — stylistics, density, sharpness, essence. Isolating it lets the lawyer iterate on voice without disturbing substance.
- **Who uses the output:** the lawyer (iteration), Audit (final pass).
- **Where the agent is reused:** invoked repeatedly with new inputs.
- **Tools & loop:** doc_read (to preserve citations). Loop: take user inputs → restyle preserving meaning + citations → return → repeat on new inputs.
- **Legal terms decoded:** none.

## 22. Audit — Internal Consistency

- **One-line job:** Check the draft doesn't contradict itself.
- **What goes in:** `StyledDraft`.
- **What it does:** scans for internal contradictions — dates, names, amounts, claims that disagree across the document — and cross-reference/numbering errors.
- **What comes out:** `ConsistencyReport` — flagged contradictions.
- **Why we need it:** a self-contradicting pleading is fatal; catches drift the spine/expander missed.
- **Who uses the output:** counsel (final gate), Expander/Stylus (to fix).
- **Where the agent is reused:** re-runs after edits.
- **Tools & loop:** doc_read. Loop: per assertion → compare against the rest → flag conflicts.
- **Legal terms decoded:** none.

## 23. Audit — Provenance

- **One-line job:** Check every factual claim in the draft can be proved by an existing document.
- **What goes in:** `StyledDraft` + `DisputeGraph` + `AnnexureSet`.
- **What it does:** traces each assertion to its source document/fact in ground truth; flags any claim with no anchor or only a low-confidence one.
- **What comes out:** `ProvenanceReport` — unsupported / weakly-supported assertions.
- **Why we need it:** anything you can't prove through the record is a liability; enforces that the draft says nothing the evidence can't back.
- **Who uses the output:** counsel, Expander (fix/remove), Counsel-Query (chase missing docs).
- **Where the agent is reused:** re-runs after edits.
- **Tools & loop:** graph_read, doc_read. Loop: per assertion → find anchor in ground truth → flag if none/weak.
- **Legal terms decoded:** *provenance* = the traceable source of a fact.

## 24. Audit — Applicability

- **One-line job:** Check the law still applies cleanly as the draft has framed it.
- **What goes in:** `StyledDraft` + `ApplicabilityMap` + `AppliedPrecedents` + `StandardsFrame`.
- **What it does:** verifies the draft's legal claims still line up with the applicability map (every ingredient it relies on is actually established), precedents are used correctly, and the frame's constraints (e.g., exhaustivity) are met.
- **What comes out:** `ApplicabilityReport` — gaps between what the draft claims and what the law/standards support.
- **Why we need it:** a draft can read well but quietly overclaim the law; final legal-soundness check.
- **Who uses the output:** counsel (final gate), Builder/Expander (to fix).
- **Where the agent is reused:** re-runs after edits.
- **Tools & loop:** graph_read. Loop: per legal claim → check against applicability map + precedents + frame → flag mismatch.
- **Legal terms decoded:** *applicability* = whether a law actually covers these facts.

---

## Final counsel review

After the three audit reports clear (or their flags are resolved), the `StyledDraft` goes to
the lawyer for final review and filing. The whole pipeline — precursors → ground truth →
law side → drafting — is now specced.
