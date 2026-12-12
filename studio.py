"""Local English dubbing and non-destructive video export."""
import base64
import fcntl
import hashlib
import json
import math
import os
import platform
import re
import signal
import subprocess
from pathlib import Path
import shutil
import tempfile
import threading
import uuid

from media import _get_video_info, run
from subtitle_editor import validate_srt
from subtitles import write_srt
from translate import fingerprint
from web_runner import build_jobs


def timestamp_seconds(value):
    h, m, rest = value.split(':')
    return int(h) * 3600 + int(m) * 60 + float(rest.replace(',', '.'))


def validate_voice(voice):
    if not isinstance(voice, str) or not voice.strip() or len(voice) > 100 or voice.startswith('-'):
        raise ValueError('Tên giọng không hợp lệ')
    return voice


def available_voices():
    if not shutil.which('say'):
        raise RuntimeError('Danh sách giọng cục bộ cần lệnh say trên macOS')
    result = run(['say', '-v', '?'])
    voices = []
    for line in result.stdout.splitlines():
        match = re.match(r'^(.+?)\s+(en[_-][A-Za-z0-9_-]+)\s+#', line)
        if match:
            voices.append({'name': match.group(1).strip(), 'locale': match.group(2)})
    return voices


def voice_duration(path, execute):
    probe = execute(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', str(path)])
    spoken = float(probe.stdout.strip())
    if not math.isfinite(spoken) or spoken <= 0:
        raise RuntimeError('Không tạo được âm thanh giọng đọc')
    return spoken


def voice_speed(spoken, duration):
    speed = max(1.0, spoken / duration)
    if speed > 2:
        raise ValueError('Câu quá dài so với thời gian hiển thị; hãy rút ngắn câu hoặc kéo dài thời gian')
    return speed


def synthesize(text, voice, duration, path, execute=None):
    execute = execute or run
    if not shutil.which('say'):
        raise RuntimeError('Lồng tiếng cục bộ cần lệnh say trên macOS')
    execute(['say', '-v', validate_voice(voice), '-o', str(path), '--', text])
    return voice_speed(voice_duration(path, execute), duration)


def cached_voice(text, voice, duration, directory, temporary, execute):
    identity = json.dumps(['say-v1', platform.mac_ver()[0], voice, text], ensure_ascii=False).encode('utf-8')
    path = directory / (hashlib.sha256(identity).hexdigest() + '.aiff')
    if path.is_file() and path.stat().st_size:
        return path, voice_speed(voice_duration(path, execute), duration), True
    speed = synthesize(text, voice, duration, temporary, execute)
    directory.mkdir(parents=True, exist_ok=True)
    temporary.replace(path)
    return path, speed, False


def preview_voice(body):
    if not isinstance(body, dict):
        raise ValueError('Yêu cầu không hợp lệ')
    text, voice, duration = body.get('text'), body.get('voice', 'Samantha'), body.get('duration')
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise ValueError('Câu nghe thử phải có nội dung và tối đa 500 ký tự')
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or not 0 < duration <= 60:
        raise ValueError('Thời lượng nghe thử phải lớn hơn 0 và không quá 60 giây')
    validate_voice(voice)
    with tempfile.TemporaryDirectory(prefix='vts-voice-') as tmp:
        audio = Path(tmp) / 'voice.aiff'
        speed = synthesize(text, voice, duration, audio)
        wav = Path(tmp) / 'voice.wav'
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', str(audio),
             '-af', f'atempo={speed:.6f},atrim=duration={duration:.6f}', '-ac', '1', '-ar', '22050', str(wav)])
        return {'audio': base64.b64encode(wav.read_bytes()).decode('ascii'), 'speed': speed}


