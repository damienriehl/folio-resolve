---
title: Layered FOLIO Classifier Experiments - Plan
type: feat
date: 2026-12-17
topic: layered-folio-classifier
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-brainstorm
execution: code
---

# Layered FOLIO Classifier Experiments - Plan

## Goal Capsule

- **Objective:** Damien knows, from measured evidence on a gold set he has personally checked, which combination of cheap candidate sources and calibrated judges tags legal text with FOLIO concepts at the highest F1 for the lowest cost.
- **Means:** A frontier-model gold pass he validates in the folio-enrich review screen, then a sequence of experiments (lane recall, judge bake-off, taxonomy mapping) scored against that gold.
- **Product authority:** Damien, in session on 2026-12-17. Experiments are benchmark evidence; the 2026-09-21 adoption gate in `docs/migration/SCHEDULE.md` still governs any change to a consumer's production pipeline.
- **Authority order:** Product Contract Requirements win on behavior; Planning Contract KTDs win on mechanism; units implement both and amend neither.
- **Stop conditions:** Stop a unit at an external blocker instead of substituting another route. Stop any paid run before the batch that would cross the KTD9 cap.
- **Execution profile:** Codex workers implement each unit against fake runners; the orchestrator verifies artifacts, runs every live model call, and ships. The work ships as nine pull requests, grouped under Implementation Units.
- **Open blockers:** none for H0 and H1. H2's Jev arm needs Damien to store his Jev key with the paste-safe prompt.

Product Contract preservation: changed — R4 and R5 now name a two-model panel, R19 adds answers as real documents, and R21 adds a check of Damien's verdicts. Damien directed all three on 2026-12-17.

## Product Contract

### Summary

Test a classifier built in layers: FOLIO's own content as the knowledge base, several cheap candidate sources running in parallel for recall, and a swappable calibrated judge for precision and abstention.
Start by checking the benchmark's gold with a frontier model and Damien's review, because every later number depends on it.

### Problem Frame

Every system scores under 6% strict F1 on the synthetic benchmark and tags 30 of 30 no-match controls.
The September verifier experiment showed why a judge alone cannot fix this: 280 of 363 gold relations never reach the top 200 candidates (`docs/benchmarks/verifier-shortlist-depth.md`).
Scores that low also raise a prior question that nobody has answered: whether the gold and its exact-concept answer rule are sound.
The recall-attribution harness from `docs/plans/2026-09-27-1922-feat-retrieval-recall-loss-attribution-plan.md` merged, but its live runs never happened, so neither consumer's production pipeline has a measured F1.

Decision models changed since September: Damien now has Jev access, OpenAI shipped a Decisions API in limited preview, and independent audits report that these models' probabilities need recalibration on the target data.

### Key Decisions

- **Four tasks, not one.** Closed-set whole-text labels, named mentions, implied concepts, and taxonomy alignment each get the tool that fits. (session-settled: user-approved — chosen over one shared pipeline for every use case: the tasks differ in label space and in what "context" means.) Governs R6, R9, R14.
- **Cheap model proposes; decision model judges; deterministic lanes run alongside.** (session-settled: user-directed — chosen over a judge-only verifier: the September run showed retrieval caps any judge.) Governs R6, R7, R9.
- **FOLIO's content is the concept card, from the first experiment.** (session-settled: user-directed — chosen over generating new concept cards with a frontier model: six years of curated definitions, synonyms, and translations already exist.) Governs R1, R2, R3.
- **Check the gold before trusting any score.** (session-settled: user-approved — chosen over reusing the September gold as is: scores under 6% may reflect the gold or the answer rule.) Governs R4, R5, R12, R13.
- **The judge sits behind one swappable interface.** (session-settled: user-directed — chosen over wiring Jev in directly: Laya, a cheap LLM, and future methods must drop in.) Governs R9, R10.
- **Stages run as soon as each is ready.** (session-settled: user-directed — chosen over a today-and-tomorrow split.) Governs sequencing only.
- **The output goal is folio-enrich's annotation model, not a per-passage concept list.** Spans may overlap and carry three layers: classes, properties, and individuals. (session-settled: user-directed — chosen over the benchmark's passage-level concept sets: "Excessive Force Claim" is a class while "Claim" inside it is the property *asserted*.) Governs R16, R17, R18.
- **Keep folio-enrich's output goals; rethink the methods.** (session-settled: user-directed — chosen over rebuilding output conventions: enrich already settled lineage, source agreement, confidence, and reviewer feedback.) Governs R16, R7.
- **H0 reviews in folio-enrich's main annotation view.** (session-settled: user-directed — chosen over the proposition review workspace, which is unfinished.) Governs R12, R13.
- **H0 uses real public documents alongside demo-style exemplars.** (session-settled: user-directed — chosen over the synthetic corpus alone.) Governs R19.
- **H0 gold comes from a staged panel.** A Claude frontier model and a Codex frontier model tag independently, Damien reviews, then a frontier model questions his verdicts. (session-settled: user-directed — chosen over a single frontier tagger: Codex capacity is plentiful and each stage catches the one before.) Governs R4, R5, R21.
- **Gold documents become public demo items.** (session-settled: user-directed, 2026-12-17 — chosen over keeping gold as benchmark data only.) Governs R22.
- **Jev spend is capped at $10, synthetic and public passages only.** (session-settled: user-approved, 2026-12-17.) Governs R11.

