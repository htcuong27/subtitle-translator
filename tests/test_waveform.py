from pathlib import Path
import shutil
import tempfile
import unittest

from media import run
from waveform import waveform


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'requires ffmpeg')
class WaveformTests(unittest.TestCase):
    def test_waveform_preserves_silence_and_audio_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / 'sample.mp4'
            run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                 'color=size=160x120:rate=10:duration=2', '-f', 'lavfi', '-i',
                 "sine=frequency=440:duration=2,volume=volume=0:enable='lt(t,1)'",
                 '-c:v', 'libx264', '-c:a', 'aac', '-shortest', str(video)])
            result = waveform(video, bins=80)
            self.assertTrue(result['has_audio'])
            self.assertEqual(len(result['peaks']), 80)
            self.assertLess(max(result['peaks'][:30]), .05)
            self.assertGreater(max(result['peaks'][50:]), .9)

    def test_video_without_audio(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / 'silent.mp4'
            run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                 'color=size=160x120:rate=10:duration=1', '-c:v', 'libx264', str(video)])
            self.assertEqual(waveform(video), {'has_audio': False, 'peaks': []})


if __name__ == '__main__':
    unittest.main()
