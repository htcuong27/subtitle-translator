import json
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Dict, List, Tuple


def clean_ocr_subtitle(text):
    return "\n".join(line.strip() for line in text.replace("\ufffd", "").splitlines() if any(c.isalnum() for c in line))


# Common partial reads of the domain when it overlaps the dialogue.
_WATERMARK = re.compile(
    r"(?i)(?<![a-z])(?:duanju\s*\.(?:\s*one|[a-z]{0,3})|(?:uanju|anju|nju|mju|ju|u|w)\s*\.\s*one)(?![a-z])"
    r"|(?<=[\u3400-\u9fff])(?:one|T[vy]u\.?one)$"
)


def prepare_ocr_frame(frame, config):
    """Mask everything outside OCR regions."""
    import numpy as np
    height, width = frame.shape[:2]
    mask = np.zeros((height, width), dtype=bool)
    for region in config['regions']:
        y1, y2, x1, x2 = parse_crop_box(','.join(map(str, region)), width, height)
        mask[y1:y2, x1:x2] = True
    for region in config.get('exclude', []):
        y1, y2, x1, x2 = parse_crop_box(','.join(map(str, region)), width, height)
        mask[y1:y2, x1:x2] = False
    result = frame.copy()
    result[~mask] = 0
    return result


def parse_ocr_config(value):
    config = json.loads(value) if isinstance(value, str) else value
    if not isinstance(config, dict) or not config.get('regions'):
        raise ValueError('Cần ít nhất một vùng OCR')
    if config.get('backend', 'rapidocr') not in ('rapidocr', 'vision'):
        raise ValueError('Bộ nhận dạng OCR không hợp lệ.')
    for name in ('regions', 'exclude'):
        regions = config.get(name, [])
        if not isinstance(regions, list):
            raise ValueError('Danh sách vùng OCR không hợp lệ')
        for box in regions:
            if (not isinstance(box, list) or len(box) != 4 or
                    any(type(v) not in (int, float) or not 0 <= v <= 1 for v in box) or
                    box[0] >= box[1] or box[2] >= box[3]):
                raise ValueError('Vùng OCR phải có tọa độ tỉ lệ hợp lệ')
    return config


def _white_horizontal_lines(crop, ocr, min_confidence):
    import cv2
    import numpy as np

    results, _ = ocr(crop)
    kept = []
    for points, text, confidence in results or []:
        text = _WATERMARK.sub("", text).strip()
        confidence = float(confidence)
        if not text or confidence <= min_confidence:
            continue

        box = np.asarray(points, dtype=np.float32)
        top, bottom = box[1] - box[0], box[2] - box[3]
        height = (np.linalg.norm(box[3] - box[0]) + np.linalg.norm(box[2] - box[1])) / 2
        width = (np.linalg.norm(top) + np.linalg.norm(bottom)) / 2
        if height < 2 or width < 0.85 * height:
            continue
        if any(abs(dy) > 0.14 * abs(dx) for dx, dy in (top, bottom)):
            continue

        x, y, w, h = cv2.boundingRect(box)
        x0, y0 = max(0, x), max(0, y)
        patch = crop[y0:y+h, x0:x+w]
        if not patch.size:
            continue
        mask = np.zeros(patch.shape[:2], dtype=np.uint8)
        cv2.fillConvexPoly(mask, np.rint(box - (x0, y0)).astype(np.int32), 1)
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        # Local contrast rejects flat bright backgrounds while retaining white strokes.
        dark_nearby = cv2.erode(gray, np.ones((5, 5), dtype=np.uint8))
        bright_edges = (patch.max(axis=2) >= 195) & (gray - dark_nearby >= 35) & (mask != 0)
        white = (patch.min(axis=2) >= 195) & (np.ptp(patch, axis=2) <= 35)
        white_edges = np.count_nonzero(bright_edges & white)
        # A bright backdrop can contribute edges around an otherwise crisp subtitle.
        area = np.count_nonzero(mask)
        edges = np.count_nonzero(bright_edges)
        white_subtitle = white_edges >= max(4, 0.015 * area, 0.5 * edges)
        crisp_subtitle = (confidence >= 0.90 and
                          white_edges >= max(4, 0.04 * area, 0.35 * edges))
        if white_subtitle or crisp_subtitle:
            center = (float(box[:, 1].mean()) / crop.shape[0],
                      float(box[:, 0].mean()) / crop.shape[1])
            kept.append((center, text, confidence))

    return sorted(kept)