### Requirements

**FOLIO as the foundation**

- R1. Every stage that shows a concept to a model uses one shared concept card built from FOLIO: preferred label, definition, synonyms, hidden labels, examples, translations, cross-references, and the parent path.
- R2. A coverage report states, per attribute and per top-level branch, how many concepts carry it. The 2026-12-17 reading of `FOLIO.owl`: 18,327 classes; 15,415 with a definition; 7,371 with a synonym; 5,689 with a non-English label; 487 with an example.
- R3. Every experiment reports its scores split by whether the gold concept has a definition, so the cost of missing attributes is measured rather than assumed.

**Output contract**

- R16. Every experiment emits folio-enrich's annotation shape: a span with character offsets, the layer (class, property, or individual), the FOLIO concept, a confidence, the lanes that agreed, and a stage-by-stage lineage.
- R17. Spans may overlap or nest, within a layer and across layers, and no stage drops a span because another span contains it.
- R18. Scoring counts a hit when span, layer, and concept all match gold. A second table gives credit for a boundary that overlaps the gold span and for a parent or child of the gold concept, so near answers are visible.

**H0: gold validity**

- R4. A Claude frontier model and a Codex frontier model, each with full ontology lookup and blind to the other, tag the H0 sample in the R16 shape with no cost limit. Where a sample passage comes from the existing benchmark, its tags are also scored against that gold under the strict passage-level rule.
- R19. The H0 sample covers contracts, complaints, answers with affirmative defenses, motions, briefs, judicial opinions, and timekeeping narratives (transactional, litigation, regulatory, advisory). It draws on real publicly filed documents where they exist, as short attributed excerpts, and on exemplars modeled on folio-enrich's demo items elsewhere.
- R5. For each tag, each model also records the concepts it weighed and rejected, with a one-line reason each. Where the two models disagree, each model's choice is a near miss of the other's.
- R12. Damien can open each H0 passage in the folio-enrich review screen and see the frontier tags in place on the text.
- R13. The review screen shows each tag's near misses, and Damien can swap a tag for one of its near misses, confirm it, or reject it, in one action each.
- R20. The review screen can order tags so the least certain come first, so a short review covers the decisions most likely to be wrong.
- R21. After Damien's review, a frontier model rereads his verdicts and returns a short list of the ones it would question, each with its reason, for him to confirm or change.
- R22. Once adjudicated, the gold documents (the Presto complaint, answer, and order, and the contracts) appear among the demo items on `enrich.openlegalstandard.org`, showing their adjudicated tags and labeled as gold standard.
- R15. Damien's verdicts are saved as the adjudicated gold, and every later experiment reports against both the original gold and the adjudicated gold.

**H1: candidate lanes**

- R6. Each candidate lane is scored alone and in union for gold recall at 50: string and ruler matching, embedding search over concept cards, a cheap LLM proposer, and top-down descent of the FOLIO tree by a decision model.
- R7. Every candidate carries the list of lanes that produced it, through to the judge and the final output.
- R8. The LLM proposer runs on at least two cheap models from different providers.

**H2: judges**

- R9. One judge contract serves every method: passage, context, candidates with their concept cards and lane provenance go in; a probability per candidate and a no-match probability come out.
- R10. The bake-off scores Jev, Laya without fine-tuning, and a cheap LLM giving yes-or-no probabilities, on a shortlist where the gold concept is guaranteed present. OpenAI's Decisions API joins when access exists.
- R11. Every arm reports strict precision, recall, and F1, the no-match false-positive rate, calibration error after fitting on a held-out fold, and cost per 1,000 passages. Jev spend stays within the $10 cap.

**H4: taxonomy mapping**

- R14. A mapping arm for folio-mapper uses tree context in place of passage context (the source node's path, siblings, and children, against each candidate's concept card) and returns a typed relation: exact, broader, narrower, or none.

### Acceptance Examples

