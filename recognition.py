import math
import os
import re
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Tuple
from media import _get_video_info, progress_items
from subtitles import format_timestamp_srt, parse_srt, write_srt
from subtitle_analysis import (
    clean_ocr_subtitle, prepare_ocr_frame, parse_ocr_config as parse_ocr_config,
    read_white_horizontal_text, _smart_max_duration, _split_whisper_by_gaps, _merge_segments,
    parse_crop_box, _group_ocr_samples, _refine_ocr_transition, subtitle_crops,
    subtitle_crop_signature,
)


def _ocr_engine(*, subtitle_only=False):
    """Lazy-load RapidOCR. Returns engine or None if not installed."""
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        return RapidOCR(det_limit_type="max", use_cls=False) if subtitle_only else RapidOCR()
    except ImportError:
        return None


@contextmanager
def subtitle_ocr_engine(config):
    if (config or {}).get('backend') == 'vision':
        from vision_ocr import vision_ocr
        with vision_ocr() as engine:
            yield engine
    else:
        engine = _ocr_engine(subtitle_only=True)
        if engine is None:
            raise RuntimeError("Cần RapidOCR để chạy chế độ Chỉ OCR")
        yield engine


def _ocr_crop_at(cap, ocr, t_sec, fps, y1, y2, x1, x2, duration, ocr_config=None, white_horizontal=False, frame_index=None) -> str:
    """Read frame at t_sec and OCR the subtitle crop region. Returns text or ''."""
    import cv2
    if t_sec < 0 or t_sec > duration:
        return ""
    cap.set(cv2.CAP_PROP_POS_FRAMES, int(t_sec * fps) if frame_index is None else frame_index)
    ret, frame = cap.read()
    if not ret:
        return ""
    if ocr_config:
        frame = prepare_ocr_frame(frame, ocr_config)
    crop = frame[y1:y2, x1:x2]
    if white_horizontal:
        return clean_ocr_subtitle("\n".join(text for text, _ in read_white_horizontal_text(crop, ocr)))
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    white_px = int((gray > 215).sum())
    if white_px < 120 or white_px > (crop.shape[0] * crop.shape[1] * 0.45):
        return ""
    res, _ = ocr(crop)
    if not res:
        return ""
    return "".join(clean_ocr_subtitle(text) for _, text, confidence in res if float(confidence) > 0.40)


# ---------------------------------------------------------------------------
# Gap scanning for hardsubs missed by Whisper
# ---------------------------------------------------------------------------

def _scan_gaps_for_hardsubs(cap, ocr, speech_segs, fps, duration, y1, y2, x1, x2,
                             gap_threshold=2.0, step=1.0, ocr_config=None) -> List[Dict]:
    """Scan silence gaps between speech segments for hardcoded subtitles."""
    gaps = []
    prev_end = 0.0
    for s in sorted(speech_segs, key=lambda x: x["start"]):
        if s["start"] - prev_end > gap_threshold:
            gaps.append((prev_end, s["start"]))
        prev_end = max(prev_end, s["end"])
    if duration - prev_end > gap_threshold:
        gaps.append((prev_end, duration))

    gap_subs = []
    for g_start, g_end in progress_items("OCR quét khoảng lặng", gaps):
        t = g_start + 0.8
        last_text = ""
        last_text_start = None
        while t < g_end - 0.4:
            text = _ocr_crop_at(cap, ocr, t, fps, y1, y2, x1, x2, duration, ocr_config=ocr_config)
            if text and len(text) >= 2:
                if text != last_text:
                    if last_text and last_text_start is not None:
                        gap_subs.append({
                            "start": max(0.0, last_text_start),
                            "end": min(duration, t - 0.1),
                            "text": last_text,
                        })
                    last_text = text
                    last_text_start = t - 0.4
            else:
                if last_text and last_text_start is not None:
                    gap_subs.append({
                        "start": max(0.0, last_text_start),
                        "end": min(duration, t - 0.05),
                        "text": last_text,
                    })
                    last_text = ""
                    last_text_start = None
            t += step
        if last_text and last_text_start is not None:
            gap_subs.append({
                "start": max(0.0, last_text_start),
                "end": min(duration, t),
                "text": last_text,
            })
    return gap_subs


# ---------------------------------------------------------------------------
# Merge overlapping / duplicate subtitle segments
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Core transcription functions
# ---------------------------------------------------------------------------

