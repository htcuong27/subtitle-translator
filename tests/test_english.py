import json
import tempfile
import unittest
from contextlib import chdir
import engine
from web_ui import mark_subtitled
from pathlib import Path
from unittest.mock import patch

from subtitle_editor import edit_subtitles
from translate import fingerprint, process
from web_runner import build_jobs
from types import SimpleNamespace

SRT = '1\n00:00:00,000 --> 00:00:01,000\nHello\n\n'


class EnglishTests(unittest.TestCase):
    def test_editor_keeps_languages_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / 'input' / 'video.mp4'
            video.parent.mkdir()
            video.write_bytes(b'video')
            body = {'video': str(video), 'output': 'out', 'text': SRT}
            vi = edit_subtitles(root, body, save=True)
            en = edit_subtitles(root, {**body, 'target': 'English', 'text': SRT.replace('Hello', 'English')}, save=True)
            self.assertNotEqual(vi['path'], en['path'])
            self.assertIn('Hello', edit_subtitles(root, body)['text'])
            self.assertIn('English', edit_subtitles(root, {**body, 'target': 'English'})['text'])
            cmd = build_jobs(root, {**body, 'target': 'English'})[0][1]
            self.assertEqual(cmd[cmd.index('--target') + 1], 'English')

    def test_english_completion_does_not_reuse_vietnamese_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / 'video.mp4'
            video.write_bytes(b'video')
            dest = root / 'project'
            cache = dest / 'outputs'
            cache.mkdir(parents=True)
            (dest / 'source.json').write_text(json.dumps({'sha256': fingerprint(video)}))
            (cache / 'video.vi.srt').write_text(SRT)
            (dest / 'srt.done').touch()
            args = SimpleNamespace(mode='srt', target='English', no_ocr=False, ocr_only=False, crop_box=None, ocr_regions=None)
            def run(command, cwd, check):
                self.assertEqual(command[command.index('--target') + 1], 'English')
                (cache / 'video.en.srt').write_text(SRT)
            with patch('translate.subprocess.run', side_effect=run) as mocked:
                process(video, dest, args)
            mocked.assert_called_once()
            self.assertTrue((dest / 'en.srt.done').exists())
            self.assertEqual((cache / 'video.vi.srt').read_text(), SRT)

    def test_vietnamese_source_has_independent_subtitles_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / 'input' / 'video.mp4'
            video.parent.mkdir()
            video.write_bytes(b'video')
            body = {'video': str(video), 'output': 'out', 'target': 'English', 'text': SRT}
            chinese = edit_subtitles(root, body, save=True)
            vietnamese = edit_subtitles(root, {**body, 'source_language': 'vi', 'text': SRT.replace('Hello', 'Vietnamese source')}, save=True)
            self.assertIn('/source-vi/', vietnamese['path'])
            self.assertIn('Hello', edit_subtitles(root, body)['text'])
            self.assertIn('Vietnamese source', edit_subtitles(root, {**body, 'source_language': 'vi'})['text'])
            vi_srt = Path(vietnamese['path'])
            vi_srt.unlink()
            self.assertEqual(edit_subtitles(root, {**body, 'source_language': 'vi'})['text'], '')
            videos = [{'path': str(video)}]
            mark_subtitled(videos, root / 'out', 'English', 'vi')
            self.assertFalse(videos[0]['subtitled'])
            mark_subtitled(videos, root / 'out', 'English', 'zh')
            self.assertTrue(videos[0]['subtitled'])
            with self.assertRaises(ValueError):
                build_jobs(root, {**body, 'source_language': 'vi'})
            cmd = build_jobs(root, {**body, 'source_language': 'vi', 'no_ocr': True})[0][1]
            self.assertEqual(cmd[cmd.index('--source-language') + 1], 'vi')

    def test_vietnamese_source_uses_whisper_even_with_embedded_subtitles(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path('video.mp4').touch()
            def transcribe(video, output, language):
                self.assertEqual(language, 'vi')
                output.write_text(SRT.replace('Hello', 'Xin chào'))
            argv = ['engine.py', '--input', 'video.mp4', '--source-language', 'vi', '--no-ocr', '--target', 'English']
            with patch('sys.argv', argv), patch('engine.check_binary'), \
                 patch('engine.transcribe_video_audio', side_effect=transcribe) as whisper, \
                 patch('engine.probe_subtitle_streams') as probe, \
                 patch('engine.translate_batch', return_value=['Hello']):
                engine.main()
            whisper.assert_called_once()
            probe.assert_not_called()
            self.assertIn('Xin chào', Path('outputs/video.source.srt').read_text())
            self.assertIn('Hello', Path('outputs/video.en.srt').read_text())
            self.assertTrue(Path('source.done').is_file())

    def test_vietnamese_queue_does_not_reuse_chinese_translation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / 'video.mp4'
            video.write_bytes(b'video')
            dest = root / 'project'
            cache = dest / 'outputs'
            cache.mkdir(parents=True)
            (dest / 'source.json').write_text(json.dumps({'sha256': fingerprint(video)}))
            (cache / 'video.en.srt').write_text(SRT)
            (dest / 'en.srt.done').touch()
            args = SimpleNamespace(mode='srt', target='English', source_language='vi', no_ocr=True, ocr_only=False, crop_box=None, ocr_regions=None)
            def run(command, cwd, check):
                self.assertEqual(command[command.index('--source-language') + 1], 'vi')
                self.assertIn('--no-ocr', command)
                out = cwd / 'outputs'
                out.mkdir()
                (out / 'video.en.srt').write_text(SRT.replace('Hello', 'Fresh'))
            with patch('translate.subprocess.run', side_effect=run) as mocked:
                process(video, dest, args)
            mocked.assert_called_once()
            self.assertIn('Hello', (cache / 'video.en.srt').read_text())
            self.assertIn('Fresh', (dest / 'source-vi' / 'outputs' / 'video.en.srt').read_text())


if __name__ == '__main__':
    unittest.main()
