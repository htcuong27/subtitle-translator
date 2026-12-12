from pathlib import Path
import json
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import web_ui
from media import run
from studio import available_voices, export_video, prepare_export, project
from web_ui import AppRequestHandler, list_studio_projects, translate_speech


SRT = '1\n00:00:00,100 --> 00:00:02,800\nHello world.\n\n'


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = self.root / 'source'
        source.mkdir()
        self.video = source / 'video.mp4'
        self.video.write_bytes(b'original')
        self.body = {'video': str(self.video), 'output': str(self.root / 'out'), 'target': 'English', 'text': SRT}

    def test_export_rejects_tiny_mask_before_generating_voice(self):
        body = {**self.body, 'masks': [{'x': .1, 'y': .1, 'width': .01, 'height': .1}]}
        with patch('studio.shutil.which', return_value='say'), \
             patch('studio._get_video_info', return_value=(10, 3, 100, 100)), \
             patch('studio.display_dimensions', return_value=(100, 100)), \
             patch('studio.cached_voice') as voice:
            with self.assertRaisesRegex(ValueError, 'Vùng làm mờ quá nhỏ'):
                export_video(self.root, body)
        voice.assert_not_called()

    def test_validate_mask_and_target(self):
        for mask in ({'x': .8, 'y': .2, 'width': .4, 'height': .2},
                     {'x': float('nan'), 'y': 0, 'width': 1, 'height': 1}, {}):
            with self.subTest(mask=mask), self.assertRaises(ValueError):
                prepare_export(self.root, {**self.body, 'mask': mask})
        with self.assertRaises(ValueError):
            prepare_export(self.root, {**self.body, 'target': 'Vietnamese'})
        with self.assertRaises(ValueError):
            prepare_export(self.root, {**self.body, 'original_volume': 1.5})

    def test_voice_list_keeps_names_with_spaces_and_english_locales(self):
        result = subprocess.CompletedProcess([], 0, 'Samantha  en_US  # Hello\nBad News  en_US  # Hello\nAlice  it_IT  # Ciao\n', '')
        with patch('studio.shutil.which', return_value='/usr/bin/say'), patch('studio.run', return_value=result):
            self.assertEqual(available_voices(), [{'name': 'Samantha', 'locale': 'en_US'},
                                                  {'name': 'Bad News', 'locale': 'en_US'}])

    def test_translate_speech_endpoint_returns_unsaved_subtitles(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), AppRequestHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def translate(video, output, language):
            self.assertEqual((video, language), (self.video.resolve(), 'vi'))
            output.write_text(SRT, encoding='utf-8')
        body = {'video': str(self.video), 'folder': str(self.video.parent), 'source_language': 'vi'}
        request = Request(f'http://127.0.0.1:{server.server_port}/api/studio/translate-speech',
                          data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
        with patch('web_ui.translate_speech', side_effect=translate):
            with urlopen(request) as response:
                self.assertEqual(json.load(response)['text'], SRT)
        self.assertEqual(list(self.root.rglob('*.srt')), [])
        def translate_with_source(video, output, language, source_output):
            self.assertEqual((video, language), (self.video.resolve(), 'vi'))
            output.write_text(SRT, encoding='utf-8')
            source_output.write_text(SRT.replace('Hello world.', 'Xin chào.'), encoding='utf-8')
        source_request = Request(f'http://127.0.0.1:{server.server_port}/api/studio/translate-speech',
                                 data=json.dumps({**body, 'include_source': True}).encode(),
                                 headers={'Content-Type': 'application/json'})
        with patch('web_ui.translate_speech', side_effect=translate_with_source):
            with urlopen(source_request) as response:
                translated = json.load(response)
        self.assertIn('Xin chào.', translated['source'])
        self.assertIn('Hello world.', translated['text'])
        self.assertEqual(list(self.root.rglob('*.srt')), [])
        def translate_with_model(video, output, language, source_output, model):
            self.assertEqual(model, 'small')
            self.assertIsNone(source_output)
            output.write_text(SRT, encoding='utf-8')
        model_request = Request(f'http://127.0.0.1:{server.server_port}/api/studio/translate-speech',
                                data=json.dumps({**body, 'whisper_model': 'small'}).encode(),
                                headers={'Content-Type': 'application/json'})
        with patch('web_ui.translate_speech', side_effect=translate_with_model):
            with urlopen(model_request) as response:
                self.assertEqual(json.load(response)['text'], SRT)
        with patch.dict('os.environ', {'WHISPER_MODEL': 'turbo'}):
            with self.assertRaises(HTTPError) as raised:
                urlopen(request)
        self.assertIn('model đa ngôn ngữ', json.load(raised.exception)['error'])
        def changed(video, output, language):
            output.write_text(SRT, encoding='utf-8')
            video.write_bytes(b'changed source')
        with patch('web_ui.translate_speech', side_effect=changed):
            with self.assertRaises(HTTPError) as raised:
                urlopen(request)
        self.assertIn('đã thay đổi', json.load(raised.exception)['error'])

    def test_speech_worker_failure_is_reported(self):
        web_ui.whisper_cancel.clear()
        result = Mock(returncode=-11)
        result.communicate.return_value = ('', 'worker crashed\n')
        with patch('web_ui.subprocess.Popen', return_value=result) as run_worker:
            with self.assertRaisesRegex(RuntimeError, 'mã -11.*worker crashed'):
                translate_speech(self.video, self.root / 'translation.srt', 'vi')
        command = run_worker.call_args.args[0]
        self.assertEqual(command[-3:], [str(self.video), str(self.root / 'translation.srt'), 'vi'])

    def test_speech_model_override_only_changes_worker_environment(self):
        web_ui.whisper_cancel.clear()
        process = Mock(returncode=0)
        process.communicate.return_value = ('', '')
        with patch.dict('os.environ', {'WHISPER_MODEL': 'base'}), \
             patch('web_ui.subprocess.Popen', return_value=process) as run_worker:
            translate_speech(self.video, self.root / 'translation.srt', 'vi', model='small')
            self.assertEqual(run_worker.call_args.kwargs['env']['WHISPER_MODEL'], 'small')
            import os
            self.assertEqual(os.environ['WHISPER_MODEL'], 'base')
            with self.assertRaises(ValueError):
                translate_speech(self.video, self.root / 'translation.srt', 'vi', model='turbo')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'requires ffmpeg')
    def test_speech_worker_reports_video_without_audio(self):
        web_ui.whisper_cancel.clear()
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'color=size=160x120:rate=5:duration=1', '-c:v', 'libx264', str(self.video)])
        original = self.video.read_bytes()
        output = self.root / 'translation.srt'
        with self.assertRaisesRegex(RuntimeError, 'Video không có âm thanh'):
            translate_speech(self.video, output, 'vi')
        self.assertFalse(output.exists())
        self.assertEqual(self.video.read_bytes(), original)

    def test_stop_speech_terminates_worker_without_returning_subtitles(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), AppRequestHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        (self.root / 'speech_worker.py').write_text('import time\ntime.sleep(30)\n')
        base = f'http://127.0.0.1:{server.server_port}'
        body = {'video': str(self.video), 'folder': str(self.video.parent), 'source_language': 'vi'}
        result = []
        def request_translation():
            request = Request(base + '/api/studio/translate-speech', data=json.dumps(body).encode(),
                              headers={'Content-Type': 'application/json'})
            try:
                with urlopen(request) as response:
                    result.append(json.load(response))
            except HTTPError as error:
                result.append(json.load(error))
        with patch('web_ui.ROOT', self.root):
            thread = threading.Thread(target=request_translation)
            thread.start()
            deadline = time.monotonic() + 5
            while web_ui.whisper_process is None and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIsNotNone(web_ui.whisper_process)
            wrong = Request(base + '/api/studio/stop-speech', data=b'{"job_id":"other"}',
                            headers={'Content-Type': 'application/json'})
            with urlopen(wrong) as response:
                self.assertFalse(json.load(response)['stopping'])
            self.assertTrue(thread.is_alive())
            request = Request(base + '/api/studio/stop-speech', data=b'{}',
                              headers={'Content-Type': 'application/json'})
            with urlopen(request) as response:
                self.assertTrue(json.load(response)['stopping'])
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertIn('Đã dừng', result[0]['error'])
            self.assertFalse(web_ui.whisper_translate_lock.locked())
            self.assertEqual(self.video.read_bytes(), b'original')
            self.assertEqual(list(self.root.rglob('*.srt')), [])

    def test_project_roundtrip_isolated_and_rejects_changed_source(self):
        masks = [{'x': .1, 'y': .7, 'width': .8, 'height': .2, 'start': .5, 'end': 2}]
        body = {**self.body, 'source_language': 'vi', 'masks': masks, 'voice': 'Samantha', 'original_volume': .2}
        saved = project(self.root, body, save=True)
        loaded = project(self.root, body)['project']
        self.assertIn('/source-vi/', saved['path'])
        self.assertEqual(loaded['text'], SRT)
        self.assertEqual(loaded['masks'], masks)
        self.assertEqual(loaded['original_volume'], .2)
        with self.assertRaises(ValueError):
            project(self.root, self.body)
        before = Path(saved['path']).read_bytes()
        self.video.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            project(self.root, body, save=True)
        self.assertEqual(Path(saved['path']).read_bytes(), before)

    def test_project_retains_optional_source_subtitles(self):
        source = SRT.replace('Hello world.', 'Xin chào.')
        project(self.root, {**self.body, 'source_text': source}, save=True)
        loaded = project(self.root, self.body)['project']
        self.assertEqual(loaded['source_text'], source)
        self.assertEqual(loaded['text'], SRT)
        project(self.root, self.body, save=True)
        self.assertEqual(project(self.root, self.body)['project']['source_text'], source)
        with self.assertRaisesRegex(ValueError, 'Phụ đề nguồn'):
            project(self.root, {**self.body, 'source_text': 123}, save=True)
        self.assertEqual(project(self.root, self.body)['project']['source_text'], source)

    def test_project_history_preserves_previous_versions_and_current_file(self):
        first = {**self.body, 'text': SRT.replace('Hello world.', 'First version.')}
        second = {**self.body, 'text': SRT.replace('Hello world.', 'Second version.')}
        path = Path(project(self.root, first, save=True)['path'])
        project(self.root, first, save=True)
        self.assertEqual(project(self.root, self.body, history=True)['revisions'], [])
        original_time = 1_700_000_000
        import os
        os.utime(path, (original_time, original_time))
        project(self.root, second, save=True)
        current = path.read_bytes()
        revisions = project(self.root, self.body, history=True)['revisions']
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]['updated'], original_time)
        self.assertEqual(revisions[0]['preview'], 'First version.')
        self.assertEqual(revisions[0]['cues'], 1)
        old = project(self.root, {**self.body, 'revision': revisions[0]['id']})
        self.assertIn('First version.', old['project']['text'])
        self.assertEqual(path.read_bytes(), current)
        self.assertIn('Second version.', project(self.root, self.body)['project']['text'])
        with self.assertRaisesRegex(ValueError, 'không hợp lệ'):
            project(self.root, {**self.body, 'revision': '../studio-project.en.json'})
        project(self.root, first, save=True)
        self.assertEqual(len(project(self.root, self.body, history=True)['revisions']), 2)

    def test_project_save_keeps_current_version_if_history_write_fails(self):
        path = Path(project(self.root, self.body, save=True)['path'])
        before = path.read_bytes()
        (path.parent / '.studio-history').write_text('not a directory')
        with self.assertRaises(OSError):
            project(self.root, {**self.body, 'text': SRT.replace('Hello', 'Changed')}, save=True)
        self.assertEqual(path.read_bytes(), before)

    def test_project_library_finds_matching_new_and_legacy_projects(self):
        body = {**self.body, 'source_language': 'vi', 'masks': [], 'voice': 'Samantha'}
        vi_path = Path(project(self.root, body, save=True)['path'])
        zh_path = Path(project(self.root, self.body, save=True)['path'])
        vi_data = json.loads(vi_path.read_text())
        vi_data.pop('video')
        vi_data.pop('source_language')
        vi_path.write_text(json.dumps(vi_data))
        projects = list_studio_projects(self.video.parent, self.root / 'out')
        self.assertEqual({entry['source_language'] for entry in projects}, {'zh', 'vi'})
        self.assertTrue(all(entry['video'] == str(self.video.resolve()) for entry in projects))
        self.assertTrue(all(entry['output'] == str((self.root / 'out').resolve()) for entry in projects))
        archived = zh_path.parent / '.archive' / 'old'
        archived.mkdir(parents=True)
        shutil.copyfile(zh_path, archived / 'studio-project.en.json')
        self.assertEqual(len(list_studio_projects(self.video.parent, self.root / 'out')), 2)
        self.video.write_bytes(b'replacement')
        self.assertEqual(list_studio_projects(self.video.parent, self.root / 'out'), [])
        self.assertTrue(zh_path.exists())

    def test_project_can_reconnect_moved_video_with_matching_content(self):
        saved = Path(project(self.root, self.body, save=True)['path'])
        original_project = saved.read_bytes()
        moved_dir = self.root / 'moved'
        moved_dir.mkdir()
        moved = moved_dir / self.video.name
        moved.write_bytes(self.video.read_bytes())
        self.assertEqual(list_studio_projects(moved_dir, self.root / 'out'), [])
        with self.assertRaisesRegex(ValueError, 'vẫn còn tồn tại'):
            project(self.root, {**self.body, 'video': str(moved)})
        self.video.unlink()
        duplicate_dir = moved_dir / 'duplicate'
        duplicate_dir.mkdir()
        duplicate = duplicate_dir / moved.name
        duplicate.write_bytes(moved.read_bytes())
        self.assertEqual(list_studio_projects(moved_dir, self.root / 'out'), [])
        duplicate.unlink()
        projects = list_studio_projects(moved_dir, self.root / 'out')
        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0]['video'], str(moved.resolve()))
        loaded = project(self.root, {**self.body, 'video': str(moved)})
        self.assertEqual(loaded['project']['video'], str(moved.resolve()))
        self.assertEqual(loaded['project']['text'], SRT)
        self.assertEqual(saved.read_bytes(), original_project)
        moved.write_bytes(b'different video')
        self.assertEqual(list_studio_projects(moved_dir, self.root / 'out'), [])
        with self.assertRaisesRegex(ValueError, 'không khớp'):
            project(self.root, {**self.body, 'video': str(moved)})

    def test_invalid_mask_time_is_rejected(self):
        for times in ({'start': 3, 'end': 2}, {'start': -1, 'end': 2}, {'start': 0, 'end': float('inf')}):
            mask = {'x': .1, 'y': .7, 'width': .8, 'height': .2, **times}
            with self.subTest(times=times), self.assertRaises(ValueError):
                prepare_export(self.root, {**self.body, 'masks': [mask]})

if __name__ == '__main__':
    unittest.main()