- AE1. **Covers R5, R13.** Given the frontier model tagged a clause *Indemnification* and weighed *Hold Harmless Provision*, when Damien opens that tag, then he sees *Hold Harmless Provision* with its reason and can swap to it in one action.
- AE6. **Covers R17.** Given the heading "Excessive Force Claim", then the output holds the class *Excessive Force Claim* on the whole phrase and the property *asserted* on "Claim", and both appear in the review screen.
- AE2. **Covers R4.** Given the frontier model also scores under 10% strict F1 against the existing gold on benchmark passages, then the report says the gold or answer rule is the limiting factor, and later experiments lead with adjudicated-gold scores.
- AE3. **Covers R7.** Given a concept proposed by both the ruler and the LLM proposer, then its record names both lanes.
- AE4. **Covers R3.** Given a gold concept with no definition, then its result counts in the "no definition" split of every score table.
- AE5. **Covers R10.** Given a no-match control passage, when a judge's no-match probability exceeds its fitted threshold, then the passage emits no tags and counts as a correct abstention.

### Success Criteria

- Damien finishes reviewing an H0 passage in the review screen without opening any other tool.
- The H1 report names the smallest set of lanes that reaches within two points of the full union's recall.
- The H2 report names one judge as the best F1 for its cost, or says plainly that none beat the cheap-LLM arm.

### Scope Boundaries

- **Deferred for later:** enriching FOLIO itself (definitions, examples, and translations for every concept) in a dedicated session, staged by the gaps R2 and R3 expose; fine-tuning Laya on pipeline verdicts; escalation tiers to stronger models; timekeeping-narrative and document-type experiments beyond what the existing benchmark strata cover.
- **Outside this work:** any change to folio-enrich's or folio-mapper's production pipeline, including how the pipeline itself computes backups; sending non-synthetic, non-public text to Jev or any new provider.

### Dependencies / Assumptions

- The folio-enrich review screen can load externally produced tags; whether through its existing gold-session routes or a new import path is a planning question.
- folio-enrich's concept record already has a `backup` state and a source-agreement count; whether near misses reuse them is a planning question.
- The existing synthetic benchmark's gold is passage-level, so it cannot score R18; span-level gold comes from R15.
- Quota-funded runs use headless Claude and Codex; only the Jev arm spends money.
- Claims about Jev, Laya, and the OpenAI Decisions API are vendor or preprint reports and count as unverified until measured here.

### Outstanding Questions

**Deferred to Planning**

- Which sections of each whole document Damien reviews, sized to the review time he gives H0.
- Which public sources supply the real documents (court opinions, filed motions and complaints, public-company contract exhibits, billing entries filed with fee petitions), and their licence terms.
- Whether tree descent in R6 needs Jev, or can run on a quota-funded cheap LLM for the first reading.

### Sources / Research

- `docs/benchmarks/verifier-ceiling.md`, `docs/benchmarks/verifier-shortlist-depth.md`, `docs/benchmarks/consumer-legacy-comparison.md`
- `docs/plans/2026-09-23-2130-feat-calibrated-shortlist-verifier-plan.md`
- `docs/plans/2026-09-27-1922-feat-retrieval-recall-loss-attribution-plan.md`
- Jev audits: https://arxiv.org/pdf/2612.07552, https://arxiv.org/pdf/2610.36311, https://arxiv.org/pdf/2609.37647
- OpenAI Decisions API coverage: https://pasqualepillitteri.it/en/news/19372/openai-decisions-api-jev

---

## Planning Contract

### Key Technical Decisions

