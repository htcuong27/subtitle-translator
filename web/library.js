'use strict';

// --- Constants & Presets ---
const STORAGE_KEYS = {
  LAST_CROP: 'vts_last_crop',
  DEFAULT_CROP: 'vts_default_crop',
  VIDEO_CROP_PREFIX: 'vts_crop_',
  SOURCE_FOLDER: 'vts_source_folder',
};

const PRESETS = {
  bottom_standard: { ymin: 0.78, ymax: 0.96, xmin: 0.12, xmax: 0.88 },
  bottom_low: { ymin: 0.84, ymax: 0.97, xmin: 0.05, xmax: 0.95 },
  middle: { ymin: 0.45, ymax: 0.55, xmin: 0.10, xmax: 0.90 },
  top: { ymin: 0.05, ymax: 0.18, xmin: 0.10, xmax: 0.90 },
  full_width: { ymin: 0.75, ymax: 0.96, xmin: 0.02, xmax: 0.98 },
};

let fallbackCrop = PRESETS.bottom_standard;

// --- State ---
const state = {
  currentVideo: '',
  folder: '',
  useSeriesOutput: true,
  regions: [],
  activeRegion: 0,
  videos: [],
  selected: new Set(),
  duration: 0,
  videoWidth: 0,
  videoHeight: 0,
  // Crop coordinates normalized (0.0 to 1.0)
  crop: {
    ymin: 0.78,
    ymax: 0.96,
    xmin: 0.12,
    xmax: 0.88,
  },
  isDragging: false,
  dragAction: null, // 'move', 'nw', 'ne', 'sw', 'se', 'n', 's', 'e', 'w', 'create'
  dragStart: { x: 0, y: 0 },
  initialCrop: null,
  isTranslating: false,
  eventSource: null,
};

// --- DOM Elements ---
const videoSelect = document.getElementById('videoSelect');
const btnRefreshVideos = document.getElementById('btnRefreshVideos');

const videoElement = document.getElementById('videoElement');
const videoPreview = document.getElementById('videoPreview');
const cropCanvas = document.getElementById('cropCanvas');
const ctx = cropCanvas.getContext('2d');
const cropInfoTag = document.getElementById('cropInfoTag');

const timelineSlider = document.getElementById('timelineSlider');
const timeDisplay = document.getElementById('timeDisplay');
const btnPlayPause = document.getElementById('btnPlayPause');
const playIcon = document.getElementById('playIcon');
const btnStepBack = document.getElementById('btnStepBack');
const btnStepForward = document.getElementById('btnStepForward');
const btnStepBackLarge = document.getElementById('btnStepBackLarge');
const btnStepForwardLarge = document.getElementById('btnStepForwardLarge');

const inputYmin = document.getElementById('inputYmin');
const inputYmax = document.getElementById('inputYmax');
const inputXmin = document.getElementById('inputXmin');
const inputXmax = document.getElementById('inputXmax');
const cliParamText = document.getElementById('cliParamText');
const btnResetCrop = document.getElementById('btnResetCrop');
const btnSaveDefaultCrop = document.getElementById('btnSaveDefaultCrop');
const savedCropBadge = document.getElementById('savedCropBadge');

const btnTestOcr = document.getElementById('btnTestOcr');
const ocrSpinner = document.getElementById('ocrSpinner');
const ocrCropThumb = document.getElementById('ocrCropThumb');
const ocrEmptyPlaceholder = document.getElementById('ocrEmptyPlaceholder');
const ocrResultText = document.getElementById('ocrResultText');

const outputFolder = document.getElementById('outputFolder');
const btnDefaultOutput = document.getElementById('btnDefaultOutput');
const chipSeriesFolder = document.getElementById('chipSeriesFolder');
const sampleSeriesText = document.getElementById('sampleSeriesText');
const previewSrtText = document.getElementById('previewSrtText');
const previewVideoPath = document.getElementById('previewVideoPath');
const previewVideoText = document.getElementById('previewVideoText');

const btnStartTranslate = document.getElementById('btnStartTranslate');
const btnStopTranslate = document.getElementById('btnStopTranslate');
const btnResetProcess = document.getElementById('btnResetProcess');
const statusDot = document.getElementById('statusDot');
const statusText = document.getElementById('statusText');
const recognitionMode = document.getElementById('recognitionMode');
const ocrBackend = document.getElementById('ocrBackend');

