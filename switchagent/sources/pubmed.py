"""PubMed E-utilities: search and fetch abstracts."""
import os
import re
import xml.etree.ElementTree as ET
from datetime import date

from .. import db
from .http import fetch

EUTILS = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils'
_MONTHS = {m: i for i, m in enumerate(['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'], 1)}


def _secret() -> dict:
    db.load_env()
    key = os.environ.get('NCBI_API_KEY')
    return {'api_key': key} if key else {}


def search(term: str, retmax: int = 60) -> list:
    """PMIDs for a PubMed query, most relevant first."""
    data = fetch('pubmed', f'{EUTILS}/esearch.fcgi',
                 {'db': 'pubmed', 'retmode': 'json', 'retmax': retmax, 'sort': 'relevance', 'term': term},
                 secret=_secret())
    return data.get('esearchresult', {}).get('idlist', [])


def fetch_articles(pmids: list) -> list:
    """Parsed articles (with abstracts where PubMed has them) for the given PMIDs."""
    out = []
    for i in range(0, len(pmids), 100):
        batch = pmids[i:i + 100]
        data = fetch('pubmed', f'{EUTILS}/efetch.fcgi',
                     {'db': 'pubmed', 'retmode': 'xml', 'id': ','.join(batch)}, as_text=True, secret=_secret())
        out.extend(parse_articles(data.get('xml', '')))
    return out


def _text(el) -> str:
    return re.sub(r'\s+', ' ', ''.join(el.itertext())).strip() if el is not None else ''


def _pub_date(art):
    pd = art.find('.//Journal/JournalIssue/PubDate')
    if pd is None:
        return None, None
    y = pd.findtext('Year')
    if not y:
        m = re.search(r'(\d{4})', pd.findtext('MedlineDate') or '')
        y = m.group(1) if m else None
    if not y:
        return None, None
    mon = _MONTHS.get((pd.findtext('Month') or '')[:3].title()) or (int(pd.findtext('Month')) if (pd.findtext('Month') or '').isdigit() else None)
    day = pd.findtext('Day')
    try:
        d = date(int(y), mon or 1, int(day) if (day or '').isdigit() else 1)
    except ValueError:
        d = date(int(y), 1, 1)
    return d, ('day' if day else 'month' if mon else 'year')


def parse_articles(xml_text: str) -> list:
    if not xml_text:
        return []
    root = ET.fromstring(xml_text)
    out = []
    for art in root.findall('.//PubmedArticle'):
        pmid = art.findtext('.//MedlineCitation/PMID')
        if not pmid:
            continue
        parts = []
        for at in art.findall('.//Abstract/AbstractText'):
            label, txt = at.get('Label'), _text(at)
            if txt:
                parts.append(f'{label}: {txt}' if label else txt)
        published, precision = _pub_date(art)
        out.append({
            'pmid': pmid,
            'title': _text(art.find('.//ArticleTitle')),
            'abstract': '\n'.join(parts),
            'journal': _text(art.find('.//Journal/Title')),
            'published_on': published, 'date_precision': precision,
            'publication_types': [_text(p) for p in art.findall('.//PublicationTypeList/PublicationType')],
            'doi': next((_text(i) for i in art.findall('.//ArticleIdList/ArticleId') if i.get('IdType') == 'doi'), None),
        })
    return out
