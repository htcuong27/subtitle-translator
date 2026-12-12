'use strict';

async function stopTranslate() {
  try {
    btnStopTranslate.disabled = true;
    const res = await fetch('/api/stop_translate', { method: 'POST' });
    const data = await res.json();
    logMessage('Đã dừng tiến trình dịch.', 'warning');
    await checkStatus();
  } catch (err) {
    logMessage(`Lỗi khi dừng: ${err.message}`, 'error');
  } finally {
    btnStopTranslate.disabled = false;
  }
}

async function resetProcess() {
  try {
    const res = await fetch('/api/reset_process_status', { method: 'POST' });
    const data = await res.json();
    await checkStatus();
    logMessage('Đã yêu cầu dừng và giải phóng hàng đợi.', 'system');
  } catch (err) {
    logMessage(`Lỗi khi reset: ${err.message}`, 'error');
  }
}

function connectLogStream() {
  if (state.eventSource) {
    state.eventSource.close();
  }

  state.eventSource = new EventSource('/api/logs');
  state.eventSource.onmessage = (e) => {
    try {
      const msg = JSON.parse(e.data);
      if (msg.type === 'log') {
        logMessage(msg.text, msg.level || 'info');
      } else if (msg.type === 'status') {
        renderProgress(msg.items);
        handleStatusChange(msg.status);
        if (msg.status !== 'running') loadVideoList();
      }
    } catch (err) {
      logMessage(e.data);
    }
  };

  state.eventSource.onerror = () => {
    checkStatus();
  };
}

async function checkStatus() {
  try {
    const res = await fetch('/api/status');
    const data = await res.json();
    renderProgress(data.items);
    handleStatusChange(data.status);
  } catch (err) {}
}

function handleStatusChange(status) {
  state.isTranslating = status === 'running';
  updateStartButton();
  if (status === 'running') {
    setProcessStatus('running', 'Đang xử lý…');
    btnStartTranslate.style.display = 'none';
    btnStopTranslate.style.display = 'inline-flex';
  } else {
    btnStartTranslate.style.display = 'inline-flex';
    btnStopTranslate.style.display = 'none';
    if (status === 'completed') {
      setProcessStatus('success', 'Hoàn tất');
      logMessage('🎉 Tiến trình dịch hoàn tất thành công!', 'success');
    } else if (status === 'failed') {
      setProcessStatus('error', 'Thất bại');
      logMessage('❌ Tiến trình dịch kết thúc có lỗi.', 'error');
    } else if (status === 'stopped') {
      setProcessStatus('idle', 'Đã dừng');
      logMessage('⏹ Tiến trình đã dừng hoàn toàn. Bạn có thể bắt đầu lại.', 'warning');
    } else {
      setProcessStatus('idle', 'Sẵn sàng');
    }
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
  }
}

function setProcessStatus(type, text) {
  statusDot.className = `status-dot status-${type}`;
  statusText.textContent = text;
}

function logMessage(text, level = 'system') {
  const line = document.createElement('div');
  line.className = `terminal-line log-${level}`;
  line.textContent = text;
  terminalLogs.appendChild(line);
  while (terminalLogs.childElementCount > 500) terminalLogs.firstElementChild.remove();
  terminalLogs.scrollTop = terminalLogs.scrollHeight;
}

