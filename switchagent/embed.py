"""Embeddings stored in pgvector, one table per embedding model (evidence.chunk_embedding_<tag>).

A chunk is stored and quoted whole, but embedded as one or more windows so no window exceeds the model's input
limit. Windows are split on sentence boundaries and checked with the model's own tokenizer, so nothing is silently
truncated. Each window carries the chunk's short context header (title, journal, year).

Models (ENCODERS):
  pubmedbert_768  NeuML/pubmedbert-base-embeddings. One model for questions and documents. The context header is
                  prefixed to the text. Vectors L2-normalized, compared by cosine (pgvector <=>). Kept for comparison.
  medcpt_768      ncbi/MedCPT-Query-Encoder (questions, max 64 tokens) + ncbi/MedCPT-Article-Encoder (documents,
                  given as the pair [context header, text] the way the model card shows). Raw [CLS] vectors, compared
                  by inner product (pgvector <#>), the scoring MedCPT was trained with. ACTIVE since 2026-11-18 (acceptance
                  test v4: better first stage than PubMedBERT on every measure).
The active model is the row marked is_active in evidence.embedding_model (scripts/evidence/set_active_model.py).
"""
import re
import threading
import time

from . import chunker, db

MODEL_NAME = 'NeuML/pubmedbert-base-embeddings'
TAG = 'pubmedbert_768'
DIMS = 768
START_CHARS = 1800        # first-try window size; windows are halved until they fit
MAX_TOKENS = 500          # hard ceiling per window, below the models' 512 (special tokens included)
CONTEXT_CHARS = 200       # context header cap
_model = None
token_counts = []         # filled while building windows; used for the run report
_model_lock = threading.Lock()


# ------------------------------------------------------------------ PubMedBERT (sentence-transformers)
def model():
    global _model
    if _model is None:
        with _model_lock:              # the server warms the model in a thread; load it only once
            if _model is None:
                from sentence_transformers import SentenceTransformer
                from . import hf
                _model = SentenceTransformer(MODEL_NAME, token=hf.token())
    return _model


def embed_texts(texts: list, batch_size: int = 16):
    """PubMedBERT vectors (normalized) for plain strings: documents windows or questions."""
    return model().encode(texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False,
                          convert_to_numpy=True)


class PubMedBERT:
    tag, model_name, dims, distance, provider = TAG, MODEL_NAME, DIMS, 'cosine', 'local-sentence-transformers'

    def count(self, context, piece):
        t = f'{context}\n{piece}' if context else piece
        return len(model().tokenizer(t, add_special_tokens=True, truncation=False)['input_ids'])

    def window(self, context, piece):
        return f'{context}\n{piece}' if context else piece

    def docs(self, windows):
        return embed_texts(windows)

    def query(self, text):
        return embed_texts([text])[0]

    def loaded(self):
        return _model is not None


# ------------------------------------------------------------------ MedCPT (transformers, two encoders)
class MedCPT:
    tag, dims, distance, provider = 'medcpt_768', 768, 'inner_product', 'local-transformers'
    model_name = 'ncbi/MedCPT-Article-Encoder + ncbi/MedCPT-Query-Encoder'
    ARTICLE, QUERY, QUERY_MAX = 'ncbi/MedCPT-Article-Encoder', 'ncbi/MedCPT-Query-Encoder', 64

    def __init__(self):
        self._art = self._qry = None
        self._lock = threading.Lock()

    def _load(self, which):
        with self._lock:
            if which == 'art' and self._art is None:
                from transformers import AutoModel, AutoTokenizer
                from . import hf
                t = hf.token()
                self._art = (AutoTokenizer.from_pretrained(self.ARTICLE, token=t),
                             AutoModel.from_pretrained(self.ARTICLE, token=t).eval())
            if which == 'qry' and self._qry is None:
                from transformers import AutoModel, AutoTokenizer
                from . import hf
                t = hf.token()
                self._qry = (AutoTokenizer.from_pretrained(self.QUERY, token=t),
                             AutoModel.from_pretrained(self.QUERY, token=t).eval())
        return self._art if which == 'art' else self._qry

    def count(self, context, piece):
        tok, _ = self._load('art')
        return len(tok(context or '', piece, add_special_tokens=True, truncation=False)['input_ids'])

    def window(self, context, piece):
        return (context or '', piece)

    def docs(self, windows, batch=16):
        import torch
        tok, mdl = self._load('art')
        out = []
        with torch.no_grad():
            for i in range(0, len(windows), batch):
                enc = tok([list(w) for w in windows[i:i + batch]], truncation=True, padding=True,
                          return_tensors='pt', max_length=512)
                out += mdl(**enc).last_hidden_state[:, 0, :].tolist()
        return out

    def query(self, text):
        import torch
        tok, mdl = self._load('qry')
        with torch.no_grad():
            enc = tok([text], truncation=True, padding=True, return_tensors='pt', max_length=self.QUERY_MAX)
            return mdl(**enc).last_hidden_state[:, 0, :][0].tolist()

    def loaded(self):
        return self._qry is not None


ENCODERS = {e.tag: e for e in (PubMedBERT(), MedCPT())}


_active = {'tag': None, 'at': 0.0}


def active_tag() -> str:
    """The model search uses: the row marked is_active in evidence.embedding_model (cached 60 s), else PubMedBERT."""
    if _active['tag'] and time.time() - _active['at'] < 60:
        return _active['tag']
    try:
        r = db.query('SELECT tag FROM evidence.embedding_model WHERE is_active')
        tag = r[0]['tag'] if r and r[0]['tag'] in ENCODERS else TAG
    except Exception:  # noqa: BLE001 - no database: fall back rather than fail
        tag = TAG
    _active.update(tag=tag, at=time.time())
    return tag


