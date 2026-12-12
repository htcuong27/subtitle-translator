"""Live OCR rows, ordered translation, and atomic publication of complete SRT."""
import fcntl
import json
import queue
import threading
import time
from collections import deque
from contextlib import contextmanager

from gemini import TranslationUnavailable, translate_batch, translation_profile
from media import report_progress
from subtitles import has_source_subtitles, parse_srt, write_srt

BATCH_MAX_ITEMS = 100
BATCH_MAX_CHARS = 6000
BATCH_IDLE_WAIT = 1.5
BATCH_MAX_WAIT = 8.0


def live_options(prompt, rules):
    if not isinstance(prompt, str) or len(prompt) > 4000:
        raise ValueError('Prompt phải là văn bản tối đa 4000 ký tự.')
    if not isinstance(rules, list) or len(rules) > 100:
        raise ValueError('Cần danh sách tối đa 100 quy tắc từ khóa.')
    for rule in rules:
        if (not isinstance(rule, dict) or rule.get('scope') not in ('source', 'translation', 'both')
                or rule.get('action') not in ('delete', 'replace')
                or not isinstance(rule.get('word'), str) or not rule['word'].strip()
                or len(rule['word']) > 500 or not isinstance(rule.get('replacement'), str)
                or len(rule['replacement']) > 500):
            raise ValueError('Quy tắc từ khóa không hợp lệ.')
    return {'prompt': prompt.strip(), 'rules': rules}


def apply_rules(text, rules, column):
    for rule in rules:
        if rule['scope'] in (column, 'both') and rule['word'] in text:
            if rule['action'] == 'delete':
                return ''
            text = text.replace(rule['word'], rule['replacement'])
    return text.strip()


class IncompleteTranslation(RuntimeError):
    pass


class LiveOCR:
    def __init__(self, destination, stem, code):
        self.destination = destination
        self.path = destination / f'.live-{code}.json'
        self.output = destination / 'outputs' / f'{stem}.{code}.srt'
        self.prefix = '' if code == 'vi' else f'{code}.'

    def snapshot(self):
        try:
            return json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}

    @contextmanager
    def transaction(self):
        with self.path.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.snapshot()
            yield state
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            temp.replace(self.path)

    def publish(self, state):
        rows = [row for row in state['rows'].values() if not row.get('deleted')]
        missing = [row for row in rows if not row.get('translation')]
        if missing:
            errors = dict.fromkeys(row['error'] for row in missing if row.get('error'))
            detail = ' | '.join(errors)
            raise IncompleteTranslation(
                f'Còn {len(missing)}/{len(rows)} câu chưa dịch. '
                f'Chạy lại để thử các câu còn thiếu. {detail}'.strip()
            )
        if not rows:
            self.output.unlink(missing_ok=True)
            for name in ('srt.done', 'burn.done', 'soft.done'):
                (self.destination / (self.prefix + name)).unlink(missing_ok=True)
            state['stamp'] = None
            return
        items = [{'index': str(index), 'timestamp': row['timestamp'], 'text': row['translation']}
                 for index, row in enumerate(rows, 1)]
        if self.output.is_file() and parse_srt(self.output.read_text(encoding='utf-8')) == items:
            state['stamp'] = self.output.stat().st_mtime_ns
            return
        temp = self.output.with_suffix('.live.tmp')
        write_srt(items, temp)
        for name in ('burn.done', 'soft.done'):
            (self.destination / (self.prefix + name)).unlink(missing_ok=True)
        temp.replace(self.output)
        (self.destination / (self.prefix + 'srt.done')).touch()
        state['stamp'] = self.output.stat().st_mtime_ns

    def change(self, token, index, action, text=None, *, finished=False):
        if not self.path.is_file():
            raise ValueError('Chưa có dữ liệu OCR.')
        with self.transaction() as state:
            if state.get('token') != token:
                raise ValueError('Lượt OCR đã thay đổi.')
            phase = state['phase']
            if phase == 'finalizing' and not finished:
                raise ValueError('Đang ghi SRT hoặc xuất video.')
            row = state['rows'].get(index)
            if not row or row.get('deleted'):
                raise ValueError('Câu này đã bị xóa hoặc đã thay đổi.')
            if action == 'delete':
                row['deleted'] = True
                row['manual_deleted'] = True
            elif action == 'edit' and (row.get('translation') or row.get('error')):
                if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                    raise ValueError('Nhập bản dịch từ 1 đến 4000 ký tự.')
                row['translation'] = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
                row['edited'] = True
                row.pop('error', None)
            else:
                raise ValueError('Chỉ sửa được câu đã dịch hoặc bị lỗi dịch.')
            if phase == 'finalizing':
                stamp = self.output.stat().st_mtime_ns if self.output.is_file() else None
                if stamp != state.get('stamp'):
                    raise ValueError('SRT đã được sửa ở nơi khác. Chạy lại để nạp bản hiện tại.')
                self.publish(state)
        return self.snapshot()


