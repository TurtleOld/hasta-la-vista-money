const REQUIRED_FNS_FIELDS = ['t', 's', 'fn', 'i', 'fp', 'n'];

export const QR_READER_OPTIONS = Object.freeze({
  formats: ['QRCode'],
  returnErrors: true,
  maxNumberOfSymbols: 2,
  binarizer: 'LocalAverage',
  tryHarder: true,
  tryRotate: false,
  tryInvert: true,
  tryDownscale: true,
  tryDenoise: false,
  textMode: 'Plain',
});

const TARGET_PX_PER_MODULE = 6;
const MIN_MAGNIFICATION_SCALE = 1;
const MAX_MAGNIFICATION_SCALE = 4;
const MAX_MAGNIFIED_SIDE = 1200;
const ENHANCE_TARGET_PX_PER_MODULE = 10;
const ENHANCE_MIN_SCALE = 0.25;
const ENHANCE_MAX_SCALE = 4;
const ENHANCE_MAX_SIDE = 800;
const ENHANCE_DETECT_MAX_SIDE = 1600;
const ENHANCE_RESCALE_TOLERANCE = 0.15;
const DEFAULT_QR_VERSION = 5;
const MIN_PADDING_MODULES = 4;
const PADDING_RATIO = 0.15;
const AUTOZOOM_MIN = 1.5;
const AUTOZOOM_MAX = 3;
const AUTOZOOM_START = 2;
const AUTOZOOM_FACTOR = 1.25;
const AUTOZOOM_MIN_PX_PER_MODULE = 3;
const AUTOZOOM_MIN_SHARE = 0.25;
const AUTOZOOM_MAX_SHARE = 0.7;
const AUTOZOOM_STREAK = 3;
const AUTOZOOM_COOLDOWN_MS = 600;
const AUTOZOOM_SETTLE_MS = 300;
const DEFAULT_ZOOM_STEP = 0.1;

const PHOTO_BUTTON_DELAY_MS = 5000;
const PHOTO_MIN_PX_PER_MODULE = 3;

const HINT_WARMUP_MS = 800;
const HINT_HOLD_MS = 400;
const HINT_MIN_DWELL_MS = 1500;
const HINT_SETTLE_MS = 300;
const HINT_WRONG_QR_MS = 3000;
const HINT_NOT_FOUND_MS = 4000;
const HINT_SHARPNESS_WINDOW_MS = 3000;
const HINT_DARK_ENTER = 40;
const HINT_DARK_EXIT = 55;
const HINT_BLUR_ENTER = 0.35;
const HINT_BLUR_EXIT = 0.5;
const HINT_MIN_PX_PER_MODULE = 3;
const HINT_MIN_SHARE = 0.25;
const HINT_MAX_SHARE = 0.7;

// Order is priority: the first active condition wins.
const HINT_PRIORITY = [
  'wrongQr',
  'dark',
  'blurry',
  'tooSmall',
  'tooLarge',
  'found',
  'notFound',
  'idle',
];
const HINT_IMMEDIATE = new Set(['wrongQr', 'notFound', 'idle']);
const HINT_MEASURED = ['dark', 'blurry', 'tooSmall', 'tooLarge'];

export function calculateCenteredScanRegion(width, height, ratio = 0.72) {
  const boundedRatio = Math.min(1, Math.max(0.1, ratio));
  const size = Math.max(1, Math.floor(Math.min(width, height) * boundedRatio));

  return {
    x: Math.floor((width - size) / 2),
    y: Math.floor((height - size) / 2),
    width: size,
    height: size,
  };
}

export function isFNSReceiptQR(rawValue) {
  if (typeof rawValue !== 'string' || !rawValue.trim()) {
    return false;
  }

  const values = new URLSearchParams(rawValue.trim());
  return REQUIRED_FNS_FIELDS.every((field) => values.get(field)?.trim());
}

export function shouldScanFullFrame(currentTime, lastFullFrameTime, interval) {
  return currentTime - lastFullFrameTime >= interval;
}

function cameraFacing(camera) {
  const facingMode = camera.capabilities?.facingMode;
  if (Array.isArray(facingMode) && facingMode.length) {
    if (facingMode.includes('environment')) {
      return 'back';
    }
    if (facingMode.includes('user')) {
      return 'front';
    }
  }
  const label = camera.label || '';
  if (/facing front/i.test(label)) {
    return 'front';
  }
  return /facing back/i.test(label) ? 'back' : null;
}

