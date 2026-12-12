"""Run speech translation in a process separate from the OpenCV web server."""
import sys
import os
from pathlib import Path

import av
from recognition import transcribe_video_audio


if __name__ == '__main__':
    video = Path(sys.argv[1])
    with av.open(str(video)) as container:
        if not container.streams.audio:
            sys.exit('Video không có âm thanh để Whisper dịch.')
    model = None
    if len(sys.argv) > 4:
        from faster_whisper import WhisperModel
        model = WhisperModel(os.getenv('WHISPER_MODEL', 'base'), device='auto', compute_type='default')
        transcribe_video_audio(video, Path(sys.argv[4]), language=sys.argv[3], model=model)
    transcribe_video_audio(video, Path(sys.argv[2]), language=sys.argv[3], task='translate', model=model)