def run_live_ocr(live, source, options, identity, target, scan):
    """scan(callback) produces the raw source SRT while a single worker translates."""
    rules = options['rules']
    signature = {'identity': identity, 'rules': rules, 'prompt': options['prompt']}
    with live.transaction() as state:
        stamp = live.output.stat().st_mtime_ns if live.output.is_file() else None
        scan_complete = state.get('scan_complete') or state.get('phase') == 'finalizing'
        saved_signature = state.get('signature', {})
        prior_identity = saved_signature.get('identity', {})
        same_source = bool(saved_signature) and prior_identity.get('sha256') == identity.get('sha256')
        crop_changed = same_source and any(prior_identity.get(key) != identity.get(key)
                                          for key in ('crop_box', 'ocr_regions'))
        rescan = crop_changed or (same_source and state.get('rescan') and not scan_complete)
        matching_file = stamp == state.get('stamp')
        history = dict(state.get('rows', {})) if same_source and matching_file else {}
        previous = history if saved_signature == signature else {}
        state.clear()
        state.update(token=options['token'], signature=signature, phase='processing', rows={}, stamp=stamp, rescan=rescan)
    older_cues = {(row['raw'], row['timestamp']): row for row in history.values()}
    pending = queue.Queue()
    worker_errors = []
    recent = deque(maxlen=6)

    def store_many(received):
        if not received:
            return
        with live.transaction() as state:
            for index, translation in received.items():
                row = state['rows'][index]
                if not row.get('deleted') and not row.get('edited'):
                    row['raw_translation'] = translation
                    translated = apply_rules(translation, rules, 'translation')
                    if translated:
                        row['translation'] = translated
                        row.pop('error', None)
                        recent.append({'source': row['source'], 'translation': translated})
                    else:
                        row['deleted'] = True

    def store(index, translation):
        store_many({index: translation})

    def worker():
        connection = None
        done = False
        quota_error = None
        try:
            while not done:
                first = pending.get()
                if first is None:
                    break
                group = [first]
                max_deadline = time.monotonic() + BATCH_MAX_WAIT
                while len(group) < BATCH_MAX_ITEMS and sum(len(row['text']) for row in group) < BATCH_MAX_CHARS:
                    remaining = min(BATCH_IDLE_WAIT, max_deadline - time.monotonic())
                    if remaining <= 0:
                        break
                    try:
                        item = pending.get(timeout=remaining)
                    except queue.Empty:
                        break
                    if item is None:
                        done = True
                        break
                    group.append(item)
                rows = live.snapshot()['rows']
                batch = [row for row in group if not rows[row['index']].get('deleted')]
                if not batch:
                    continue
                if quota_error:
                    with live.transaction() as state:
                        for item in batch:
                            row = state['rows'][item['index']]
                            if not row.get('translation') and not row.get('deleted'):
                                row['error'] = quota_error
                    continue
                try:
                    if connection is None:
                        provider, config = translation_profile()
                        connection = provider, {**config, 'live_prompt': options['prompt']}
                    translate_batch(batch, target_language=target, connection=connection,
                                    context={'previous': list(recent)} if recent else None,
                                    on_result=store, on_batch=store_many)
                except (OSError, ValueError, RuntimeError) as error:
                    if isinstance(error, TranslationUnavailable) and error.daily_limit:
                        quota_error = str(error)
                    with live.transaction() as state:
                        for item in batch:
                            row = state['rows'][item['index']]
                            if not row.get('translation') and not row.get('deleted'):
                                row['error'] = str(error)
        except Exception as error:
            worker_errors.append(error)

    def _prepare_row(item, cached=None):
        index, raw = item['index'], item['text']
        timestamp = item['timestamp']
        row = previous.get(index, {})
        if (row.get('raw'), row.get('timestamp')) != (raw, timestamp):
            older = older_cues.get((raw, timestamp), {})
            text = apply_rules(raw, rules, 'source')
            row = {'timestamp': timestamp, 'raw': raw, 'source': text}
            if (older.get('raw'), older.get('timestamp')) == (raw, timestamp):
                if older.get('manual_deleted'):
                    row.update(deleted=True, manual_deleted=True)
                if older.get('source') == text:
                    cached = older.get('translation') if older.get('edited') else older.get('raw_translation')
                    if older.get('edited'):
                        row['edited'] = True
            elif raw and text != raw:
                cached = None
            if raw and not text:
                row['deleted'] = True
            if cached and not row.get('deleted'):
                row['raw_translation'] = cached
                translated = cached if row.get('edited') else apply_rules(cached, rules, 'translation')
                if translated:
                    row['translation'] = translated
                else:
                    row['deleted'] = True
        row.pop('error', None)
        return index, row

    def add(item, cached=None):
        index, row = _prepare_row(item, cached)
        with live.transaction() as state:
            state['rows'][index] = row
        if not row.get('deleted') and not row.get('translation'):
            pending.put({'index': index, 'text': row['source']})

    def add_many(entries):
        prepared = [_prepare_row(item, cached) for item, cached in entries]
        if not prepared:
            return
        with live.transaction() as state:
            for index, row in prepared:
                state['rows'][index] = row
        for index, row in prepared:
            if not row.get('deleted') and not row.get('translation'):
                pending.put({'index': index, 'text': row['source']})

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        if rescan:
            scan(add)
        elif history and scan_complete:
            add_many([({'index': index, 'text': row['raw'], 'timestamp': row['timestamp']}, None)
                      for index, row in history.items()])
        elif live.output.is_file() and live.output.stat().st_size:
            source_rows = parse_srt(source.read_text(encoding='utf-8-sig', errors='replace')) if source.is_file() else []
            original = {row['timestamp']: row['text'] for row in source_rows}
            add_many([({**row, 'index': str(index), 'text': original.get(row['timestamp'], '')}, row['text'])
                      for index, row in enumerate(parse_srt(live.output.read_text(encoding='utf-8')), 1)])
        elif has_source_subtitles(source):
            add_many([(row, None) for row in parse_srt(source.read_text(encoding='utf-8-sig', errors='replace'))])
        else:
            scan(add)
        with live.transaction() as state:
            state['scan_complete'] = True
        report_progress('Nhận dạng', 100)
    finally:
        pending.put(None)
        thread.join()
    if worker_errors:
        raise RuntimeError(str(worker_errors[0]))
    with live.transaction() as state:
        live.publish(state)
        state['phase'] = 'finalizing'