- KTD1. **A new span-evaluation lane, beside the frozen campaign.** New modules under `eval/folio_eval/` and new data under `eval/spanbench/` hold the span-level work. Nothing under `eval/synthetic/`, the September reports, or `src/folio_resolve/` changes for H0. The reason is isolation: experiment code that has not earned a place in the released library stays out of it. Governs R16, R18.
- KTD2. **The interchange format is folio-enrich's job file.** The panel exporter writes folio-enrich's job shape: a `cache.job` whose `result` holds `annotations`, `properties`, and `individuals`, as in `frontend/demos/rich_motion.json`. Each file must pass `Job.model_validate`, carry status `completed`, and give every individual a class link that resolves, because folio-enrich's startup and its demo-data tests enforce all three.
- KTD11. **Review sets are real jobs, not demos.** Demo mode reloads from the static file and reseeds on every restart, which would erase verdicts. Review sets live in their own directory, seed only when the job is absent from the store, and open through the existing `?job=<id>` loader. Governs R12, R15. Governs R12, R16.
- KTD3. **Near misses ride on folio-enrich's existing backup concepts.** For class tags, a concept record already has a `backup` state, `backend/app/api/routes/enrich.py` already promotes a backup to primary (singly or across every tag sharing the concept), and the tag popover already lists alternatives. The exporter fills backups from the panel's rejected candidates, and folio-enrich adds the reason and source fields. Property and individual tags hold one concept each today, with no alternates, reject, promote, or feedback; U12 builds that plumbing. Governs R5, R13.
- KTD4. **folio-python supplies all tree knowledge.** Concept cards, parent paths, sibling lists, the parent-or-child credit in R18, and the R6 tree-descent lane all read the tree through folio-python 0.3.6 (the locked version), using its parent and child traversal with a depth limit and deriving siblings from a parent's children. folio-python installs through this repo's `folio` extra. Every report cites the ontology snapshot's hash. Governs R1, R6, R18.
- KTD5. **Model calls go through an injectable runner.** The pattern is `eval/folio_eval/verifier_collect.py`: a `Runner` protocol, a Codex runner, and fake runners in tests. The existing Codex runner starts in an empty read-only directory with user config ignored, so it cannot look anything up. This lane adds tool-enabled variants for the panel: a headless-Claude runner and a Codex runner that each start in a read-only directory holding a lookup command built on folio-python and the cached ontology. A Jev runner follows. Workers test against fakes only; the orchestrator runs live collections. Governs R4, R8, R10.
- KTD6. **Panel merge keeps both voices.** Tags are keyed by span, layer, and concept. A key both models produced becomes a primary with two agreeing sources. A key only one produced becomes a primary marked single-source, and when the other model tagged the same span and layer differently, each becomes the other's backup. Review order (R20) comes from a separate review-priority field: disagreements first, then single-source tags, then agreements. It is never encoded as low confidence, because the main view hides tags under 50% confidence by default. Governs R5, R7, R20.
- KTD7. **Inter-model agreement is reported as a number.** Span-level agreement between the two panel models, before any human review, is the first estimate of how well-defined the task is. Governs R4.
- KTD8. **Real excerpts live in the repo with a source manifest.** Each document carries its court or agency, docket or accession number, source, retrieval date, and filer. Documents are tagged whole, because complex contracts and full pleadings are what the classifier must handle; Damien's review covers named sections of each, least-certain first. Source PDFs stay outside the repo; the repo holds the extracted text of the reviewed sections and the manifest.
- KTD12. **The tagged text is the text folio-enrich shows.** Each source document passes through folio-enrich's own ingestion and normalization, and the panel tags that output, so offsets match the review screen and court page headers and line wraps do not split spans. Governs R12, R16.
- KTD13. **Related documents are checked against each other.** When a complaint, its answer, and an order from one case are all in the sample, the merge report lists concepts tagged for the same claim or defense in one document and missing in another. Governs R4. Timekeeping narratives are modeled exemplars unless a publicly filed fee petition supplies real entries. Governs R19.
- KTD9. **Paid calls reuse the pinned-price guard.** The cumulative guard and canary from `eval/folio_eval/recall_consumers.py` gate the Jev arm: a pinned price with a date, a five-item canary, and a hard stop before the batch that would cross the cap. That module fixes its cap at $25, so the cap becomes a parameter and the Jev arm passes $10. Governs R11.
- KTD10. **The judge contract stays in the evaluation lane.** `src/folio_resolve/judge.py` keeps its current verdict protocol. The R9 contract is new code under `eval/folio_eval/` and moves into the library only after a judge clears the R11 report. Governs R9.

### High-Level Technical Design

```mermaid
flowchart TB
  S[H0 sample + source manifest] --> C[Claude frontier tagger]
  S --> X[Codex frontier tagger]
  K[Concept cards from FOLIO via folio-python] --> C
  K --> X
  C --> M[Panel merge: agreements, single-source, disagreements]
  X --> M
  M --> J[folio-enrich job files]
  J --> V[Main annotation view: review, near misses, least-certain first]
  V --> E[Verdict export]
  E --> Q[Frontier check of Damien's verdicts]
  Q --> V
  E --> G[Adjudicated span gold]
  G --> H1[H1 lane recall]
  G --> H2[H2 judge bake-off]
  G --> H4[H4 mapping arm]
```

### Assumptions

- The `frontend/demos/` payload shape in folio-enrich is stable enough to target; U4 pins the folio-enrich commit it was read from.
- A dozen excerpts give too few tags for tight intervals on per-type scores; H0 answers whether the gold is sound, and the sample grows before H1 and H2 claim significance.
- Headless Claude and Codex can each run the KTD5 lookup command during tagging; U5's canary confirms it before the full run.
- The leak check allowlists only exact FOLIO labels, so real court text may raise false hits. Hits on public text are cleared under the existing generic-vocabulary disposition rule and recorded with the merge.

### Sequencing

Groups A, B1, and B2 start together. The live panel run (U5) needs Group A. Damien's class-layer review needs U5 and Group B1; his property and individual review needs Group B2. The gold pull request follows his answers to U8's list. Then Group C, Group D, and Group E run in that order, because each consumes the one before.

---

## Implementation Units

### Group A: span-evaluation foundation (folio-resolve, one pull request: U1, U2, U3, U4, U8)

