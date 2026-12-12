'use strict';

// --- OCR Test Execution ---
async function testOcr() {
  if (!state.currentVideo) {
    alert('Vui lòng chọn video trước!');
    return;
  }

  btnTestOcr.disabled = true;
  ocrSpinner.style.display = 'inline-block';
  ocrResultText.textContent = 'Đang nhận diện…';

  saveCropToLocal(true);
  const payload = {
    video: state.currentVideo,
    time: videoElement.currentTime || 0,
    crop: [state.crop.ymin, state.crop.ymax, state.crop.xmin, state.crop.xmax],
    ocr_regions: ocrRegionConfig(),
    ocr_only: recognitionMode.value === 'ocr',
    rules: liveRules,
  };

  try {
    const res = await fetch('/api/test_ocr', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Test OCR thất bại');

    if (data.crop_image) {
      ocrCropThumb.src = `data:image/jpeg;base64,${data.crop_image}`;
      ocrCropThumb.style.display = 'block';
      ocrEmptyPlaceholder.style.display = 'none';
    }

    if (data.text && data.text.trim()) {
      state.lastOcrText = data.text;
      state.lastOcrVideo = payload.video;
      ocrResultText.textContent = data.text + (data.filtered ? `\nĐã lọc: ${data.filtered}` : '');
      logMessage(`[OCR Test @ ${formatTime(payload.time)}] Tìm thấy: "${data.text}"`, 'info');
    } else {
      ocrResultText.textContent = data.filtered ? `Đã lọc: ${data.filtered}` : payload.ocr_only
        ? '[Không tìm thấy dòng chữ trắng nằm ngang trong vùng OCR]'
        : '[Không phát hiện chữ trong vùng này]';
      logMessage(`[OCR Test @ ${formatTime(payload.time)}] Không tìm thấy chữ trong vùng chọn. Hãy tua tới frame có phụ đề và thử lại.`, 'warning');
    }
  } catch (err) {
    ocrResultText.textContent = `Lỗi: ${err.message}`;
    logMessage(`Lỗi OCR test: ${err.message}`, 'error');
  } finally {
    btnTestOcr.disabled = false;
    ocrSpinner.style.display = 'none';
  }
}

// --- Translation Runner ---
const liveById = id => document.getElementById(id);
const liveStatus = liveById('liveOcrStatus');
const liveTable = liveById('liveRows');
const liveRuleDialog = liveById('liveRuleDialog');
const livePromptDialog = liveById('livePromptDialog');
const liveIcons = {
  delete: '<path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 3v7m4-7v7"/>',
  edit: '<path d="m4 16-1 5 5-1L20 8l-4-4L4 16zm10-10 4 4"/>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
};
let liveSnapshot = {};
let liveVersion = 0;
let livePolling = false;
let liveChanging = false;
let liveEditing = null;
let liveError = '';
let promptVideo = '';
let liveRules = [];
try {
  const stored = JSON.parse(localStorage.getItem('vts_live_rules') || '[]');
  if (Array.isArray(stored)) liveRules = stored;
} catch {}

function liveContext() {
  return {video: state.currentVideo, target: liveById('targetLanguage').value,
    output: outputFolder.value.trim() || 'outputs'};
}

function liveButton(label, handler, icon) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'btn btn-sm btn-secondary';
  if (icon) {
    button.setAttribute('aria-label', label);
    button.title = label;
    button.innerHTML = '<svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' + liveIcons[icon] + '</svg>';
  } else button.textContent = label;
  button.addEventListener('click', handler);
  return button;
}

function renderLiveRules() {
  const labels = {source: 'Chữ gốc', translation: 'Phụ đề đã dịch', both: 'Cả hai'};
  liveById('liveRules').replaceChildren(...liveRules.map((rule, index) => {
    const card = document.createElement('div'); card.className = 'live-rule';
    const copy = document.createElement('div');
    const label = document.createElement('small');
    label.textContent = labels[rule.scope] + ' · ' + (rule.action === 'delete' ? 'Xóa cả câu' : 'Thay thế chữ');
    const word = document.createElement('div');
    word.textContent = rule.action === 'delete' ? rule.word : rule.word + ' → ' + (rule.replacement || '(trống)');
    copy.append(label, word);
    card.append(copy, liveButton('Xóa quy tắc ' + rule.word, () => {
      liveRules = liveRules.filter((_, i) => i !== index);
      localStorage.setItem('vts_live_rules', JSON.stringify(liveRules));
      renderLiveRules();
    }, 'delete'));
    return card;
  }));
}

