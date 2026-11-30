"""Cross-encoder reranker: reads the question and each candidate together and scores relevance (build guide section 6:
retrieve candidates with hybrid search, rerank, pass the top 5 to the Extractor).

Model: ncbi/MedCPT-Cross-Encoder (public domain, NCBI). A PubMedBERT-size cross-encoder trained on PubMed search logs,
512-token input. Runs locally. Called the way the model card shows (transformers, raw logits): higher = more relevant.
Raw logits matter: a sigmoid on top (what sentence-transformers' CrossEncoder applies by default) saturates at 1.0
for MedCPT's large logits and erases the ranking.
Article text is given as "title. section: text", the format MedCPT was trained on (title + abstract).
"""
import threading
import time

MODEL_NAME = 'ncbi/MedCPT-Cross-Encoder'
MAX_TOKENS = 512
BATCH = 16
_model = None
_lock = threading.Lock()


def model():
    """(tokenizer, model), loaded once."""
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                from transformers import AutoModelForSequenceClassification, AutoTokenizer
                from . import hf
                tok = AutoTokenizer.from_pretrained(MODEL_NAME, token=hf.token())
                mdl = AutoModelForSequenceClassification.from_pretrained(MODEL_NAME, token=hf.token())
                mdl.eval()
                _model = (tok, mdl)
    return _model


def article_text(row: dict) -> str:
    title = (row.get('title') or '').strip()
    section = row.get('section') or ''
    lead = f'{title}. ' if title else ''
    if section and section not in ('abstract', 'summary'):
        lead += f'{section.replace("_", " ")}: '
    return lead + (row.get('text') or '')


def scores(query: str, texts: list) -> list:
    import torch
    tok, mdl = model()
    out = []
    with torch.no_grad():
        for i in range(0, len(texts), BATCH):
            enc = tok([[query, t] for t in texts[i:i + BATCH]], truncation=True, padding=True,
                      return_tensors='pt', max_length=MAX_TOKENS)
            out += mdl(**enc).logits.squeeze(dim=1).tolist()
    return out


# Study-design weight (approved 2026-11-18). MedCPT scores topic match only; it cannot tell a randomized trial from a
# chart review, and on broad switching questions its top scores sit within a few tenths of each other. A P&T committee
# reads randomized and systematic evidence first (the dossier rubric gives evidence support 30%). So a stronger design
# gets a small bonus, which only reorders results whose relevance scores are already within DESIGN_MARGIN.
DESIGN_MARGIN = 0.3
DESIGN_BONUS = {'rct': 1.0, 'systematic': 1.0, 'trial': 0.5, 'other': 0.0}   # fraction of DESIGN_MARGIN


def design(row: dict) -> str:
    """'rct' | 'systematic' | 'trial' | 'other', from PubMed publication types or the trial record."""
    meta = row.get('metadata') or {}
    if row.get('source') == 'pubmed':
        pts = {p.lower() for p in meta.get('publication_types') or []}
        if 'randomized controlled trial' in pts or 'equivalence trial' in pts:
            return 'rct'
        if 'systematic review' in pts or 'meta-analysis' in pts:
            return 'systematic'
        if any(p.startswith('clinical trial') for p in pts):
            return 'trial'
        return 'other'
    if row.get('source') == 'clinicaltrials' and str(meta.get('study_type', '')).upper() == 'INTERVENTIONAL':
        return 'trial'
    return 'other'


# Soft indication filter (approved soft, 2026-11-18): a document about the question's indication (or a parent /
# child of it, e.g. IBD for a Crohn's question) gets INDICATION_BONUS. Nothing is removed; untagged and
# multi-disease documents are never penalized.
INDICATION_BONUS = 0.3


def rerank(query: str, rows: list, k: int = 5, design_weight: bool = False, question_indications: list = None) -> list:
    """Return the top-k of rows by cross-encoder score + study-design bonus (if design_weight) + indication bonus
    (if question_indications). Adds rerank_score (raw logit), design, design_bonus, indication_bonus, final_score,
    pre_rank (incoming rank), rank."""
    from . import indications
    if not rows:
        return []
    t0 = time.time()
    sc = scores(query, [article_text(r) for r in rows])
    designs = [design(r) for r in rows]
    bonus = [DESIGN_MARGIN * DESIGN_BONUS[d] if design_weight else 0.0 for d in designs]
    ind_bonus = [INDICATION_BONUS if question_indications and indications.matches(question_indications, r.get('indications'))
                 else 0.0 for r in rows]
    final = [sc[i] + bonus[i] + ind_bonus[i] for i in range(len(rows))]
    order = sorted(range(len(rows)), key=lambda i: -final[i])[:k]
    out = []
    for new_rank, i in enumerate(order, 1):
        r = dict(rows[i])
        r['pre_rank'] = r.get('rank')
        r['rank'] = new_rank
        r['rerank_score'] = round(float(sc[i]), 3)
        r['design'] = designs[i]
        r['design_bonus'] = round(bonus[i], 3)
        r['indication_bonus'] = round(ind_bonus[i], 3)
        r['final_score'] = round(float(final[i]), 3)
        out.append(r)
    out[0]['rerank_seconds'] = round(time.time() - t0, 2)
    return out