Waits on: nothing to start. U3's real excerpts need the orchestrator to fetch the texts first.

#### U1. Concept card and coverage report

**Goal:** One function returns the R1 card for any concept, and one report states attribute coverage.
**Requirements:** R1, R2, R3.
**Files:** `eval/folio_eval/concept_card.py` (new), `eval/run_concept_coverage.py` (new), `tests/test_eval_concept_card.py` (new), `docs/benchmarks/folio-attribute-coverage.md` (generated).
**Approach:** Read every attribute through folio-python (KTD4). The card has a fixed field order and a rendered text form with a length cap that trims translations first and never the definition. The report counts each attribute overall and per top-level branch, and cites the ontology hash.
**Test scenarios:**
- A concept with every attribute renders all fields in order.
- A concept with no definition renders without one and reports `has_definition: false`.
- A card over the cap drops translations before examples and keeps the parent path.
- The coverage totals equal the sum of the per-branch counts.
- Two runs on one snapshot produce byte-identical reports.
**Verification:** The report's totals match an independent count of the pinned ontology file.

#### U2. Span annotation schema and span-level scorer

**Goal:** One schema for tagged output and gold, and a scorer that implements R18.
**Requirements:** R16, R17, R18, R3.
**Files:** `eval/folio_eval/span_schema.py` (new), `eval/folio_eval/span_score.py` (new), `eval/run_span_score.py` (new), `tests/test_eval_span_score.py` (new).
**Approach:** A record holds document id, character offsets, layer, concept, confidence, review priority, sources, rejected candidates with reasons, reviewer verdict, and lineage. A projection collapses a document's span tags to its set of concepts, so benchmark-derived passages can also be scored against the existing passage-level gold (R4). The strict table matches on offsets, layer, and concept. The lenient table matches any overlapping span in the same layer whose concept is the gold concept, its parent, or its child. Both tables split by whether the gold concept has a definition, and both report per layer and per document type.
**Test scenarios:**
- Covers AE6. A class on "Excessive Force Claim" and a property on "Claim" both score as hits against gold holding both.
- A predicted span one word short of gold misses strictly and hits leniently.
- A predicted parent of the gold concept misses strictly and hits leniently, and a grandparent misses both.
- A class prediction never matches a property gold tag on the same span.
- Duplicate predictions for one key count once.
- Covers AE4. A gold concept without a definition lands in the no-definition split.
- An empty prediction set on a document with gold yields recall zero without error.
- Covers AE2. The projection of a benchmark-derived passage scores against that passage's existing gold under the strict rule.
**Verification:** A hand-computed fixture of ten tags reproduces exactly.

#### U3. H0 sample and source manifest

**Goal:** The excerpts R19 names exist in the repo, each traceable to its source.
**Requirements:** R19.
**Files:** `eval/spanbench/h0/documents/*.txt` (new), `eval/spanbench/h0/manifest.json` (new), `tests/test_eval_spanbench_manifest.py` (new).
**Approach:** Damien supplied the litigation core on 2026-12-17, all from *National Presto Industries, Inc. v. U.S. Merchants Financial Group, Inc.*, No. 0:18-cv-03321 (D. Minn.): the complaint (Doc. 1, eleven counts), the answer with sixteen affirmative defenses and counterclaims (Doc. 13), and the summary-judgment order (Doc. 335). The same docket's public RECAP copies supply the brief (Doc. 243, memorandum supporting summary judgment), a motion (Doc. 39, motion to compel), and a fee memorandum (Doc. 763). Contracts are long, complex agreements from SEC filings in three transactional areas: an executive employment agreement (Intelligent Protection Management Corp., 8-K of 2025-01-02, Ex. 10.5; about 9,800 words), a merger agreement (Inozyme Pharma and BioMarin, 8-K of 2025-05-16, Ex. 2.1; about 43,700 words), and a credit agreement (Galaxy Gaming and BMO Bank, 8-K of 2025-01-06, Ex. 10.1; about 35,100 words). One document per type at minimum, per KTD8, plus four passages taken from `eval/synthetic/corpus_v1.jsonl` so R4's comparison with the existing gold has data. Modeled exemplars are marked `modeled` in the manifest and follow the style of folio-enrich's demo items. A worker has no network, so the orchestrator fetches real documents and hands the worker the texts.
**Test scenarios:**
- Every document file has a manifest row and every row has a file.
- Every `real` row carries court or agency, identifier, URL, retrieval date, and filer.
- Every document type in R19 has at least one row.
- Each excerpt's stored hash matches its file.
**Verification:** The orchestrator opens each real source URL and confirms the excerpt appears in it.

#### U4. Panel tagger harness, merge, and job-file exporter

