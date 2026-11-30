"""D9 (Phase 8.0): one study design per study.

Two sources can disagree: the search's design tag (PubMed publication types: rct / systematic / trial / other) and
the Extractor's design field (RCT / extension / observational / registry / systematic_review / other), which the
Verifier grades against the abstract. Rule (fixed before Phase 8's evidence scoring):

  1. The Extractor's design counts when the Verifier marked it VERIFIED (it is read from the abstract itself).
  2. PARTIAL: the Extractor's design still counts, marked partial (the Verifier's qualifier is kept).
  3. Otherwise (UNSUPPORTED, CONTRADICTED, NOT_FOUND, not verified or not reported) the PubMed tag counts.
  4. When both exist and fall in different evidence tiers, the study carries a design_conflict flag with both values,
     shown to the pharmacist. The design is never averaged or upgraded to the stronger of the two.

Evidence tiers (used by the Phase 8 product score): randomized 3 · extension of a randomized trial 2 ·
systematic review 2 · other clinical trial 2 · observational / registry 1 · other 0.
"""

FROM_EXTRACTOR = {'RCT': 'rct', 'extension': 'extension', 'observational': 'observational', 'registry': 'registry',
                  'systematic_review': 'systematic', 'other': 'other'}
FROM_TAG = {'rct': 'rct', 'systematic': 'systematic', 'trial': 'trial', 'other': None}   # PubMed 'other' says nothing
TIER = {'rct': 3, 'extension': 2, 'systematic': 2, 'trial': 2, 'observational': 1, 'registry': 1, 'other': 0}


def resolve_design(extracted=None, verdict=None, tag=None, qualifier=None) -> dict:
    """extracted: the Extractor's design value; verdict: the Verifier's status for that field; tag: the search's
    design tag. Returns {'design', 'tier', 'source', 'partial', 'conflict', 'qualifier'}."""
    ext = FROM_EXTRACTOR.get(extracted) if extracted and extracted != 'not reported' else None
    tg = FROM_TAG.get(tag) if tag else None
    if ext and verdict in ('VERIFIED', 'PARTIAL'):
        design, source, partial = ext, 'extractor', verdict == 'PARTIAL'
    elif tg:
        design, source, partial = tg, 'pubmed_type', False
    elif ext and verdict is None:
        design, source, partial = ext, 'extractor_unverified', True
    else:
        design, source, partial = 'other', 'none', False
    conflict = None
    if ext and tg and TIER[ext] != TIER[tg]:
        conflict = {'extractor': ext, 'extractor_verdict': verdict, 'pubmed_type': tg}
    return {'design': design, 'tier': TIER[design], 'source': source, 'partial': partial, 'conflict': conflict,
            'qualifier': qualifier if partial and source == 'extractor' else None}