function cameraIndex(camera) {
  const match = /camera2?\s*(\d+)/i.exec(camera.label || '');
  return match ? Number(match[1]) : Infinity;
}

function cameraScore(camera) {
  const capabilities = camera.capabilities || {};
  return [
    (capabilities.focusMode || []).includes('continuous') ? 1 : 0,
    capabilities.torch === true ? 1 : 0,
    capabilities.zoom?.max || 0,
    capabilities.imageWidth?.max || 0,
    -cameraIndex(camera),
  ];
}

function compareScores(left, right) {
  for (let index = 0; index < left.length; index += 1) {
    if (left[index] !== right[index]) {
      return right[index] - left[index];
    }
  }
  return 0;
}

export function rankCameras(cameras) {
  return cameras
    .filter((camera) => cameraFacing(camera) === 'back')
    .map((camera, order) => ({ camera, order, score: cameraScore(camera) }))
    .sort((a, b) => compareScores(a.score, b.score) || a.order - b.order)
    .map((item) => item.camera);
}

export function pickCamera(cameras, savedDeviceId) {
  const back = cameras.filter((camera) => cameraFacing(camera) === 'back');
  if (savedDeviceId && back.some((item) => item.deviceId === savedDeviceId)) {
    return savedDeviceId;
  }
  if (!back.some((camera) => camera.capabilities)) {
    return back[0]?.deviceId ?? null;
  }
  return rankCameras(back)[0]?.deviceId ?? null;
}

export function parseQRVersion(extra) {
  if (typeof extra !== 'string' || !extra) {
    return null;
  }
  try {
    const version = Number(JSON.parse(extra).Version);
    return Number.isInteger(version) && version >= 1 && version <= 40
      ? version
      : null;
  } catch (_error) {
    return null;
  }
}

function positionBounds(position) {
  const points = [
    position.topLeft,
    position.topRight,
    position.bottomRight,
    position.bottomLeft,
  ];
  const xs = points.map((point) => point.x);
  const ys = points.map((point) => point.y);
  return {
    minX: Math.min(...xs),
    maxX: Math.max(...xs),
    minY: Math.min(...ys),
    maxY: Math.max(...ys),
  };
}

export function magnificationRegion(
  position,
  version,
  frameSize,
  {
    targetPxPerModule = TARGET_PX_PER_MODULE,
    minScale = MIN_MAGNIFICATION_SCALE,
    maxScale = MAX_MAGNIFICATION_SCALE,
    maxSide = MAX_MAGNIFIED_SIDE,
    defaultVersion = DEFAULT_QR_VERSION,
    minPaddingModules = MIN_PADDING_MODULES,
    paddingRatio = PADDING_RATIO,
    minPxPerModule = 0,
  } = {},
) {
  const bounds = positionBounds(position);
  const side = Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY);
  const modules = 17 + 4 * (version || defaultVersion);
  const modulePx = side / modules;
  const padding = Math.max(minPaddingModules * modulePx, paddingRatio * side);

  const x = Math.max(0, Math.floor(bounds.minX - padding));
  const y = Math.max(0, Math.floor(bounds.minY - padding));
  const right = Math.min(frameSize.width, Math.ceil(bounds.maxX + padding));
  const bottom = Math.min(frameSize.height, Math.ceil(bounds.maxY + padding));
  const width = right - x;
  const height = bottom - y;

  let scale = Math.min(
    maxScale,
    Math.max(minScale, targetPxPerModule / modulePx),
  );
  const longest = Math.max(width, height);
  if (longest * scale > maxSide) {
    scale = Math.max(maxSide / longest, minPxPerModule / modulePx);
  }
  return { x, y, width, height, scale };
}

// A full-resolution photo: crop at the source resolution, shrink only when
// the crop is over 1200 px and never below 3 px per module.
export const PHOTO_MAGNIFICATION = Object.freeze({
  minScale: 1,
  maxScale: 1,
  minPxPerModule: PHOTO_MIN_PX_PER_MODULE,
});

function translatePosition(position, offsetX, offsetY) {
  const shift = (point) => ({ x: point.x + offsetX, y: point.y + offsetY });
  return {
    topLeft: shift(position.topLeft),
    topRight: shift(position.topRight),
    bottomRight: shift(position.bottomRight),
    bottomLeft: shift(position.bottomLeft),
  };
}

function distanceToCenter(position, frameSize) {
  const bounds = positionBounds(position);
  return Math.hypot(
    (bounds.minX + bounds.maxX) / 2 - frameSize.width / 2,
    (bounds.minY + bounds.maxY) / 2 - frameSize.height / 2,
  );
}