def read_white_horizontal_text(crop, ocr, config=None):
    # Vision reports 0.3 for some legible lines with overlapping text.
    minimum = 0.25 if (config or {}).get('backend') == 'vision' else 0.40
    return [(text, confidence) for _, text, confidence in _white_horizontal_lines(crop, ocr, minimum)]


def _smart_max_duration(text: str) -> float:
    """Max display duration based on text length. Prevents static subtitles."""
    return max(1.0, min(6.0, len(text) * 0.4 + 0.6))


# ---------------------------------------------------------------------------
# Whisper split by intra-segment silence
# ---------------------------------------------------------------------------

def _split_whisper_by_gaps(segments, gap_threshold: float = 0.75, language: str = "zh") -> List[Dict]:
    """
    Split Whisper segments further whenever word-level gap > gap_threshold.
    This prevents one segment from spanning a long silence (frozen subtitle).
    Returns list of {'start', 'end', 'text'} dicts.
    """
    result = []
    for seg in segments:
        words = [w for w in (seg.words or []) if w.start is not None and w.end is not None]
        if not words:
            if seg.text.strip():
                result.append({"start": seg.start, "end": seg.end, "text": seg.text.strip()})
            continue
        cur = [words[0]]
        for w in words[1:]:
            if w.start - cur[-1].end > gap_threshold:
                s, e = cur[0].start, cur[-1].end
                t = ("".join(x.word.strip() for x in cur) if language == "zh" else "".join(x.word for x in cur).strip())
                if t:
                    result.append({"start": s, "end": e, "text": t})
                cur = [w]
            else:
                cur.append(w)
        if cur:
            s, e = cur[0].start, cur[-1].end
            t = ("".join(x.word.strip() for x in cur) if language == "zh" else "".join(x.word for x in cur).strip())
            if t:
                result.append({"start": s, "end": e, "text": t})
    return result


def _text_overlap_ratio(a: str, b: str) -> float:
    """Ratio of matching chars between two strings (simple longest-common-chars approach)."""
    if not a or not b:
        return 0.0
    # Use shorter/longer as basis
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    # Count characters of shorter that appear in longer (positional)
    matched = 0
    pos = 0
    for ch in shorter:
        idx = longer.find(ch, pos)
        if idx != -1:
            matched += 1
            pos = idx + 1
    return matched / max(len(shorter), 1)


def _merge_segments(items: List[Dict]) -> List[Dict]:
    """Merge overlapping or same/similar-text adjacent segments."""
    items = sorted(items, key=lambda x: x["start"])
    merged = []
    for item in items:
        if not item.get("text", "").strip():
            continue
        if not merged:
            merged.append(dict(item))
            continue
        prev = merged[-1]
        gap = item["start"] - prev["end"]

        # Exact same text within 2s gap -> extend
        if item["text"] == prev["text"] and gap < 2.0:
            prev["end"] = max(prev["end"], item["end"])
            continue

        # One contains the other (substring match)
        if item["text"] in prev["text"] and gap < 2.0:
            prev["end"] = max(prev["end"], item["end"])
            continue
        if prev["text"] in item["text"] and gap < 2.0:
            prev["text"] = item["text"]  # prefer the longer/fuller version
            prev["end"] = max(prev["end"], item["end"])
            continue

        # Fuzzy near-duplicate: > 85% char overlap and gap < 1.5s -> merge, keep longer text
        if gap < 1.5 and _text_overlap_ratio(prev["text"], item["text"]) > 0.85:
            if len(item["text"]) > len(prev["text"]):
                prev["text"] = item["text"]
            prev["end"] = max(prev["end"], item["end"])
            continue

        # Overlapping segments
        if item["start"] < prev["end"]:
            # Trim previous end to avoid overlap
            prev["end"] = item["start"] - 0.05
            if prev["end"] <= prev["start"]:
                merged.pop()
            merged.append(dict(item))
        else:
            merged.append(dict(item))
    return merged