const terminalLogs = document.getElementById('terminalLogs');
const btnClearLog = document.getElementById('btnClearLog');
const btnCopyLog = document.getElementById('btnCopyLog');

// --- Initialization ---
function init() {
  loadLocalSettings();
  ocrBackend.value = localStorage.getItem('vts_ocr_backend') === 'vision' ? 'vision' : 'rapidocr';
  state.folder = localStorage.getItem(STORAGE_KEYS.SOURCE_FOLDER) || '';
  setupInspectorTabs();
  setupDialogLightDismiss();
  bindEvents();
  loadVideoList();
  updateCoordsInputs();
  setupCanvas();
  paintSubtitles();
  checkStatus().then(() => { if (state.isTranslating) connectLogStream(); });
  updateOutputPreview();
}

function setupInspectorTabs() {
  const root = document.getElementById('inspectorTabs');
  if (!root) return;
  const tabs = Array.from(root.querySelectorAll('[role="tab"]'));
  const panels = Array.from(root.querySelectorAll('[role="tabpanel"]'));
  const hasFocusGroup = Object.hasOwn(HTMLElement.prototype, 'focusGroup');

  function selectTab(nextTab, { focus = false } = {}) {
    if (!nextTab) return;
    const targetId = nextTab.dataset.panel;
    for (const tab of tabs) {
      const active = tab === nextTab;
      tab.setAttribute('aria-selected', String(active));
      tab.toggleAttribute('focusgroupstart', active);
      if (!hasFocusGroup) tab.tabIndex = active ? 0 : -1;
    }
    for (const panel of panels) {
      const active = panel.id === targetId;
      if (active) panel.removeAttribute('hidden');
      else panel.setAttribute('hidden', 'until-found');
    }
    nextTab.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    if (focus) nextTab.focus();
    try { sessionStorage.setItem('vts_active_tab', targetId); } catch {}
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => selectTab(tab));
    if (!hasFocusGroup) {
      tab.addEventListener('keydown', (event) => {
        let next = -1;
        if (event.key === 'ArrowRight') next = (index + 1) % tabs.length;
        else if (event.key === 'ArrowLeft') next = (index - 1 + tabs.length) % tabs.length;
        else if (event.key === 'Home') next = 0;
        else if (event.key === 'End') next = tabs.length - 1;
        if (next >= 0) {
          event.preventDefault();
          selectTab(tabs[next], { focus: true });
        }
      });
    }
  });

  panels.forEach((panel) => {
    panel.addEventListener('beforematch', () => {
      const owner = tabs.find(t => t.dataset.panel === panel.id);
      selectTab(owner);
    });
  });

  let initial = tabs[0];
  try {
    const saved = sessionStorage.getItem('vts_active_tab');
    if (saved) initial = tabs.find(t => t.dataset.panel === saved) || initial;
  } catch {}
  selectTab(initial);
}

function setupDialogLightDismiss() {
  if ('closedBy' in HTMLDialogElement.prototype) return;
  document.querySelectorAll('dialog[closedby="any"]').forEach((dialog) => {
    dialog.addEventListener('click', (event) => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      const inside = rect.top <= event.clientY && event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX && event.clientX <= rect.left + rect.width;
      if (!inside) dialog.close();
    });
  });
}

// --- Local Storage Management ---
function loadLocalSettings() {
  const savedCrop = localStorage.getItem(STORAGE_KEYS.LAST_CROP) || localStorage.getItem(STORAGE_KEYS.DEFAULT_CROP);
  if (savedCrop) {
    try {
      const parsed = JSON.parse(savedCrop);
      if (isValidCrop(parsed)) {
        fallbackCrop = parsed;
        state.crop = { ...parsed };
      }
    } catch (e) {}
  }
}

function isValidCrop(c) {
  return c && typeof c.ymin === 'number' && typeof c.ymax === 'number' &&
    typeof c.xmin === 'number' && typeof c.xmax === 'number' &&
    [c.ymin,c.ymax,c.xmin,c.xmax].every(v => Number.isFinite(v) && v >= 0 && v <= 1) &&
    c.ymin < c.ymax && c.xmin < c.xmax;
}

