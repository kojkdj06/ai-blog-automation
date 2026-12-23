"""Offline tests for simplify 2-1b, using the first real post (12/05) as a fixture.

The fixture is a copy with phone numbers replaced; nothing is fetched and no model is called.
"""
from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import re
import unittest

from case_evidence import auto_link, case_related, split_inline_heading
from check_summary import build as build_summary, diagnose
from claim_review import review_claims
from evidence_candidates import CURRENT_METHOD, build_candidates, select_candidate, spans, validate_book
import final_review as fr
import gemini_operating as gemini
import publication
from review_scope import commentary_candidates, confirm_commentary, sentence_scope

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'repro_case_post.json').read_text(encoding='utf-8'))
DAY = date(2026, 12, 5)
MARK = re.compile(r'\s*\[자료 ID: [^\]]+\]')


def make_state(draft=None):
    draft = FIXTURE['draft_body'] if draft is None else draft
    sources = deepcopy(FIXTURE['sources'])
    book = build_candidates(draft, sources, FIXTURE['draft_title'], method=CURRENT_METHOD)
    return dict(draft=draft, draft_title=FIXTURE['draft_title'], manual_sources=sources, topic=FIXTURE['draft_title'],
                references='', active_work_id='w1', evidence_candidates=auto_link(book))


def sentence_rows(state):
    book = state['evidence_candidates']
    return [(row, row['sentence_id'] in book['selections']) for row in book['sentences']]


class AutoLinkTests(unittest.TestCase):
    def test_repro_draft_links_most_fact_sentences_and_leaves_uncited_ones(self):
        state = make_state()
        rows = sentence_rows(state)
        linked = [row for row, flag in rows if flag]
        unlinked = [row for row, flag in rows if not flag]
        self.assertEqual(len(rows), 14)
        self.assertEqual(len(linked), 10)
        self.assertTrue(all('[자료 ID:' in row['text'] for row in linked))
        self.assertTrue(all('[자료 ID:' not in row['text'] for row in unlinked))
        book = state['evidence_candidates']
        self.assertEqual(set(book['auto_links']), set(book['selections']))
        validate_book(book, state['draft'], state['manual_sources'], state['draft_title'])

    def test_every_linked_sentence_cites_the_source_of_its_passage(self):
        state = make_state()
        book = state['evidence_candidates']
        for row, flag in sentence_rows(state):
            if not flag:
                continue
            chosen = next(item for item in row['candidates'] if item['candidate_id'] == book['selections'][row['sentence_id']])
            self.assertIn(chosen['source_id'], row['text'])

    def test_forged_number_is_never_linked(self):
        draft = FIXTURE['draft_body']
        self.assertEqual(draft.count('63%'), 1)
        for forged in ('36%', '630%', '63명'):
            state = make_state(draft.replace('63%', forged))
            row = next(item for item, _ in sentence_rows(state) if forged in item['text'])
            self.assertNotIn(row['sentence_id'], state['evidence_candidates']['selections'], forged)

    def test_forged_date_is_never_linked(self):
        draft = FIXTURE['draft_body']
        self.assertIn('2025년 12월', draft)
        state = make_state(draft.replace('2025년 12월', '2025년 11월'))
        row = next(item for item, _ in sentence_rows(state) if '2025년 11월' in item['text'])
        self.assertNotIn(row['sentence_id'], state['evidence_candidates']['selections'])

    def test_ambiguous_or_uncited_sentence_is_not_linked(self):
        draft = MARK.sub('', FIXTURE['draft_body'])
        state = make_state(draft)
        self.assertEqual(state['evidence_candidates']['selections'], {})

    def test_manual_choice_replaces_the_automatic_link(self):
        state = make_state()
        book = state['evidence_candidates']
        sentence_id = next(iter(book['auto_links']))
        row = next(item for item in book['sentences'] if item['sentence_id'] == sentence_id)
        other = next((item for item in row['candidates'] if item['candidate_id'] != book['auto_links'][sentence_id]), None)
        target = other or row['candidates'][0]
        changed = select_candidate(book, sentence_id, target['candidate_id'])
        self.assertNotIn(sentence_id, changed.get('auto_links', {}))
        self.assertIn(sentence_id, book['auto_links'])  # the input is not modified

    def test_case_article_sentences_are_not_all_held_back(self):
        book = build_candidates(FIXTURE['draft_body'], FIXTURE['sources'], FIXTURE['draft_title'], method=CURRENT_METHOD)
        with_candidates = [row for row in book['sentences'] if row['candidates']]
        self.assertGreaterEqual(len(with_candidates), 10)
        self.assertFalse(case_related('신청 대상은 만 19세 이상입니다.', '신청 대상은 만 19세 이상 청년입니다.'))