def parse_crop_box(crop_str: str, width: int, height: int) -> Tuple[int, int, int, int]:
    """Parse 'ymin,ymax,xmin,xmax' to pixel coordinates (y1, y2, x1, x2)."""
    if not crop_str:
        return int(height * 0.78), int(height * 0.96), int(width * 0.12), int(width * 0.88)
    parts = [float(p.strip()) for p in crop_str.split(",")]
    if len(parts) != 4:
        raise ValueError("crop-box phải có 4 giá trị: ymin,ymax,xmin,xmax")
    ymin, ymax, xmin, xmax = parts
    y1 = int(ymin * height) if ymin <= 1.0 else int(ymin)
    y2 = int(ymax * height) if ymax <= 1.0 else int(ymax)
    x1 = int(xmin * width) if xmin <= 1.0 else int(xmin)
    x2 = int(xmax * width) if xmax <= 1.0 else int(xmax)
    y1 = max(0, min(height - 1, y1))
    y2 = max(y1 + 1, min(height, y2))
    x1 = max(0, min(width - 1, x1))
    x2 = max(x1 + 1, min(width, x2))
    return y1, y2, x1, x2


def _similar_ocr_text(first, second):
    if first == second:
        return True
    length = min(len(first), len(second))
    if length < 5:
        return False
    limit = min(2, max(1, length // 6))
    if abs(len(first) - len(second)) > limit:
        return False
    changes = SequenceMatcher(None, first, second, autojunk=False).get_opcodes()
    return sum(max(a2 - a1, b2 - b1) for tag, a1, a2, b1, b2 in changes if tag != 'equal') <= limit


def _group_ocr_samples(texts):
    readings = Counter()
    anchor = ""
    start = 0
    end = 0
    for index, text in enumerate(texts):
        normalized = "".join(text.split())
        # Compare against the first sample so small changes cannot accumulate.
        if readings and (not normalized or not _similar_ocr_text(anchor, normalized)):
            yield start, index, readings.most_common(1)[0][0]
            readings.clear()
        if normalized:
            if not readings:
                anchor, start = normalized, index
            readings[text] += 1
            end = index + 1
    if readings:
        yield start, end, readings.most_common(1)[0][0]


def _refine_ocr_transition(left_frame, right_frame, left_text, right_text, read, stride):
    left = "".join(left_text.split())
    right = "".join(right_text.split())
    frames = [*range(left_frame, right_frame, stride), right_frame]
    readings = [left, *("".join(read(frame).split()) for frame in frames[1:-1]), right]

    # Follow the new reading back from the confirmed sample on the right.
    start = len(frames) - 1
    while start > 1:
        previous = readings[start - 1]
        if previous == left or not _similar_ocr_text(right, previous):
            break
        start -= 1

    # A short blank between two cues can fit entirely inside this bracket.
    last = start - 1
    while last > 0 and not _similar_ocr_text(left, readings[last]):
        last -= 1
    return frames[last + 1], frames[start]


def subtitle_crops(frame, config, bounds):
    height, width = frame.shape[:2]
    if not config:
        y1, y2, x1, x2 = bounds
        yield frame[y1:y2, x1:x2]
        return
    def boxes(name):
        return [parse_crop_box(','.join(map(str, box)), width, height)
                for box in config.get(name, [])]

    excluded = boxes('exclude')
    for y1, y2, x1, x2 in sorted(boxes('regions')):
        crop = frame[y1:y2, x1:x2]
        if excluded:
            crop = crop.copy()
            for top, bottom, left, right in excluded:
                a, b = max(top, y1), min(bottom, y2)
                c, d = max(left, x1), min(right, x2)
                if a < b and c < d:
                    crop[a-y1:b-y1, c-x1:d-x1] = 0
        yield crop


def subtitle_crop_signature(crop):
    import cv2
    import numpy as np

    low, high = crop.min(axis=2), crop.max(axis=2)
    bright = (low >= 195) & (high - low <= 35)
    if np.count_nonzero(bright) < 4:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return bright & (gray - cv2.erode(gray, np.ones((5, 5), np.uint8)) >= 35)