function saveCropToLocal(videoSpecific = false) {
  if (!isValidCrop(state.crop)) return;
  state.crop.exclude = Boolean(state.regions[state.activeRegion]?.exclude || state.crop.exclude);
  state.regions[state.activeRegion] = {...state.crop};
  const firstIncluded = state.regions.find(box => !box.exclude);
  try {
    if (videoSpecific && state.currentVideo) {
      localStorage.setItem('vts_regions_' + state.currentVideo, JSON.stringify({regions: state.regions}));
    }
    localStorage.setItem(STORAGE_KEYS.LAST_CROP, JSON.stringify(firstIncluded));
    if (videoSpecific && state.currentVideo) {
      localStorage.setItem(STORAGE_KEYS.VIDEO_CROP_PREFIX + state.currentVideo, JSON.stringify(firstIncluded));
    }
  } catch (e) {}
}

function savedRegions(video) {
  try {
    const saved = JSON.parse(localStorage.getItem('vts_regions_' + video));
    if (saved?.regions?.length && saved.regions.every(isValidCrop) && saved.regions.some(box => !box.exclude)) return saved.regions;
    const legacy = JSON.parse(localStorage.getItem(STORAGE_KEYS.VIDEO_CROP_PREFIX + video));
    if (isValidCrop(legacy)) return [legacy];
  } catch (e) {}
  return null;
}

function applyRegions(regions) {
  state.regions = regions;
  state.activeRegion = 0;
  state.crop = {...regions[0]};
  updateRegionSelect();
  renderCropBox();
  updateCoordsInputs();
}

function ocrRegionConfig(regions = state.regions, backend = selectedOcrBackend()) {
  const bounds = box => [box.ymin, box.ymax, box.xmin, box.xmax];
  return {regions: regions.filter(box => !box.exclude).map(bounds),
    exclude: regions.filter(box => box.exclude).map(bounds),
    ...(backend === 'vision' ? {backend} : {})};
}

function selectedOcrBackend() {
  return recognitionMode.value === 'ocr' ? ocrBackend.value : 'rapidocr';
}

function updateRegionSelect() {
  const select = document.getElementById('ocrRegionSelect');
  select.replaceChildren();
  state.regions.forEach((box, index) => {
    const option = document.createElement('option');
    option.value = index;
    option.textContent = `${box.exclude ? 'Loại trừ' : 'OCR'} ${index + 1}`;
    select.appendChild(option);
  });
  select.value = state.activeRegion;
}

const pendingDetection = new Map();

function detectRegion(video, folder) {
  if (!pendingDetection.has(video)) {
    const request = editorRequest('/api/detect_ocr', {video, folder}).then(({region}) => {
      if (!region) return null;
      const [ymin, ymax, xmin, xmax] = region;
      const crop = {ymin, ymax, xmin, xmax};
      if (!isValidCrop(crop)) return null;
      if (!savedRegions(video)) localStorage.setItem('vts_regions_' + video, JSON.stringify({regions: [crop]}));
      return savedRegions(video);
    }).finally(() => pendingDetection.delete(video));
    pendingDetection.set(video, request);
  }
  return pendingDetection.get(video);
}

function showSavedBadge(msg = 'Đã ghi nhớ toạ độ') {
  if (!savedCropBadge) return;
  savedCropBadge.textContent = msg;
  savedCropBadge.style.display = 'inline-block';
  clearTimeout(savedCropBadge._timer);
  savedCropBadge._timer = setTimeout(() => {
    savedCropBadge.style.display = 'none';
  }, 2500);
}

// --- API Calls ---
let listRequest = 0;
let scanning = false;
let preparing = false;
async function loadVideoList() {
  const request = ++listRequest;
  const folder = state.folder;
  const output = outputFolder.value.trim() || 'outputs';
  const folderLabel = document.getElementById('sourceFolder');
  scanning = true;
  updateStartButton();
  try {
    const res = await fetch('/api/videos?' + new URLSearchParams({folder, output, target: document.getElementById('targetLanguage').value, source_language: document.getElementById('sourceLanguage').value}));
    const data = await res.json();
    if (request !== listRequest) return;
    if (!res.ok) throw new Error(data.error || 'Không thể quét thư mục');
    state.folder = data.folder;
    state.videos = data.videos;
  } catch (err) {
    if (request !== listRequest) return;
    state.videos = [];
    logMessage(`Lỗi tải danh sách video: ${err.message}`, 'error');
  }
  scanning = false;
  folderLabel.textContent = state.folder ? state.folder.split('/').pop() || '/' : 'Chưa chọn thư mục';
  folderLabel.title = state.folder;
  state.selected = new Set([...state.selected].filter(path => canSelect(path)));
  renderVideoQueue();
  const first = state.videos.find(canQueue) || state.videos[0];
  videoSelect.replaceChildren(new Option(first ? 'Chọn video' : state.folder ? 'Không tìm thấy video' : 'Chọn thư mục video', ''));
  for (const video of state.videos) {
    const label = video.subtitled ? ' · Đã sub' : '';
    const option = new Option(`${video.rel_path} (${video.size})${label}`, video.path);
    videoSelect.add(option);
  }
  if (!state.videos.some(video => video.path === state.currentVideo) && !editorDirty) loadVideo(first?.path || '');
  videoSelect.value = state.videos.some(video => video.path === state.currentVideo) ? state.currentVideo : '';
  updateStartButton();
}

