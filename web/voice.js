'use strict';

const waveformCanvas = document.getElementById('audioWaveform');
const waveformStatus = document.getElementById('waveformStatus');
const waveformButton = document.getElementById('loadWaveform');
let waveformPeaks = [], waveformRequest = 0;
function drawWaveform() {
  const bounds = waveformCanvas.getBoundingClientRect();
  const scale = window.devicePixelRatio || 1;
  waveformCanvas.width = Math.max(1, Math.round(bounds.width * scale));
  waveformCanvas.height = Math.max(1, Math.round(bounds.height * scale));
  const ctx = waveformCanvas.getContext('2d');
  ctx.clearRect(0, 0, waveformCanvas.width, waveformCanvas.height);
  ctx.fillStyle = '#53d9b0';
  waveformPeaks.forEach((peak, index) => {
    const x = index * waveformCanvas.width / waveformPeaks.length;
    const width = Math.max(1, waveformCanvas.width / waveformPeaks.length);
    const height = peak * (waveformCanvas.height - 4 * scale);
    ctx.fillRect(x, (waveformCanvas.height - height) / 2, width, height);
  });
}
function clearWaveform() {
  waveformRequest++; waveformPeaks = []; waveformButton.disabled = false;
  waveformStatus.textContent = ''; drawWaveform();
}
new ResizeObserver(drawWaveform).observe(waveformCanvas.parentElement);
waveformButton.addEventListener('click', async () => {
  const video = state.currentVideo, folder = state.folder;
  if (!video) { waveformStatus.textContent = 'Hãy chọn video trước.'; return; }
  const request = ++waveformRequest;
  waveformButton.disabled = true; waveformStatus.textContent = 'Đang phân tích âm thanh…';
  try {
    const result = await editorRequest('/api/studio/waveform', {video, folder});
    if (request !== waveformRequest || video !== state.currentVideo || folder !== state.folder) return;
    waveformPeaks = result.peaks; drawWaveform();
    waveformStatus.textContent = result.has_audio ? 'Đã phân tích âm thanh gốc.' : 'Video không có âm thanh gốc.';
  } catch (error) {
    if (request === waveformRequest) waveformStatus.textContent = `Lỗi: ${error.message}`;
  } finally { if (request === waveformRequest) waveformButton.disabled = false; }
});
const maskList = document.getElementById('maskList');
const maskTimeline = document.getElementById('maskTimeline');
const maskStart = document.getElementById('maskStart');
const maskEnd = document.getElementById('maskEnd');
function selectMask(index) {
  const mask = studioMasks[index];
  if (!mask) return;
  selectedMask = index;
  state.crop = {xmin: mask.x, ymin: mask.y, xmax: mask.x + mask.width, ymax: mask.y + mask.height};
  maskStart.value = mask.start; maskEnd.value = mask.end == null ? '' : mask.end;
  renderCropBox(); updateCoordsInputs();
  videoElement.pause(); videoElement.currentTime = mask.start;
}
const maskPreview = document.getElementById('maskPreview');
const showMaskPreview = document.getElementById('showMaskPreview');
const maskPreviewStatus = document.getElementById('maskPreviewStatus');
let lastMaskKey = '';
function paintMaskPreview(force = false) {
  if (!showMaskPreview.checked || !state.currentVideo || !state.duration) {
    if (lastMaskKey !== '') { lastMaskKey = ''; maskPreview.replaceChildren(); }
    return;
  }
  const active = Timeline.activeMasks(studioMasks, videoElement.currentTime || 0, state.duration);
  const key = active.map(m => `${m.x},${m.y},${m.width},${m.height}`).join('|');
  if (!force && key === lastMaskKey) return;
  lastMaskKey = key;
  const frag = document.createDocumentFragment();
  for (const mask of active) {
    const region = document.createElement('div'); region.className = 'mask-preview-region';
    region.style.left = `${mask.x * 100}%`; region.style.top = `${mask.y * 100}%`;
    region.style.width = `${mask.width * 100}%`; region.style.height = `${mask.height * 100}%`;
    frag.append(region);
  }
  maskPreview.replaceChildren(frag);
}
if (!CSS.supports('backdrop-filter', 'blur(6px)') && !CSS.supports('-webkit-backdrop-filter', 'blur(6px)')) {
  showMaskPreview.disabled = true;
  maskPreviewStatus.textContent = 'Trình duyệt không hỗ trợ xem trước vùng mờ; vùng che vẫn được áp dụng khi xuất.';
}
showMaskPreview.addEventListener('change', paintMaskPreview);
videoElement.addEventListener('timeupdate', paintMaskPreview);
videoElement.addEventListener('seeked', paintMaskPreview);
function renderMasks() {
  paintMaskPreview(true);
  maskList.replaceChildren(); maskTimeline.querySelectorAll('.track-clip').forEach(clip => clip.remove());
  studioMasks.forEach((mask, index) => {
    const row = document.createElement('div'); row.className = 'mask-row';
    const select = document.createElement('button'); select.type = 'button'; select.className = 'btn btn-sm btn-secondary';
    select.textContent = `Vùng ${index + 1} · ${formatTime(mask.start)} → ${mask.end == null ? 'hết video' : formatTime(mask.end)}`;
    select.addEventListener('click', () => selectMask(index));
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'btn btn-sm btn-secondary';
    remove.textContent = 'Xóa'; remove.setAttribute('aria-label', `Xóa vùng ${index + 1}`);
    remove.addEventListener('click', () => { studioMasks.splice(index, 1); selectedMask = -1; studioDirty = true; renderMasks(); });
    row.append(select, remove); maskList.append(row);
    if (state.duration > 0) {
      const clip = document.createElement('button'); clip.type = 'button'; clip.className = 'track-clip';
      clip.style.left = `${100 * mask.start / state.duration}%`;
      clip.style.width = `${100 * ((mask.end ?? state.duration) - mask.start) / state.duration}%`;
      clip.setAttribute('aria-label', `Chọn vùng ${index + 1}`); clip.title = select.textContent;
      attachClipDrag(clip, maskTimeline, mask.start, mask.end ?? state.duration, interval => {
        if (studioMasks[index] !== mask) return;
        mask.start = interval.start; mask.end = interval.end; studioDirty = true; renderMasks(); selectMask(index);
      }, () => selectMask(index)); maskTimeline.append(clip);
    }
  });
}
function applyMask(update) {
  const start = Number(maskStart.value);
  const end = maskEnd.value === '' ? null : Number(maskEnd.value);
  const crop = state.crop;
  if (!state.currentVideo || !state.duration || maskStart.value === '' || !Number.isFinite(start) || start < 0 || start >= state.duration ||
      (end !== null && (!Number.isFinite(end) || end <= start || end > state.duration)) ||
      crop.xmax <= crop.xmin || crop.ymax <= crop.ymin || (!update && studioMasks.length >= 30) || (update && !studioMasks[selectedMask])) {
    studioStatus.textContent = 'Chọn video, vùng hợp lệ và thời gian trong video (tối đa 30 vùng).'; return;
  }
  const mask = {x: crop.xmin, y: crop.ymin, width: crop.xmax - crop.xmin, height: crop.ymax - crop.ymin, start, end};
  if (update) studioMasks[selectedMask] = mask;
  else { studioMasks.push(mask); selectedMask = studioMasks.length - 1; }
  studioDirty = true; renderMasks();
}
document.getElementById('addMask').addEventListener('click', () => applyMask(false));
document.getElementById('updateMask').addEventListener('click', () => applyMask(true));
fetch('/api/studio/voices').then(async response => {
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Không tải được danh sách giọng.');
  const options = document.getElementById('studioVoiceOptions');
  for (const voice of result.voices) {
    const option = document.createElement('option');
    option.value = voice.name; option.label = voice.locale; options.append(option);
  }
  document.getElementById('studioVoiceListStatus').textContent = result.voices.length
    ? 'Chọn giọng tiếng Anh từ danh sách hoặc nhập tên giọng macOS.'
    : 'Không tìm thấy giọng tiếng Anh; bạn có thể nhập tên giọng macOS.';
}).catch(() => {
  document.getElementById('studioVoiceListStatus').textContent = 'Không tải được danh sách giọng; bạn vẫn có thể nhập tên giọng macOS.';
});
for (const id of ['studioVoice', 'studioVolume']) document.getElementById(id).addEventListener('input', () => { studioDirty = true; });
const voicePreview = document.getElementById('voicePreview');
const voicePreviewStatus = document.getElementById('voicePreviewStatus');
const previewVoiceButton = document.getElementById('previewVoice');
const previewVoiceWithVideo = document.getElementById('previewVoiceWithVideo');
const studioVolume = document.getElementById('studioVolume');
let voiceVideoCue = null;
let previousVideoVolume = null;
function selectedOriginalVolume() {
  const value = Number(studioVolume.value);
  return studioVolume.value !== '' && Number.isFinite(value) && value >= 0 && value <= 100 ? value / 100 : null;
}
function stopVoiceVideo() {
  voiceVideoCue = null;
  voicePreview.pause();
  if (previousVideoVolume !== null) {
    videoElement.volume = previousVideoVolume;
    previousVideoVolume = null;
  }
}
studioVolume.addEventListener('input', () => {
  const volume = selectedOriginalVolume();
  if (voiceVideoCue && volume !== null) videoElement.volume = volume;
});
function invalidateVoicePreview() {
  if (voiceVideoCue) videoElement.pause();
  stopVoiceVideo(); previewVoiceWithVideo.disabled = true;
  if (voiceWaveform) { voiceWaveform = null; renderCueTimeline(); }
  voicePreview.pause(); voicePreview.removeAttribute('src'); voicePreview.hidden = true;
  voicePreviewStatus.textContent = '';
}
document.getElementById('studioVoice').addEventListener('input', invalidateVoicePreview);
previewVoiceButton.addEventListener('click', async () => {
  try {
    requireEditor();
    if (document.getElementById('targetLanguage').value !== 'English') throw new Error('Chọn tiếng Anh trước khi nghe thử.');
    const cue = cues[selectedCue];
    if (!cue) throw new Error('Hãy chọn một câu phụ đề trước.');
    const voice = document.getElementById('studioVoice').value.trim();
    const request = {text: cue.text, voice, duration: cue.end - cue.start};
    const context = JSON.stringify({request, selectedCue, editorContext});
    invalidateVoicePreview(); previewVoiceButton.disabled = true;
    voicePreviewStatus.textContent = 'Đang tạo giọng đọc…';
    const result = await editorRequest('/api/studio/voice-preview', request);
    const current = cues[selectedCue];
    if (!current || context !== JSON.stringify({request: {text: current.text, voice: document.getElementById('studioVoice').value.trim(), duration: current.end - current.start}, selectedCue, editorContext}))
      throw new Error('Câu hoặc giọng đã thay đổi. Hãy nghe thử lại.');
    voicePreview.src = 'data:audio/wav;base64,' + result.audio;
    voicePreview.hidden = false;
    previewVoiceWithVideo.disabled = false;
    voicePreviewStatus.textContent = result.speed > 1.01 ? `Đã tăng tốc ${result.speed.toFixed(2)} lần để khớp thời gian.` : 'Giọng đọc đã sẵn sàng.';
    const audioSource = voicePreview.src;
    try {
      const bytes = Uint8Array.from(atob(result.audio), char => char.charCodeAt(0));
      const buffer = await new OfflineAudioContext(1, 1, 22050).decodeAudioData(bytes.buffer);
      if (voicePreview.src === audioSource && cues[selectedCue] === cue) {
        voiceWaveform = {cue, peaks: Timeline.waveformPeaks(buffer.getChannelData(0), 80),
          fraction: Math.min(1, buffer.duration / (cue.end - cue.start))};
        renderCueTimeline();
      }
    } catch (_) { /* Audio playback remains available if waveform decoding fails. */ }
  } catch (error) { voicePreviewStatus.textContent = `Lỗi: ${error.message}`; }
  finally { previewVoiceButton.disabled = false; }
});
previewVoiceWithVideo.addEventListener('click', () => {
  const cue = cues[selectedCue];
  if (!cue || !voicePreview.src) return;
  const volume = selectedOriginalVolume();
  if (volume === null) { voicePreviewStatus.textContent = 'Âm lượng gốc phải từ 0 đến 100.'; return; }
  stopVoiceVideo(); videoElement.pause();
  previousVideoVolume = videoElement.volume;
  videoElement.volume = volume;
  voiceVideoCue = {start: cue.start, end: cue.end};
  const session = voiceVideoCue;
  videoElement.currentTime = cue.start;
  videoElement.play().catch(error => {
    if (voiceVideoCue !== session) return;
    stopVoiceVideo(); voicePreviewStatus.textContent = `Không thể phát video: ${error.message}`;
  });
});
videoElement.addEventListener('playing', () => {
  if (!voiceVideoCue) return;
  const session = voiceVideoCue;
  voicePreview.currentTime = Math.max(0, videoElement.currentTime - session.start);
  voicePreview.play().catch(error => {
    if (voiceVideoCue !== session) return;
    stopVoiceVideo(); videoElement.pause();
    voicePreviewStatus.textContent = `Không thể phát giọng: ${error.message}`;
  });
});
videoElement.addEventListener('waiting', () => { if (voiceVideoCue) voicePreview.pause(); });
videoElement.addEventListener('pause', () => { if (voiceVideoCue && videoElement.paused) stopVoiceVideo(); });
videoElement.addEventListener('timeupdate', () => {
  if (!voiceVideoCue) return;
  const offset = videoElement.currentTime - voiceVideoCue.start;
  if (offset < 0 || videoElement.currentTime >= voiceVideoCue.end) {
    const end = voiceVideoCue.end;
    const finished = offset >= 0;
    stopVoiceVideo(); videoElement.pause();
    if (finished) videoElement.currentTime = end;
  } else if (!voicePreview.paused && Math.abs(voicePreview.currentTime - offset) > .2) {
    voicePreview.currentTime = offset;
  }
});
const studioButton = document.getElementById('studioExportButton');
const studioStopButton = document.getElementById('studioStopButton');
const studioStatus = document.getElementById('studioStatus');
const studioResult = document.getElementById('studioResult');
let studioPolling = false;
async function pollStudio() {
  if (studioPolling) return;
  studioPolling = true;
  try {
    const response = await fetch('/api/studio/status', {cache: 'no-store'});
    const result = await response.json();
    studioButton.disabled = result.status === 'running';
    studioStopButton.hidden = result.status !== 'running';
    studioStopButton.disabled = !!(result.stopping || result.finishing);
    if (result.status === 'running') {
      studioStatus.textContent = result.message;
      setTimeout(pollStudio, 1000);
    } else if (result.status === 'completed') {
      studioStatus.textContent = `Đã xuất: ${result.path}`;
      studioResult.href = '/api/stream?path=' + encodeURIComponent(result.path);
      studioResult.hidden = false;
    } else if (result.status === 'failed') studioStatus.textContent = `Lỗi: ${result.message}`;
    else if (result.status === 'stopped') studioStatus.textContent = result.message;
  } catch (error) { studioStatus.textContent = `Không thể kiểm tra tiến độ: ${error.message}`; }
  finally { studioPolling = false; }
}
studioButton.addEventListener('click', async () => {
  try {
    requireEditor();
    if (document.getElementById('targetLanguage').value !== 'English') throw new Error('Chọn tiếng Anh và tải SRT trước khi lồng tiếng.');
    const volume = selectedOriginalVolume();
    if (volume === null) throw new Error('Âm lượng gốc phải từ 0 đến 100.');
    studioButton.disabled = true; studioResult.hidden = true;
    studioStatus.textContent = 'Đang chuẩn bị…';
    await editorRequest('/api/studio/export', {...editorContext, folder: state.folder, text: editor.value,
      voice: document.getElementById('studioVoice').value.trim(), original_volume: volume, masks: studioMasks});
    await pollStudio();
  } catch (error) { studioButton.disabled = false; studioStatus.textContent = `Lỗi: ${error.message}`; }
});
studioStopButton.addEventListener('click', async () => {
  studioStopButton.disabled = true;
  try {
    await editorRequest('/api/studio/stop', {});
    studioStatus.textContent = 'Đang dừng…';
    await pollStudio();
  } catch (error) { studioStopButton.disabled = false; studioStatus.textContent = `Lỗi: ${error.message}`; }
});
document.getElementById('saveStudioProject').addEventListener('click', async () => {
  try {
    requireEditor();
    const text = editor.value;
    const settings = () => ({voice: document.getElementById('studioVoice').value.trim(),
      original_volume: selectedOriginalVolume(), masks: studioMasks,
      source_text: document.getElementById('subtitleSource').value});
    if (settings().original_volume === null) throw new Error('Âm lượng gốc phải từ 0 đến 100.');
    const savedSettings = JSON.stringify(settings());
    const data = await editorRequest('/api/studio/project/save', {...editorContext, folder: state.folder, text, ...settings()});
    if (text === editor.value) editorDirty = false;
    if (savedSettings === JSON.stringify(settings())) studioDirty = false;
    studioStatus.textContent = `Đã lưu dự án: ${data.path}`;
  } catch (error) { studioStatus.textContent = `Lỗi: ${error.message}`; }
});
async function loadStudioProject(revision = null) {
  try {
    if ((editorDirty || studioDirty) && !confirm('Thay phần sửa chưa lưu bằng dự án đã lưu?')) return;
    const context = currentEditorContext();
    if (!context.video) throw new Error('Hãy chọn video trước.');
    const before = JSON.stringify({text: editor.value, source: document.getElementById('subtitleSource').value, masks: studioMasks, voice: document.getElementById('studioVoice').value, volume: document.getElementById('studioVolume').value});
    const data = await editorRequest('/api/studio/project/load', {...context, folder: state.folder, ...(revision ? {revision} : {})});
    let source = '';
    try { source = (await editorRequest('/api/subtitles/load', context)).source; } catch { /* Source is optional for a saved project. */ }
    const after = JSON.stringify({text: editor.value, source: document.getElementById('subtitleSource').value, masks: studioMasks, voice: document.getElementById('studioVoice').value, volume: document.getElementById('studioVolume').value});
    if (JSON.stringify(context) !== JSON.stringify(currentEditorContext()) || before !== after) throw new Error('Video hoặc phần chỉnh sửa đã thay đổi.');
    const project = data.project;
    invalidateVoicePreview(); setSourceText(project.source_text ?? source);
    cues = Subtitles.parse(project.text); editor.value = Subtitles.serialize(cues);
    editorContext = context; editorDirty = !!revision; srtDirty = true; rawValid = true; selectedCue = -1;
    studioMasks = project.masks; selectedMask = -1; studioDirty = !!revision;
    document.getElementById('studioVoice').value = project.voice;
    document.getElementById('studioVolume').value = project.original_volume * 100;
    renderCueList(); renderMasks(); paintSubtitles();
    studioStatus.textContent = revision ? 'Đã mở bản lưu cũ; bấm Lưu dự án Studio để dùng bản này.' : `Đã mở dự án: ${data.path}`;
    return true;
  } catch (error) { studioStatus.textContent = `Lỗi: ${error.message}`; return false; }
}
document.getElementById('loadStudioProject').addEventListener('click', () => loadStudioProject());
document.getElementById('refreshProjectHistory').addEventListener('click', async () => {
  try {
    const context = currentEditorContext();
    if (!context.video || context.target !== 'English') throw new Error('Chọn video và English trước.');
    const data = await editorRequest('/api/studio/project/history', {...context, folder: state.folder});
    if (JSON.stringify(context) !== JSON.stringify(currentEditorContext())) throw new Error('Video hoặc thư mục đã đổi.');
    const select = document.getElementById('projectHistory');
    select.replaceChildren();
    const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = 'Chọn bản lưu'; select.append(placeholder);
    for (const revision of data.revisions) {
      const option = document.createElement('option'); option.value = revision.id;
      option.textContent = `${new Date(revision.updated * 1000).toLocaleString('vi-VN')} · ${revision.cues} câu · ${revision.preview}`;
      select.append(option);
    }
    studioStatus.textContent = data.revisions.length ? `Có ${data.revisions.length} bản lưu trước.` : 'Chưa có bản lưu trước.';
  } catch (error) { studioStatus.textContent = `Lỗi: ${error.message}`; }
});
document.getElementById('loadProjectRevision').addEventListener('click', () => {
  const revision = document.getElementById('projectHistory').value;
  if (!revision) { studioStatus.textContent = 'Chọn một bản lưu trước.'; return; }
  loadStudioProject(revision);
});
pollStudio();
editorAction('useOcrText' , () => {
  if (!state.lastOcrText || state.lastOcrVideo !== state.currentVideo) throw new Error('Hãy Test OCR cho video hiện tại trước.');
  instant.value = state.lastOcrText;
});
editorAction('translateText', async () => {
  const original = instant.value;
  editorStatus.textContent = 'Đang dịch qua AI…';
  const data = await editorRequest('/api/translate_text', {text: original, target: document.getElementById('targetLanguage').value});
  if (instant.value !== original) throw new Error('Văn bản đã đổi trong lúc dịch. Hãy dịch lại.');
  instant.value = data.text;
  editorStatus.textContent = 'Đã dịch; bấm Áp dụng cho câu đang chọn để đưa lên video.';
});
editorAction('translateSourceText', async () => {
  requireEditor();
  const cue = cues[selectedCue];
  if (!cue) throw new Error('Chọn một câu phụ đề trước.');
  const source = Subtitles.matchingSources(cue, sourceCues).map(item => item.text).join(' ').trim();
  if (!source) throw new Error('Không có lời gốc khớp thời gian với câu đã chọn.');
  const snapshot = () => JSON.stringify({context: currentEditorContext(), selectedCue, cue: cues[selectedCue],
    input: instant.value, source: document.getElementById('subtitleSource').value});
  const before = snapshot();
  editorStatus.textContent = 'Đang dịch lời gốc qua AI…';
  const data = await editorRequest('/api/translate_text', {text: source, target: document.getElementById('targetLanguage').value});
  if (!sameEditorContext() || before !== snapshot()) throw new Error('Câu hoặc nội dung đã đổi trong lúc dịch; kết quả không được áp dụng.');
  instant.value = data.text;
  editorStatus.textContent = 'Đã dịch lời gốc; kiểm tra rồi bấm Áp dụng cho câu đang chọn.';
});
editorAction('textNow', () => {
  const time = videoElement.currentTime || 0;
  document.getElementById('textStart').value = time.toFixed(3);
  document.getElementById('textEnd').value = Math.min(time + 3, state.duration || time + 3).toFixed(3);
});
function cueFromFields() {
  const start = Number(document.getElementById('textStart').value);
  const end = Number(document.getElementById('textEnd').value);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start || end > state.duration || !instant.value.trim())
    throw new Error('Nhập nội dung và thời gian trong video, kết thúc sau bắt đầu.');
  return {start, end, text: instant.value.trim()};
}
editorAction('appendText', async () => {
  if (!sameEditorContext() && !await loadEditor()) return;
  requireEditor();
  const start = videoElement.currentTime || 0;
  if (start >= state.duration) throw new Error('Tua tới trước cuối video để thêm câu.');
  cues.push({start, end: Math.min(start + 3, state.duration), text: 'Nhập phụ đề'});
  commitCues(); selectCue(cues.length - 1, true);
  overlay.querySelector(`[data-cue-index="${selectedCue}"]`)?.focus();
  editorStatus.textContent = 'Bấm vào chữ trên video để nhập. Lưu trước khi xuất.';
});
editorAction('updateCue', () => {
  requireEditor();
  if (!cues[selectedCue]) throw new Error('Chọn một câu trong danh sách hoặc trên video.');
  cues[selectedCue] = cueFromFields();
  commitCues(); selectCue(selectedCue, true);
  editorStatus.textContent = 'Đã cập nhật câu · chưa lưu.';
});
editorAction('deleteCue', () => {
  requireEditor();
  if (!cues[selectedCue]) throw new Error('Chọn câu cần xóa.');
  if (cues.length === 1) throw new Error('Cần giữ ít nhất một câu để xuất SRT.');
  cues.splice(selectedCue, 1);
  selectedCue = Math.min(selectedCue, cues.length - 1);
  commitCues(); selectCue(selectedCue, true);
  editorStatus.textContent = 'Đã xóa câu · chưa lưu.';
});