function scalePosition(position, factor) {
  const scale = (point) => ({ x: point.x * factor, y: point.y * factor });
  return {
    topLeft: scale(position.topLeft),
    topRight: scale(position.topRight),
    bottomRight: scale(position.bottomRight),
    bottomLeft: scale(position.bottomLeft),
  };
}

function rgbaToLuma(image) {
  const { width, height, data } = image;
  const total = width * height;
  const luma = new Uint8ClampedArray(total);
  for (let i = 0; i < total; i += 1) {
    const offset = i * 4;
    luma[i] =
      (77 * data[offset] + 150 * data[offset + 1] + 29 * data[offset + 2]) >> 8;
  }
  return luma;
}

function morphLuma(luma, width, height, radius, isMin) {
  const total = width * height;
  const horizontal = new Uint8ClampedArray(total);
  for (let y = 0; y < height; y += 1) {
    const row = y * width;
    for (let x = 0; x < width; x += 1) {
      let best = luma[row + x];
      const x0 = x > radius ? x - radius : 0;
      const x1 = x + radius < width ? x + radius : width - 1;
      for (let k = x0; k <= x1; k += 1) {
        const value = luma[row + k];
        if (isMin ? value < best : value > best) {
          best = value;
        }
      }
      horizontal[row + x] = best;
    }
  }

  const out = new Uint8ClampedArray(total * 4);
  for (let y = 0; y < height; y += 1) {
    const y0 = y > radius ? y - radius : 0;
    const y1 = y + radius < height ? y + radius : height - 1;
    const row = y * width;
    for (let x = 0; x < width; x += 1) {
      let best = horizontal[row + x];
      for (let k = y0; k <= y1; k += 1) {
        const value = horizontal[k * width + x];
        if (isMin ? value < best : value > best) {
          best = value;
        }
      }
      const offset = (row + x) * 4;
      out[offset] = best;
      out[offset + 1] = best;
      out[offset + 2] = best;
      out[offset + 3] = 255;
    }
  }
  return { data: out, width, height };
}

function nearestDetection(results, offsetX, offsetY, frameSize) {
  let nearest = null;
  let nearestDistance = Infinity;
  for (const item of results) {
    if (!item.position) {
      continue;
    }
    const full = translatePosition(item.position, offsetX, offsetY);
    const distance = distanceToCenter(full, frameSize);
    if (distance < nearestDistance) {
      nearest = { item, full, distance };
      nearestDistance = distance;
    }
  }
  return nearest;
}

const ENHANCE_REGION_OPTIONS = Object.freeze({
  targetPxPerModule: ENHANCE_TARGET_PX_PER_MODULE,
  minScale: ENHANCE_MIN_SCALE,
  maxScale: ENHANCE_MAX_SCALE,
  maxSide: ENHANCE_MAX_SIDE,
});

// Thin thermal dots need dark dilation (min); over-inked bleed needs dark erosion (max).
async function decodeMorphVariants(normalized, decode) {
  const luma = rgbaToLuma(normalized);
  for (const [radius, isMin] of [
    [2, true],
    [1, true],
    [1, false],
  ]) {
    const results = await decode(
      morphLuma(luma, normalized.width, normalized.height, radius, isMin),
    );
    const read = results.find((item) => item.text);
    if (read) {
      return read.text;
    }
  }
  return '';
}

async function normalizeForEnhance(
  image,
  position,
  version,
  zoomed,
  zoomedRegion,
  magnify,
) {
  const target = magnificationRegion(
    position,
    version,
    { width: image.width, height: image.height },
    ENHANCE_REGION_OPTIONS,
  );
  if (zoomed && zoomedRegion) {
    const rescale = target.scale / zoomedRegion.scale;
    if (Math.abs(rescale - 1) <= ENHANCE_RESCALE_TOLERANCE) {
      return zoomed;
    }
    return magnify(zoomed, {
      x: 0,
      y: 0,
      width: zoomed.width,
      height: zoomed.height,
      scale: rescale,
    });
  }
  return magnify(image, target);
}

/**
 * Runs the passes center -> magnified center -> full frame -> magnified full
 * frame and stops at the first successful read. When raw decoding fails on
 * real pixel data (faded/thin-dot or over-inked thermal receipts), falls back
 * to morphological dark dilation/erosion on a module-normalized crop.
 */
