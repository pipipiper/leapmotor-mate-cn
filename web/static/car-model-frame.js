(() => {
  const send = state => window.parent.postMessage({ mateCarModel: state }, '*');
  const preparedScenes = new WeakSet();
  const params = new URLSearchParams(location.search);
  const useGeometryCache = params.get('geometry') === '1';
  const chargeModes = new Set(['off', 'plugged', 'charging']);
  let chargeState = chargeModes.has(params.get('charge')) ? params.get('charge') : 'off';
  const chargerStates = new WeakMap();
  const waitingChargers = new WeakSet();
  let framed = false;
  let previewSent = false;

  function applyCharge() {
    const { car, viewer } = window;
    const charger = car?.__charger__;
    if (!charger?.charge || !charger?.uncharge) return;
    if (!charger.chargeAnim) {
      // The cable and body load independently. Keep the renderer's placement callback.
      if (!waitingChargers.has(charger)) {
        waitingChargers.add(charger);
        const onloaded = charger.onloaded;
        charger.onloaded = function (...args) {
          onloaded?.apply(this, args);
          applyCharge();
        };
      }
      return;
    }
    const uniforms = charger.lineMaterial?.uniforms;
    const color = uniforms?.additiveColor?.value;
    if (!color?.clone || !color.copy || !uniforms.charging) return;
    if (!chargerStates.has(charger)) {
      chargerStates.set(charger, { mode: 'off', glow: color.clone(), speed: uniforms.charging.value });
    }
    const state = chargerStates.get(charger);
    if (state.mode === chargeState) return;
    const connected = chargeState !== 'off';
    const active = chargeState === 'charging';
    // Use the official cable geometry without its camera transition, so orbit remains available.
    if (connected && state.mode === 'off') charger.charge(true);
    if (!connected) charger.uncharge(true);
    color.copy(state.glow);
    if (!active) color.multiplyScalar(0);
    uniforms.charging.value = active ? state.speed : 0;
    viewer?.setFPS?.(30, active ? Infinity : 1000, 'mateCharging');
    state.mode = chargeState;
  }

  window.addEventListener('message', event => {
    const mode = event.data?.mateCarModelCharge;
    if (event.source !== window.parent || event.origin !== params.get('origin') || !chargeModes.has(mode)) return;
    chargeState = mode;
    applyCharge();
  });

  function frameCar(centerCamera) {
    const { viewer, car, THREE } = window;
    const { camera, controls, viewportSetter } = viewer || {};
    if (!car || !THREE || !camera?.isPerspectiveCamera || !controls?.target) return false;
    // The renderer's FBX node excludes accessory meshes such as the charging cable.
    const bounds = new THREE.Box3().setFromObject(car.__carNode__?.model || car);
    if (bounds.isEmpty()) return false;

    if (centerCamera) {
      if (viewer.getTargetPixelRatio) {
        const targetPixelRatio = viewer.getTargetPixelRatio.bind(viewer);
        viewer.getTargetPixelRatio = () => {
          const nativeRatio = targetPixelRatio();
          // Bound GPU work as the view grows while keeping the package's transition quality policy.
          const pixelBudget = Math.sqrt(2_500_000 / Math.max(1, window.innerWidth * window.innerHeight));
          return Math.min(Math.max(1.5, nativeRatio * 1.25), 3, pixelBudget);
        };
      }
      if (viewportSetter) {
        const setViewport = viewportSetter.setViewport.bind(viewportSetter);
        viewportSetter.setViewport = () => {
          // The package reserves part of the viewport for the native app's controls.
          viewportSetter.__animflag__ = false;
          viewportSetter.offsetVerticalRate = 0;
          viewportSetter.offsetVertical = 0;
          viewportSetter.__cur_offset__ = 0;
          setViewport();
        };
      }
      // Keep the original viewing angle and orbit around the body instead of the ground.
      const center = bounds.getCenter(new THREE.Vector3());
      center.y += (bounds.max.y - bounds.min.y) * 0.13;
      camera.position.add(center.clone().sub(controls.target));
      controls.target.copy(center);
      car.__viewAnimSet__?.clear();
      controls.update();
    }
    window.rect?.(true);
    viewportSetter?.setViewport();
    camera.updateMatrixWorld();

    // Fit all eight corners so narrow cards can still show the full model.
    const corner = new THREE.Vector3();
    let horizontal = 0;
    let vertical = 0;
    for (const x of [bounds.min.x, bounds.max.x]) {
      for (const y of [bounds.min.y, bounds.max.y]) {
        for (const z of [bounds.min.z, bounds.max.z]) {
          corner.set(x, y, z).project(camera);
          horizontal = Math.max(horizontal, Math.abs(corner.x));
          vertical = Math.max(vertical, Math.abs(corner.y));
        }
      }
    }
    // Leave room when the user rotates past the initial angle.
    const radius = bounds.getSize(new THREE.Vector3()).length() / 2;
    const distance = camera.position.distanceTo(controls.target);
    if (distance > radius) {
      const sphereWidth = camera.projectionMatrix.elements[0] * radius / Math.sqrt(distance ** 2 - radius ** 2);
      horizontal = Math.max(horizontal, sphereWidth);
    }
    const scale = Math.min(0.84 / horizontal, 0.74 / vertical);
    if (!Number.isFinite(scale) || scale <= 0) return false;
    camera.zoom = Math.min(3, camera.zoom * scale);
    camera.updateProjectionMatrix();
    if (centerCamera) controls.saveState?.();
    return true;
  }

  function applyBackground() {
    const { scene, renderer, frameState } = window.viewer || {};
    if (!scene || !renderer) return;
    const sky = frameState?.skyBox;
    const background = window.mateCarModelBackground;
    if (window.mateCarModelTheme && frameState?.bg2D) {
      if (sky) sky.visible = false;
      frameState.bg2D.visible = true;
      return;
    }
    if ((background === 'daytime' || background === 'night') && sky?.setDayOrNightImmediately) {
      sky.visible = true;
      if (frameState.bg2D) frameState.bg2D.visible = false;
      if (!preparedScenes.has(scene)) {
        sky.setDayOrNightImmediately(background === 'night' ? 1 : 0);
        preparedScenes.add(scene);
      }
      return;
    }
    if (!preparedScenes.has(scene)) {
      preparedScenes.add(scene);
      // Keep reflections from the original environment after removing the backdrop.
      const PMREM = window.THREE?.PMREMGenerator;
      if (!scene.environment && PMREM) {
        let generator;
        try {
          generator = new PMREM(renderer);
          scene.environment = generator.fromScene(scene, 0, 0.1, 1000).texture;
        } catch {
          // The model still renders with its existing lights.
        } finally {
          generator?.dispose();
        }
      }
    }
    // The car is a group. The renderer puts its scenery meshes directly in the scene.
    for (const child of scene.children) {
      if (child.isMesh && child !== window.car) child.visible = false;
    }
    scene.background = null;
    renderer.setClearColor(0x000000, 0);
  }

  function sendPreview() {
    const { scene, renderer, camera } = window.viewer || {};
    const source = renderer?.domElement;
    if (previewSent || chargeState !== 'off' || !source?.width || !source.height || !camera) return;
    try {
      // Drawing immediately after a render works with preserveDrawingBuffer disabled.
      renderer.render(scene, camera);
      const scale = Math.min(1, 440 / Math.max(source.width, source.height));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(source.width * scale));
      canvas.height = Math.max(1, Math.round(source.height * scale));
      const context = canvas.getContext('2d');
      context.drawImage(source, 0, 0, canvas.width, canvas.height);
      const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
      if (!pixels.some((value, index) => index % 4 === 3 && value > 128)) return;
      const image = canvas.toDataURL('image/png');
      window.parent.postMessage({ mateCarModel: 'preview', image }, '*');
      previewSent = true;
    } catch {
      // A preview is optional. The live renderer remains available.
    }
  }

  window.IOSWebview = true;
  window.prompt = (name, detail) => {
    if (name === 'onFirstFrame' || name === 'onFullCarLoaded') {
      applyCharge();
      applyBackground();
      if (!framed) framed = frameCar(true);
      // An expanded settings panel can push the iframe below the fold, pausing its animation frames.
      send('ready');
      requestAnimationFrame(() => {
        applyBackground();
        sendPreview();
      });
    }
    if (name === 'printLog' && String(detail).includes('车模型加载链路异常终止:')) send('failed');
    return null;
  };
  window.addEventListener('webglcontextlost', () => send('failed'), true);
  window.addEventListener('keydown', event => {
    if (event.key === 'Escape') send('escape');
  });
  window.addEventListener('resize', () => {
    if (framed && window.innerWidth && window.innerHeight) requestAnimationFrame(() => frameCar(false));
  });

  function cachedGeometry(url) {
    if (!useGeometryCache) return null;
    const directory = new URL('./', location.href).href;
    const absolute = new URL(url, directory).href;
    if (!absolute.startsWith(directory)) return null;
    const path = absolute.slice(directory.length);
    if (!/^[\w-]+\/[\w-]+_(starter|full)_car\.fbx$/.test(path)) return null;
    return new Promise(resolve => {
      const channel = new MessageChannel();
      const finish = blob => {
        clearTimeout(timeout);
        channel.port1.close();
        resolve(blob instanceof Blob ? blob : null);
      };
      const timeout = setTimeout(() => finish(null), 20000);
      channel.port1.onmessage = event => finish(event.data);
      window.parent.postMessage({ mateCarModel: 'geometry', path }, '*', [channel.port2]);
    });
  }

  async function prepareWorker() {
    if (!window.mateCarModelHasWorker) return;
    const workerUrl = new URL('./FBX.worker.js', location.href).href;
    const response = await fetch(workerUrl);
    if (!response.ok) throw new Error('FBX worker unavailable');
    const script = await response.blob();
    // The sandbox has an opaque origin, so Worker cannot load an HTTP URL directly.
    // A blob created inside the frame has the same origin as the frame.
    const workerBlob = URL.createObjectURL(script);
    const NativeWorker = window.Worker;
    window.Worker = class extends NativeWorker {
      constructor(url, options) {
        const isFbxWorker = new URL(url, location.href).href === workerUrl;
        super(isFbxWorker ? workerBlob : url, options);
        if (isFbxWorker) {
          const post = this.postMessage.bind(this);
          // Leapmotor sends a relative FBX URL. Resolve it before the worker sees it.
          this.postMessage = async url => {
            const blob = await cachedGeometry(url);
            // The worker shares the frame's opaque origin and can read its blob URLs.
            const asset = blob ? URL.createObjectURL(blob) : new URL(url, location.href).href;
            if (blob) this.addEventListener('message', () => URL.revokeObjectURL(asset), { once: true });
            post(asset);
          };
        }
      }
    };
  }

  async function prepareTheme(config) {
    if (!window.mateCarModelTheme) return;
    const response = await fetch(window.mateCarModelTheme);
    if (!response.ok) throw new Error('Car theme background unavailable');
    config.theme = URL.createObjectURL(await response.blob());
  }

  async function start(deadline) {
    if (typeof window.newInit !== 'function') {
      if (performance.now() < deadline) setTimeout(() => start(deadline), 50);
      else send('failed');
      return;
    }
    try {
      // The renderer expects JSON strings. Its asset filenames use inland=0 for China.
      const config = { ...window.mateCarModelConfig };
      await Promise.all([prepareWorker(), prepareTheme(config)]);
      const fetchAsset = window.fetch.bind(window);
      window.fetch = async (input, options) => {
        if ((options?.method || input?.method || 'GET') === 'GET') {
          const blob = await cachedGeometry(input?.url || input);
          if (blob) return new Response(blob, { headers: { 'Content-Length': blob.size } });
        }
        return fetchAsset(input, options);
      };
      await window.newInit(JSON.stringify(config), JSON.stringify({
        width: window.innerWidth, height: window.innerHeight, energy: 0, inland: 0,
      }));
    } catch {
      send('failed');
    }
  }

  window.addEventListener('DOMContentLoaded', () => {
    // Chrome paints an opaque backdrop when the iframe and its embedder use different schemes.
    document.documentElement.style.colorScheme = 'dark';
    document.documentElement.style.overflow = 'hidden';
    document.documentElement.style.background = 'transparent';
    document.body.style.margin = '0';
    document.body.style.overflow = 'hidden';
    document.body.style.background = 'transparent';
    start(performance.now() + 10000);
  });
})();
