'use strict';

async function loadVideo(path) {
  if ((path && !state.videos.some(video => video.path === path)) || path === state.currentVideo) return;
  if ((editorDirty || studioDirty) && !confirm('Đổi video sẽ bỏ phần sửa chưa lưu. Tiếp tục?')) {
    videoSelect.value = state.currentVideo;
    return;
  }
  resetDirectEditor();
  editOnVideo.checked = false;
  state.currentVideo = path;
  resetLiveOcr();
  clearWaveform();
  const status = document.getElementById('ocrDetectionStatus');
  status.textContent = '';
  if (!path) {
    state.duration = 0;
    timelineSlider.value = 0;
    updateTimeDisplay(0);
    videoElement.removeAttribute('src');
    videoElement.load();
    ctx.clearRect(0, 0, cropCanvas.width, cropCanvas.height);
    cropInfoTag.style.display = 'none';
    updateOutputPreview();
    updateStartButton();
    return;
  }
  const saved = savedRegions(path);
  applyRegions(saved || [{...fallbackCrop}]);
  updateOutputPreview();
  updateStartButton();
  logMessage(`Đang tải video: ${path}`, 'system');
  videoElement.src = `/api/stream?path=${encodeURIComponent(path)}`;
  videoElement.load();
  if (saved) {
    status.textContent = 'Đang dùng vùng OCR đã lưu.';
    return;
  }
  status.textContent = 'Đang tự dò vùng OCR…';
  try {
    const detected = await detectRegion(path, state.folder);
    if (state.currentVideo !== path) return;
    if (detected && !state.isDragging) applyRegions(detected);
    status.textContent = detected ? 'Đã dò vùng OCR. Bạn có thể chỉnh lại.' : 'Chưa tìm được vùng chữ rõ. Hãy kiểm tra vùng OCR trên video.';
  } catch (error) {
    if (state.currentVideo === path) status.textContent = `Lỗi dò OCR: ${error.message}`;
  }
}

function getSeriesName(videoPath) {
  if (!videoPath) return '{tên-bộ}';
  const parts = videoPath.split('/').filter(Boolean);
  if (parts.length >= 2) {
    // The parent folder of the video file is usually the series name
    return parts[parts.length - 2];
  }
  return 'series-name';
}

function updateOutputPreview() {
  if (!outputFolder) return;
  const series = getSeriesName(state.currentVideo);
  const seriesOutput = `outputs/${series}`;
  if (state.useSeriesOutput) {
    const nextOutput = state.currentVideo ? seriesOutput : '';
    if (nextOutput !== outputFolder.value) {
      outputFolder.value = nextOutput;
      resetLiveOcr();
    }
  }
  paintSubtitles();
  const val = outputFolder.value.trim() || 'outputs';

  if (chipSeriesFolder) {
    const codeEl = chipSeriesFolder.querySelector('code');
    if (codeEl) codeEl.textContent = `outputs/${series}`;
  }
  if (sampleSeriesText) {
    sampleSeriesText.textContent = `outputs/${series}`;
  }

  // Active state on sample chips
  document.querySelectorAll('.chip-sample').forEach((chip) => {
    const s = chip.dataset.sample;
    chip.classList.toggle('active', state.useSeriesOutput ? s === 'series' : s === val);
  });

  const selected = [...state.selected];
  const sample = selected.length ? selected[0] : state.currentVideo;
  const epName = sample ? sample.split('/').pop().replace(/\.[^/.]+$/, '') : 'ep-001';
  let sampleFolder = val;
  if (selected.length > 1) {
    const parents = selected.map(path => path.split('/').slice(0, -1));
    let common = 0;
    while (common < parents[0].length && parents.every(parts => parts[common] === parents[0][common])) common++;
    const relative = parents[0].slice(common).join('/');
    if (relative) sampleFolder += `/${relative}`;
  }
  const videoFolder = document.getElementById('sourceLanguage').value === 'vi' ? `${sampleFolder}/${epName}/source-vi` : `${sampleFolder}/${epName}`;
  if (previewSrtText) previewSrtText.textContent = `${videoFolder}/outputs/${epName}.${document.getElementById('targetLanguage').value === 'English' ? 'en' : 'vi'}.srt`;

  const selectedMode = document.querySelector('input[name="outputMode"]:checked')?.value || 'srt_burn';
  if (previewVideoPath && previewVideoText) {
    if (selectedMode === 'soft') {
      previewVideoPath.style.display = 'flex';
      previewVideoText.textContent = `${videoFolder}/outputs/${epName}.${document.getElementById('targetLanguage').value === 'English' ? 'en' : 'vi'}.softsub.mp4`;
    } else if ((selectedMode === 'burn' || selectedMode === 'srt_burn')) {
      previewVideoPath.style.display = 'flex';
      previewVideoText.textContent = `${videoFolder}/outputs/${epName}.${document.getElementById('targetLanguage').value === 'English' ? 'en' : 'vi'}.burned.mp4`;

    } else {
      previewVideoPath.style.display = 'none';
    }
  }
}

