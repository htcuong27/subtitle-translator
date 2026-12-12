import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from live_ocr import LiveOCR, live_options, run_live_ocr
from subtitles import parse_srt, write_srt


def cue(index, text):
    return {'index': str(index), 'text': text,
            'timestamp': f'00:00:{index:02},000 --> 00:00:{index + 1:02},000'}


class LiveOCRTest(unittest.TestCase):
    def test_streams_edits_deletes_and_reuses_translation(self):
        with TemporaryDirectory() as temp:
            destination = Path(temp)
            (destination / 'outputs').mkdir()
            live = LiveOCR(destination, 'ep', 'vi')
            source = destination / 'outputs' / 'ep.zh.srt'
            raw = [cue(1, '走吧'), cue(2, '你好'), cue(3, '关注本账号')]
            rules = [
                {'scope': 'source', 'action': 'delete', 'word': '关注本账号', 'replacement': ''},
                {'scope': 'translation', 'action': 'replace', 'word': 'Chào', 'replacement': 'Xin chào'},
            ]
            options = {**live_options('Giữ tên nhân vật.', rules), 'token': 'a'}
            identity = {'sha256': 'video'}
            received, edited = threading.Event(), threading.Event()

            def translate(batch, *, connection, on_result, **kwargs):
                self.assertEqual(connection[1]['live_prompt'], options['prompt'])
                self.assertEqual([item['index'] for item in batch], ['1'])
                on_result('1', 'Chào bạn')
                received.set()
                if not edited.wait(4):
                    raise RuntimeError('OCR did not edit while translation was running.')

            def scan(add):
                add(raw[0])
                self.assertTrue(received.wait(4))
                self.assertEqual(live.snapshot()['rows']['1']['translation'], 'Xin chào bạn')
                live.change('a', '1', 'edit', 'Chào nhé!')
                add(raw[1])
                with self.assertRaisesRegex(ValueError, 'đã dịch'):
                    live.change('a', '2', 'edit', 'Không hợp lệ')
                live.change('a', '2', 'delete')
                add(raw[2])
                edited.set()
                self.assertFalse(live.output.exists())
                write_srt(raw, source)

            with patch('live_ocr.translation_profile', return_value=('gemini', {})), \
                 patch('live_ocr.translate_batch', side_effect=translate) as translate_mock:
                run_live_ocr(live, source, options, identity, 'Vietnamese', scan)
                run_live_ocr(live, source, {**options, 'token': 'b'}, identity, 'Vietnamese', scan)
                translate_mock.assert_called_once()
            self.assertEqual(parse_srt(live.output.read_text()), [cue(1, 'Chào nhé!')])
            (destination / 'burn.done').touch()
            with self.assertRaisesRegex(ValueError, 'thay đổi'):
                live.change('a', '1', 'edit', 'Lượt cũ', finished=True)
            live.change('b', '1', 'edit', 'Đi thôi', finished=True)
            self.assertEqual(parse_srt(live.output.read_text()), [cue(1, 'Đi thôi')])
            self.assertFalse((destination / 'burn.done').exists())

    def test_retry_requests_only_missing_ids_and_reapplies_changed_rules(self):
        with TemporaryDirectory() as temp:
            destination = Path(temp)
            (destination / 'outputs').mkdir()
            live = LiveOCR(destination, 'ep', 'vi')
            source = destination / 'outputs' / 'ep.zh.srt'
            write_srt([cue(1, '好'), cue(2, '再见')], source)
            options = {**live_options('', []), 'token': 'first'}

            def partial(batch, *, on_result, **kwargs):
                on_result(batch[0]['index'], 'Được')
                raise RuntimeError('Thiếu câu 2')

            with patch('live_ocr.translation_profile', return_value=('gemini', {})), \
                 patch('live_ocr.translate_batch', side_effect=partial):
                with self.assertRaisesRegex(RuntimeError, 'chưa dịch'):
                    run_live_ocr(live, source, options, {}, 'Vietnamese', None)
            self.assertFalse(live.output.exists())

            def retry(batch, *, on_result, **kwargs):
                self.assertEqual([row['index'] for row in batch], ['2'])
                on_result('2', 'Tạm biệt')

            with patch('live_ocr.translation_profile', return_value=('gemini', {})), \
                 patch('live_ocr.translate_batch', side_effect=retry):
                run_live_ocr(live, source, {**options, 'token': 'retry'}, {}, 'Vietnamese', None)
            rules = [{'scope': 'both', 'action': 'replace', 'word': 'Tạm biệt', 'replacement': 'Hẹn gặp lại'}]
            with patch('live_ocr.translate_batch') as request:
                run_live_ocr(live, source, {**options, 'token': 'rules', 'rules': rules}, {}, 'Vietnamese', None)
                request.assert_not_called()
            self.assertEqual([row['text'] for row in parse_srt(live.output.read_text())], ['Được', 'Hẹn gặp lại'])

    def test_changing_exclusions_rescans_and_reuses_unchanged_cues(self):
        with TemporaryDirectory() as temp:
            destination = Path(temp)
            (destination / 'outputs').mkdir()
            live = LiveOCR(destination, 'ep', 'vi')
            source = destination / 'outputs' / 'ep.zh.srt'
            keep, remove = cue(1, '你好'), cue(2, '关注本账号')
            write_srt([keep, remove], source)
            options = {**live_options('', []), 'token': 'original'}
            identity = {'sha256': 'video', 'ocr_regions': '{"regions":[[0,1,0,1]]}'}

            def translate(batch, *, on_result, **kwargs):
                for row in batch:
                    on_result(row['index'], 'Bản dịch ' + row['index'])

            with patch('live_ocr.translation_profile', return_value=('gemini', {})), \
                 patch('live_ocr.translate_batch', side_effect=translate):
                run_live_ocr(live, source, options, identity, 'Vietnamese', None)

            def rescan(add):
                add(keep)
                write_srt([keep], source)

            updated = {**identity, 'ocr_regions': '{"regions":[[0,1,0,1]],"exclude":[[0,0.5,0,0.5]]}'}
            with patch('live_ocr.translate_batch') as request:
                run_live_ocr(live, source, {**options, 'token': 'crop'}, updated, 'Vietnamese', rescan)
                request.assert_not_called()
            self.assertEqual(parse_srt(live.output.read_text()), [cue(1, 'Bản dịch 1')])

    def test_failed_translation_row_can_be_edited_manually(self):
        with TemporaryDirectory() as temp:
            destination = Path(temp)
            (destination / 'outputs').mkdir()
            live = LiveOCR(destination, 'ep', 'vi')
            source = destination / 'outputs' / 'ep.zh.srt'
            write_srt([cue(1, '好'), cue(2, '再见')], source)
            options = {**live_options('', []), 'token': 'err'}

            def partial(batch, *, on_result, **kwargs):
                on_result(batch[0]['index'], 'Được')
                raise RuntimeError('Model 503')

            with patch('live_ocr.translation_profile', return_value=('gemini', {})), \
                 patch('live_ocr.translate_batch', side_effect=partial):
                with self.assertRaisesRegex(RuntimeError, 'chưa dịch'):
                    run_live_ocr(live, source, options, {'sha256': 'v'}, 'Vietnamese', None)

            snapshot = live.change('err', '2', 'edit', 'Tạm biệt nhé')
            self.assertEqual(snapshot['rows']['2']['translation'], 'Tạm biệt nhé')
            self.assertTrue(snapshot['rows']['2']['edited'])
            self.assertNotIn('error', snapshot['rows']['2'])

            with patch('live_ocr.translate_batch') as request:
                run_live_ocr(live, source, {**options, 'token': 'done'}, {'sha256': 'v'}, 'Vietnamese', None)
                request.assert_not_called()
            self.assertEqual([row['text'] for row in parse_srt(live.output.read_text())], ['Được', 'Tạm biệt nhé'])

    def test_daily_quota_error_stops_further_api_calls_in_live_run(self):
        from gemini import TranslationUnavailable

        with TemporaryDirectory() as temp:
            destination = Path(temp)
            (destination / 'outputs').mkdir()
            live = LiveOCR(destination, 'ep', 'vi')
            source = destination / 'outputs' / 'ep.zh.srt'
            raw = [cue(i, f'句{i}') for i in range(1, 5)]
            write_srt(raw, source)
            options = {**live_options('', []), 'token': 'quota'}
            calls = []

            def fail_daily(batch, **kwargs):
                calls.append([item['index'] for item in batch])
                raise TranslationUnavailable('Hết hạn mức ngày', 429, daily_limit=True)

            with patch('live_ocr.BATCH_MAX_ITEMS', 2), \
                 patch('live_ocr.translation_profile', return_value=('gemini', {})), \
                 patch('live_ocr.translate_batch', side_effect=fail_daily):
                with self.assertRaisesRegex(RuntimeError, 'Hết hạn mức ngày'):
                    run_live_ocr(live, source, options, {'sha256': 'v'}, 'Vietnamese', None)
            self.assertEqual(len(calls), 1)
            rows = live.snapshot()['rows']
            self.assertTrue(all('Hết hạn mức ngày' in rows[str(i)]['error'] for i in range(1, 5)))
