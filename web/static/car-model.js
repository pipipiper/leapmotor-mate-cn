(() => {
  const hero = document.querySelector('#hero-card[data-car-model]');
  if (!hero) return;
  const controls = hero.querySelector('[data-model-controls]');
  const status = hero.querySelector('[data-model-status]');
  const viewport = hero.querySelector('[data-model-viewport]');
  const preview = viewport.querySelector('[data-model-preview]');
  const previewStorage = 'mate-car-model-preview';
  const button2D = controls.querySelector('[data-model-mode="2d"]');
  const button3D = controls.querySelector('[data-model-mode="3d"]');
  const expandButton = controls.querySelector('[data-model-expand]');
  const collapseButton = viewport.querySelector('[data-model-collapse]');
  const appearance = controls.querySelector('[data-model-appearance]');
  const form = appearance.querySelector('form');
  const fields = form.querySelector('fieldset');
  const variantSelect = form.elements.variant;
  const paintSelect = form.elements.paint;
  const backgroundSelect = form.elements.background;
  const original = { variant: '', paint: '', background: 'transparent' };
  let vehicleId;
  let frame;
  let load;
  let variants = new Map();
  let backgrounds = ['transparent'];
  let backgroundLabels = {};
  let applied = original;
  let previewKey;
  let wants3D = false;

  function collapseModel(restoreFocus = false) {
    if (!viewport.matches(':modal')) return;
    viewport.close();
    viewport.setAttribute('role', 'presentation');
    viewport.setAttribute('open', '');
    if (restoreFocus) expandButton.focus({ preventScroll: true });
  }

  function preference(suffix, value) {
    if (!vehicleId) return;
    const key = 'mate-car-model-' + vehicleId + suffix;
    try {
      if (value !== undefined) localStorage.setItem(key, value);
      return localStorage.getItem(key);
    } catch {
      // The switch still works in browsers that disable local storage.
    }
  }

  function savedAppearance() {
    try {
      return JSON.parse(preference('-appearance') || 'null') || original;
    } catch {
      return original;
    }
  }

  function appearanceKey(selection) {
    return JSON.stringify([previewKey, selection.variant || '', selection.paint || '',
      selection.background || 'transparent']);
  }

  function hidePreview() {
    hero.classList.remove('model-preview');
    preview.hidden = true;
    preview.removeAttribute('src');
  }

  function selectMode(is3D) {
    button2D.setAttribute('aria-pressed', String(!is3D));
    button3D.setAttribute('aria-pressed', String(is3D));
  }

  function restorePreview(selection) {
    if (!previewKey) return;
    try {
      const saved = JSON.parse(sessionStorage.getItem(previewStorage) || 'null');
      if (saved?.key !== appearanceKey(selection)) return;
      preview.src = saved.image;
      preview.hidden = false;
      hero.classList.add('model-preview');
      if (saved.catalog) {
        variants = new Map(saved.catalog.variants);
        backgrounds = saved.catalog.backgrounds;
        backgroundLabels = saved.catalog.labels;
        updateAppearance(selection);
      }
    } catch {
      // Tab storage may be unavailable.
    }
  }

  function rememberPreview(image) {
    if (!previewKey || typeof image !== 'string' || image.length > 450000
      || !/^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(image)) return;
    try {
      const catalog = { variants: [...variants], backgrounds, labels: backgroundLabels };
      sessionStorage.setItem(previewStorage, JSON.stringify({ key: appearanceKey(applied), image, catalog }));
    } catch {
      // Tab storage may be unavailable.
    }
  }

  function updatePaint(value) {
    const paints = variants.get(variantSelect.value)?.paints || [];
    paintSelect.closest('label').hidden = !paints.length;
    paintSelect.replaceChildren(new Option(paintSelect.dataset.default, ''),
      ...paints.map(paint => new Option(paint.label, paint.id)));
    if (paints.some(paint => String(paint.id) === value)) paintSelect.value = value;
  }

  function updateAppearance(selection) {
    variantSelect.closest('label').hidden = variants.size <= 1 && !variants.get('')?.label;
    variantSelect.replaceChildren(...Array.from(variants.values(), variant => {
      const label = variant.id ? variant.label :
        [variant.label, variantSelect.dataset.default].filter(Boolean).join(' · ');
      return new Option(label, variant.id);
    }));
    variantSelect.value = selection.variant;
    updatePaint(selection.paint);
    backgroundSelect.closest('label').hidden = backgrounds.length <= 1;
    backgroundSelect.replaceChildren(...backgrounds.map(background =>
      new Option(backgroundSelect.dataset[background] || backgroundLabels[background] || background, background)));
    backgroundSelect.value = selection.background;
    form.hidden = false;
    appearance.hidden = !wants3D || (variants.size <= 1 && !variants.get('')?.paints.length
      && backgrounds.length <= 1);
  }

  function finishLoading() {
    if (!load) return;
    load.controller.abort();
    clearTimeout(load.timeout);
    load.frame?.remove();
    load = null;
    fields.disabled = false;
  }

  function show2D(message = '') {
    wants3D = false;
    collapseModel();
    expandButton.hidden = true;
    hidePreview();
    if (frame) {
      frame.setAttribute('aria-hidden', 'true');
      frame.tabIndex = -1;
    }
    appearance.open = false;
    appearance.hidden = true;
    hero.classList.remove('model-ready');
    selectMode(false);
    status.textContent = message;
  }

  function showFrame() {
    hidePreview();
    expandButton.hidden = false;
    hero.classList.add('model-ready');
    frame.removeAttribute('aria-hidden');
    frame.removeAttribute('tabindex');
    selectMode(true);
    status.textContent = '';
    updateAppearance(applied);
  }

  function fail() {
    finishLoading();
    if (!wants3D) return;
    if (frame) {
      status.textContent = status.dataset.appearanceFailed;
    } else {
      preference('', '2d');
      show2D(status.dataset.failed);
    }
  }

  async function show3D(selection) {
    if (!vehicleId || load) return;
    const request = { controller: new AbortController(), timeout: setTimeout(fail, 90000) };
    load = request;
    fields.disabled = true;
    status.textContent = preview.hidden ? status.dataset.loading : '';
    try {
      const response = await fetch('api/car-model/' + vehicleId, {
        method: 'POST', signal: request.controller.signal,
      });
      if (!response.ok) throw new Error('Car model unavailable');
      const { ticket, variants: choices, backgrounds: availableBackgrounds, backgroundLabels: labels } = await response.json();
      if (load !== request) return;
      if (!/^[A-Za-z0-9_-]{32}$/.test(ticket)) throw new Error('Invalid package ticket');
      request.variants = new Map(choices.map(choice => [choice.id, choice]));
      request.backgrounds = availableBackgrounds;
      request.backgroundLabels = labels || {};
      const variant = request.variants.has(selection.variant) ? selection.variant : '';
      const paint = request.variants.get(variant)?.paints.some(paint => String(paint.id) === selection.paint)
        ? selection.paint : '';
      const background = availableBackgrounds.includes(selection.background) ? selection.background : 'transparent';
      request.selection = { variant, paint, background };
      if (wants3D && !frame && form.hidden) {
        variants = request.variants;
        backgrounds = request.backgrounds;
        backgroundLabels = request.backgroundLabels;
        updateAppearance(request.selection);
      }
      const params = new URLSearchParams({ origin: location.origin });
      if (variant) params.set('variant', variant);
      if (paint) params.set('paint', paint);
      if (background !== 'transparent') params.set('background', background);
      const viewer = document.createElement('iframe');
      viewer.setAttribute('sandbox', 'allow-scripts');
      viewer.setAttribute('aria-hidden', 'true');
      viewer.tabIndex = -1;
      viewer.title = status.dataset.viewerTitle;
      viewer.src = 'api/car-model-assets/' + ticket + '/index.html?' + params;
      request.frame = viewer;
      viewport.append(viewer);
    } catch {
      if (load === request) fail();
    }
  }

  function enter3D() {
    if (!vehicleId) return;
    wants3D = true;
    preference('', '3d');
    selectMode(true);
    if (frame) {
      showFrame();
      return;
    }
    const selection = savedAppearance();
    appearance.hidden = false;
    form.hidden = true;
    restorePreview(selection);
    if (load) status.textContent = preview.hidden ? status.dataset.loading : '';
    else show3D(selection);
  }

  function syncVehicle() {
    const stage = hero.querySelector('[data-model-vehicle]');
    const current = stage?.dataset.modelVehicle;
    const key = stage?.dataset.modelPreviewKey;
    if (current === vehicleId && key === previewKey) return;
    vehicleId = current;
    previewKey = key;
    finishLoading();
    frame?.remove();
    frame = null;
    show2D();
    controls.hidden = !vehicleId;
    if (preference('') === '3d') enter3D();
  }

  button2D.addEventListener('click', () => {
    preference('', '2d');
    show2D();
  });
  preview.addEventListener('error', () => {
    hidePreview();
    if (load && !frame && wants3D) {
      status.textContent = status.dataset.loading;
    }
  });
  button3D.addEventListener('click', () => {
    if (!wants3D) enter3D();
  });
  expandButton.addEventListener('click', () => {
    if (!frame || !wants3D || viewport.matches(':modal')) return;
    viewport.close();
    viewport.removeAttribute('role');
    viewport.showModal();
  });
  collapseButton.addEventListener('click', () => collapseModel(true));
  viewport.addEventListener('cancel', event => {
    event.preventDefault();
    collapseModel(true);
  });
  variantSelect.addEventListener('change', () => updatePaint(paintSelect.value));
  form.addEventListener('submit', event => {
    event.preventDefault();
    show3D({ variant: variantSelect.value, paint: paintSelect.value, background: backgroundSelect.value });
  });
  form.addEventListener('reset', event => {
    event.preventDefault();
    show3D(original);
  });
  window.addEventListener('message', event => {
    if (event.origin !== 'null' || !event.source) return;
    const state = event.data?.mateCarModel;
    if (state === 'escape' && event.source === frame?.contentWindow) {
      collapseModel(true);
      return;
    }
    if (state === 'preview' && event.source === frame?.contentWindow) {
      rememberPreview(event.data.image);
      return;
    }
    if (state === 'failed' && !load && event.source === frame?.contentWindow) {
      frame.remove();
      frame = null;
      if (wants3D) fail();
    }
    const pending = load?.frame;
    if (!pending || event.source !== pending.contentWindow) return;
    if (state === 'failed') return fail();
    if (state !== 'ready') return;
    const { selection } = load;
    variants = load.variants;
    backgrounds = load.backgrounds;
    backgroundLabels = load.backgroundLabels;
    load.frame = null;
    finishLoading();
    frame?.remove();
    frame = pending;
    frame.dataset.modelReady = '';
    applied = selection;
    preference('-appearance', JSON.stringify(selection));
    if (wants3D) showFrame();
  });
  document.addEventListener('htmx:afterSwap', event => {
    if (event.detail.target?.id === 'hero-body') syncVehicle();
  });
  syncVehicle();
})();