// --- Bind All Events ---
function bindEvents() {
  document.getElementById('ocrRegionSelect').addEventListener('change', event => {
    editOnVideo.checked = false; paintSubtitles();
    state.activeRegion = Number(event.target.value);
    state.crop = {...state.regions[state.activeRegion]};
    renderCropBox(); updateCoordsInputs();
  });
  function addOcrRegion(exclude) {
    editOnVideo.checked = false; paintSubtitles();
    state.activeRegion = state.regions.length;
    state.crop = {...PRESETS.top, exclude};
    saveCropToLocal(true); updateRegionSelect(); renderCropBox(); updateCoordsInputs();
  }
  document.getElementById('btnAddOcrRegion').addEventListener('click', () => addOcrRegion(false));
  document.getElementById('btnAddOcrExclusion').addEventListener('click', () => addOcrRegion(true));
  document.getElementById('btnDeleteOcrRegion').addEventListener('click', () => {
    if (!state.regions[state.activeRegion]?.exclude && state.regions.filter(box => !box.exclude).length <= 1) return;
    state.regions.splice(state.activeRegion, 1);
    applyRegions(state.regions);
    saveCropToLocal(true);
  });
  document.getElementById('btnSelectAll').addEventListener('click', () => {
    state.selected = new Set(state.videos.filter(canQueue).map(v => v.path));
    renderVideoQueue();
  });
  document.getElementById('btnClearSelection').addEventListener('click', () => {
    state.selected.clear();
    renderVideoQueue();
  });
  videoSelect.addEventListener('change', (e) => {
    loadVideo(e.target.value);
  });

  const targetLanguage = document.getElementById('targetLanguage');
  let previousTarget = targetLanguage.value;
  targetLanguage.addEventListener('change', () => {
    if ((editorDirty || studioDirty) && !confirm('Phần sửa chưa lưu sẽ bị bỏ. Đổi ngôn ngữ?')) { targetLanguage.value = previousTarget; return; }
    previousTarget = targetLanguage.value;
    resetLiveOcr();
    resetDirectEditor(); updateOutputPreview(); loadVideoList();
  });
  const sourceLanguage = document.getElementById('sourceLanguage');
  let previousSource = sourceLanguage.value;
  let previousRecognition = recognitionMode.value;
  sourceLanguage.addEventListener('change', () => {
    if ((editorDirty || studioDirty) && !confirm('Phần sửa chưa lưu sẽ bị bỏ. Đổi ngôn ngữ nguồn?')) { sourceLanguage.value = previousSource; return; }
    if (sourceLanguage.value === 'vi') { previousRecognition = recognitionMode.value; recognitionMode.value = 'whisper'; recognitionMode.disabled = true; }
    else { recognitionMode.disabled = false; recognitionMode.value = previousRecognition; }
    previousSource = sourceLanguage.value;
    resetDirectEditor(); updateOutputPreview(); loadVideoList();
  });
  document.getElementById('refreshProjects').addEventListener('click', async () => {
    const list = document.getElementById('projectList');
    const status = document.getElementById('projectListStatus');
    const folder = state.folder, output = outputFolder.value.trim() || 'outputs';
    status.textContent = 'Đang tìm dự án…'; list.replaceChildren();
    try {
      const response = await fetch('/api/studio/projects?' + new URLSearchParams({folder, output}));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Không thể tìm dự án.');
      if (folder !== state.folder || output !== (outputFolder.value.trim() || 'outputs')) throw new Error('Thư mục đã thay đổi; hãy tìm lại.');
      for (const item of data.projects) {
        const button = document.createElement('button'); button.type = 'button'; button.className = 'btn btn-secondary';
        button.textContent = `${item.name} · ${item.source_language === 'vi' ? 'Việt → Anh' : 'Trung → Anh'}`;
        button.title = item.path;
        button.addEventListener('click', async () => {
          if ((editorDirty || studioDirty) && !confirm('Mở dự án khác sẽ bỏ phần sửa chưa lưu. Tiếp tục?')) return;
          editorDirty = false; studioDirty = false;
          state.selected.clear(); state.useSeriesOutput = false; outputFolder.value = item.output;
          if (sourceLanguage.value !== item.source_language) { sourceLanguage.value = item.source_language; sourceLanguage.dispatchEvent(new Event('change')); }
          if (targetLanguage.value !== 'English') { targetLanguage.value = 'English'; targetLanguage.dispatchEvent(new Event('change')); }
          await loadVideoList();
          if (!state.videos.some(video => video.path === item.video)) { status.textContent = 'Không tìm thấy video nguồn trong thư mục hiện tại.'; return; }
          await loadVideo(item.video); videoSelect.value = item.video;
          const opened = await loadStudioProject();
          status.textContent = opened ? `Đã mở dự án ${item.name}.` : 'Không mở được dự án; xem lỗi tại Studio.';
        });
        list.append(button);
      }
      status.textContent = data.projects.length ? `Tìm thấy ${data.projects.length} dự án.` : 'Không tìm thấy dự án khớp video trong thư mục này.';
    } catch (error) { status.textContent = `Lỗi: ${error.message}`; }
  });
  btnRefreshVideos.addEventListener('click', loadVideoList);

  document.getElementById('btnChooseFolder').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const response = await fetch('/api/choose_folder', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}',
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Không chọn được thư mục');
      if (!data.folder) return;
      if (data.folder !== state.folder) {
        if ((editorDirty || studioDirty) && !confirm('Đổi thư mục sẽ bỏ phần sửa chưa lưu. Tiếp tục?')) return;
        editorDirty = false; studioDirty = false;
        state.videos = [];
        state.selected.clear();
        loadVideo('');
        state.folder = data.folder;
        localStorage.setItem(STORAGE_KEYS.SOURCE_FOLDER, data.folder);
      }
      await loadVideoList();
    } catch (error) {
      logMessage(error.message, 'error');
    } finally {
      button.disabled = false;
    }
  });

  btnPlayPause.addEventListener('click', () => {
    if (videoElement.paused) videoElement.play();
    else videoElement.pause();
  });

  timelineSlider.addEventListener('input', (e) => {
    videoElement.currentTime = parseFloat(e.target.value);
    updateTimeDisplay(videoElement.currentTime);
  });

  btnStepBack.addEventListener('click', () => { videoElement.currentTime = Math.max(0, videoElement.currentTime - 1); });
  btnStepForward.addEventListener('click', () => { videoElement.currentTime = Math.min(state.duration, videoElement.currentTime + 1); });
  btnStepBackLarge.addEventListener('click', () => { videoElement.currentTime = Math.max(0, videoElement.currentTime - 5); });
  btnStepForwardLarge.addEventListener('click', () => { videoElement.currentTime = Math.min(state.duration, videoElement.currentTime + 5); });

  document.querySelectorAll('.btn-preset').forEach((btn) => {
    btn.addEventListener('click', () => {
      applyPreset(btn.dataset.preset);
    });
  });

  btnResetCrop.addEventListener('click', () => {
    const savedDef = localStorage.getItem(STORAGE_KEYS.DEFAULT_CROP);
    if (savedDef) {
      try {
        const parsed = JSON.parse(savedDef);
        if (isValidCrop(parsed)) {
          state.crop = { ...parsed };
          renderCropBox();
          updateCoordsInputs();
          saveCropToLocal(true);
          showSavedBadge('Đã khôi phục toạ độ mặc định');
          return;
        }
      } catch (e) {}
    }
    applyPreset('bottom_standard');
  });

  if (btnSaveDefaultCrop) {
    btnSaveDefaultCrop.addEventListener('click', () => {
      try {
        fallbackCrop = {...state.crop};
        localStorage.setItem(STORAGE_KEYS.DEFAULT_CROP, JSON.stringify(state.crop));
        localStorage.setItem(STORAGE_KEYS.LAST_CROP, JSON.stringify(state.crop));
        if (state.currentVideo) {
          localStorage.setItem(STORAGE_KEYS.VIDEO_CROP_PREFIX + state.currentVideo, JSON.stringify(state.crop));
        }
        saveCropToLocal(true);
        showSavedBadge('✅ Đã ghi nhớ toạ độ mặc định');
        logMessage(`Đã ghi nhớ toạ độ mặc định: Y [${(state.crop.ymin*100).toFixed(1)}% - ${(state.crop.ymax*100).toFixed(1)}%], X [${(state.crop.xmin*100).toFixed(1)}% - ${(state.crop.xmax*100).toFixed(1)}%]`, 'success');
      } catch (e) {
        logMessage(`Lỗi ghi nhớ toạ độ: ${e.message}`, 'error');
      }
    });
  }

  btnDefaultOutput.addEventListener('click', () => chipSeriesFolder.click());

  outputFolder.addEventListener('input', () => { state.useSeriesOutput = false; });
  outputFolder.addEventListener('change', () => { resetLiveOcr(); loadVideoList(); });
  recognitionMode.addEventListener('change', renderVideoQueue);
  ocrBackend.addEventListener('change', () => localStorage.setItem('vts_ocr_backend', ocrBackend.value));

  document.querySelectorAll('.chip-sample').forEach(chip => {
    chip.addEventListener('click', () => {
      state.useSeriesOutput = chip.dataset.sample === 'series';
      if (!state.useSeriesOutput) outputFolder.value = chip.dataset.sample;
      updateOutputPreview();
      resetLiveOcr();
      loadVideoList();
    });
  });

  document.querySelectorAll('input[name="outputMode"]').forEach((radio) => {
    radio.addEventListener('change', () => {
      state.selected = new Set([...state.selected].filter(canSelect));
      renderVideoQueue();
    });
  });

  [inputYmin, inputYmax, inputXmin, inputXmax].forEach((inp) => {
    inp.addEventListener('input', readCoordsInputs);
  });

  btnTestOcr.addEventListener('click', testOcr);
  btnStartTranslate.addEventListener('click', startTranslate);
  btnStopTranslate.addEventListener('click', () => stopTranslate());

  if (btnResetProcess) {
    btnResetProcess.addEventListener('click', resetProcess);
  }

  btnClearLog.addEventListener('click', () => { terminalLogs.innerHTML = ''; });
  btnCopyLog.addEventListener('click', () => {
    navigator.clipboard.writeText(terminalLogs.innerText).then(() => {
      const prev = btnCopyLog.textContent;
      btnCopyLog.textContent = 'Đã copy ✓';
      setTimeout(() => { btnCopyLog.textContent = prev; }, 1500);
    });
  });
}

// Run on DOM ready
document.addEventListener('DOMContentLoaded', init);