liveById('addLiveRule').addEventListener('click', () => {
  if (liveRules.length >= 100) return;
  liveById('liveRuleForm').reset();
  liveById('liveRuleReplacementLabel').hidden = true;
  liveRuleDialog.showModal();
});
liveById('liveRuleAction').addEventListener('change', event => {
  liveById('liveRuleReplacementLabel').hidden = event.target.value !== 'replace';
});
liveById('liveRuleForm').addEventListener('submit', event => {
  event.preventDefault();
  const word = liveById('liveRuleWord').value.trim();
  if (!word) return;
  liveRules = [...liveRules, {word, scope: liveById('liveRuleScope').value, action: liveById('liveRuleAction').value,
    replacement: liveById('liveRuleReplacement').value}];
  localStorage.setItem('vts_live_rules', JSON.stringify(liveRules));
  renderLiveRules();
  liveRuleDialog.close();
});
liveById('openLivePrompt').addEventListener('click', () => {
  if (!state.currentVideo) return;
  promptVideo = state.currentVideo;
  liveById('livePromptVideo').textContent = promptVideo.split('/').pop();
  liveById('livePrompt').value = localStorage.getItem('vts_live_prompt_' + promptVideo) || '';
  livePromptDialog.showModal();
});
liveById('livePromptForm').addEventListener('submit', event => {
  event.preventDefault();
  localStorage.setItem('vts_live_prompt_' + promptVideo, liveById('livePrompt').value.trim());
  livePromptDialog.close();
});
document.querySelectorAll('[data-close-live-dialog]').forEach(button => {
  button.addEventListener('click', () => button.closest('dialog').close());
});
liveById('startLiveOcr').addEventListener('click', startTranslate);
liveById('stopLiveOcr').addEventListener('click', () => stopTranslate());
renderLiveRules();

function resetLiveOcr() {
  liveVersion++;
  liveEditing = null;
  liveError = '';
  renderLiveOcr({});
  refreshLiveOcr();
}

async function refreshLiveOcr() {
  const context = liveContext();
  if (!context.video || livePolling || liveChanging || document.hidden) return;
  livePolling = true;
  const version = liveVersion;
  try {
    const response = await fetch('/api/live_ocr?' + new URLSearchParams(context));
    if (!response.ok) throw Error('Không đọc được kết quả OCR.');
    const data = await response.json();
    if (version === liveVersion && !liveChanging) renderLiveOcr(data);
  } catch (error) {
    if (version === liveVersion && !liveChanging) liveStatus.textContent = error.message;
  } finally {
    livePolling = false;
  }
}

async function changeLiveRow(row, action, text) {
  if (liveChanging) return;
  if (action === 'delete' && !confirm('Xóa câu này khỏi chữ gốc, bản dịch và timeline?')) return;
  const version = ++liveVersion;
  liveChanging = true;
  liveError = '';
  try {
    const data = await editorRequest('/api/live_ocr', {...liveContext(), token: liveSnapshot.token,
      index: row.index, action, text});
    if (version === liveVersion) {
      liveEditing = null;
      renderLiveOcr(data);
    }
  } catch (error) {
    if (version === liveVersion) {
      liveError = error.message;
      renderLiveOcr(liveSnapshot);
    }
  } finally {
    liveChanging = false;
  }
}

function liveCue(row) {
  try {
    return Subtitles.parse(`1\n${row.timestamp}\n${row.translation || 'Chờ dịch'}`)[0];
  } catch {
    return null;
  }
}