export async function scanFrames({
  frames,
  frameSize,
  decode,
  magnify,
  regionOptions,
}) {
  let magnified = false;
  let enhanced = false;
  let detection = null;
  let detectionDistance = Infinity;

  const rememberDetection = (candidate) => {
    if (candidate && candidate.distance < detectionDistance) {
      detection = {
        position: candidate.full,
        version: candidate.item.version ?? null,
      };
      detectionDistance = candidate.distance;
    }
  };

  for (let index = 0; index < frames.length; index += 1) {
    const frame = frames[index];
    const results = await decode(frame.image);
    const read = results.find((item) => item.text);
    if (read) {
      return { value: read.text, detection: null, magnified };
    }

    const nearest = nearestDetection(results, frame.x, frame.y, frameSize);
    rememberDetection(nearest);

    if (nearest && !magnified) {
      magnified = true;
      const region = magnificationRegion(
        nearest.item.position,
        nearest.item.version,
        { width: frame.image.width, height: frame.image.height },
        regionOptions,
      );
      const zoomed = await magnify(frame.image, region);
      const zoomedRead = (await decode(zoomed)).find((item) => item.text);
      if (zoomedRead) {
        return { value: zoomedRead.text, detection: null, magnified };
      }
      if (zoomed?.data) {
        const normalized = await normalizeForEnhance(
          frame.image,
          nearest.item.position,
          nearest.item.version,
          zoomed,
          region,
          magnify,
        );
        const enhancedValue = await decodeMorphVariants(normalized, decode);
        if (enhancedValue) {
          return { value: enhancedValue, detection: null, magnified };
        }
      }
      continue;
    }

    if (!nearest && !enhanced && index === 0 && frame.image?.data) {
      enhanced = true;
      const longest = Math.max(frame.image.width, frame.image.height);
      const detectScale =
        longest > ENHANCE_DETECT_MAX_SIDE
          ? ENHANCE_DETECT_MAX_SIDE / longest
          : 1;
      const detectImage =
        detectScale < 1
          ? await magnify(frame.image, {
              x: 0,
              y: 0,
              width: frame.image.width,
              height: frame.image.height,
              scale: detectScale,
            })
          : frame.image;

      const detectLuma = rgbaToLuma(detectImage);
      let enhancedNearest = null;
      for (const [radius, isMin] of [
        [1, true],
        [2, true],
        [1, false],
      ]) {
        const morphResults = await decode(
          morphLuma(
            detectLuma,
            detectImage.width,
            detectImage.height,
            radius,
            isMin,
          ),
        );
        const morphRead = morphResults.find((item) => item.text);
        if (morphRead) {
          return { value: morphRead.text, detection: null, magnified };
        }
        const scaled =
          detectScale < 1
            ? morphResults.map((item) =>
                item.position
                  ? {
                      ...item,
                      position: scalePosition(item.position, 1 / detectScale),
                    }
                  : item,
              )
            : morphResults;
        enhancedNearest = nearestDetection(scaled, frame.x, frame.y, frameSize);
        if (enhancedNearest) {
          break;
        }
      }

      if (enhancedNearest) {
        rememberDetection(enhancedNearest);
        if (!magnified) {
          magnified = true;
          const normalized = await normalizeForEnhance(
            frame.image,
            enhancedNearest.item.position,
            enhancedNearest.item.version,
            null,
            null,
            magnify,
          );
          const rawRead = (await decode(normalized)).find((item) => item.text);
          if (rawRead) {
            return { value: rawRead.text, detection: null, magnified };
          }
          const enhancedValue = await decodeMorphVariants(normalized, decode);
          if (enhancedValue) {
            return { value: enhancedValue, detection: null, magnified };
          }
        }
      }
    }
  }
  return { value: '', detection, magnified };
}

export function zoomCorridor(capabilities) {
  const zoom = capabilities?.zoom;
  if (
    !zoom ||
    typeof zoom.min !== 'number' ||
    typeof zoom.max !== 'number' ||
    zoom.max <= zoom.min
  ) {
    return null;
  }
  const step = zoom.step > 0 ? zoom.step : DEFAULT_ZOOM_STEP;
  const steps = (value) => (value - zoom.min) / step;
  const snap = (count) => roundZoom(zoom.min + count * step);
  const min = snap(Math.ceil(steps(Math.max(AUTOZOOM_MIN, zoom.min)) - 1e-9));
  const max = snap(Math.floor(steps(Math.min(AUTOZOOM_MAX, zoom.max)) + 1e-9));
  return min > max ? null : { min, max, step, base: zoom.min };
}

function roundZoom(value) {
  return Number(value.toFixed(4));
}