def _recognize_speech(video_path: Path, language: str, task: str = 'transcribe', model=None):
    if model is None:
        print(f"Đang tải Whisper model để nhận diện âm thanh ({language})...")
        from faster_whisper import WhisperModel
        whisper_model_name = os.getenv("WHISPER_MODEL", "base")
        model = WhisperModel(whisper_model_name, device="auto", compute_type="default")
    print(f"Đang phân tích âm thanh từ {video_path.name}...")
    segments, _ = model.transcribe(
        str(video_path),
        language=language,
        task=task,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=400),
    )
    return _split_whisper_by_gaps(segments, language='en' if task == 'translate' else language)


def transcribe_video_audio(video_path: Path, output_srt: Path, language: str = "zh", task: str = 'transcribe', model=None) -> None:
    """Whisper-only audio transcription with smart word-gap splitting."""
    options = {}
    if task != 'transcribe':
        options['task'] = task
    if model is not None:
        options['model'] = model
    raw_segs = _recognize_speech(video_path, language, **options)
    items = []
    for idx, seg in enumerate(raw_segs, start=1):
        text = seg["text"].strip()
        if not text:
            continue
        start_ts = format_timestamp_srt(seg["start"])
        end_ts = format_timestamp_srt(seg["end"])
        items.append({
            "index": str(idx),
            "timestamp": f"{start_ts} --> {end_ts}",
            "text": text,
        })
    write_srt(items, output_srt)
    print(f"Hoàn thành trích xuất âm thanh ({language}, {len(items)} câu): {output_srt}")


def transcribe_video_ocr(video_path, output_srt, crop_box=None, ocr_config=None, on_cue=None):
    """Read hardcoded subtitles and publish each cue once its timing is resolved."""
    with subtitle_ocr_engine(ocr_config) as ocr:
        return _transcribe_video_ocr(video_path, output_srt, crop_box, ocr_config, on_cue, ocr)


def _transcribe_video_ocr(video_path, output_srt, crop_box, ocr_config, on_cue, ocr):
    import cv2
    import numpy as np

    fps, duration, width, height = _get_video_info(video_path)
    bounds = crop_box or parse_crop_box(None, width, height)
    cap = cv2.VideoCapture(str(video_path))
    fine_cap = cv2.VideoCapture(str(video_path))
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if frame_count > 0:
        duration = min(duration, frame_count / fps)
    last_frame = max(0, math.ceil(duration * fps) - 1)
    if frame_count > 0:
        last_frame = min(last_frame, frame_count - 1)
    coarse_stride = max(1, round(0.20 * fps))
    fine_stride = max(1, round(0.05 * fps))
    frames = [*range(0, last_frame, coarse_stride), last_frame]
    items = []
    recognized = OrderedDict()
    next_frame = 0
    next_fine = None

    def read(frame_index, *, fine=False):
        nonlocal next_frame, next_fine
        capture = fine_cap if fine else cap
        position = next_fine if fine else next_frame
        if fine and (position is None or not 0 <= frame_index - position <= coarse_stride):
            capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
            position = frame_index
        while position < frame_index:
            if not capture.grab():
                raise RuntimeError(f"Không đọc được khung OCR {frame_index}")
            position += 1
        if fine:
            next_fine = frame_index + 1
        else:
            next_frame = frame_index + 1
        ok, frame = capture.read()
        if not ok:
            raise RuntimeError(f"Không đọc được khung OCR {frame_index}")
        result = []
        for region, crop in enumerate(subtitle_crops(frame, ocr_config, bounds)):
            signature = subtitle_crop_signature(crop)
            if signature is None or not signature.any():
                continue
            # Share exact stroke matches between the main scan and timing refinement.
            key = region, np.packbits(signature).tobytes()
            if key not in recognized:
                text = clean_ocr_subtitle("\n".join(t for t, _ in read_white_horizontal_text(crop, ocr, ocr_config)))
                recognized[key] = text
                if len(recognized) > 64:
                    recognized.popitem(last=False)
            else:
                text = recognized[key]
                recognized.move_to_end(key)
            if text and text not in result:
                result.append(text)
        return "\n".join(result)

    readings = []
    transitions = {}

    def transition(index):
        if index not in transitions:
            transitions[index] = _refine_ocr_transition(
                frames[index - 1], frames[index], readings[index - 1], readings[index],
                lambda frame: read(frame, fine=True), fine_stride,
            )
        return transitions[index]

    def samples():
        for frame in progress_items("OCR quét khung hình", frames):
            readings.append(read(frame))
            yield readings[-1]

    try:
        for first, last, text in _group_ocr_samples(samples()):
            start = transition(first)[1] / fps if first else 0.0
            end = transition(last)[0] / fps if last < len(readings) else duration
            # Brief false reads on cuts can survive frame-level filtering.
            if end - start >= 0.12:
                item = {"index": str(len(items) + 1), "text": text,
                        "timestamp": f"{format_timestamp_srt(start)} --> {format_timestamp_srt(end)}"}
                items.append(item)
                if on_cue:
                    on_cue(item)
    finally:
        cap.release()
        fine_cap.release()
    if not items:
        raise RuntimeError("OCR không tìm thấy phụ đề. Hãy kiểm tra vùng OCR và chữ trên video.")
    temporary = output_srt.with_suffix(".srt.tmp")
    write_srt(items, temporary)
    temporary.replace(output_srt)
    print(f"Hoàn thành trích xuất OCR ({len(items)} câu): {output_srt}")


