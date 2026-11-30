"""Offline tests for the PubMed parser, trial/label parsers and the chunker. No network, no database.

  .venv/bin/python -m unittest tests.test_ingest_parsers -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent import chunker  # noqa: E402
from switchagent.sources import clinicaltrials, labels, pubmed  # noqa: E402

PUBMED_XML = """<?xml version="1.0"?>
<PubmedArticleSet>
 <PubmedArticle><MedlineCitation><PMID Version="1">111</PMID><Article>
  <Journal><JournalIssue><PubDate><Year>2017</Year><Month>Jun</Month><Day>10</Day></PubDate></JournalIssue><Title>Lancet</Title></Journal>
  <ArticleTitle>Switching from <i>originator</i> infliximab to CT-P13 (NOR-SWITCH)</ArticleTitle>
  <Abstract><AbstractText Label="BACKGROUND">Biosimilars are cheaper.</AbstractText>
            <AbstractText Label="FINDINGS">In 482 patients, switching was non-inferior &amp; safe.</AbstractText></Abstract>
  <PublicationTypeList><PublicationType>Randomized Controlled Trial</PublicationType></PublicationTypeList>
 </Article></MedlineCitation>
 <PubmedData><ArticleIdList><ArticleId IdType="doi">10.1/x</ArticleId></ArticleIdList></PubmedData></PubmedArticle>
 <PubmedArticle><MedlineCitation><PMID Version="1">222</PMID><Article>
  <Journal><JournalIssue><PubDate><MedlineDate>2019 Jan-Feb</MedlineDate></PubDate></JournalIssue><Title>J Test</Title></Journal>
  <ArticleTitle>Editorial without abstract</ArticleTitle></Article></MedlineCitation></PubmedArticle>
</PubmedArticleSet>"""


class PubmedParser(unittest.TestCase):
    def setUp(self):
        self.arts = pubmed.parse_articles(PUBMED_XML)

    def test_two_articles_parsed(self):
        self.assertEqual([a['pmid'] for a in self.arts], ['111', '222'])

    def test_title_inline_markup_flattened(self):
        self.assertEqual(self.arts[0]['title'], 'Switching from originator infliximab to CT-P13 (NOR-SWITCH)')

    def test_structured_abstract_keeps_labels_and_entities(self):
        self.assertEqual(self.arts[0]['abstract'],
                         'BACKGROUND: Biosimilars are cheaper.\nFINDINGS: In 482 patients, switching was non-inferior & safe.')

    def test_dates_and_metadata(self):
        a, b = self.arts
        self.assertEqual((a['published_on'].isoformat(), a['date_precision']), ('2017-06-10', 'day'))
        self.assertEqual(b['published_on'].year, 2019)          # MedlineDate fallback
        self.assertEqual(a['publication_types'], ['Randomized Controlled Trial'])
        self.assertEqual(a['doi'], '10.1/x')

    def test_article_without_abstract_gives_no_chunks(self):
        self.assertEqual(chunker.chunk_pubmed(self.arts[1]), [])


class Chunker(unittest.TestCase):
    def test_abstract_is_one_chunk_with_context_outside_text(self):
        (c,) = chunker.chunk_pubmed(pubmed.parse_articles(PUBMED_XML)[0])
        self.assertEqual(c['section'], 'abstract')
        self.assertIn('Lancet, 2017', c['context'])
        self.assertNotIn('Lancet', c['text'])

    def test_long_text_splits_on_sentences_never_mid_sentence(self):
        text = ' '.join(f'Sentence number {i} ends here.' for i in range(400))
        parts = chunker.split_text(text, max_chars=500)
        self.assertGreater(len(parts), 5)
        self.assertTrue(all(len(p) <= 500 for p in parts))
        self.assertTrue(all(p.endswith('here.') for p in parts))
        self.assertEqual(' '.join(parts).split(), text.split())      # nothing lost

    def test_label_chunks_by_section(self):
        lab = {'brand': 'Remicade', 'generic': 'infliximab',
               'sections': {'indications_and_usage': 'Crohn disease.', 'how_supplied': 'Single-dose vial.\n\nStore at 2-8 C.'}}
        chunks = chunker.chunk_label(lab)
        self.assertEqual([c['section'] for c in chunks], ['indications_and_usage', 'how_supplied'])
        self.assertIn('Remicade (infliximab) label', chunks[0]['context'])

    def test_chunk_hash_matches_text(self):
        from switchagent.sources.http import sha256_text
        (c,) = chunker.chunk_pubmed(pubmed.parse_articles(PUBMED_XML)[0])
        self.assertEqual(c['text_sha256'], sha256_text(c['text']))


class TrialAndLabelParsers(unittest.TestCase):
    def test_trial(self):
        study = {'protocolSection': {
            'identificationModule': {'nctId': 'NCT1', 'briefTitle': 'Brief', 'officialTitle': 'Official title'},
            'statusModule': {'overallStatus': 'COMPLETED'},
            'designModule': {'studyType': 'INTERVENTIONAL', 'phases': ['PHASE4'], 'enrollmentInfo': {'count': 482}},
            'descriptionModule': {'briefSummary': 'A switching trial.'},
            'conditionsModule': {'conditions': ['Crohn Disease']},
            'armsInterventionsModule': {'interventions': [{'name': 'CT-P13'}]},
            'outcomesModule': {'primaryOutcomes': [{'measure': 'Disease worsening', 'timeFrame': '52 weeks'}]}}}
        t = clinicaltrials.parse_study(study)
        self.assertEqual((t['nct_id'], t['enrollment'], t['phases']), ('NCT1', 482, ['PHASE4']))
        sections = [c['section'] for c in chunker.chunk_trial(t)]
        self.assertEqual(sections, ['summary', 'outcomes'])

    def test_label_picks_sections_and_date(self):
        rec = {'set_id': 'abc', 'effective_time': '20240131', 'version': '9',
               'openfda': {'brand_name': ['Renflexis'], 'generic_name': ['INFLIXIMAB-ABDA'], 'manufacturer_name': ['Organon']},
               'indications_and_usage': ['Crohn disease'], 'how_supplied': ['Vial', 'Store refrigerated'], 'unrelated': ['x']}
        lab = labels.parse_label(rec, 'BLA761054')
        self.assertEqual(lab['effective'].isoformat(), '2024-01-31')
        self.assertEqual(set(lab['sections']), {'indications_and_usage', 'how_supplied'})
        self.assertEqual(lab['sections']['how_supplied'], 'Vial\nStore refrigerated')


if __name__ == '__main__':
    unittest.main()