def prepare_export(root, body):
    jobs = build_jobs(root, {**body, 'mode': 'srt', 'no_ocr': body.get('source_language') == 'vi'})
    video = Path(body.get('video', '')).resolve()
    command = next((cmd for path, cmd in jobs if path == str(video)), None)
    if command is None:
        raise ValueError('Video đang xem phải nằm trong nhóm đã chọn')
    items = validate_srt(body.get('text'))
    if len(items) > 500:
        raise ValueError('Mỗi lần xuất hỗ trợ tối đa 500 câu')
    target = body.get('target', 'Vietnamese')
    if target != 'English':
        raise ValueError('Lồng tiếng hiện hỗ trợ bản dịch tiếng Anh')
    voice = body.get('voice', 'Samantha')
    validate_voice(voice)
    original_volume = body.get('original_volume', 0.15)
    if isinstance(original_volume, bool) or not isinstance(original_volume, (int, float)) or not math.isfinite(original_volume) or not 0 <= original_volume <= 1:
        raise ValueError('Âm lượng gốc phải từ 0 đến 1')
    masks = body.get('masks')
    if masks is None:
        masks = [body['mask']] if body.get('mask') is not None else []
    if not isinstance(masks, list) or len(masks) > 30:
        raise ValueError('Tối đa 30 vùng làm mờ')
    parsed_masks = []
    for mask in masks:
        if not isinstance(mask, dict):
            raise ValueError('Vùng làm mờ không hợp lệ')
        try:
            x, y, w, h = (float(mask[k]) for k in ('x', 'y', 'width', 'height'))
            start = float(mask.get('start', 0))
            end = None if mask.get('end') is None else float(mask['end'])
        except (KeyError, TypeError, ValueError):
            raise ValueError('Vùng làm mờ không hợp lệ') from None
        values = (x, y, w, h, start) + (() if end is None else (end,))
        if (not all(math.isfinite(n) for n in values) or min(x, y, start) < 0 or min(w, h) <= 0
                or x + w > 1 or y + h > 1 or (end is not None and end <= start)):
            raise ValueError('Vùng hoặc thời gian làm mờ không hợp lệ')
        parsed_masks.append({'x': x, 'y': y, 'width': w, 'height': h, 'start': start, 'end': end})
    output = Path(command[command.index('--output') + 1])
    return video, output, items, voice, original_volume, parsed_masks


def mix_voice_group(entries, output, execute):
    start = min(entry[1] for entry in entries)
    inputs, filters = [], []
    for index, (path, offset, speed, duration) in enumerate(entries):
        inputs.extend(['-i', str(path)])
        delay = max(0, round((offset - start) * 1000))
        filters.append(f'[{index}:a]atempo={speed:.6f},atrim=duration={duration:.6f},adelay={delay}:all=1[v{index}]')
    count = len(entries)
    filters.append(''.join(f'[v{index}]' for index in range(count)) +
                   f'amix=inputs={count}:duration=longest:normalize=0,volume={1 / count:.12f}[mix]')
    execute(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', *inputs,
             '-filter_complex', ';'.join(filters), '-map', '[mix]', '-ac', '1', '-ar', '22050',
             '-c:a', 'flac', str(output)])
    return start, count


def display_dimensions(video, width, height, execute):
    probe = execute(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                     'stream_side_data=rotation:stream_tags=rotate', '-of', 'json', str(video)])
    stream = json.loads(probe.stdout)['streams'][0]
    rotation = next((entry['rotation'] for entry in stream.get('side_data_list', [])
                     if 'rotation' in entry), stream.get('tags', {}).get('rotate', 0))
    if round(float(rotation)) % 180 == 90:
        return height, width
    return width, height