function renderLiveOcr(data) {
  if (data.token !== liveSnapshot.token) liveEditing = null;
  const rows = data.rows || [];
  const changed = Boolean(data.phase) !== Boolean(liveSnapshot.phase) ||
    JSON.stringify(rows) !== JSON.stringify(liveSnapshot.rows || []);
  liveSnapshot = data;
  const done = rows.filter(row => row.translation).length;
  const busy = data.status === 'running' || data.status === 'pending';
  const readOnly = busy && data.phase === 'finalizing';
  liveById('openLivePrompt').disabled = !state.currentVideo;
  liveById('stopLiveOcr').hidden = !busy;
  liveById('startLiveOcr').textContent = data.status === 'failed' || data.status === 'stopped' ? 'Thử lại' : 'Bắt đầu quét';
  liveById('liveTranslationHeading').textContent = liveContext().target === 'English' ? 'Phụ đề tiếng Anh' : 'Phụ đề tiếng Việt';
  liveById('liveScanCount').value = `${data.progress || 0}%`;
  liveById('liveScanProgress').value = data.progress || 0;
  liveById('liveTranslationCount').value = `${done}/${rows.length} câu`;
  liveById('liveTranslationProgress').max = Math.max(1, rows.length);
  liveById('liveTranslationProgress').value = done;
  const status = {running: readOnly ? 'Đang lưu phụ đề hoặc xuất video…' : 'Đang quét và dịch…',
    pending: 'Video đang chờ trong hàng đợi.', completed: rows.length ? 'Đã hoàn tất.' : 'Không còn câu sau khi lọc.',
    failed: 'Có lỗi. Chạy lại để thử các câu chưa dịch.', stopped: 'Đã dừng. Có thể chạy lại để tiếp tục.'};
  liveStatus.textContent = liveError || status[data.status] || 'Chọn video và bắt đầu hàng đợi ở chế độ Chỉ OCR.';
  const byId = new Map(Array.from(liveTable.rows, tr => [tr.dataset.index, tr]));
  for (const row of rows) {
    let tr = byId.get(row.index);
    byId.delete(row.index);
    const canEdit = Boolean(row.translation || row.error);
    const editing = liveEditing === row.index && canEdit;
    const key = JSON.stringify([data.token, row, readOnly, editing]);
    if (tr?.dataset.key === key) continue;
    const replacement = document.createElement('tr');
    replacement.dataset.index = row.index;
    replacement.dataset.token = data.token;
    replacement.dataset.key = key;
    const time = replacement.insertCell(); time.className = 'live-time';
    time.append(liveButton(row.timestamp.split(' --> ').map(value => value.replace(/^00:/, '').replace(',', '.')).join(' – '), () => {
      const cue = liveCue(row);
      if (cue) videoElement.currentTime = cue.start;
    }));
    const source = document.createElement('div'); source.className = 'live-cell';
    const original = document.createElement('span'); original.textContent = row.source || '—';
    const remove = liveButton('Xóa câu gốc', () => changeLiveRow(row, 'delete'), 'delete');
    remove.disabled = readOnly;
    source.append(original, remove);
    replacement.insertCell().append(source);
    const translation = replacement.insertCell();
    if (editing) {
      const form = document.createElement('form'); form.className = 'live-edit';
      const input = document.createElement('textarea');
      input.className = 'form-input'; input.rows = 2; input.required = true; input.maxLength = 4000;
      input.setAttribute('aria-label', 'Sửa phụ đề đã dịch'); input.value = tr?.dataset.token === data.token ? tr.querySelector('textarea')?.value ?? (row.translation || '') : (row.translation || '');
      const actions = document.createElement('div'); actions.className = 'live-actions';
      const save = liveButton('Lưu', () => {}); save.type = 'submit'; save.className = 'btn btn-primary'; save.disabled = readOnly;
      actions.append(save, liveButton('Hủy', () => { liveEditing = null; renderLiveOcr(liveSnapshot); }));
      form.append(input, actions);
      form.addEventListener('submit', event => { event.preventDefault(); changeLiveRow(row, 'edit', input.value); });
      translation.append(form);
    } else {
      const cell = document.createElement('div'); cell.className = 'live-cell';
      const text = document.createElement('span');
      text.textContent = row.translation || (row.error ? 'Lỗi dịch' : 'Chờ dịch');
      if (!row.translation) { text.className = 'live-pending'; text.title = row.error || ''; }
      const button = liveButton(canEdit ? 'Sửa bản dịch' : 'Chưa thể sửa', () => {
        liveEditing = row.index;
        renderLiveOcr(liveSnapshot);
        liveTable.querySelector('textarea')?.focus();
      }, canEdit ? 'edit' : 'lock');
      button.disabled = readOnly || !canEdit;
      cell.append(text, button); translation.append(cell);
    }
    if (tr) tr.replaceWith(replacement); else liveTable.append(replacement);
  }
  byId.forEach(tr => tr.remove());
  if (changed) renderCueTimeline();
}

