import unittest
from contextlib import chdir
from unittest.mock import Mock, patch
import engine
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory

from engine import copy_srt_timing
from recognition import _split_whisper_by_gaps, prepare_ocr_frame, read_white_horizontal_text
from subtitles import format_timestamp_srt


class SubtitleTimingTest(unittest.TestCase):

    def test_ocr_only_passes_regions_and_writes_subtitles(self):
        import numpy as np
        from recognition import transcribe_video_ocr

        cap, fine_cap = Mock(), Mock()
        cap.get.return_value = 10
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        frame[75:80, 30:35] = 255
        cap.read.return_value = (True, frame)
        config = {'regions': [[0.7, 0.9, 0.1, 0.9]]}
        with TemporaryDirectory() as directory, \
             patch('recognition._ocr_engine', return_value=Mock()), \
             patch('recognition._get_video_info', return_value=(10, 1, 100, 100)), \
             patch('cv2.VideoCapture', side_effect=[cap, fine_cap]), \
             patch('recognition.read_white_horizontal_text', return_value=[('你好', 0.9)]) as read:
            output = Path(directory) / 'out.srt'
            on_cue = Mock()
            transcribe_video_ocr(Path('input.mp4'), output, ocr_config=config, on_cue=on_cue)
            self.assertEqual(read.call_args.args[0].shape, (20, 80, 3))
            read.assert_called_once()
            on_cue.assert_called_once()
            fine_cap.release.assert_called_once()
            self.assertIn('你好', output.read_text())
            self.assertIn('00:00:00,000 --> 00:00:01,000', output.read_text())
            cap.release.assert_called_once()



    def test_white_subtitle_with_bright_background_and_watermark(self):
        import numpy as np

        crop = np.zeros((24, 40, 3), dtype=np.uint8)
        crop[4:20, 4:34:4] = (140, 220, 250)
        crop[4:20, 6:28:6] = (255, 255, 255)
        box = [[2, 2], [36, 2], [36, 21], [2, 21]]
        ocr = Mock(return_value=([(box, '宋制片nju.one', .99)], None))
        self.assertEqual(read_white_horizontal_text(crop, ocr), [('宋制片', .99)])
        for raw, cleaned in [('地址我发你mju.one', '地址我发你'),
                             ('宋澜这个人很务实one', '宋澜这个人很务实'),
                             ('duanju.b', ''), ('duanju. OK', 'OK'), ('someone', 'someone')]:
            ocr.return_value = ([(box, raw, .99)], None)
            self.assertEqual(read_white_horizontal_text(crop, ocr), [(cleaned, .99)] if cleaned else [])
        ocr.return_value = ([(box, '地址我发你Tvu.one', .3)], None)
        clean_crop = crop.copy()
        clean_crop[:, 4:34:4] = (0, 0, 0)
        clean_crop[4:20, 6:28:6] = (255, 255, 255)
        self.assertEqual(read_white_horizontal_text(clean_crop, ocr), [])
        self.assertEqual(read_white_horizontal_text(clean_crop, ocr, {'backend': 'vision'}), [('地址我发你', .3)])
        ocr.return_value = ([(box, '宋制片', .70)], None)
        self.assertEqual(read_white_horizontal_text(crop, ocr), [])

    def test_exclusion_masks_intersection_in_local_crop_coordinates(self):
        import numpy as np
        from recognition import subtitle_crops

        frame = np.full((100, 100, 3), 255, dtype=np.uint8)
        config = engine.parse_ocr_config({'regions': [[.5, .9, .1, .8]],
                                          'exclude': [[.4, .6, 0, .2]]})
        [cropped] = subtitle_crops(frame, config, None)
        self.assertEqual(cropped.shape, (40, 70, 3))
        self.assertFalse(cropped[:10, :10].any())
        self.assertTrue((cropped[10:, :] == 255).all())
        self.assertTrue((frame == 255).all())

    def test_multiple_ocr_regions_mask_outside_without_changing_source(self):
        import numpy as np
        frame = np.full((100, 100, 3), 255, dtype=np.uint8)
        config = engine.parse_ocr_config({'regions': [[0.1,0.3,0.1,0.9], [0.7,0.9,0.1,0.9]]})
        masked = prepare_ocr_frame(frame, config)
        self.assertTrue((masked[12:18,72:88] == 255).all())
        self.assertTrue((masked[72:88,12:88] == 255).all())
        self.assertTrue((masked[40:60] == 0).all())
        self.assertTrue((frame == 255).all())
        for config in ({'regions': []}, {'regions': [[0.5,0.1,0,1]]},
                       {'regions': [[0,1,0,2]]}):
            with self.assertRaises(ValueError):
                engine.parse_ocr_config(config)

    def test_existing_translation_skips_recognition_and_api_for_all_modes(self):
        with TemporaryDirectory() as directory, chdir(directory):
            Path('ep.mp4').touch()
            Path('outputs').mkdir()
            subtitle = Path('outputs/ep.vi.srt')
            content = '1\n00:00:01,000 --> 00:00:02,000\nXin chào\n'
            subtitle.write_text(content)
            def export(video, srt, output, **options):
                output.write_bytes(b'exported')

            with patch('engine.check_binary'), patch('engine.probe_subtitle_streams') as probe, \
                 patch('engine.translate_srt') as translate, \
                 patch('engine.add_soft_subtitle_to_video', side_effect=export) as soft, \
                 patch('engine.burn_subtitle_to_video', side_effect=export) as burn:
                for mode in ['srt', 'soft', 'burn', 'srt_burn']:
                    with patch('sys.argv', ['engine.py', '--input', 'ep.mp4', '--mode', mode]):
                        engine.main()
                probe.assert_not_called()
                translate.assert_not_called()
                soft.assert_called_once()
                self.assertEqual(burn.call_count, 2)
                self.assertEqual(subtitle.read_text(), content)

    def test_existing_chinese_srt_survives_failed_translation_and_ocr_only_retry(self):
        with TemporaryDirectory() as directory, chdir(directory):
            Path('ep.mp4').touch()
            Path('outputs').mkdir()
            source = Path('outputs/ep.zh.srt')
            content = '1\n00:00:01,000 --> 00:00:02,000\n你好\n'
            source.write_text(content)
            argv = ['engine.py', '--input', 'ep.mp4', '--ocr-only']
            with patch('sys.argv', argv), patch('engine.check_binary'), \
                 patch('engine.transcribe_video_ocr') as ocr, patch('engine.translate_batch') as api:
                api.side_effect = RuntimeError('API error')
                with self.assertRaisesRegex(RuntimeError, 'API error'):
                    engine.main()
                self.assertTrue(Path('zh.done').is_file())
                self.assertFalse(Path('srt.done').exists())
                api.side_effect = None
                api.return_value = ['Xin chào']
                engine.main()
                engine.main()
                self.assertEqual(api.call_count, 2)
                ocr.assert_not_called()
                self.assertTrue(Path('srt.done').is_file())
                self.assertEqual(source.read_text(), content)



    def test_translation_preserves_source_text(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'zh.srt'
            output = Path(directory) / 'vi.srt'
            source.write_text('1\n00:00:01,000 --> 00:00:02,000\n你好 example.test\n')
            with patch('engine.translate_batch', return_value=['Xin chào example.test']) as api:
                engine.translate_srt(source, output)
            self.assertEqual(api.call_args.args[0][0]['text'], '你好 example.test')
            self.assertIn('Xin chào example.test', output.read_text())

    def test_interrupted_srt_write_does_not_publish_partial_translation(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'zh.srt'
            output = Path(directory) / 'vi.srt'
            source.write_text('1\n00:00:01,000 --> 00:00:02,000\n你好\n')

            def interrupted_write(items, path):
                path.write_text('partial')
                raise OSError('interrupted')

            with patch('engine.translate_batch', return_value=['Xin chào']), \
                 patch('engine.write_srt', side_effect=interrupted_write):
                with self.assertRaises(OSError):
                    engine.translate_srt(source, output)
            self.assertFalse(output.exists())

    def test_splits_long_silence_between_words(self):
        segment = SimpleNamespace(start=0, end=8, text="你好", words=[
            SimpleNamespace(start=1, end=2, word="你"),
            SimpleNamespace(start=5, end=6, word="好"),
        ])
        self.assertEqual(_split_whisper_by_gaps([segment]), [
            {"start": 1, "end": 2, "text": "你"},
            {"start": 5, "end": 6, "text": "好"},
        ])

    def test_splits_vietnamese_without_removing_word_spacing(self):
        segment = SimpleNamespace(start=0, end=6, text="Xin chào, các bạn", words=[
            SimpleNamespace(start=0, end=.4, word=" Xin"),
            SimpleNamespace(start=.4, end=.8, word=" chào,"),
            SimpleNamespace(start=2, end=2.4, word=" các"),
            SimpleNamespace(start=2.4, end=3, word=" bạn"),
        ])
        self.assertEqual(_split_whisper_by_gaps([segment], language='vi'), [
            {'start': 0, 'end': .8, 'text': 'Xin chào,'},
            {'start': 2, 'end': 3, 'text': 'các bạn'},
        ])

    def test_whisper_translation_uses_source_language_and_english_word_spacing(self):
        from recognition import _recognize_speech
        model = Mock()
        model.transcribe.return_value = ([], None)
        with patch('faster_whisper.WhisperModel', return_value=model), \
             patch('recognition._split_whisper_by_gaps', return_value=[]) as split:
            _recognize_speech(Path('sample.mp4'), 'vi', task='translate')
        self.assertEqual(model.transcribe.call_args.kwargs['task'], 'translate')
        self.assertEqual(model.transcribe.call_args.kwargs['language'], 'vi')
        self.assertEqual(split.call_args.kwargs['language'], 'en')

    def test_rounds_srt_timestamp_without_losing_a_millisecond(self):
        self.assertEqual(format_timestamp_srt(1.9996), "00:00:02,000")

    def test_updates_timing_without_changing_translation(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.srt"
            translated = Path(directory) / "translated.srt"
            source.write_text("1\n00:00:02,000 --> 00:00:03,000\n你好\n", encoding="utf-8")
            translated.write_text("1\n00:00:01,000 --> 00:00:09,000\nXin chào\n", encoding="utf-8")

            copy_srt_timing(source, translated)

            self.assertEqual(
                translated.read_text(encoding="utf-8"),
                "1\n00:00:02,000 --> 00:00:03,000\nXin chào\n\n",
            )

    def test_parse_crop_box_ratios_and_pixels(self):
        # Default fallback
        y1, y2, x1, x2 = engine.parse_crop_box(None, 1000, 2000)
        self.assertEqual((y1, y2, x1, x2), (1560, 1920, 120, 880))

        # Percentage ratios
        y1, y2, x1, x2 = engine.parse_crop_box("0.5, 0.8, 0.2, 0.9", 1000, 2000)
        self.assertEqual((y1, y2, x1, x2), (1000, 1600, 200, 900))

        # Absolute pixels
        y1, y2, x1, x2 = engine.parse_crop_box("100, 500, 50, 400", 1000, 2000)
        self.assertEqual((y1, y2, x1, x2), (100, 500, 50, 400))


if __name__ == "__main__":
    unittest.main()
