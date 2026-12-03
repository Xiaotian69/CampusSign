"""U校园答题完整性及截图中的未答完提示回归。"""
import logging
import unittest
from unittest.mock import Mock, patch

from unipus_guard.answer import AnswerEngine
from unipus_guard.answer.fill import FillReport, Layout, QuestionFiller
from unipus_guard.answer.unipus_api import AnswerPayload, AnswerItem
from unipus_guard.config import AnswerConfig


class AnswerIntegrityTests(unittest.TestCase):
    def engine(self):
        engine = AnswerEngine(Mock(), AnswerConfig(mode='api', submit=True))
        engine._ensure_open_id = Mock(return_value=True)
        engine._wait_question = Mock(return_value=True)
        engine.filler = Mock()
        engine.filler.detect.return_value = Layout(kind='blank', inputs=10)
        engine.filler.submit.return_value = (False, '未提交')
        engine._answers_for = Mock(return_value=([f'word{i}' for i in range(10)], 'api'))
        return engine

    def test_partial_fill_never_submits(self):
        engine = self.engine()
        engine.filler.fill.return_value = FillReport(kind='blank', expected=10, filled=0, ok=False)
        with patch('unipus_guard.answer.dismiss_blockers'):
            result = engine.solve()
        engine.filler.submit.assert_not_called()
        self.assertFalse(result.submitted)
        self.assertTrue(any('未填完整' in note for note in result.notes))

    def test_api_answers_are_not_silently_truncated_to_wrong_slot_count(self):
        engine = self.engine()
        del engine._answers_for
        engine._fetch_api = Mock(return_value=AnswerPayload(items=[AnswerItem(index=i, answers=[str(i)]) for i in range(10)]))
        answers, _ = engine._answers_for(Layout(kind='choice', groups=1))
        self.assertEqual(len(answers), 10)

    def test_inputs_take_priority_over_word_bank_choice_group(self):
        filler = QuestionFiller(Mock())
        with patch.object(filler, '_eval', return_value={'inputs': 10, 'groups': 1, 'groupSizes': [10]}):
            layout = filler.detect()
        self.assertEqual(layout.kind, 'blank')
        self.assertEqual(layout.answer_slots, 10)

    def test_partial_answers_do_not_report_complete_fill(self):
        filler = QuestionFiller(Mock())
        with patch('unipus_guard.answer.fill.dismiss_blockers'), \
                patch.object(filler, 'detect', return_value=Layout(kind='blank', inputs=10)), \
                patch.object(filler, '_fill_inputs', return_value=1):
            report = filler.fill(['only-one'])
        self.assertFalse(report.ok)

    def test_llm_mode_does_not_request_platform_answer_identity(self):
        engine = self.engine()
        engine.cfg.mode = 'llm'
        engine.filler.fill.return_value = FillReport(expected=10, filled=10, ok=True)
        with patch('unipus_guard.answer.dismiss_blockers'):
            engine.solve()
        engine._ensure_open_id.assert_not_called()

    def test_llm_parser_rejects_extra_answers_instead_of_truncating(self):
        from unipus_guard.answer.llm import LLMAnswerProvider
        self.assertEqual(LLMAnswerProvider._parse('{"answers":["one","two"]}', 1), [])

    def test_model_error_does_not_log_the_configured_key(self):
        from unipus_guard.answer.llm import LLMAnswerProvider
        key = 'example-private-api-key'
        logger = Mock()
        llm = LLMAnswerProvider(api_keys=[key], logger=logger)
        with patch.object(llm, '_chat', side_effect=RuntimeError('401: '+key)):
            self.assertEqual(llm.answer('example', 'blank', 1), [])
        self.assertNotIn(key, str(logger.warning.call_args_list))
        self.assertNotIn(key, getattr(llm, 'last_error', ''))


if __name__ == '__main__':
    unittest.main()
