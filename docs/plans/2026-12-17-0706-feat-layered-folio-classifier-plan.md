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
- **Open blockers:** none for H0 and H1. H2's Jev arm needs Damien to store his Jev key with the paste-safe prompt.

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

- R4. A frontier model with full ontology lookup tags the H0 sample in the R16 shape with no cost limit. Where a sample passage comes from the existing benchmark, its tags are also scored against that gold under the strict passage-level rule.
- R19. The H0 sample covers contracts, complaints, answers, motions, briefs, judicial opinions, and timekeeping narratives (transactional, litigation, regulatory, advisory), drawing on real public documents where they exist and on exemplars modeled on folio-enrich's demo items elsewhere.
- R5. For each tag, the frontier model also records the concepts it weighed and rejected, with a one-line reason each.
- R12. Damien can open each H0 passage in the folio-enrich review screen and see the frontier tags in place on the text.
- R13. The review screen shows each tag's near misses, and Damien can swap a tag for one of its near misses, confirm it, or reject it, in one action each.
- R20. The review screen can order tags so the least certain come first, so a short review covers the decisions most likely to be wrong.
- R15. Damien's verdicts are saved as the adjudicated gold, and every later experiment reports against both the original gold and the adjudicated gold.

**H1: candidate lanes**

- R6. Each candidate lane is scored alone and in union for gold recall at 50: string and ruler matching, embedding search over concept cards, a cheap LLM proposer, and top-down descent of the FOLIO tree by a decision model.
- R7. Every candidate carries the list of lanes that produced it, through to the judge and the final output.
- R8. The LLM proposer runs on at least two cheap models from different providers.

**H2: judges**

- R9. One judge contract serves every method: passage, context, candidates with their concept cards and lane provenance go in; a probability per candidate and a no-match probability come out.
- R10. The bake-off scores Jev, Laya without fine-tuning, and a cheap LLM giving yes-or-no probabilities, on a shortlist where the gold concept is guaranteed present. OpenAI's Decisions API joins when access exists.
- R11. Every arm reports strict precision, recall, and F1, the no-match false-positive rate, calibration error after fitting on a held-out fold, and cost per 1,000 passages.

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
- **Outside this work:** any change to folio-enrich's or folio-mapper's production pipeline; sending non-synthetic, non-public text to Jev or any new provider.

### Dependencies / Assumptions

- The folio-enrich review screen can load externally produced tags; whether through its existing gold-session routes or a new import path is a planning question.
- folio-enrich's concept record already has a `backup` state and a source-agreement count; whether near misses reuse them is a planning question.
- The existing synthetic benchmark's gold is passage-level, so it cannot score R18; span-level gold comes from R15.
- Quota-funded runs use headless Claude and Codex; only the Jev arm spends money.
- Claims about Jev, Laya, and the OpenAI Decisions API are vendor or preprint reports and count as unverified until measured here.

### Outstanding Questions

**Deferred to Planning**

- How many documents and tags H0 covers, balancing Damien's review time against statistical power (the working figure is 12 excerpts of 300 to 500 words).
- Which public sources supply the real documents (court opinions, filed motions and complaints, public-company contract exhibits, billing entries filed with fee petitions), and their licence terms.
- Whether tree descent in R6 needs Jev, or can run on a quota-funded cheap LLM for the first reading.

### Sources / Research

- `docs/benchmarks/verifier-ceiling.md`, `docs/benchmarks/verifier-shortlist-depth.md`, `docs/benchmarks/consumer-legacy-comparison.md`
- `docs/plans/2026-09-23-2130-feat-calibrated-shortlist-verifier-plan.md`
- `docs/plans/2026-09-27-1922-feat-retrieval-recall-loss-attribution-plan.md`
- Jev audits: https://arxiv.org/pdf/2612.07552, https://arxiv.org/pdf/2610.36311, https://arxiv.org/pdf/2609.37647
- OpenAI Decisions API coverage: https://pasqualepillitteri.it/en/news/19372/openai-decisions-api-jev
