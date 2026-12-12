"""Read a bounded-resolution waveform without retaining decoded audio."""
from array import array
import json
import math
import subprocess
import sys
from tempfile import TemporaryFile

from media import _get_video_info, run


def waveform(video, bins=512):
    _, duration, _, _ = _get_video_info(video)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('Không xác định được thời lượng video')
    probe = run(['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                 '-show_entries', 'stream=index', '-of', 'json', str(video)])
    if not json.loads(probe.stdout).get('streams'):
        return {'has_audio': False, 'peaks': []}
    sample_rate = 2000
    total_samples = max(1, math.ceil(duration * sample_rate))
    peaks = [0] * bins
    command = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', str(video),
               '-map', '0:a:0', '-vn', '-af', 'aresample=async=1:first_pts=0', '-t', str(duration),
               '-ac', '1', '-ar', str(sample_rate), '-f', 's16le', 'pipe:1']
    with TemporaryFile(mode='w+t', encoding='utf-8', errors='replace') as errors:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as proc:
            index = 0
            remainder = b''
            try:
                while True:
                    chunk = proc.stdout.read(32768)
                    if not chunk:
                        break
                    chunk = remainder + chunk
                    remainder = chunk[-1:] if len(chunk) % 2 else b''
                    samples = array('h')
                    samples.frombytes(chunk[:len(chunk) - len(remainder)])
                    if sys.byteorder != 'little':
                        samples.byteswap()
                    position = 0
                    while position < len(samples) and index < total_samples:
                        bucket = min(bins - 1, index * bins // total_samples)
                        next_boundary = min(total_samples, ((bucket + 1) * total_samples + bins - 1) // bins)
                        count = min(len(samples) - position, next_boundary - index)
                        if count <= 0:
                            break
                        peaks[bucket] = max(peaks[bucket], max(map(abs, samples[position:position + count])))
                        position += count
                        index += count
                code = proc.wait()
                if code:
                    errors.seek(0)
                    raise RuntimeError(f'Không phân tích được âm thanh: {errors.read()[-1000:].strip()}')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    maximum = max(peaks)
    return {'has_audio': True, 'peaks': [round(value / maximum, 3) for value in peaks] if maximum else [0] * bins}
