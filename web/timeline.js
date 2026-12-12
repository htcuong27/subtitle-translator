/* Keep a moved clip inside the video without changing its duration. */
(function (root) {
  function shift(start, end, delta, duration) {
    if (![start, end, delta, duration].every(Number.isFinite) || start < 0 || end <= start || end > duration) return null;
    const newStart = Math.round(Math.max(0, Math.min(duration - (end - start), start + delta)) * 1000) / 1000;
    return {start: newStart, end: Math.round((newStart + end - start) * 1000) / 1000};
  }
  function resize(start, end, delta, duration, edge) {
    if (!shift(start, end, 0, duration) || !Number.isFinite(delta) || !['start', 'end'].includes(edge)) return null;
    const minimum = Math.min(.05, end - start);
    const round = value => Math.round(value * 1000) / 1000;
    if (edge === 'start') return {start: Math.max(0, Math.min(end - minimum, round(start + delta))), end};
    return {start, end: Math.min(duration, Math.max(start + minimum, round(end + delta)))};
  }
  function activeMasks(masks, time, duration) {
    return masks.filter(mask => time >= mask.start && time < (mask.end ?? duration));
  }
  function waveformPeaks(samples, count) {
    const peaks = [];
    for (let i = 0; i < count; i++) {
      let peak = 0;
      for (let j = Math.floor(i * samples.length / count); j < Math.floor((i + 1) * samples.length / count); j++)
        peak = Math.max(peak, Math.abs(samples[j]));
      peaks.push(peak);
    }
    return peaks;
  }
  if (typeof module !== 'undefined') module.exports = {shift, resize, activeMasks, waveformPeaks};
  else root.Timeline = {shift, resize, activeMasks, waveformPeaks};
})(typeof window === 'undefined' ? globalThis : window);
