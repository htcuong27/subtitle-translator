from pathlib import Path
from array import array
import base64
import json
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
import shutil
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from media import run
from studio import (
    StudioCancelled, StudioExport, cached_voice, export_video, mix_voice_group, preview_voice,
    voice_speed,
)
from web_ui import AppRequestHandler


SRT = '1\n00:00:00,100 --> 00:00:02,800\nHello world.\n\n'


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = self.root / 'source'
        source.mkdir()
        self.video = source / 'video.mp4'
        self.video.write_bytes(b'original')
        self.body = {'video': str(self.video), 'output': str(self.root / 'out'), 'target': 'English', 'text': SRT}

    def test_voice_preview_rejects_invalid_requests_before_synthesis(self):
        for body in ({'text': '', 'voice': 'Samantha', 'duration': 1},
                     {'text': 'Hi', 'voice': '-bad', 'duration': 1},
                     {'text': 'Hi', 'voice': 'Samantha', 'duration': 0},
                     {'text': 'Hi', 'voice': 'Samantha', 'duration': 61}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                preview_voice(body)

    def test_voice_cache_reuses_same_content_and_recomputes_speed(self):
        cache = self.root / 'voices'
        temporary = self.root / 'pending.aiff'
        def fake_speech(text, voice, duration, path, execute):
            path.write_bytes((voice + text).encode())
            return voice_speed(1.2, duration)
        with patch('studio.synthesize', side_effect=fake_speech) as generate, \
             patch('studio.voice_duration', return_value=1.2):
            first, speed, reused = cached_voice('Hello', 'Samantha', 2, cache, temporary, run)
            self.assertFalse(reused)
            self.assertEqual(speed, 1)
            again, speed, reused = cached_voice('Hello', 'Samantha', .8, cache, temporary, run)
            self.assertTrue(reused)
            self.assertEqual(first, again)
            self.assertAlmostEqual(speed, 1.5)
            with self.assertRaises(ValueError):
                cached_voice('Hello', 'Samantha', .5, cache, temporary, run)
            changed_text, _, _ = cached_voice('Hi', 'Samantha', 2, cache, temporary, run)
            changed_voice, _, _ = cached_voice('Hello', 'Alex', 2, cache, temporary, run)
            self.assertEqual(generate.call_count, 3)
            self.assertEqual(len({first, changed_text, changed_voice}), 3)
            self.assertEqual(first.read_bytes(), b'SamanthaHello')

    def test_interrupted_voice_generation_does_not_publish_cache(self):
        cache = self.root / 'voices'
        temporary = self.root / 'partial.aiff'
        def interrupted(text, voice, duration, path, execute):
            path.write_bytes(b'incomplete')
            raise StudioCancelled()
        with patch('studio.synthesize', side_effect=interrupted):
            with self.assertRaises(StudioCancelled):
                cached_voice('Hello', 'Samantha', 2, cache, temporary, run)
        self.assertFalse(cache.exists())

    def test_failed_voice_does_not_publish_partial_output(self):
        with patch('studio.shutil.which', return_value='/usr/bin/say'), \
             patch('studio._get_video_info', return_value=(10, 3, 320, 240)), \
             patch('studio.run', side_effect=RuntimeError('voice failed')):
            with self.assertRaisesRegex(RuntimeError, 'voice failed'):
                export_video(self.root, self.body)
        self.assertEqual(list((self.root / 'out').rglob('*.mp4')), [])
        self.assertEqual(self.video.read_bytes(), b'original')

    def test_stop_terminates_subprocess_and_waits_for_cleanup(self):
        runner = StudioExport(self.root)
        cleaning, release = threading.Event(), threading.Event()
        def work(root, body, progress, execute, publish):
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                (Path(tmp) / 'partial.mp4').write_bytes(b'partial')
                try:
                    execute([sys.executable, '-c', 'import time; time.sleep(30)'])
                    publish(Path(tmp) / 'partial.mp4', root / 'final.mp4')
                finally:
                    cleaning.set()
                    release.wait(5)
        with patch('studio.export_video', side_effect=work):
            runner.start(self.body)
            deadline = time.monotonic() + 5
            while runner.process is None and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIsNotNone(runner.process)
            runner.stop()
            self.assertTrue(cleaning.wait(5))
            self.assertEqual(runner.snapshot()['status'], 'running')
            with self.assertRaises(ValueError):
                runner.start(self.body)
            release.set()
            deadline = time.monotonic() + 5
            while runner.snapshot()['status'] == 'running' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(runner.snapshot()['status'], 'stopped')
            self.assertFalse((self.root / 'final.mp4').exists())
            self.assertEqual(list(self.root.glob('*/partial.mp4')), [])

    def test_export_progress_is_visible_and_remains_cancellable(self):
        runner = StudioExport(self.root)
        def work(root, body, progress, execute, publish):
            execute([sys.executable, '-u', '-c',
                     'import time; print("out_time_us=125000000", flush=True); time.sleep(30)',
                     '-progress', 'pipe:1'])
        with patch('studio.export_video', side_effect=work):
            runner.start(self.body)
            deadline = time.monotonic() + 5
            while '00:02:05' not in runner.snapshot().get('message', '') and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIn('00:02:05', runner.snapshot()['message'])
            runner.stop()
            deadline = time.monotonic() + 5
            while runner.snapshot()['status'] == 'running' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(runner.snapshot()['status'], 'stopped')

    def test_stop_after_publish_reports_completed_after_cleanup(self):
        runner = StudioExport(self.root)
        published, release = threading.Event(), threading.Event()
        def work(root, body, progress, execute, publish):
            temporary = root / 'partial.mp4'
            temporary.write_bytes(b'complete')
            publish(temporary, root / 'final.mp4')
            published.set()
            release.wait(5)
        with patch('studio.export_video', side_effect=work):
            runner.start(self.body)
            self.assertTrue(published.wait(5))
            runner.stop()
            self.assertEqual(runner.snapshot()['status'], 'running')
            with self.assertRaises(ValueError):
                runner.start(self.body)
            release.set()
            deadline = time.monotonic() + 5
            while runner.snapshot()['status'] == 'running' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(runner.snapshot()['status'], 'completed')
            self.assertEqual((self.root / 'final.mp4').read_bytes(), b'complete')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'requires ffmpeg')
    def test_voice_group_keeps_overlaps_and_unsorted_offsets(self):
        tone = self.root / 'tone.wav'
        group = self.root / 'group.flac'
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'sine=frequency=440:duration=0.08', '-ac', '1', '-ar', '22050', str(tone)])
        start, gain = mix_voice_group([(tone, 1, 1, .06), (tone, 0, 1, .06), (tone, 0, 1, .06)], group, run)
        self.assertEqual((start, gain), (0, 3))
        decoded = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', str(group),
                                  '-ac', '1', '-ar', '8000', '-f', 's16le', '-'],
                                 capture_output=True, check=True).stdout
        samples = array('h'); samples.frombytes(decoded)
        if sys.byteorder != 'little':
            samples.byteswap()
        def energy(at):
            part = samples[int(at * 8000):int((at + .02) * 8000)]
            return sum(map(abs, part)) / len(part)
        self.assertAlmostEqual(energy(.03) / energy(1.03), 2, delta=.05)
        self.assertLess(energy(.5), 2)
        self.assertLess(energy(.065), 2)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires ffmpeg')
    def test_many_voice_cues_are_mixed_in_bounded_groups_with_correct_timing(self):
        filters = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True).stdout
        if ' subtitles ' not in filters:
            self.skipTest('ffmpeg needs libass subtitles filter')
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'color=size=160x120:rate=10:duration=7', '-c:v', 'libx264', str(self.video)])
        tone = self.root / 'tone.wav'
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'sine=frequency=440:duration=0.08', '-ac', '1', '-ar', '22050', str(tone)])
        def fake_speech(text, voice, duration, path, execute):
            shutil.copyfile(tone, path)
            return 1.0
        inputs = []
        def execute(command, *, cwd=None):
            if command[0] == 'ffmpeg':
                inputs.append(command.count('-i'))
            return run(command, cwd=cwd)
        def timestamp(ms):
            return f'00:00:{ms // 1000:02d},{ms % 1000:03d}'
        text = '\n'.join(f'{i + 1}\n{timestamp(i * 200)} --> {timestamp(i * 200 + 120)}\nHello\n' for i in range(30))
        with patch('studio.shutil.which', return_value='/usr/bin/say'), patch('studio.synthesize', side_effect=fake_speech):
            result = export_video(self.root, {**self.body, 'text': text}, execute=execute)
        self.assertEqual(inputs[:2], [24, 6])
        self.assertLessEqual(max(inputs), 24)
        decoded = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', result,
                                  '-map', '0:a:0', '-ac', '1', '-ar', '8000', '-f', 's16le', '-'],
                                 capture_output=True, check=True).stdout
        samples = array('h'); samples.frombytes(decoded)
        if sys.byteorder != 'little':
            samples.byteswap()
        def energy(at):
            part = samples[int(at * 8000):int((at + .02) * 8000)]
            return sum(map(abs, part)) / len(part)
        for at in (.03, 4.63, 4.83, 5.83):
            self.assertGreater(energy(at), 100, f'missing cue near {at}')
        self.assertLess(energy(4.73), 25)
        self.assertLess(energy(4.93), 25)

    @unittest.skipUnless(shutil.which('say') and shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires macOS speech and ffmpeg')
    def test_real_voice_is_reused_on_second_export(self):
        filters = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True).stdout
        if ' subtitles ' not in filters:
            self.skipTest('ffmpeg needs libass subtitles filter')
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'color=size=160x120:rate=10:duration=3', '-c:v', 'libx264', str(self.video)])
        calls = []
        def execute(command, *, cwd=None):
            if command[0] == 'say':
                calls.append(command[0])
            return run(command, cwd=cwd)
        first = Path(export_video(self.root, self.body, execute=execute))
        messages = []
        second = Path(export_video(self.root, self.body, progress=messages.append, execute=execute))
        self.assertEqual(len(calls), 1)
        self.assertTrue(any('Dùng lại giọng' in message for message in messages))
        self.assertNotEqual(first, second)
        self.assertTrue(first.is_file() and second.is_file())
        self.assertEqual(len(list((self.root / 'out' / 'video' / 'outputs' / '.voice-cache').glob('*.aiff'))), 1)

    @unittest.skipUnless(shutil.which('say') and shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires macOS speech and ffmpeg')
    def test_export_limits_overlapping_loud_audio_without_delaying_it(self):
        filters = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True).stdout
        if ' subtitles ' not in filters:
            self.skipTest('ffmpeg needs libass subtitles filter')
        run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=size=160x120:rate=10:duration=3',
             '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-filter:a', 'volume=6',
             '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(self.video)])
        tone = self.root / 'tone.wav'
        run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1.5',
             '-filter:a', 'volume=6', '-ac', '1', '-ar', '22050', str(tone)])
        def speech(text, voice, duration, path, execute):
            shutil.copyfile(tone, path)
            return 1
        body = {**self.body, 'original_volume': 1, 'text': '1\n00:00:00,500 --> 00:00:02,500\nHello\n\n'}
        with patch('studio.synthesize', side_effect=speech):
            result = export_video(self.root, body)
        decoded = subprocess.run(['ffmpeg', '-v', 'error', '-i', result, '-vn', '-ac', '1', '-ar', '22050',
                                  '-f', 'f32le', '-'], capture_output=True, check=True).stdout
        samples = array('f'); samples.frombytes(decoded)
        if sys.byteorder != 'little':
            samples.byteswap()
        peak = max(abs(v) for v in samples[int(.7 * 22050):int(1.5 * 22050)])
        before = max(abs(v) for v in samples[int(.1 * 22050):int(.3 * 22050)])
        onset = max(abs(v) for v in samples[int(.52 * 22050):int(.56 * 22050)])
        self.assertLess(peak, 1.05)
        self.assertGreater(before, .6)
        self.assertGreater(peak, before)
        self.assertGreater(onset, before * 1.1)

    @unittest.skipUnless(shutil.which('say') and shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires macOS speech and ffmpeg')
    def test_rotated_video_blurs_selected_display_region(self):
        filters = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True).stdout
        if ' subtitles ' not in filters:
            self.skipTest('ffmpeg needs libass subtitles filter')
        raw = self.root / 'raw.mp4'
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'color=gray:size=320x240:rate=10:duration=3,drawgrid=w=8:h=8:t=2:c=white',
             '-c:v', 'libx264', str(raw)])
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-display_rotation', '90',
             '-i', str(raw), '-c', 'copy', str(self.video)])
        result = export_video(self.root, {**self.body, 'masks': [
            {'x': .65, 'y': .2, 'width': .3, 'height': .3, 'start': .4, 'end': 1}]})
        import cv2
        cap = cv2.VideoCapture(str(result))
        def sharpness(at):
            cap.set(cv2.CAP_PROP_POS_MSEC, at * 1000)
            ok, frame = cap.read()
            self.assertTrue(ok)
            self.assertEqual(frame.shape[:2], (320, 240))
            region = cv2.cvtColor(frame[75:125, 165:210], cv2.COLOR_BGR2GRAY)
            return cv2.Laplacian(region, cv2.CV_64F).var()
        try:
            before, during, after = [sharpness(t) for t in (.2, .6, 1.2)]
        finally:
            cap.release()
        self.assertLess(during, before * .5)
        self.assertGreater(after, before * .8)

    @unittest.skipUnless(shutil.which('say') and shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires macOS speech and ffmpeg')
    def test_real_export_has_video_and_audio(self):
        filters = subprocess.run(['ffmpeg', '-hide_banner', '-filters'], capture_output=True, text=True).stdout
        if ' subtitles ' not in filters:
            self.skipTest('ffmpeg needs libass subtitles filter')
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
             'color=gray:size=320x240:rate=10:duration=3,drawgrid=w=8:h=8:t=2:c=white', '-f', 'lavfi', '-i',
             'sine=frequency=440:duration=3', '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(self.video)])
        before = self.video.read_bytes()
        server = ThreadingHTTPServer(('127.0.0.1', 0), AppRequestHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        body = {**self.body, 'source_language': 'vi', 'folder': str(self.video.parent),
                'voice': 'Samantha', 'masks': [{'x': .1, 'y': .1, 'width': .3, 'height': .3, 'start': .4, 'end': 1},
                                               {'x': .6, 'y': .1, 'width': .3, 'height': .3, 'start': 1.5, 'end': 2.5}]}
        def post(path, data=None):
            request = Request(base + path, data=json.dumps(body if data is None else data).encode(), headers={'Content-Type': 'application/json'})
            with urlopen(request) as response:
                return json.load(response)
        preview = post('/api/studio/voice-preview', {'text': 'Hello world.', 'voice': 'Samantha', 'duration': 2.7})
        self.assertTrue(base64.b64decode(preview['audio']).startswith(b'RIFF'))
        self.assertGreaterEqual(preview['speed'], 1)
        saved_project = post('/api/studio/project/save')
        self.assertIn('/source-vi/', saved_project['path'])
        self.assertEqual(post('/api/studio/project/load')['project']['masks'], body['masks'])
        saved = post('/api/subtitles/save')
        self.assertIn('/source-vi/', saved['path'])
        self.assertTrue(post('/api/studio/export')['ok'])
        deadline = time.monotonic() + 30
        while True:
            with urlopen(base + '/api/studio/status') as response:
                state = json.load(response)
            if state['status'] != 'running' or time.monotonic() >= deadline:
                break
            time.sleep(.1)
        self.assertEqual(state['status'], 'completed', state)
        result = Path(state['path'])
        self.assertIn('/source-vi/', str(result))
        streams = run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', str(result)]).stdout.splitlines()
        self.assertEqual(streams, ['video', 'audio'])
        self.assertGreater(result.stat().st_size, 0)
        import cv2
        cap = cv2.VideoCapture(str(result))
        def sharpness(at):
            cap.set(cv2.CAP_PROP_POS_MSEC, at * 1000)
            ok, frame = cap.read()
            self.assertTrue(ok)
            region = cv2.cvtColor(frame[35:70, 45:100], cv2.COLOR_BGR2GRAY)
            return cv2.Laplacian(region, cv2.CV_64F).var()
        try:
            before_blur, during_blur, after_blur = [sharpness(t) for t in (.2, .6, 1.2)]
        finally:
            cap.release()
        self.assertLess(during_blur, before_blur * .5)
        self.assertGreater(after_blur, before_blur * .8)
        self.assertEqual(before, self.video.read_bytes())


if __name__ == '__main__':
    unittest.main()