// --- Canvas & Crop Box Handling ---
function setupCanvas() {
  const hideVideo = document.getElementById('hideVideo');
  const togglePreviewAudio = document.getElementById('togglePreviewAudio');
  const syncPreviewAudio = () => togglePreviewAudio.setAttribute('aria-pressed', String(!videoElement.muted));
  togglePreviewAudio.addEventListener('click', () => { videoElement.muted = !videoElement.muted; });
  videoElement.addEventListener('volumechange', syncPreviewAudio);
  syncPreviewAudio();
  const updateVideoVisibility = () => { videoPreview.hidden = hideVideo.checked; };
  hideVideo.addEventListener('change', updateVideoVisibility);
  updateVideoVisibility();

  function resizeCanvas() {
    const rect = videoElement.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      cropCanvas.width = rect.width;
      cropCanvas.height = rect.height;
      cropCanvas.style.width = `${rect.width}px`;
      cropCanvas.style.height = `${rect.height}px`;
      renderCropBox();
    }
  }

  videoElement.addEventListener('loadedmetadata', () => {
    state.duration = videoElement.duration || 0;
    state.videoWidth = videoElement.videoWidth;
    state.videoHeight = videoElement.videoHeight;
    document.getElementById('stageWrapper').style.setProperty('--video-ratio', String(state.videoWidth / state.videoHeight || 16 / 9));
    timelineSlider.max = state.duration;
    timelineSlider.value = 0;
    updateTimeDisplay(0);
    resizeCanvas(); renderCueTimeline(); renderMasks(); updateTrackPlayheads();
  });

  window.addEventListener('resize', resizeCanvas);
  new ResizeObserver(resizeCanvas).observe(videoElement);
  document.getElementById('expandVideo').addEventListener('click', async () => {
    try { await document.getElementById('stageContainer').requestFullscreen(); }
    catch (error) { editorStatus.textContent = 'Không mở được toàn màn hình: ' + error.message; }
  });
  videoElement.addEventListener('play', () => { playIcon.textContent = '⏸'; });
  videoElement.addEventListener('pause', () => { playIcon.textContent = '▶'; });
  videoElement.addEventListener('timeupdate', () => {
    if (!state.isDragging) {
      timelineSlider.value = videoElement.currentTime;
      updateTimeDisplay(videoElement.currentTime);
    }
  });

  // Mouse events on Canvas (avoid global mousemove hit-testing when idle)
  cropCanvas.addEventListener('mousedown', onMouseDown);
  cropCanvas.addEventListener('mousemove', onCanvasHover);
  window.addEventListener('mousemove', onMouseMove);
  window.addEventListener('mouseup', onMouseUp);
}

function getPixelBox() {
  const w = cropCanvas.width;
  const h = cropCanvas.height;
  return {
    x: state.crop.xmin * w,
    y: state.crop.ymin * h,
    w: (state.crop.xmax - state.crop.xmin) * w,
    h: (state.crop.ymax - state.crop.ymin) * h,
  };
}