def transcribe_video_hybrid(video_path: Path, output_srt: Path, language: str = "zh",
                             crop_box: Tuple[int, int, int, int] = None, ocr_config=None) -> None:
    """
    Hybrid transcription combining Whisper ASR + RapidOCR hardsub reading.

    Pipeline:
    1. Whisper: get word-level timestamps (accurate start/end of speech)
    2. OCR: read actual hardsub text from video frames (more accurate than Whisper ASR)
    3. Gap scan: find subtitles in silence gaps that Whisper completely missed
    4. Merge: deduplicate overlapping entries
    5. Smart timing: cap duration per text length so subtitles disappear with speech
    """
    import cv2

    ocr = _ocr_engine()
    if ocr is None:
        print("⚠ rapidocr-onnxruntime không được cài. Dùng chế độ Whisper-only.")
        print("  Để cài: pip install rapidocr-onnxruntime")
        return transcribe_video_audio(video_path, output_srt, language)

    speech_segs = _recognize_speech(video_path, language)
    print(f"Whisper nhận diện {len(speech_segs)} đoạn lời nói.")

    fps, duration, width, height = _get_video_info(video_path)
    cap = cv2.VideoCapture(str(video_path))
    try:
        if ocr_config:
            y1, y2, x1, x2 = 0, height, 0, width
        elif crop_box:
            y1, y2, x1, x2 = crop_box
        else:
            y1, y2, x1, x2 = parse_crop_box(None, width, height)

        # Phase 1: enrich speech segments with OCR text
        print("Đang trích xuất chữ hardsub từ video bằng OCR...")
        combined = []
        for seg in progress_items("OCR theo lời thoại", speech_segs):
            mid = (seg["start"] + seg["end"]) / 2.0
            text_ocr = _ocr_crop_at(cap, ocr, mid, fps, y1, y2, x1, x2, duration, ocr_config=ocr_config)
            if not text_ocr:
                text_ocr = _ocr_crop_at(cap, ocr, seg["start"] + 0.3, fps, y1, y2, x1, x2, duration, ocr_config=ocr_config)
            final_text = text_ocr if text_ocr else seg["text"].strip()
            if not final_text:
                continue
            combined.append({
                "start": seg["start"],
                "end": seg["end"],
                "text": final_text,
                "source": "hybrid" if text_ocr else "whisper",
            })

        # Phase 2: gap scan for missed hardsubs
        print("Đang quét khoảng lặng để tìm phụ đề bị bỏ sót...")
        gap_subs = _scan_gaps_for_hardsubs(
            cap, ocr, speech_segs, fps, duration, y1, y2, x1, x2,
            gap_threshold=2.0, step=1.0, ocr_config=ocr_config,
        )
        if gap_subs:
            print(f"  → Tìm thêm {len(gap_subs)} câu phụ đề trong khoảng lặng.")
        for gs in gap_subs:
            combined.append({**gs, "source": "gap_ocr"})
    finally:
        cap.release()

    # Phase 3: merge overlapping/duplicates
    merged = _merge_segments(combined)

    # Phase 4: apply smart duration cap
    final_items = []
    for idx, item in enumerate(merged, start=1):
        text = item["text"].strip()
        if not text:
            continue
        start = item["start"]
        end = item["end"]
        max_dur = _smart_max_duration(text)
        if end - start > max_dur:
            end = start + max_dur
        if end - start < 0.4:
            end = start + 0.4
        start_ts = format_timestamp_srt(start)
        end_ts = format_timestamp_srt(end)
        final_items.append({
            "index": str(idx),
            "timestamp": f"{start_ts} --> {end_ts}",
            "text": text,
        })

    write_srt(final_items, output_srt)
    print(f"Hoàn thành trích xuất hybrid ({len(final_items)} câu): {output_srt}")