class StageTests(unittest.TestCase):
    def finish(self, state):
        local = review_claims(state['draft'], state['manual_sources'], state['draft_title'])
        state['semantic_review'] = local
        state['semantic_result'] = None
        return local, fr.refresh_view(state, local, None)

    def tokens(self, session, stage):
        return tuple(fr.card_epoch(session, item) for item in fr.STAGES[stage][1])

    def test_stages_one_and_two_open_after_commentary_confirmation_and_acknowledgement(self):
        state = make_state()
        local, view = self.finish(state)
        session = view[0]
        self.assertFalse(fr.apply_stage(state, 'source', session.epoch, self.tokens(session, 'source'), local, None))
        eligible = commentary_candidates(state, list(spans(state['draft'])))
        self.assertEqual(len(eligible), 4)
        self.assertTrue(confirm_commentary(state, [start for start, _ in eligible]))
        local, view = self.finish(state)
        session = view[0]
        self.assertTrue(fr._limitation(state, session, view[3]))
        self.assertFalse(fr.apply_stage(state, 'facts', session.epoch, self.tokens(session, 'facts'), local, None))
        self.assertTrue(fr.apply_stage(state, 'source', session.epoch, self.tokens(session, 'source'), local, None))
        local, view = self.finish(state)
        session = view[0]
        fr.acknowledge_limitation(state, session.epoch, local, None)
        local, view = self.finish(state)
        session = view[0]
        self.assertTrue(fr.apply_stage(state, 'facts', session.epoch, self.tokens(session, 'facts'), local, None))

    def test_forged_number_keeps_the_facts_stage_closed(self):
        state = make_state(FIXTURE['draft_body'].replace('63%', '36%'))
        eligible = commentary_candidates(state, list(spans(state['draft'])))
        confirm_commentary(state, [start for start, _ in eligible])
        local, view = self.finish(state)
        session = view[0]
        fr.acknowledge_limitation(state, session.epoch, local, None)
        local, view = self.finish(state)
        session = view[0]
        self.assertFalse(fr.apply_stage(state, 'facts', session.epoch, self.tokens(session, 'facts'), local, None))

    def test_commentary_confirmation_is_refused_for_sentences_with_numbers_or_citations(self):
        state = make_state()
        cited = [(start, text) for start, _, text in spans(state['draft']) if re.search(r'\d|\[자료 ID', text)]
        self.assertTrue(cited)
        self.assertFalse(confirm_commentary(state, [start for start, _ in cited]))
        for start, text in cited:
            self.assertNotEqual(sentence_scope(state, start, text)[0], 'commentary')

    def test_summary_card_counts_linked_sentences_and_lists_only_unlinked(self):
        state = make_state()
        review = review_claims(state['draft'], state['manual_sources'], state['draft_title'])
        summary = build_summary(review, title=state['draft_title'], draft=state['draft'], topic=state['topic'],
                                sources=state['manual_sources'], book=state['evidence_candidates'])
        self.assertEqual(summary['with_evidence'], 10)
        self.assertEqual(summary['auto_linked'], 10)
        self.assertEqual(summary['without_evidence'], 4)
        shown = [item['text'] for item in summary['attention']]
        self.assertFalse(any('[자료 ID:' in text for text in shown))


class SummaryWarningTests(unittest.TestCase):
    def test_only_sentences_repeated_word_for_word_are_reported(self):
        self.assertEqual(diagnose('안내', '같은 안내입니다.\n\n다른 안내입니다.\n같은  안내입니다.')['duplicates'], ['같은 안내입니다.'])
        self.assertEqual(diagnose('안내', '신청은 내일부터입니다.')['duplicates'], [])

    def test_amount_and_date_discrepancies_are_hints_with_normalized_values(self):
        draft = '지원금은 200,000원이며 마감은 2026-05-02입니다.'
        self.assertEqual(diagnose('지원금 20만원, 2026년 5월 2일', draft)['differences'], {})
        diff = diagnose('지원금 30만원, 2026년 5월 3일', draft)['differences']
        self.assertEqual(diff['amount'], (['300000'], ['200000']))
        self.assertEqual(diff['date'], (['5월3일'], ['5월2일']))
        self.assertEqual(diagnose('지원금 20만원', '모집 예정입니다.')['differences'], {})