function renderCropBox() {
  const w = cropCanvas.width;
  const h = cropCanvas.height;
  if (!state.currentVideo || w === 0 || h === 0) return;

  ctx.clearRect(0, 0, w, h);

  const b = getPixelBox();
  const activeColor = state.regions[state.activeRegion]?.exclude ? '#f69c76' : '#c6ed84';
  state.regions.forEach((box, index) => {
    if (index === state.activeRegion) return;
    ctx.strokeStyle = box.exclude ? '#f69c76' : '#c6ed84';
    ctx.lineWidth = 2;
    ctx.strokeRect(box.xmin*w, box.ymin*h, (box.xmax-box.xmin)*w, (box.ymax-box.ymin)*h);
    ctx.fillStyle = ctx.strokeStyle;
    ctx.fillText(`${box.exclude ? 'Loại trừ' : 'OCR'} ${index + 1}`, box.xmin*w+4, box.ymin*h+14);
  });

  // 2. Crop Box Border & Glow
  ctx.save();
  ctx.strokeStyle = activeColor;
  ctx.lineWidth = 2;
  ctx.shadowColor = 'rgba(6, 182, 212, 0.6)';
  ctx.shadowBlur = 8;
  ctx.strokeRect(b.x, b.y, b.w, b.h);
  ctx.restore();

  // 3. Subtitle Center Reference Line (dashed)
  ctx.save();
  ctx.strokeStyle = 'rgba(6, 182, 212, 0.35)';
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(b.x, b.y + b.h / 2);
  ctx.lineTo(b.x + b.w, b.y + b.h / 2);
  ctx.stroke();
  ctx.restore();

  // 4. Resize Handles (4 corners + 4 edges)
  const handles = getHandles(b);
  handles.forEach((pt) => {
    ctx.fillStyle = activeColor;
    ctx.strokeStyle = '#ffffff';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(pt.x, pt.y, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  });

  // 5. Update Floating Tag Position
  cropInfoTag.style.display = 'block';
  const tagX = Math.max(10, Math.min(w - 220, b.x));
  const tagY = b.y > 30 ? b.y - 28 : b.y + b.h + 8;
  cropInfoTag.style.transform = `translate(${tagX}px, ${tagY}px)`;
  cropInfoTag.textContent = `Y: ${(state.crop.ymin * 100).toFixed(1)}% - ${(state.crop.ymax * 100).toFixed(1)}% | X: ${(state.crop.xmin * 100).toFixed(1)}% - ${(state.crop.xmax * 100).toFixed(1)}%`;
}

function getHandles(b) {
  return [
    { id: 'nw', x: b.x, y: b.y },
    { id: 'ne', x: b.x + b.w, y: b.y },
    { id: 'sw', x: b.x, y: b.y + b.h },
    { id: 'se', x: b.x + b.w, y: b.y + b.h },
    { id: 'n', x: b.x + b.w / 2, y: b.y },
    { id: 's', x: b.x + b.w / 2, y: b.y + b.h },
    { id: 'w', x: b.x, y: b.y + b.h / 2 },
    { id: 'e', x: b.x + b.w, y: b.y + b.h / 2 },
  ];
}

function detectHit(mx, my) {
  const b = getPixelBox();
  const handles = getHandles(b);
  for (const h of handles) {
    const dist = Math.hypot(mx - h.x, my - h.y);
    if (dist <= 8) return h.id;
  }
  if (mx >= b.x && mx <= b.x + b.w && my >= b.y && my <= b.y + b.h) {
    return 'move';
  }
  return null;
}

function onMouseDown(e) {
  if (!state.currentVideo) return;
  const rect = cropCanvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  const hit = detectHit(mx, my);
  state.isDragging = true;
  state.dragStart = { x: mx, y: my };
  state.initialCrop = { ...state.crop };

  if (hit) {
    state.dragAction = hit;
  } else {
    state.dragAction = 'create';
    const nx = Math.max(0, Math.min(1, mx / cropCanvas.width));
    const ny = Math.max(0, Math.min(1, my / cropCanvas.height));
    state.crop = { ymin: ny, ymax: ny, xmin: nx, xmax: nx };
  }
}

let dragRafId = 0;

function onCanvasHover(e) {
  if (state.isDragging || !state.currentVideo) return;
  const rect = cropCanvas.getBoundingClientRect();
  const hit = detectHit(e.clientX - rect.left, e.clientY - rect.top);
  if (hit === 'move') cropCanvas.style.cursor = 'move';
  else if (hit === 'nw' || hit === 'se') cropCanvas.style.cursor = 'nwse-resize';
  else if (hit === 'ne' || hit === 'sw') cropCanvas.style.cursor = 'nesw-resize';
  else if (hit === 'n' || hit === 's') cropCanvas.style.cursor = 'ns-resize';
  else if (hit === 'w' || hit === 'e') cropCanvas.style.cursor = 'ew-resize';
  else cropCanvas.style.cursor = 'crosshair';
}

function onMouseMove(e) {
  if (!state.isDragging) return;
  const rect = cropCanvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  const dxNorm = (mx - state.dragStart.x) / cropCanvas.width;
  const dyNorm = (my - state.dragStart.y) / cropCanvas.height;
  const c0 = state.initialCrop;

  if (state.dragAction === 'move') {
    const width = c0.xmax - c0.xmin;
    const height = c0.ymax - c0.ymin;
    let newXmin = c0.xmin + dxNorm;
    let newYmin = c0.ymin + dyNorm;

    newXmin = Math.max(0, Math.min(1 - width, newXmin));
    newYmin = Math.max(0, Math.min(1 - height, newYmin));

    state.crop = {
      xmin: newXmin,
      xmax: newXmin + width,
      ymin: newYmin,
      ymax: newYmin + height,
    };
  } else if (state.dragAction === 'create') {
    const curX = Math.max(0, Math.min(1, mx / cropCanvas.width));
    const curY = Math.max(0, Math.min(1, my / cropCanvas.height));
    const startX = state.dragStart.x / cropCanvas.width;
    const startY = state.dragStart.y / cropCanvas.height;

    state.crop = {
      xmin: Math.min(startX, curX),
      xmax: Math.max(startX, curX),
      ymin: Math.min(startY, curY),
      ymax: Math.max(startY, curY),
    };
  } else {
    let { ymin, ymax, xmin, xmax } = c0;
    if (state.dragAction.includes('n')) ymin = Math.min(ymax - 0.02, Math.max(0, c0.ymin + dyNorm));
    if (state.dragAction.includes('s')) ymax = Math.max(ymin + 0.02, Math.min(1, c0.ymax + dyNorm));
    if (state.dragAction.includes('w')) xmin = Math.min(xmax - 0.02, Math.max(0, c0.xmin + dxNorm));
    if (state.dragAction.includes('e')) xmax = Math.max(xmin + 0.02, Math.min(1, c0.xmax + dxNorm));

    state.crop = { ymin, ymax, xmin, xmax };
  }

  if (!dragRafId) {
    dragRafId = requestAnimationFrame(() => {
      dragRafId = 0;
      renderCropBox();
      updateCoordsInputs();
    });
  }
}

function onMouseUp() {
  if (!state.isDragging) return;
  state.isDragging = false;
  if (state.crop.xmax - state.crop.xmin < 0.04 || state.crop.ymax - state.crop.ymin < 0.02) {
    applyPreset('bottom_standard');
  }
  renderCropBox();
  updateCoordsInputs();
  saveCropToLocal(true);
}

// --- UI & Controls ---
function updateCoordsInputs() {
  inputYmin.value = (state.crop.ymin * 100).toFixed(1);
  inputYmax.value = (state.crop.ymax * 100).toFixed(1);
  inputXmin.value = (state.crop.xmin * 100).toFixed(1);
  inputXmax.value = (state.crop.xmax * 100).toFixed(1);

  const param = `${state.regions.length || 1} vùng OCR · Đang chỉnh: OCR ${state.activeRegion + 1}`;
  cliParamText.textContent = param;
}

function readCoordsInputs() {
  state.crop.ymin = Math.max(0, Math.min(100, parseFloat(inputYmin.value) || 0)) / 100;
  state.crop.ymax = Math.max(0, Math.min(100, parseFloat(inputYmax.value) || 0)) / 100;
  state.crop.xmin = Math.max(0, Math.min(100, parseFloat(inputXmin.value) || 0)) / 100;
  state.crop.xmax = Math.max(0, Math.min(100, parseFloat(inputXmax.value) || 0)) / 100;
  renderCropBox();
  updateCoordsInputs();
  saveCropToLocal(true);
}

function applyPreset(name) {
  if (!PRESETS[name]) return;
  state.crop = { ...PRESETS[name] };
  document.querySelectorAll('.btn-preset').forEach((b) => {
    b.classList.toggle('active', b.dataset.preset === name);
  });
  renderCropBox();
  updateCoordsInputs();
  saveCropToLocal(true);
}

function formatTime(seconds) {
  const s = Math.max(0, seconds);
  const mins = Math.floor(s / 60);
  const secs = Math.floor(s % 60);
  const ms = Math.floor((s % 1) * 100);
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}.${String(ms).padStart(2, '0')}`;
}

function updateTimeDisplay(current) {
  timeDisplay.textContent = `${formatTime(current)} / ${formatTime(state.duration)}`;
}