**Goal:** Two blind taggers' outputs become merged, reviewable folio-enrich job files.
**Requirements:** R4, R5, R7, R12, R16, R17.
**Files:** `eval/folio_eval/panel_tag.py` (new), `eval/folio_eval/panel_merge.py` (new), `eval/folio_eval/enrich_job_export.py` (new), `eval/run_panel_tag.py` (new), `eval/spanbench/h0/prompt_template_v1.md` (new), `tests/test_eval_panel_tag.py`, `tests/test_eval_panel_merge.py`, `tests/test_eval_enrich_job_export.py` (new).
**Approach:** The prompt asks for three passes over one document (classes, properties, individuals), permits overlap explicitly, and requires rejected candidates with reasons. The harness validates offsets against the source text and rejects a reply whose quoted span does not match. Merge follows KTD6 and reports KTD7. The exporter writes the KTD2 payload and a fixture copied from one folio-enrich demo file pins the shape. Runs checkpoint per document so a stopped run resumes.
**Test scenarios:**
- Fake replies from two runners merge into agreements, single-source tags, and disagreements with mutual backups.
- Covers R7. An agreed tag's record names both sources.
- A reply whose span text does not match its offsets is rejected and logged, and the run continues.
- A reply naming a concept absent from the ontology snapshot is dropped and counted.
- Overlapping and nested spans survive merge and export unchanged.
- An exported file validates against the pinned folio-enrich fixture's structure for annotations, properties, and individuals.
- A run stopped after three documents resumes at the fourth and produces the same output as an uninterrupted run.
- Neither tagger's prompt contains the other's output.
- Two class tags on one span with the same concept, one per model, merge to one record before export.
**Verification:** A fake-runner end-to-end run produces job files that load in a local folio-enrich main view.

### Group B1: class-layer review in the main annotation view (folio-enrich, one pull request: U6, U7)

Waits on: nothing to start. U7's verification needs U2's schema from Group A.

#### U6. Review sets and near-miss reasons

**Goal:** Damien opens an H0 document in the main view as a persistent job and sees every class tag's near misses with reasons. All three layers render; property and individual near misses arrive with U12.
**Requirements:** R12, R13, R5.
**Files:** `frontend/index.html`, `backend/app/models/annotation.py`, `backend/app/api/routes/enrich.py`, `backend/app/services/demo_seed.py`, `backend/tests/` (new tests beside the existing route and seed tests), `backend/tests/browser/` (new spec beside `demo_tag_ui.cjs`).
**Approach:** Review sets follow KTD11 and appear under their own heading, so demos stay unchanged. Concept records gain an optional reason and a per-source list; the existing alternatives list in the tag popover shows each backup with its reason and which model chose it. Review sets show every tag regardless of the confidence threshold. Swap, confirm, and reject each take one action (R13).
**Test scenarios:**
- Covers AE1. A tag with a backup shows the backup's label and reason, and one action promotes it.
- Covers AE6. Nested class and property tags on one phrase both render and both open.
- A verdict made on a review set survives a page reload and a server restart.
- A tag under 50% confidence is visible in a review set.
- A job file with no reasons or sources loads exactly as today.
- Existing demo files load and render unchanged.
- A review set seeded at startup survives the periodic cleanup.
**Verification:** A browser run with screenshots shows a review document, an opened near-miss list, and a completed swap.

#### U7. Least-certain-first ordering and verdict export

**Goal:** A short review covers the riskiest tags, and verdicts leave as gold.
**Requirements:** R20, R15.
**Files:** `frontend/index.html`, `backend/app/models/annotation.py`, `backend/app/api/routes/enrich.py`, a new review-export route beside `backend/app/api/routes/export.py`, `backend/tests/` (new tests), `backend/tests/browser/` (new spec).
**Approach:** A review queue steps through tags by KTD6's review priority and shows progress as reviewed out of total. Tags gain a reviewer-verdict field (unreviewed, confirmed, rejected, swapped), because `confirmed` is already the pipeline's default state and cannot mean a human agreed. The existing export drops rejected tags, so a new route returns every tag with its verdict, final concept, and original panel record, in the U2 schema. The worker first checks whether the existing gold-session storage fits these verdicts and reuses it if so.
**Test scenarios:**
- The queue visits disagreements before single-source tags before agreements.
- A confirmed, a rejected, and a swapped tag each export with the right final concept and action.
- An unreviewed tag exports as unreviewed, never as confirmed.
- Keyboard-only review completes one document.
**Verification:** An exported file from a browser session validates against the U2 schema in folio-resolve.

### Group B2: property and individual review (folio-enrich, one pull request: U12)

Waits on: Group B1 merged.

#### U12. Alternates and verdicts for property and individual tags