class PublicationTests(unittest.TestCase):
    def build(self, draft=None, sources=None, title=None):
        return publication.build(title or FIXTURE['draft_title'], FIXTURE['draft_body'] if draft is None else draft,
                                 deepcopy(FIXTURE['sources']) if sources is None else sources, DAY)

    def test_inline_headings_become_h2_and_paragraphs_become_p(self):
        result = self.build()
        self.assertEqual(result.html.count('<h2>'), 2)
        self.assertIn('<h2>행정안전부의 공무원 주도 AI 업무혁신 사례</h2>', result.html)
        self.assertIn('<h2>서울시의 생성형 AI 행정 지원 확대 사례</h2>', result.html)
        self.assertNotIn('##', result.html)
        self.assertNotIn('자료 ID', result.html + result.text)
        for paragraph in re.findall(r'<p>(.*?)</p>', result.html):
            if '기준일' in paragraph or paragraph == '출처':
                continue
            sentences = re.findall(r'[.!?](?:\s|$|\s*\[)', paragraph)
            self.assertLessEqual(len(sentences), 3, paragraph)

    def test_heading_splitter_keeps_the_sentence_that_follows(self):
        self.assertEqual(split_inline_heading('## 서울시의 AI 활용 사례 서울시에서는 63%가 활용합니다.'),
                         ('서울시의 AI 활용 사례', '서울시에서는 63%가 활용합니다.'))

    def test_heading_lines_with_line_breaks_still_work(self):
        result = publication.build('제목', '## 소제목\n\n첫 문장입니다. 둘째 문장입니다.', [], DAY)
        self.assertIn('<h2>소제목</h2><p>첫 문장입니다. 둘째 문장입니다.</p>', result.html)

    def test_citation_numbers_stand_once_at_the_paragraph_end(self):
        result = self.build()
        paragraphs = [p for p in result.text.split('\n\n') if '[' in p and not p.startswith('[')]
        self.assertTrue(paragraphs)
        for paragraph in paragraphs:
            if paragraph.startswith(('핵심 요약', '출처')):
                continue
            body, _, marks = paragraph.rpartition(' ')
            self.assertRegex(marks, r'^(\[\d+\])+$')
            self.assertNotRegex(body, r'\[\d+\]')
            self.assertEqual(len(re.findall(r'\[\d+\]', marks)), len(set(re.findall(r'\[\d+\]', marks))))

    def test_two_sources_in_one_paragraph_give_adjacent_numbers(self):
        a, b = deepcopy(FIXTURE['sources'])
        draft = f'첫 문장입니다. [자료 ID: {a["source_id"]}] 둘째 문장입니다. [자료 ID: {b["source_id"]}] 셋째입니다. [자료 ID: {a["source_id"]}]'
        result = publication.build('제목', draft, [a, b], DAY)
        self.assertIn('첫 문장입니다. 둘째 문장입니다. 셋째입니다. [1][2]', result.text)

    def test_draft_and_sources_are_not_modified(self):
        draft, sources = FIXTURE['draft_body'], deepcopy(FIXTURE['sources'])
        before = deepcopy(sources)
        self.build(draft, sources)
        self.assertEqual(sources, before)
        self.assertIn('[자료 ID: ', draft)

    def test_disclaimer_follows_the_post_type(self):
        self.assertIn('자세한 내용은 아래 공식 자료를 확인하세요.', self.build().text)
        self.assertNotIn('신청·이용 전', self.build().html)
        a = FIXTURE['sources'][0]
        support = publication.build('청년 지원금 신청 방법', f'신청 기간은 12월 31일까지입니다. [자료 ID: {a["source_id"]}]', [a], DAY)
        self.assertIn('신청·이용 전 공식 자료를 확인하세요.', support.text)
        self.assertNotIn('자세한 내용은 아래', support.text)

    def test_summary_box_uses_three_existing_sentences(self):
        result = self.build()
        box = re.search(r'핵심 요약\n((?:- .*\n?)+)', result.text).group(1).strip().splitlines()
        self.assertEqual(len(box), 3)
        plain = ' '.join(MARK.sub('', FIXTURE['draft_body']).split())
        plain = re.sub(r'\s+([.!?])', r'\1', plain)
        for line in box:
            sentence = re.sub(r'(?:\s*\[\d+\])+$', '', line[2:])
            self.assertIn(sentence, plain)
        self.assertIn('<b>핵심 요약</b>', result.html)
        self.assertIn('style="', result.html)
        self.assertNotIn('<script', result.html)

    def test_comparison_table_only_with_two_numeric_pairs_from_the_draft(self):
        result = self.build()
        self.assertIn('<table', result.html)
        rows = publication.comparison_rows(FIXTURE['draft_body'])
        self.assertEqual([(before, after) for _, before, after in rows], [('3~4시간', '1시간 내외'), ('1~3시간', '30분 수준')])
        for _, before, after in rows:
            self.assertIn(before, FIXTURE['draft_body'])
            self.assertIn(after, FIXTURE['draft_body'])
        self.assertEqual(publication.comparison_rows('만족도가 50%에서 60%로 올랐습니다.'), [])
        self.assertNotIn('<table', publication.build('제목', '만족도가 50%에서 60%로 올랐습니다.', [], DAY).html)

    def test_table_keeps_qualifiers_uses_noun_phrase_labels_and_follows_its_paragraph(self):
        rows = publication.comparison_rows(FIXTURE['draft_body'])
        self.assertEqual(rows, [('보고서 작성', '3~4시간', '1시간 내외'), ('자료조사', '1~3시간', '30분 수준')])
        result = self.build()
        table = re.search(r'<table.*?</table>', result.html).group(0)
        for value in ('1시간 내외', '30분 수준', '보고서 작성', '자료조사'):
            self.assertIn('>' + value + '<', table)
        before = result.html[:result.html.index('<table')]
        self.assertTrue(before.endswith('</p>'))
        self.assertIn('30분 수준으로 단축되었습니다', before.rsplit('<p>', 1)[1])
        after = result.html[result.html.index('</table>') + 8:]
        self.assertTrue(after.startswith('<p>공공부문에서'))  # closing paragraphs come after the table
        for word in ('이상', '이하', '가량', '정도'):
            found = publication.comparison_rows(f'처리 시간이 10분에서 3분 {word}로 줄었고, 대기는 5일에서 2일로 줄었습니다.')
            self.assertEqual(found[0][2], f'3분 {word}')

    def test_pair_without_a_findable_item_name_is_left_out(self):
        draft = '10분에서 3분으로 줄었습니다. 대기는 5일에서 2일로 줄었습니다. 신청은 8건에서 9건으로 늘었습니다.'
        self.assertEqual([row[0] for row in publication.comparison_rows(draft)], ['대기', '신청'])
        self.assertEqual(publication.comparison_rows('10분에서 3분으로 줄었습니다. 5일에서 2일로 줄었습니다.'), [])

    def test_summary_prefers_numbers_and_takes_one_per_section_first(self):
        result = self.build()
        box = re.search(r'핵심 요약\n((?:- .*\n?)+)', result.text).group(1).strip().splitlines()
        self.assertEqual(len(box), 3)
        self.assertIn('국정ON', box[0])  # section 1 has no figures: its first cited sentence
        self.assertIn('63%', box[1])     # section 2: a sentence with figures
        self.assertTrue(re.search(r'\d', box[2]))
        self.assertEqual(sum('[1]' in line for line in box), 1)

    def test_republisher_attribution_names_the_original_agency(self):
        result = self.build()
        self.assertIn('행정안전부 보도자료(정책브리핑)', result.text)
        self.assertIn('행정안전부 보도자료(정책브리핑)</li>', result.html)
        self.assertIn('서울특별시', result.text)  # a primary publisher keeps the current label

    def test_republisher_without_a_findable_agency_keeps_the_current_label(self):
        row = deepcopy(FIXTURE['sources'][0])
        row['text'] = '본문에 기관 이름이 없는 안내입니다.'
        self.assertEqual(publication.republisher_attribution(row), '')
        draft = f'문장입니다. [자료 ID: {row["source_id"]}]'
        self.assertIn('정책브리핑(대한민국 정책포털)', publication.build('제목', draft, [row], DAY).text)

    def test_kdi_education_center_page_with_source_line(self):
        row = dict(FIXTURE['sources'][0], url='https://eiec.kdi.re.kr/policy/materialView.do?num=1',
                   text='경제 자료\n\n출처: 기획재정부\n\n본문입니다.')
        self.assertEqual(publication.republisher_attribution(row), '기획재정부(KDI 경제교육·정보센터)')


class GeminiGuideTests(unittest.TestCase):
    def test_guide_requires_blank_lines_around_headings_and_paragraphs(self):
        guide = gemini.GENERATION_GUIDE
        self.assertIn('빈 줄', guide)
        self.assertIn('\\n\\n', guide)
        self.assertIn('2~3문장', guide)


if __name__ == '__main__':
    unittest.main()