let livePollTimer = 0;
function scheduleLivePoll() {
  clearTimeout(livePollTimer);
  const active = state.isTranslating || liveSnapshot.status === 'running' || liveSnapshot.status === 'pending';
  livePollTimer = setTimeout(async () => {
    await refreshLiveOcr();
    scheduleLivePoll();
  }, active ? 1000 : 5000);
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { refreshLiveOcr(); scheduleLivePoll(); }
});
scheduleLivePoll();

async function startTranslate() {
  if (scanning || preparing || state.isTranslating) return;
  const videos = (state.selected.size ? [...state.selected] : [state.currentVideo]).filter(canSelect);
  if (!videos.length) return;
  if (sameEditorContext() && srtDirty && videos.includes(state.currentVideo)) {
    editorStatus.textContent = 'Dự án và SRT được lưu riêng. Hãy bấm Lưu SRT đã sửa trước khi chạy hàng đợi.';
    document.getElementById('saveSubtitles').focus();
    return;
  }

  const backend = selectedOcrBackend();
  const payload = {
    videos, folder: state.folder, target: document.getElementById('targetLanguage').value, source_language: document.getElementById('sourceLanguage').value,
    mode: document.querySelector('input[name="outputMode"]:checked').value,
    no_ocr: recognitionMode.value === 'whisper',
    ocr_only: recognitionMode.value === 'ocr',
    output: outputFolder.value.trim() || 'outputs',
    video_ocr_regions: {},
  };
  if (payload.ocr_only) {
    payload.live_ocr = {rules: liveRules, prompts: Object.fromEntries(videos.map(video =>
      [video, localStorage.getItem('vts_live_prompt_' + video) || '']))};
  }
  preparing = true;
  updateStartButton();
  try {
    if (!payload.no_ocr) {
      for (const video of videos) {
        let regions = savedRegions(video);
        if (!regions) {
          setProcessStatus('running', `Đang dò vùng OCR · ${video.split('/').pop()}`);
          try { regions = await detectRegion(video, payload.folder); }
          catch (error) { logMessage(error.message, 'warning'); }
        }
        if (!regions) logMessage(`Chưa dò được vùng OCR: ${video}. Dùng vùng mặc định hoặc chỉnh vùng trên video trước khi chạy.`, 'warning');
        payload.video_ocr_regions[video] = ocrRegionConfig(regions || [fallbackCrop], backend);
      }
    }
    if (state.folder !== payload.folder || document.getElementById('sourceLanguage').value !== payload.source_language || document.getElementById('targetLanguage').value !== payload.target || (outputFolder.value.trim() || 'outputs') !== payload.output)
      throw new Error('Thư mục nguồn hoặc đầu ra đã thay đổi.');
    btnStartTranslate.style.display = 'none';
    btnStopTranslate.style.display = 'inline-flex';
    setProcessStatus('running', 'Đang xử lý…');

    logMessage('========================================', 'system');
    logMessage(`Bắt đầu hàng đợi: ${payload.videos.length} video`, 'info');
    logMessage(`  Chế độ: ${payload.mode}`, 'info');
    logMessage(`  Đầu ra: ${payload.output}`, 'info');
    logMessage('  OCR: dùng vùng nhận chữ riêng cho từng video.', 'info');
    logMessage('========================================', 'system');

    const res = await fetch('/api/start_translate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!data.ok) {
      await loadVideoList();
      throw new Error(data.error || 'Không thể khởi động translate.py');
    }

    connectLogStream();
    refreshLiveOcr();
    scheduleLivePoll();
  } catch (err) {
    logMessage(`Không thể khởi động dịch: ${err.message}`, 'error');
    // If error indicates running process, check if server is truly running or can be reset
    await checkStatus();
    if (statusText.textContent !== 'Đang xử lý…') {
      setProcessStatus('error', 'Lỗi khởi động');
      btnStartTranslate.style.display = 'inline-flex';
      btnStopTranslate.style.display = 'none';
    }
  } finally {
    preparing = false;
    updateStartButton();
  }
}