**Goal:** Property and individual tags get the same review actions as class tags.
**Requirements:** R13, R17, R5.
**Files:** `backend/app/models/annotation.py`, `backend/app/api/routes/enrich.py`, `backend/app/api/routes/feedback.py`, `frontend/index.html`, `backend/tests/` (new tests), `backend/tests/browser/` (new spec).
**Approach:** `PropertyAnnotation` and `Individual` gain an alternates list with reason and sources, a state, and the reviewer-verdict field. Reject, restore, promote, and feedback routes mirror the class routes. The popover for each layer shows alternates as the class popover does. Records without the new fields load as today.
**Test scenarios:**
- Covers AE6. The property on "Claim" shows its alternates and accepts a swap while the enclosing class tag is unchanged.
- Promoting a property alternate makes it primary and keeps the old primary as an alternate.
- Rejecting an individual and restoring it returns the original record.
- Feedback on a property tag is stored and returned.
- An existing demo job with no alternates renders and exports as before.
**Verification:** A browser run with screenshots shows a property swap and an individual rejection, both present in the U7 export.

### Group B3: gold documents as demo items (folio-enrich, one pull request: U14)

Waits on: the gold pull request merged in folio-resolve; Group B2 merged.

#### U14. Gold-standard demo items

**Goal:** R22.
**Requirements:** R22.
**Files:** `frontend/demos/` (new gold demo files), `frontend/index.html` (demo list entries), `backend/scripts/generate_demos.py` and the demo tests under `backend/tests/` as the existing demo bake requires.
**Approach:** Convert each adjudicated job to the demo payload, with reviewer state cleared and rejected tags removed. List the items in the demo picker under a "Gold standard" label with the case or filing named. Follow the existing demo bake's version stamps and density and freshness tests. Very long documents ship as the reviewed sections if the full file makes the page slow; the worker measures load time and says which. Deploy through folio-enrich's normal release to `enrich.openlegalstandard.org`.
**Test scenarios:**
- Each gold demo loads, renders all three layers, and shows nested tags.
- No rejected tag and no reviewer note appears in a gold demo.
- Existing demos and the demo-data tests pass unchanged.
**Verification:** A browser check with screenshots on the deployed site shows each gold demo.

### Orchestrator-run steps

#### U5. Live panel run

**Goal:** Real job files for the H0 sample.
**Requirements:** R4, R5.
**Approach:** Run U4 with the headless-Claude runner and the Codex runner on quota. Canary one document per model first and read both outputs before the full run.
**Verification:** Every document has both models' outputs, the merge report states agreement (KTD7), each job file loads in the main view, and a short report gives the R4 comparison with the existing gold on the four benchmark passages (AE2).

#### U8. Check of Damien's verdicts (code ships in Group A; the orchestrator runs it live)

**Goal:** The R21 list.
**Requirements:** R21, R15.
**Files:** `eval/folio_eval/verdict_check.py` (new), `eval/run_verdict_check.py` (new), `tests/test_eval_verdict_check.py` (new).
**Approach:** The checker reads the U7 export and questions a verdict in three cases: he overrode a tag both models agreed on; he gave one phrase different concepts in different places without a difference in context; or his chosen concept's definition conflicts with the sentence. The output is a job file holding only the questioned tags, with the reason as the near-miss text, so he answers in the same screen.
**Test scenarios:**
- An override of an agreed tag is listed with both models' original reasons.
- Two different verdicts on the same phrase are listed together.
- A verdict matching both models is never listed.
- An empty list produces a report that says so and no job file.
**Verification:** Damien's answers re-export, and the adjudicated gold records which verdicts changed.

#### Gold pull request (folio-resolve, data only)

After Damien answers U8's list, the orchestrator commits the adjudicated gold, the KTD7 agreement figure, and the AE2 report under `eval/spanbench/h0/`, through the normal gate and leak check.

### Group C: lane recall, H1 (folio-resolve, one pull request: U13, U9)

Waits on: Group A and the gold pull request merged.

#### U13. Sample growth

**Goal:** Enough gold for H1 and H2 to report intervals.
**Requirements:** R19, R15.
**Files:** `eval/spanbench/v1/` (new documents and manifest), `tests/test_eval_spanbench_manifest.py`.
**Approach:** Grow the sample to at least forty excerpts under U3's rules and run the panel. Tags both models agree on enter the gold marked `panel-agreed`; Damien reviews only disagreements and single-source tags. Reports state scores on human-reviewed gold and on panel-agreed gold separately.
**Test scenarios:**
- A panel-agreed tag is never labeled human-reviewed.
- A document with unreviewed disagreements is excluded from scoring until reviewed.
**Verification:** The manifest covers every R19 document type at least three times.

#### U9. Candidate lanes and recall report