function fitZoom(corridor, value) {
  const bounded = Math.min(corridor.max, Math.max(corridor.min, value));
  const steps = Math.round((bounded - corridor.base) / corridor.step);
  const snapped = roundZoom(corridor.base + steps * corridor.step);
  return Math.min(corridor.max, Math.max(corridor.min, snapped));
}

export function measureQR(detection, frameSize) {
  const bounds = positionBounds(detection.position);
  const side = Math.max(bounds.maxX - bounds.minX, bounds.maxY - bounds.minY);
  const version = detection.version;
  return {
    pxPerModule: version ? side / (17 + 4 * version) : null,
    share: side / Math.min(frameSize.width, frameSize.height),
    center: {
      x: (bounds.minX + bounds.maxX) / 2,
      y: (bounds.minY + bounds.maxY) / 2,
    },
  };
}

export function createAutozoomState(capabilities) {
  const corridor = zoomCorridor(capabilities);
  return {
    corridor,
    zoom: corridor ? fitZoom(corridor, AUTOZOOM_START) : null,
    direction: null,
    streak: 0,
    changedAt: null,
  };
}

export function zoomLimit(state) {
  if (!state?.corridor) {
    return 'unavailable';
  }
  if (state.zoom >= state.corridor.max) {
    return 'max';
  }
  return state.zoom <= state.corridor.min ? 'min' : null;
}

function zoomDirection(measurement) {
  if (measurement.share > AUTOZOOM_MAX_SHARE) {
    return 'out';
  }
  const small =
    measurement.pxPerModule === null
      ? measurement.share < AUTOZOOM_MIN_SHARE
      : measurement.pxPerModule < AUTOZOOM_MIN_PX_PER_MODULE;
  return small ? 'in' : null;
}

export function autozoomStep(state, measurement, now) {
  if (!state.corridor) {
    return { state, zoom: null };
  }
  if (state.changedAt !== null && now - state.changedAt < AUTOZOOM_SETTLE_MS) {
    return { state, zoom: null };
  }
  const direction = measurement ? zoomDirection(measurement) : null;
  if (!direction) {
    return { state: { ...state, direction: null, streak: 0 }, zoom: null };
  }
  const streak = direction === state.direction ? state.streak + 1 : 1;
  const next = { ...state, direction, streak };
  const ready =
    streak >= AUTOZOOM_STREAK &&
    (state.changedAt === null || now - state.changedAt >= AUTOZOOM_COOLDOWN_MS);
  if (!ready) {
    return { state: next, zoom: null };
  }
  const factor = direction === 'in' ? AUTOZOOM_FACTOR : 1 / AUTOZOOM_FACTOR;
  const zoom = fitZoom(state.corridor, state.zoom * factor);
  if (zoom === state.zoom) {
    return { state: { ...next, streak: 0 }, zoom: null };
  }
  return {
    state: { ...next, zoom, streak: 0, changedAt: now },
    zoom,
  };
}

export function createScanHints(now) {
  return {
    startedAt: now,
    active: {},
    since: {},
    samples: [],
    relativeSharpness: 1,
    lastQrAt: now,
    wrongQrUntil: -Infinity,
    settleUntil: -Infinity,
    shown: { id: 'idle', since: -Infinity },
  };
}

function hintKey(id, observation) {
  if (id === 'dark') {
    const torch = observation.torch;
    return torch?.available && !torch.on ? 'darkTorch' : 'dark';
  }
  return id;
}

/**
 * Live hint reducer. `observation`:
 * `{brightness, sharpness, qr: {pxPerModule, share} | null,
 *   wrongQr: boolean, zoomStepped: boolean,
 *   zoom: {available, atMin, atMax}, torch: {available, on}}`
 * where `wrongQr` means a non-receipt QR was read in this very frame.
 * Returns `{state, hint: {id, key}}`.
 */