def _run_ocr_correction_pass(video_path: Path, zh_srt: Path,
                             crop_box: Tuple[int, int, int, int] = None, ocr_config=None) -> None:
    """
    When video has an embedded subtitle stream, run OCR to verify/correct text.
    Updates zh_srt in-place when OCR reads hardsub more accurately.
    """
    import cv2

    ocr = _ocr_engine()
    if ocr is None:
        return

    items = parse_srt(zh_srt.read_text(encoding="utf-8", errors="ignore"))
    if not items:
        return

    fps, duration, width, height = _get_video_info(video_path)
    cap = cv2.VideoCapture(str(video_path))
    try:
        if ocr_config:
            y1, y2, x1, x2 = 0, height, 0, width
        elif crop_box:
            y1, y2, x1, x2 = crop_box
        else:
            y1, y2, x1, x2 = parse_crop_box(None, width, height)

        def _ts_to_sec(s):
            h, m, rest = s.split(":")
            secs, ms = rest.replace(",", ".").split(".")
            return int(h) * 3600 + int(m) * 60 + int(secs) + int(ms) / 1000

        corrected = 0
        updated_items = []
        for item in progress_items("OCR hiệu chỉnh phụ đề", items):
            parts = item["timestamp"].split(" --> ")
            t_start = _ts_to_sec(parts[0])
            t_end = _ts_to_sec(parts[1])
            mid = (t_start + t_end) / 2.0

            ocr_text = _ocr_crop_at(cap, ocr, mid, fps, y1, y2, x1, x2, duration, ocr_config=ocr_config)
            if ocr_text and len(ocr_text) >= 2 and ocr_text != item["text"]:
                item = dict(item)
                item["text"] = ocr_text
                corrected += 1
            updated_items.append(item)
    finally:
        cap.release()
    if corrected > 0:
        write_srt(updated_items, zh_srt)
        print(f"  OCR correction: {corrected}/{len(items)} câu được hiệu chỉnh.")


def detect_subtitle_region(video):
    """Find a centered band with changing Chinese text across sampled frames."""
    import cv2

    ocr = _ocr_engine()
    if ocr is None:
        raise RuntimeError("RapidOCR chưa được cài đặt")
    cap = cv2.VideoCapture(str(video))
    bands = {}
    try:
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if frame_count <= 0:
            raise ValueError("Không đọc được video")
        for index in sorted({int((frame_count - 1) * fraction / 10) for fraction in range(1, 10)}):
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = cap.read()
            if not ok:
                continue
            height, width = frame.shape[:2]
            if max(height, width) > 960:
                scale = 960 / max(height, width)
                frame = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))))
                height, width = frame.shape[:2]
            results, _ = ocr(frame)
            for points, text, confidence in results or []:
                han = ''.join(re.findall(r'[\u3400-\u9fff]', text))
                if len(han) < 2 or float(confidence) < 0.55:
                    continue
                xs, ys = zip(*points)
                x1, x2 = min(xs) / width, max(xs) / width
                y1, y2 = min(ys) / height, max(ys) / height
                cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                if abs(cx - 0.5) <= 0.2 and 0.38 <= cy <= 0.98 and y2 - y1 <= 0.13:
                    # Overlap bands so a line close to a boundary can still cluster.
                    for band in range(round(cy * 25) - 1, round(cy * 25) + 2):
                        bands.setdefault(band, []).append((index, han, y1, y2, x1, x2))
    finally:
        cap.release()
    candidates = [rows for rows in bands.values()
                  if len({row[0] for row in rows}) >= 2 and len({row[1] for row in rows}) >= 2]
    if not candidates:
        return None
    rows = max(candidates, key=lambda rows: (len({row[0] for row in rows}), sum(row[2] for row in rows) / len(rows)))
    return [max(0, min(row[2] for row in rows) - 0.025),
            min(1, max(row[3] for row in rows) + 0.025),
            max(0, min(0.04, min(row[4] for row in rows) - 0.025)),
            min(1, max(0.96, max(row[5] for row in rows) + 0.025))]