**Goal:** The R6 table.
**Requirements:** R6, R7, R8, R3.
**Files:** `eval/folio_eval/lanes.py` (new), `eval/run_lane_recall.py` (new), `tests/test_eval_lanes.py` (new), `docs/benchmarks/lane-recall.md` (generated).
**Approach:** Each lane returns candidates per layer with spans. The string lane wraps the library's span tagger and entity ruler, which index class labels only, and adds a property-label index so the property layer has candidates. The embedding lane indexes concept cards. The proposer lane uses the U4 runner seam with two cheap models. The descent lane walks the tree through folio-python, choosing children at each level. The report gives recall at 50 per lane, per layer, and for every union, against the adjudicated span gold, split by whether the gold concept has a definition. It names the smallest union within two points of the full union.
**Test scenarios:**
- A fixture where only the descent lane finds a concept credits descent alone.
- Covers AE3. A candidate from two lanes carries both names.
- The union's recall is never below any member lane's.
- A lane that returns nothing for a document yields zeros without error.
**Verification:** Lane counts reconcile with a manual count on two documents.

### Group D: judge bake-off, H2 (folio-resolve, one pull request)

Waits on: Group C merged; the Jev key stored.

#### U10. Judge contract, adapters, and bake-off report

**Goal:** The R11 table across judges.
**Requirements:** R9, R10, R11.
**Files:** `eval/folio_eval/span_judge.py` (new), `eval/folio_eval/judges/` (new: `jev.py`, `laya.py`, `llm_yesno.py`), `eval/run_judge_bakeoff.py` (new), `tests/test_eval_span_judge.py` (new), `docs/benchmarks/judge-bakeoff.md` (generated).
**Approach:** The contract takes a document, a span with its sentence and paragraph, the layer, and candidates with cards and lanes; it returns a probability per candidate and a no-match probability, and the ranked rejects become near misses. Every adapter's raw scores pass through a calibration fit on a held-out fold. The shortlist is the lane union with the gold concept injected, and scores are against the adjudicated span gold; the existing passage-level gold applies only to the benchmark-derived passages, through U2's projection. The Jev adapter reads its key from a mode-600 file outside the repo and runs under KTD9.
**Test scenarios:**
- Covers AE5. A control passage above the fitted no-match threshold emits nothing.
- A fake judge that inverts its scores produces a calibration error the report flags.
- The Jev adapter stops before the batch that would cross the cap.
- A request over an adapter's option limit splits into batches and merges to one result.
- No adapter writes its key, or any header carrying it, to a log or report.
**Verification:** Reported spend matches the provider's usage page; no committed file contains a key.

### Group E: mapping arm, H4 (folio-resolve and folio-mapper's test runner, one pull request each)

Waits on: Group D's judge contract.

#### U11. Tree-context mapping arm

**Goal:** The R14 comparison against today's mapper.
**Requirements:** R14.
**Files:** `eval/folio_eval/map_arm.py` (new), `tests/test_eval_map_arm.py` (new), `docs/benchmarks/mapping-arm.md` (generated), and folio-mapper's synthetic runner, extended only as its `--llm-on` lane was.
**Approach:** Expand each source node into a short description from its path, siblings, and children; retrieve against concept cards; judge with the U10 contract returning a typed relation. A parent's accepted mapping narrows its children's candidates to that branch first.
**Test scenarios:**
- A leaf whose label is ambiguous alone maps correctly when its parent path is supplied.
- A node with no FOLIO counterpart returns `none`.
- A child's candidates widen beyond the parent's branch when nothing in the branch clears the threshold.
**Verification:** The arm scores on folio-mapper's existing synthetic set beside the incumbent.

---

## Verification Contract

- **folio-resolve gate, on the exact pushed commit:** `uv sync --frozen --extra dev --extra folio`, then `env -u XDG_CACHE_HOME uv run --no-sync pytest -q`, `uv run --no-sync ruff check .`, and `uv run --no-sync mypy`. Report counts and exit status.
- **folio-enrich gate:** in `backend/`, `uv sync --frozen --extra dev`, the spaCy model install the repo's test instructions name, then `uv run --no-sync python -m pytest tests/ -q -p no:cacheprovider`, plus the browser specs under `backend/tests/browser/` with screenshots read by the orchestrator.
- **Review receipt:** a recorded Codex review per pull request, as `CLAUDE.md` requires for folio-resolve.
- **Leak check:** new committed files in folio-resolve pass `eval/run_leakcheck.py` on the home box before merge.
- **No Actions CI** is added or relied on; gates run locally.

## Definition of Done

- H0: Damien has reviewed the sample in the main view, answered the R21 list, and the adjudicated gold and the KTD7 agreement figure are committed.
- H1, H2, H4: each report named in its unit is committed with the ontology hash, the gold version, and the cost figures it cites.
- Every pull request merged with its gate output and review receipt recorded.
- No experimental or abandoned-attempt code remains in any diff.
- No key, private filing text beyond the attributed excerpts, or firm surface string appears in any commit.