def export_video(root, body, progress=lambda message: None, execute=None, publish=None):
    execute = execute or run
    video, output, items, voice, volume, masks = prepare_export(root, body)
    if not shutil.which('say'):
        raise RuntimeError('Lồng tiếng cục bộ cần lệnh say trên macOS')
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.translate.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Hàng đợi đang dùng thư mục này; hãy đợi hoàn tất') from None
        destination = output / video.stem
        if body.get('source_language') == 'vi':
            destination /= 'source-vi'
        marker = destination / 'source.json'
        if marker.exists() and json.loads(marker.read_text()).get('sha256') != fingerprint(video):
            raise ValueError('Video nguồn đã thay đổi; hãy tạo lại phụ đề trước')
        _, duration, width, height = _get_video_info(video)
        if masks:
            width, height = display_dimensions(video, width, height, execute)
        if any(min(int(mask['width'] * width), int(mask['height'] * height)) < 4 for mask in masks):
            raise ValueError('Vùng làm mờ quá nhỏ')
        if any(mask['start'] >= duration or (mask['end'] is not None and mask['end'] > duration + .05) for mask in masks):
            raise ValueError('Thời gian làm mờ phải nằm trong video')
        for i, item in enumerate(items, 1):
            start, end = map(timestamp_seconds, item['timestamp'].split(' --> '))
            if end > duration + 0.05:
                raise ValueError(f'Câu {i} kết thúc sau video')
        cache = destination / 'outputs'
        cache.mkdir(parents=True, exist_ok=True)
        final = cache / f'{video.stem}.en.studio-{uuid.uuid4().hex[:12]}.mp4'
        with tempfile.TemporaryDirectory(prefix='.studio-', dir=cache) as tmp:
            work = Path(tmp)
            write_srt(items, work / 'captions.srt')
            audio = []
            filters = []
            groups = []
            group_size = 24
            for group_start in range(0, len(items), group_size):
                entries = []
                for i in range(group_start, min(group_start + group_size, len(items))):
                    item = items[i]
                    progress(f'Chuẩn bị giọng {i + 1}/{len(items)}')
                    temporary_voice = work / f'voice-{i}.aiff'
                    start, end = map(timestamp_seconds, item['timestamp'].split(' --> '))
                    try:
                        path, speed, reused = cached_voice(item['text'], voice, end - start,
                                                          cache / '.voice-cache', temporary_voice, execute)
                    except ValueError as error:
                        raise ValueError(f'Câu {i + 1}: {error}') from None
                    if reused:
                        progress(f'Dùng lại giọng {i + 1}/{len(items)}')
                    entries.append((path, start, speed, end - start))
                progress(f'Ghép nhóm giọng {len(groups) + 1}')
                group_path = work / f'group-{len(groups)}.flac'
                offset, gain = mix_voice_group(entries, group_path, execute)
                groups.append((group_path, offset, gain))
            for index, (path, offset, gain) in enumerate(groups):
                audio.extend(['-i', str(path)])
                filters.append(f'[{index + 1}:a]volume={gain},adelay={round(offset * 1000)}:all=1[a{index}]')
            probe = execute(['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=index', '-of', 'json', str(video)])
            has_audio = bool(json.loads(probe.stdout).get('streams'))
            if has_audio:
                filters.append(f'[0:a:0]volume={volume},apad,atrim=duration={duration}[original]')
            else:
                filters.append(f'anullsrc=r=44100:cl=stereo,atrim=duration={duration}[original]')
            filters.append('[original]' + ''.join(f'[a{i}]' for i in range(len(groups))) +
                           f'amix=inputs={len(groups)+1}:duration=first:normalize=0,'
                           'alimiter=limit=0.95:level=0:latency=1[aout]')
            current = '0:v'
            for i, mask in enumerate(masks):
                px, py = int(mask['x'] * width), int(mask['y'] * height)
                pw, ph = int(mask['width'] * width), int(mask['height'] * height)
                radius = max(1, min(12, (pw - 2) // 4, (ph - 2) // 4))
                start = mask['start']
                end = duration if mask['end'] is None else mask['end']
                filters.extend([f'[{current}]split[base{i}][crop{i}]',
                                f'[crop{i}]crop={pw}:{ph}:{px}:{py},boxblur={radius}:1[blur{i}]',
                                f"[base{i}][blur{i}]overlay={px}:{py}:enable='gte(t,{start})*lt(t,{end})'[masked{i}]"])
                current = f'masked{i}'
            filters.append(f'[{current}]subtitles=captions.srt[vout]')
            temporary = work / 'result.mp4'
            progress('Đang ghép giọng và xuất video')
            execute(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-progress', 'pipe:1', '-nostats', '-y', '-i', str(video), *audio,
                 '-filter_complex', ';'.join(filters), '-map', '[vout]', '-map', '[aout]', '-c:v', 'libx264',
                 '-preset', 'veryfast', '-c:a', 'aac', '-movflags', '+faststart', str(temporary)], cwd=work)
            if not temporary.is_file() or not temporary.stat().st_size:
                raise RuntimeError('Không tạo được video đầu ra')
            if publish is None:
                temporary.replace(final)
            else:
                publish(temporary, final)
        return str(final)


def project(root, body, save=False, history=False):
    jobs = build_jobs(root, {**body, 'mode': 'srt', 'no_ocr': body.get('source_language') == 'vi'})
    video = Path(body.get('video', '')).resolve()
    command = next((cmd for path, cmd in jobs if path == str(video)), None)
    if command is None or body.get('target') != 'English':
        raise ValueError('Chọn video và ngôn ngữ đích tiếng Anh')
    output = Path(command[command.index('--output') + 1])
    destination = output / video.stem
    if body.get('source_language') == 'vi':
        destination /= 'source-vi'
    path = destination / 'studio-project.en.json'
    history_dir = destination / '.studio-history'
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.translate.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Hàng đợi đang dùng thư mục này; hãy đợi hoàn tất') from None
        if save:
            previous = None
            if path.exists():
                previous = json.loads(path.read_text(encoding='utf-8'))
                if previous.get('version') != 1 or previous.get('source_sha256') != fingerprint(video):
                    raise ValueError('Dự án cũ không khớp video hiện tại; hãy lưu vào thư mục khác')
            _, _, _, voice, volume, masks = prepare_export(root, body)
            source_text = body.get('source_text', previous.get('source_text', '') if previous else '')
            if not isinstance(source_text, str) or len(source_text) > 1_000_000:
                raise ValueError('Phụ đề nguồn không hợp lệ hoặc quá dài')
            data = {'version': 1, 'source_sha256': fingerprint(video), 'video': str(video),
                    'source_language': body.get('source_language', 'zh'), 'text': body['text'],
                    'voice': voice, 'original_volume': volume, 'masks': masks}
            if source_text:
                data['source_text'] = source_text
            destination.mkdir(parents=True, exist_ok=True)
            temporary = destination / f'.studio-project-{uuid.uuid4().hex}.tmp'
            try:
                temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
                if previous is not None and previous != data:
                    history_dir.mkdir(parents=True, exist_ok=True)
                    revision = uuid.uuid4().hex
                    pending = history_dir / f'.{revision}.tmp'
                    try:
                        saved_time = path.stat().st_mtime_ns
                        pending.write_bytes(path.read_bytes())
                        os.utime(pending, ns=(saved_time, saved_time))
                        pending.replace(history_dir / f'{revision}.json')
                    finally:
                        pending.unlink(missing_ok=True)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
            return {'path': str(path)}
        if history:
            revisions = []
            if history_dir.is_dir():
                current_hash = fingerprint(video)
                for candidate in history_dir.glob('*.json'):
                    try:
                        if candidate.is_symlink() or not re.fullmatch(r'[0-9a-f]{32}\.json', candidate.name):
                            continue
                        data = json.loads(candidate.read_text(encoding='utf-8'))
                        if data.get('version') == 1 and data.get('source_sha256') == current_hash:
                            items = validate_srt(data.get('text'))
                            preview = ' '.join(items[0]['text'].split())[:80]
                            revisions.append({'id': candidate.name, 'updated': candidate.stat().st_mtime,
                                              'preview': preview, 'cues': len(items)})
                    except (OSError, ValueError, TypeError, AttributeError):
                        continue
            return {'revisions': sorted(revisions, key=lambda item: item['updated'], reverse=True)}
        revision = body.get('revision')
        if revision is not None:
            if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{32}\.json', revision):
                raise ValueError('Bản lưu không hợp lệ')
            path = history_dir / revision
            if path.is_symlink():
                raise ValueError('Bản lưu không hợp lệ')
        if not path.exists():
            raise ValueError('Chưa có dự án Studio cho video và ngôn ngữ này')
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('version') != 1 or data.get('source_sha256') != fingerprint(video):
            raise ValueError('Dự án không khớp video hiện tại hoặc không được hỗ trợ')
        original = data.get('video')
        if original and Path(original).resolve() != video and Path(original).is_file():
            raise ValueError('Dự án đang gắn với một video khác vẫn còn tồn tại')
        data['video'] = str(video)
        prepare_export(root, {**body, **data})
        return {'path': str(path), 'project': data}


class StudioCancelled(Exception):
    pass


class StudioExport:
    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.process = None
        self.published_path = None
        self.state = {'status': 'idle'}

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def start(self, body):
        prepare_export(self.root, body)
        with self.lock:
            if self.state['status'] == 'running':
                raise ValueError('Một video đang được xuất hoặc đang dừng')
            self.cancel.clear()
            self.published_path = None
            self.state = {'status': 'running', 'message': 'Đang chuẩn bị'}
        threading.Thread(target=self._run, args=(body,), daemon=True).start()

    def stop(self):
        with self.lock:
            if self.state['status'] != 'running' or self.cancel.is_set() or self.published_path is not None:
                return
            self.cancel.set()
            self.state.update(message='Đang dừng…', stopping=True)
            proc = self.process
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            def force_stop():
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            threading.Thread(target=force_stop, daemon=True).start()

    def _execute(self, command, *, cwd=None):
        with tempfile.TemporaryFile(mode='w+t') as errors:
            with self.lock:
                if self.cancel.is_set():
                    raise StudioCancelled()
                proc = subprocess.Popen(command, cwd=cwd, text=True, stdout=subprocess.PIPE,
                                        stderr=errors, start_new_session=True)
                self.process = proc
            try:
                if '-progress' in command:
                    for line in proc.stdout:
                        key, _, value = line.strip().partition('=')
                        if key == 'out_time_us' and value.isdigit():
                            seconds = int(value) // 1000000
                            hours, remainder = divmod(seconds, 3600)
                            minutes, seconds = divmod(remainder, 60)
                            with self.lock:
                                if not self.cancel.is_set():
                                    self.state['message'] = f'Đang xuất video · đã xử lý {hours:02d}:{minutes:02d}:{seconds:02d}'
                    proc.stdout.close()
                    proc.wait()
                    stdout = ''
                else:
                    stdout, _ = proc.communicate()
            finally:
                with self.lock:
                    if self.process is proc:
                        self.process = None
            errors.seek(0)
            stderr = errors.read()[-2000:]
        if self.cancel.is_set():
            raise StudioCancelled()
        if proc.returncode:
            raise RuntimeError(f'{command[0]} thất bại (mã {proc.returncode}): {(stderr or "").strip()[-2000:]}')
        return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)

    def _run(self, body):
        def progress(message):
            with self.lock:
                if self.cancel.is_set():
                    raise StudioCancelled()
                self.state['message'] = message
        def publish(temporary, final):
            with self.lock:
                if self.cancel.is_set():
                    raise StudioCancelled()
                temporary.replace(final)
                self.published_path = str(final)
                self.state.update(message='Đang hoàn tất…', finishing=True)
        try:
            export_video(self.root, body, progress, execute=self._execute, publish=publish)
            with self.lock:
                self.state = {'status': 'completed', 'path': self.published_path}
        except Exception as error:
            with self.lock:
                if self.published_path is not None:
                    self.state = {'status': 'completed', 'path': self.published_path}
                else:
                    self.state = ({'status': 'stopped', 'message': 'Đã dừng xuất video.'}
                                  if self.cancel.is_set() else {'status': 'failed', 'message': str(error)})