function canQueue(video) {
  return recognitionMode.value === 'ocr' || !video.subtitled || document.querySelector('input[name="outputMode"]:checked').value !== 'srt';
}

function canSelect(path) {
  return state.videos.some(video => video.path === path && canQueue(video));
}

function updateStartButton() {
  ocrBackend.disabled = recognitionMode.value !== 'ocr' || preparing || state.isTranslating;
  btnStartTranslate.disabled = scanning || preparing || !(state.selected.size || canSelect(state.currentVideo));
  const start = document.getElementById('startLiveOcr');
  start.disabled = btnStartTranslate.disabled || state.isTranslating || recognitionMode.value !== 'ocr';
}

function renderVideoQueue() {
  const container = document.getElementById('videoQueue');
  container.replaceChildren();
  for (const video of state.videos) {
    const row = document.createElement('label');
    row.className = 'video-queue-row';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.disabled = !canQueue(video);
    checkbox.checked = state.selected.has(video.path);
    checkbox.addEventListener('change', () => {
      if (checkbox.checked) state.selected.add(video.path);
      else state.selected.delete(video.path);
      document.getElementById('selectionCount').textContent = `Đã chọn ${state.selected.size} video`;
      updateOutputPreview();
      updateStartButton();
    });
    const name = document.createElement('span');
    name.textContent = video.rel_path + (video.subtitled ? ' · Đã sub' : '');
    const preview = document.createElement('button');
    preview.type = 'button';
    preview.className = 'btn btn-sm btn-secondary';
    preview.textContent = 'Xem';
    preview.addEventListener('click', (event) => { event.preventDefault(); videoSelect.value = video.path; loadVideo(video.path); });
    row.append(checkbox, name, preview);
    container.append(row);
  }
  document.getElementById('selectionCount').textContent = `Đã chọn ${state.selected.size} video · Không chọn sẽ chạy video đang xem`;
  updateOutputPreview();
  updateStartButton();
}

function renderProgress(items = []) {
  const container = document.getElementById('queueProgress');
  container.replaceChildren();
  const labels = {pending: 'Chờ', running: 'Đang xử lý', completed: 'Hoàn tất', failed: 'Lỗi', stopped: 'Đã dừng'};
  items.forEach((item, index) => {
    const row = document.createElement('div');
    row.className = `queue-result queue-${item.status}`;
    row.textContent = `${index + 1}. ${item.video.split('/').slice(-2).join('/')} · ${labels[item.status] || item.status}`;
    if (item.progress) {
      const p = item.progress;
      const stages = {processing:'Đang xử lý AI',muxing:'Đang ghép âm thanh',burning_subtitles:'Đang in SRT',completed:'Đã xuất xong',failed:'Xuất lỗi'};
      const detail = document.createElement('div');
      detail.textContent = `${stages[p.stage] || p.stage} · ${p.percent ?? 0}%` +
        (p.eta_seconds ? ` · còn khoảng ${(p.eta_seconds/3600).toFixed(1)} giờ` : '') +
        (p.error ? ` · ${p.error}` : '');
      row.append(detail);
      if (p.output) {
        const path = document.createElement('div'); path.textContent = p.output; row.append(path);
        if (p.stage === 'completed') {
          const link = document.createElement('a'); link.textContent = 'Mở video đã xuất';
          link.href = '/api/stream?path=' + encodeURIComponent(p.output); link.target = '_blank'; row.append(link);
        }
      }
    }
    container.append(row);
  });
}