def set_active(tag: str) -> None:
    encoder(tag)
    if not db.query('SELECT 1 FROM evidence.embedding_model WHERE tag = %s', (tag,)):
        raise ValueError(f'{tag} has no embedding table yet; run scripts/evidence/embed_chunks.py --tag {tag} first')
    db.query('UPDATE evidence.embedding_model SET is_active = (tag = %s)', (tag,))
    _active.update(tag=tag, at=time.time())


def registered_tags() -> list:
    return [r['tag'] for r in db.query('SELECT tag FROM evidence.embedding_model ORDER BY created_at') if r['tag'] in ENCODERS]


def encoder(tag: str = None):
    tag = tag or active_tag()
    if tag not in ENCODERS:
        raise ValueError(f'unknown embedding model tag {tag!r}; known: {sorted(ENCODERS)}')
    return ENCODERS[tag]


# ------------------------------------------------------------------ windows
def _split_half(text: str):
    """Split near the middle, preferring a sentence boundary, else whitespace."""
    mid = len(text) // 2
    spans = [m.end() for m in re.finditer(r'(?<=[.!?])\s+', text)]
    cut = min(spans, key=lambda i: abs(i - mid)) if spans and abs(min(spans, key=lambda i: abs(i - mid)) - mid) < len(text) * 0.4 else None
    if cut is None:
        sp = [m.start() for m in re.finditer(r'\s', text)]
        cut = min(sp, key=lambda i: abs(i - mid)) if sp else mid
    a, b = text[:cut].strip(), text[cut:].strip()
    return (a, b) if a and b else (text[:mid], text[mid:])


def windows_for(text: str, context: str = None, tag: str = None) -> list:
    """Embedding inputs for one chunk, each guaranteed <= MAX_TOKENS tokens with its context header included.
    PubMedBERT: strings. MedCPT: (context, piece) pairs."""
    enc = encoder(tag)
    prefix = (context or '')[:CONTEXT_CHARS].strip()
    out = []

    def fit(piece):
        n = enc.count(prefix, piece)
        if n <= MAX_TOKENS or len(piece) < 120:
            token_counts.append(n)
            out.append(enc.window(prefix, piece))
            return
        a, b = _split_half(piece)
        fit(a)
        fit(b)

    for piece in chunker.split_text(text, START_CHARS):
        fit(piece)
    return out


def vec_literal(v) -> str:
    return '[' + ','.join(f'{float(x):.7f}' for x in v) + ']'


# ------------------------------------------------------------------ tables
def ensure_table(tag: str = None, activate: bool = None) -> str:
    """Create the model's table on first use. activate: True/False sets is_active (only one model may be active);
    None leaves it alone, except that the first model ever registered becomes active."""
    enc = encoder(tag)
    tag = enc.tag
    if not db.query('SELECT 1 FROM evidence.embedding_model WHERE tag = %s', (tag,)):
        db.query('SELECT evidence.create_embedding_table(%s, %s, %s, %s)', (tag, enc.provider, enc.model_name, enc.dims))
        db.query('UPDATE evidence.embedding_model SET distance = %s WHERE tag = %s', (enc.distance, tag))
        if not db.query('SELECT 1 FROM evidence.embedding_model WHERE is_active'):
            activate = True if activate is None else activate
    if activate:
        db.query('UPDATE evidence.embedding_model SET is_active = (tag = %s)', (tag,))
    return f'evidence.chunk_embedding_{tag}'


def embed_pending(log=print, tag: str = None, insert_batch: int = 200) -> dict:
    """Embed every chunk that has no vectors yet for this model (default: the active one). Safe to re-run."""
    enc = encoder(tag)
    tag = enc.tag
    table = ensure_table(tag)
    rows = db.query(f'SELECT c.chunk_id, c.text, c.context FROM evidence.chunk c '
                    f'WHERE NOT EXISTS (SELECT 1 FROM {table} e WHERE e.chunk_id = c.chunk_id) ORDER BY c.chunk_id')
    log(f'{len(rows)} chunks to embed with {tag} ({enc.model_name}); loading model ...')
    t0 = time.time()
    token_counts.clear()
    items = []                                     # (chunk_id, part, window)
    for r in rows:
        for part, w in enumerate(windows_for(r['text'], r['context'], tag)):
            items.append((r['chunk_id'], part, w))
    log(f'  model loaded and windows built in {time.time() - t0:.1f}s')
    if not items:
        log('  nothing to embed')
        return {'tag': tag, 'chunks': 0, 'windows': 0, 'max_tokens': 0, 'seconds': 0.0}
    log(f'  {len(items)} windows; tokens per window: max {max(token_counts)}, '
        f'mean {sum(token_counts) / len(token_counts):.0f}')
    t1 = time.time()
    done = 0
    for i in range(0, len(items), insert_batch):
        batch = items[i:i + insert_batch]
        vecs = enc.docs([b[2] for b in batch])
        params = [(b[0], b[1], vec_literal(v)) for b, v in zip(batch, vecs)]

        def tx(conn, params=params):
            with conn.cursor() as cur:
                cur.executemany(f'INSERT INTO {table} (chunk_id, part, embedding) VALUES (%s, %s, %s::vector)', params)
        db.run_in_tx(tx)
        done += len(batch)
        log(f'  embedded {done}/{len(items)} windows ({time.time() - t1:.0f}s)')
    return {'tag': tag, 'chunks': len(rows), 'windows': len(items), 'max_tokens': max(token_counts),
            'seconds': round(time.time() - t1, 1)}
