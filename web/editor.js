'use strict';

let editorContext = null;
let editorDirty = false;
let srtDirty = false;
let studioDirty = false;
let studioMasks = [];
let selectedMask = -1;
const editor = document.getElementById('subtitleText');
const instant = document.getElementById('instantText');
const editorStatus = document.getElementById('editorStatus');
let cues = [];
let sourceCues = [];
let selectedCue = -1;
let voiceWaveform = null;
let rawValid = true;
const overlay = document.getElementById('subtitleOverlay');
const cueList = document.getElementById('cueList');
const editOnVideo = document.getElementById('editOnVideo');
function sameEditorContext() {
  return editorContext && JSON.stringify(editorContext) === JSON.stringify(currentEditorContext());
}
function resetDirectEditor() {
  invalidateVoicePreview();
  editorContext = null; editorDirty = false; srtDirty = false; studioDirty = false; studioMasks = []; selectedMask = -1; cues = []; sourceCues = []; selectedCue = -1;
  renderMasks(); renderCueTimeline();
  editor.value = ''; instant.value = ''; rawValid = true;
  document.getElementById('subtitleSource').value = '';
  overlay.replaceChildren(); cueList.replaceChildren();
  document.getElementById('selectedCue').textContent = 'Tải phụ đề cho video đang xem để bắt đầu.';
}
function requireEditor() {
  if (!sameEditorContext()) throw new Error('Bấm Tải SRT của video đang xem trước khi chỉnh.');
  if (!rawValid) throw new Error('Sửa lỗi SRT nâng cao trước khi chỉnh trên video.');
}
function selectCue(index, seek = false) {
  if (selectedCue !== index) invalidateVoicePreview();
  selectedCue = index;
  const cue = cues[index];
  if (!cue) return;
  instant.value = cue.text;
  document.getElementById('textStart').value = cue.start.toFixed(3);
  document.getElementById('textEnd').value = cue.end.toFixed(3);
  document.getElementById('selectedCue').textContent = `Đang sửa câu ${index + 1} · ${Subtitles.timestamp(cue.start)} → ${Subtitles.timestamp(cue.end)}`;
  if (seek) { videoElement.pause(); videoElement.currentTime = cue.start; }
  renderCueList();
  paintSubtitles();
  if (seek && !videoPreview.hidden && window.matchMedia('(max-width: 1100px)').matches) videoElement.scrollIntoView({block: 'center'});
}
function setSourceText(text) {
  document.getElementById('subtitleSource').value = text || '';
  try { sourceCues = Subtitles.parse(text || ''); }
  catch { sourceCues = []; }
}
function renderCueList() {
  const fragment = document.createDocumentFragment();
  cues.forEach((cue, index) => {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'cue-row';
    button.setAttribute('aria-pressed', String(index === selectedCue));
    const time = document.createElement('span'); time.className = 'cue-time';
    time.textContent = `${index + 1} · ${Subtitles.timestamp(cue.start)}`; button.append(time);
    const matched = Subtitles.matchingSources(cue, sourceCues);
    if (matched.length) {
      const source = document.createElement('span'); source.className = 'cue-source';
      source.textContent = `Nguồn (theo thời gian): ${matched.map(item => item.text).join(' ')}`; button.append(source);
    }
    const translation = document.createElement('span'); translation.className = 'cue-translation';
    translation.textContent = cue.text; button.append(translation);
    button.addEventListener('click', () => selectCue(index, true));
    fragment.append(button);
  });
  cueList.replaceChildren(fragment);
  renderCueTimeline();
}
function attachClipDrag(clip, track, start, end, onMove, onClick) {
  let drag = null, suppressClick = false;
  clip.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !Timeline.shift(start, end, 0, state.duration)) return;
    const rect = clip.getBoundingClientRect();
    const edgeWidth = Math.min(8, rect.width / 4);
    const edge = event.clientX - rect.left < edgeWidth ? 'start' : rect.right - event.clientX < edgeWidth ? 'end' : null;
    drag = {id: event.pointerId, x: event.clientX, width: track.getBoundingClientRect().width,
      duration: state.duration, moved: false, interval: null, edge};
    if (drag.width > 0) clip.setPointerCapture(event.pointerId);
    else drag = null;
  });
  clip.addEventListener('pointermove', event => {
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.x;
    if (Math.abs(dx) < 4 && !drag.moved) return;
    drag.moved = true;
    const delta = dx / drag.width * drag.duration;
    drag.interval = drag.edge ? Timeline.resize(start, end, delta, drag.duration, drag.edge) : Timeline.shift(start, end, delta, drag.duration);
    if (drag.interval) {
      clip.style.left = `${100 * drag.interval.start / drag.duration}%`;
      clip.style.width = `${100 * (drag.interval.end - drag.interval.start) / drag.duration}%`;
    }
  });
  clip.addEventListener('pointerup', event => {
    if (!drag || event.pointerId !== drag.id) return;
    const completed = drag; drag = null;
    if (completed.moved) {
      suppressClick = true;
      if (completed.interval && state.duration === completed.duration) onMove(completed.interval);
      else { clip.style.left = `${100 * start / completed.duration}%`; clip.style.width = `${100 * (end - start) / completed.duration}%`; }
    }
  });
  clip.addEventListener('pointercancel', () => { drag = null; clip.style.left = `${100 * start / state.duration}%`; clip.style.width = `${100 * (end - start) / state.duration}%`; });
  clip.addEventListener('click', event => {
    if (suppressClick) { suppressClick = false; event.preventDefault(); return; }
    onClick();
  });
}
const trackPlayheads = Array.from(document.querySelectorAll('.timeline-playhead'));
function renderCueTimeline() {
  const tracks = [document.getElementById('subtitleTrack'), document.getElementById('voiceTrack')];
  tracks.forEach(track => track.querySelectorAll('.track-clip').forEach(clip => clip.remove()));
  if (!state.duration) return;
  const useLiveTimeline = Boolean(liveSnapshot.phase) && !editOnVideo.checked && !editorDirty;
  if (useLiveTimeline) {
    const liveFrag = document.createDocumentFragment();
    for (const row of liveSnapshot.rows || []) {
      const cue = liveCue(row);
      if (!cue || cue.start >= state.duration) continue;
      const clip = liveButton(cue.text, () => { videoElement.currentTime = cue.start; });
      clip.className = `track-clip${row.translation ? '' : ' live-pending'}`;
      clip.style.left = `${100 * cue.start / state.duration}%`;
      clip.style.width = `${100 * (Math.min(state.duration, cue.end) - cue.start) / state.duration}%`;
      liveFrag.append(clip);
    }
    tracks[0].append(liveFrag);
  }
  tracks.forEach((track, trackIndex) => {
    if (trackIndex === 0 && useLiveTimeline) return;
    if (trackIndex === 1 && document.getElementById('targetLanguage').value !== 'English') return;
    const frag = document.createDocumentFragment();
    cues.forEach((cue, index) => {
      if (cue.start >= state.duration || cue.end <= 0) return;
      const clip = document.createElement('button');
      clip.type = 'button'; clip.className = 'track-clip';
      clip.style.left = `${100 * Math.max(0, cue.start) / state.duration}%`;
      clip.style.width = `${100 * (Math.min(state.duration, cue.end) - Math.max(0, cue.start)) / state.duration}%`;
      clip.textContent = cue.text; clip.title = cue.text;
      if (trackIndex === 1 && voiceWaveform?.cue === cue) {
        const canvas = document.createElement('canvas');
        canvas.className = 'voice-waveform'; canvas.width = 160; canvas.height = 20;
        const context = canvas.getContext('2d'); context.fillStyle = '#ffe1a6';
        voiceWaveform.peaks.forEach((peak, i) => {
          const height = Math.max(1, peak * canvas.height);
          context.fillRect(i * canvas.width * voiceWaveform.fraction / voiceWaveform.peaks.length,
            (canvas.height - height) / 2, 1, height);
        });
        clip.prepend(canvas);
      }
      clip.setAttribute('aria-label', `${trackIndex ? 'Giọng dự kiến' : 'Câu'} ${index + 1}: ${cue.text}`);
      clip.setAttribute('aria-pressed', String(index === selectedCue));
      attachClipDrag(clip, track, cue.start, cue.end, interval => {
        if (cues[index] !== cue || !sameEditorContext()) return;
        Object.assign(cue, interval); commitCues(); selectCue(index, true);
        editorStatus.textContent = 'Đã chỉnh thời gian câu · chưa lưu.';
      }, () => selectCue(index, true));
      frag.append(clip);
    });
    track.append(frag);
  });
}
function updateTrackPlayheads() {
  const percent = state.duration ? Math.max(0, Math.min(100, 100 * videoElement.currentTime / state.duration)) : 0;
  const left = `${percent}%`;
  for (const playhead of trackPlayheads) playhead.style.left = left;
}
videoElement.addEventListener('timeupdate', updateTrackPlayheads);
videoElement.addEventListener('seeked', updateTrackPlayheads);
function commitCues(repaint = true) {
  invalidateVoicePreview();
  editor.value = Subtitles.serialize(cues); editorDirty = true; srtDirty = true; rawValid = true;
  renderCueList();
  if (repaint) paintSubtitles(true);
}
let lastSubtitleKey = '';
function paintSubtitles(force = false) {
  const enabled = editOnVideo.checked;
  cropCanvas.style.pointerEvents = enabled ? 'none' : 'auto';
  cropCanvas.style.visibility = enabled ? 'hidden' : 'visible';
  document.getElementById('cropBoxGuide').hidden = enabled;
  if (overlay.contains(document.activeElement)) return;
  if (!enabled || !sameEditorContext() || !rawValid) {
    if (lastSubtitleKey !== '') {
      lastSubtitleKey = '';
      overlay.replaceChildren();
    }
    return;
  }
  const activeIndices = Subtitles.active(cues, videoElement.currentTime || 0);
  const key = activeIndices.map(i => `${i}:${cues[i].text}`).join('\0');
  if (!force && key === lastSubtitleKey) return;
  lastSubtitleKey = key;
  const frag = document.createDocumentFragment();
  for (const index of activeIndices) {
    const line = document.createElement('div');
    line.dataset.cueIndex = String(index);
    line.contentEditable = 'plaintext-only'; line.setAttribute('role', 'textbox');
    line.setAttribute('aria-label', `Phụ đề trên video — câu ${index + 1}`);
    line.setAttribute('aria-multiline', 'true'); line.tabIndex = 0;
    line.textContent = cues[index].text;
    line.addEventListener('focus', () => { videoElement.pause(); selectCue(index); });
    line.addEventListener('input', () => {
      cues[index].text = line.innerText.replace(/\r/g, '');
      instant.value = cues[index].text;
      commitCues(false);
      editorStatus.textContent = 'Đã sửa trên video · chưa lưu.';
    });
    line.addEventListener('blur', () => {
      if (!cues[index].text.trim()) {
        cues[index].text = 'Nhập phụ đề'; commitCues(false);
        editorStatus.textContent = 'Dùng Xóa câu đang chọn nếu muốn bỏ câu này.';
      }
      paintSubtitles(true);
    });
    frag.append(line);
  }
  overlay.replaceChildren(frag);
}
editor.addEventListener('input', () => {
  invalidateVoicePreview(); editorDirty = true; srtDirty = true;
  try { cues = Subtitles.parse(editor.value); rawValid = true; selectedCue = -1; renderCueList(); }
  catch (error) { rawValid = false; editorStatus.textContent = error.message; }
  paintSubtitles();
});
editOnVideo.addEventListener('change', () => { paintSubtitles(); renderCueTimeline(); });
videoElement.addEventListener('timeupdate', paintSubtitles);
videoElement.addEventListener('seeked', paintSubtitles);
outputFolder.addEventListener('input', paintSubtitles);
document.getElementById('videoQueue').addEventListener('change', paintSubtitles);
window.addEventListener('beforeunload', event => { if (editorDirty || studioDirty) { event.preventDefault(); event.returnValue = ''; } });
function currentEditorContext() {
  return {video: state.currentVideo,
    videos: state.selected.has(state.currentVideo) ? [...state.selected] : [state.currentVideo],
    output: outputFolder.value.trim() || 'outputs', target: document.getElementById('targetLanguage').value, source_language: document.getElementById('sourceLanguage').value};
}
async function editorRequest(endpoint, payload) {
  const response = await fetch(endpoint, {method: 'POST',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
  const data = await response.json();
  if (!response.ok || data.error) throw new Error(data.error || 'Yêu cầu thất bại');
  return data;
}
const aiSettings = document.getElementById('aiSettings');
document.getElementById('openAiSettings').addEventListener('click', () => {
  aiSettings.showModal();
});
document.getElementById('closeAiSettings').addEventListener('click', () => aiSettings.close());
const aiProvider = document.getElementById('aiProvider');
const aiModel = document.getElementById('aiModel');
const aiBase = document.getElementById('aiBaseUrl');
const aiKey = document.getElementById('aiKey');
const aiClear = document.getElementById('aiClearKey');
const aiBackup = document.getElementById('aiBackupKeys');
const aiClearBackup = document.getElementById('aiClearBackupKeys');
const aiSave = document.getElementById('aiSave');
const aiTest = document.getElementById('aiTest');
const aiStatus = document.getElementById('aiStatus');
let aiConfig;
function showAIProfile() {
  const {model, base_url, has_key, backup_key_count = 0} = aiConfig.profiles[aiProvider.value];
  const compatible = aiProvider.value === 'compatible';
  document.getElementById('aiBaseField').hidden = !compatible;
  aiBase.required = compatible;
  aiBase.value = base_url;
  aiModel.value = model;
  aiKey.value = '';
  aiKey.placeholder = has_key ? 'Đã cấu hình API key' : 'Nhập API key';
  aiClear.checked = false;
  aiClear.disabled = !has_key;
  document.getElementById('aiBackupField').hidden = aiProvider.value !== 'gemini';
  aiBackup.value = '';
  aiBackup.placeholder = backup_key_count ? `Đã lưu ${backup_key_count} key dự phòng` : 'Key 1, key 2, …';
  aiClearBackup.checked = false;
  aiClearBackup.disabled = !backup_key_count;
}
aiSettings.addEventListener('toggle', async () => {
  if (!aiSettings.open || aiConfig) return;
  try {
    const response = await fetch('/api/ai_settings', {cache: 'no-store'});
    if (!response.ok) throw new Error('Không đọc được cấu hình AI.');
    aiConfig = await response.json();
    aiProvider.value = aiConfig.provider;
    showAIProfile();
    aiSave.disabled = aiTest.disabled = false;
    aiStatus.textContent = '';
  } catch (error) { aiStatus.textContent = error.message; }
});
aiProvider.addEventListener('change', () => {
  if (aiConfig) showAIProfile();
  aiStatus.textContent = '';
});
const aiForm = document.getElementById('aiForm');
aiForm.addEventListener('input', () => { aiStatus.textContent = ''; });
aiForm.addEventListener('submit', async event => {
  event.preventDefault();
  const testing = event.submitter === aiTest;
  const payload = {
    provider: aiProvider.value, model: aiModel.value, base_url: aiBase.value,
    api_key: aiKey.value, clear_key: aiClear.checked,
    backup_keys: testing ? '' : aiBackup.value, clear_backup_keys: !testing && aiClearBackup.checked
  };
  const enabled = [...aiForm.elements].filter(control => !control.disabled);
  enabled.forEach(control => { control.disabled = true; });
  aiStatus.textContent = testing ? 'Đang gọi API để kiểm tra…' : 'Đang lưu cấu hình…';
  let saved = false;
  try {
    const result = await editorRequest(testing ? '/api/ai_settings/test' : '/api/ai_settings', payload);
    if (!testing) { aiConfig = result; saved = true; }
    aiStatus.textContent = testing ? result.message : 'Đã lưu cấu hình AI.';
  } catch (error) { aiStatus.textContent = error.message; }
  finally {
    enabled.forEach(control => { control.disabled = false; });
    if (saved) showAIProfile();
  }
});
function editorAction(id, action) {
  const button = document.getElementById(id);
  button.addEventListener('click', async () => {
    button.disabled = true;
    try { await action(); } catch (error) { editorStatus.textContent = error.message; }
    finally { button.disabled = false; }
  });
}
async function loadEditor({showCue = true} = {}) {
  if (editorDirty && !confirm('Thay phần sửa chưa lưu bằng SRT đã lưu?')) return false;
  const context = currentEditorContext();
  if (!context.video) throw new Error('Đợi video tải xong hoặc chọn video trước.');
  editorStatus.textContent = 'Đang tìm SRT khớp video…';
  const data = await editorRequest('/api/subtitles/load', context);
  if (JSON.stringify(context) !== JSON.stringify(currentEditorContext())) throw new Error('Video hoặc thư mục đã đổi. Bấm tải lại.');
  const loadedCues = Subtitles.parse(data.text);
  editorContext = context;
  editor.value = Subtitles.serialize(loadedCues);
  setSourceText(data.source);
  editorDirty = false;
  srtDirty = !!data.text && data.loaded_path !== data.path;
  cues = loadedCues; rawValid = true; selectedCue = -1;
  renderCueList(); paintSubtitles();
  if (cues.length) {
    const current = Subtitles.active(cues, videoElement.currentTime || 0)[0];
    selectCue(current ?? 0, showCue && current === undefined);
    editorStatus.textContent = `Đã tải ${cues.length} câu từ ${data.loaded_path || data.path}. Bấm chữ trên video để sửa. Khi lưu: ${data.path}`;
  } else editorStatus.textContent = 'Chưa có SRT khớp video. Bấm + Câu mới tại đây để thêm chữ, rồi lưu SRT.';
  return true;
}
const stopSpeechButton = document.getElementById('stopSpeech');
let speechStopPromise = null, speechCancelled = false, speechJobId = null;
stopSpeechButton.addEventListener('click', () => {
  if (speechStopPromise) return;
  stopSpeechButton.disabled = true;
  speechStopPromise = editorRequest('/api/studio/stop-speech', {job_id: speechJobId}).then(result => {
    speechCancelled = result.stopping;
    editorStatus.textContent = result.stopping ? 'Đang dừng Whisper…' : 'Chưa thể dừng; Whisper có thể chưa bắt đầu hoặc đã hoàn tất.';
    if (!result.stopping) { speechStopPromise = null; stopSpeechButton.disabled = false; }
  }).catch(error => {
    editorStatus.textContent = `Không thể dừng Whisper: ${error.message}`;
    speechStopPromise = null; stopSpeechButton.disabled = false;
  });
});
editorAction('translateSpeech', async () => {
  if (document.getElementById('targetLanguage').value !== 'English') throw new Error('Chọn English trước khi dịch lời nói.');
  if (!sameEditorContext() && !await loadEditor({showCue: false})) return;
  requireEditor();
  if (editor.value.trim() && !confirm('Thay phụ đề đang mở bằng bản dịch Whisper? Bản đã lưu không bị thay đổi cho đến khi bạn bấm Lưu SRT.')) return;
  const context = currentEditorContext();
  const previous = editor.value;
  const previousSource = document.getElementById('subtitleSource').value;
  const speechModel = document.getElementById('speechModel');
  const sourceOption = document.getElementById('speechIncludeSource');
  speechStopPromise = null; speechCancelled = false;
  speechJobId = crypto.randomUUID();
  stopSpeechButton.hidden = false; stopSpeechButton.disabled = false;
  speechModel.disabled = true; sourceOption.disabled = true;
  editorStatus.textContent = 'Whisper đang dịch âm thanh trên máy; video dài có thể mất nhiều thời gian…';
  let result;
  try {
    result = await editorRequest('/api/studio/translate-speech', {...context, folder: state.folder, job_id: speechJobId,
      include_source: sourceOption.checked, whisper_model: speechModel.value});
    if (speechStopPromise) await speechStopPromise;
    if (speechCancelled) throw new Error('Đã dừng dịch Whisper.');
  } finally {
    if (speechStopPromise) await speechStopPromise;
    stopSpeechButton.hidden = true; speechJobId = null; speechModel.disabled = false; sourceOption.disabled = false;
  }
  if (!sameEditorContext() || JSON.stringify(context) !== JSON.stringify(currentEditorContext()) || editor.value !== previous ||
      document.getElementById('subtitleSource').value !== previousSource)
    throw new Error('Video hoặc phụ đề đã đổi trong lúc dịch; kết quả không được áp dụng.');
  const translated = Subtitles.parse(result.text);
  if (!translated.length) throw new Error('Whisper không trả về câu phụ đề hợp lệ.');
  invalidateVoicePreview(); setSourceText(result.source || '');
  cues = translated; selectedCue = -1; editor.value = Subtitles.serialize(cues);
  editorDirty = true; srtDirty = true; rawValid = true;
  renderCueList(); paintSubtitles(); selectCue(0);
  editorStatus.textContent = `Whisper đã tạo ${cues.length} câu tiếng Anh. Kiểm tra nội dung rồi lưu SRT.`;
});
editorAction('loadSubtitles', loadEditor);
editorAction('saveSubtitles', async () => {
  if (!editorContext || JSON.stringify(editorContext) !== JSON.stringify(currentEditorContext()))
    throw new Error('Hãy tải SRT cho video và nhóm nguồn hiện tại trước khi lưu.');
  const savedText = editor.value;
  await editorRequest('/api/subtitles/save', {...editorContext, text: savedText});
  editorDirty = editor.value !== savedText;
  srtDirty = editor.value !== savedText;
  editorStatus.textContent = 'Đã lưu phụ đề.';
  await loadVideoList();
});