export function scanHints(state, observation, now) {
  const qr = observation.qr;
  const zoom = observation.zoom || { available: false };
  const settleUntil = observation.zoomStepped
    ? now + HINT_SETTLE_MS
    : state.settleUntil;
  const settling = now < settleUntil;
  const wrongQrUntil = observation.wrongQr
    ? now + HINT_WRONG_QR_MS
    : state.wrongQrUntil;

  let samples = state.samples;
  let relativeSharpness = state.relativeSharpness;
  if (!settling) {
    samples = [
      ...samples.filter((item) => now - item.at < HINT_SHARPNESS_WINDOW_MS),
      { at: now, value: observation.sharpness },
    ];
    const peak = Math.max(...samples.map((item) => item.value));
    relativeSharpness = peak > 0 ? observation.sharpness / peak : 1;
  }

  const was = state.active;
  let measured;
  if (settling) {
    measured = {};
    for (const id of HINT_MEASURED) {
      measured[id] = Boolean(was[id]);
    }
  } else {
    const small =
      qr &&
      (qr.pxPerModule != null
        ? qr.pxPerModule < HINT_MIN_PX_PER_MODULE
        : qr.share < HINT_MIN_SHARE);
    measured = {
      dark: was.dark
        ? observation.brightness <= HINT_DARK_EXIT
        : observation.brightness < HINT_DARK_ENTER,
      blurry: was.blurry
        ? relativeSharpness <= HINT_BLUR_EXIT
        : relativeSharpness < HINT_BLUR_ENTER,
      tooSmall: Boolean(small) && (!zoom.available || zoom.atMax === true),
      tooLarge:
        Boolean(qr) &&
        qr.share > HINT_MAX_SHARE &&
        (!zoom.available || zoom.atMin === true),
    };
  }

  const lastQrAt = qr || observation.wrongQr ? now : state.lastQrAt;
  const active = {
    wrongQr: now < wrongQrUntil,
    ...measured,
    found: Boolean(qr),
    notFound: !qr && now - lastQrAt >= HINT_NOT_FOUND_MS,
    idle: true,
  };
  const since = {};
  for (const id of HINT_PRIORITY) {
    since[id] = active[id] ? (state.since[id] ?? now) : null;
  }

  const warm = now - state.startedAt < HINT_WARMUP_MS;
  const candidate = HINT_PRIORITY.find(
    (id) =>
      active[id] &&
      (HINT_IMMEDIATE.has(id) || (!warm && now - since[id] >= HINT_HOLD_MS)),
  );

  let shown = state.shown;
  if (
    candidate !== shown.id &&
    (candidate === 'wrongQr' || now - shown.since >= HINT_MIN_DWELL_MS)
  ) {
    shown = { id: candidate, since: now };
  }

  return {
    state: {
      ...state,
      active,
      since,
      samples,
      relativeSharpness,
      lastQrAt,
      wrongQrUntil,
      settleUntil,
      shown,
    },
    hint: { id: shown.id, key: hintKey(shown.id, observation) },
  };
}

export function createPhotoButton(now) {
  return { openedAt: now, visible: false };
}

/**
 * Reducer for the "take photo" button, called on every scan tick. Once shown,
 * the button stays visible until the scan stops.
 */
export function photoButton(state, now) {
  const visible =
    state.visible || now - state.openedAt >= PHOTO_BUTTON_DELAY_MS;
  return { state: { ...state, visible }, visible };
}

/**
 * An invalid upload re-renders the form with 200 and no redirect, so only a
 * redirected successful response means the receipt was accepted.
 */
export function isPhotoUploadAccepted(response) {
  return Boolean(response.ok && response.redirected);
}

const METRICS_STEP = 4;

/**
 * Mean brightness (0-255) and variance of the Laplacian over RGBA pixel data,
 * sampled on a grid with a step of 4 pixels.
 */
export function frameMetrics({ data, width, height }) {
  const luma = (x, y) => {
    const offset = (y * width + x) * 4;
    return (
      0.299 * data[offset] + 0.587 * data[offset + 1] + 0.114 * data[offset + 2]
    );
  };
  let brightnessSum = 0;
  let brightnessCount = 0;
  let laplacianSum = 0;
  let laplacianSquares = 0;
  let laplacianCount = 0;
  for (let y = METRICS_STEP; y < height - METRICS_STEP; y += METRICS_STEP) {
    for (let x = METRICS_STEP; x < width - METRICS_STEP; x += METRICS_STEP) {
      const center = luma(x, y);
      brightnessSum += center;
      brightnessCount += 1;
      const laplacian =
        luma(x - METRICS_STEP, y) +
        luma(x + METRICS_STEP, y) +
        luma(x, y - METRICS_STEP) +
        luma(x, y + METRICS_STEP) -
        4 * center;
      laplacianSum += laplacian;
      laplacianSquares += laplacian * laplacian;
      laplacianCount += 1;
    }
  }
  if (!brightnessCount) {
    return { brightness: 0, sharpness: 0 };
  }
  const mean = laplacianSum / laplacianCount;
  return {
    brightness: brightnessSum / brightnessCount,
    sharpness: laplacianSquares / laplacianCount - mean * mean,
  };
}
