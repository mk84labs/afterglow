/* Signature hero: 20k desktop / 4k mobile GPU particles decaying from warm entry to grey afterglow. */
(() => {
  const hero = document.getElementById("hero");
  const canvas = document.getElementById("herocanvas");
  const num = document.getElementById("heronum");
  const label = document.getElementById("herolabel");
  const cta = document.getElementById("herocta");
  if (!hero || !canvas) return;

  const reduce = () =>
    Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  /* ---------------------------------------------------------------- copy */
  let statBig = "—";
  let statLabel = "trending Solana wallets turn unprofitable after a 30s copy delay";

  const renderStat = () => {
    if (num) num.textContent = statBig;
    if (label) label.textContent = statLabel;
  };

  const setHeadline = (negative, total, text) => {
    const bad = Number(negative);
    const all = Number(total);
    if (Number.isFinite(bad) && Number.isFinite(all)) {
      statBig = `${Math.round(bad)} of ${Math.round(all)}`;
    }
    if (text) statLabel = text;
    renderStat();
  };

  /* ------------------------------------------------------------- collapse */
  let collapsed = false;
  const collapse = () => {
    if (collapsed) return;
    collapsed = true;
    hero.classList.add("done");
    window.removeEventListener("scroll", onScroll);
  };
  const onScroll = () => {
    if (window.scrollY > 28) collapse();
  };
  window.addEventListener("scroll", onScroll, { passive: true });

  const reveal = () => {
    hero.classList.add("ready");
    renderStat();
  };

  if (cta) {
    cta.addEventListener("click", () => {
      collapse();
      const input = document.getElementById("q");
      const dash = document.getElementById("dash");
      if (dash) dash.scrollIntoView({ behavior: reduce() ? "auto" : "smooth", block: "start" });
      if (input) setTimeout(() => input.focus({ preventScroll: true }), reduce() ? 0 : 420);
    });
  }
  const form = document.getElementById("sf");
  if (form) form.addEventListener("submit", () => collapse());
  if (location.hash === "#scan" || /(?:\?|&)view=(?:scan|token)/.test(location.search)) {
    hero.classList.add("instant");
    collapse();
  }

  window.AfterglowHero = {
    collapse,
    setHeadline,
  };

  /* -------------------------------------------------------------- three */
  const setFallback = () => hero.classList.add("fallback");

  const start = async () => {
    if (reduce()) {
      // One static frame, no loop: keep the composition, drop the motion.
      setFallback();
      return;
    }
    let THREE;
    try {
      THREE = await import("/three.module.min.js");
    } catch (error) {
      setFallback();
      return;
    }

    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({
        canvas,
        antialias: false,
        alpha: false,
        powerPreference: "high-performance",
      });
    } catch (error) {
      setFallback();
      return;
    }

    const mobile = window.innerWidth < 820;
    const lowPower = (navigator.hardwareConcurrency || 8) <= 4;
    const count = mobile || lowPower ? 4000 : 20000;
    const trails = 3;
    const dpr = Math.min(window.devicePixelRatio || 1, mobile ? 1.5 : 1.75);

    renderer.setPixelRatio(dpr);
    renderer.setClearColor(0x07080a, 1);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 120);
    camera.position.set(0, 0, 13);

    const seeds = new Float32Array(count * trails);
    const speeds = new Float32Array(count * trails);
    const scatter = new Float32Array(count * trails);
    const depth = new Float32Array(count * trails);
    const trail = new Float32Array(count * trails);
    const position = new Float32Array(count * trails * 3);

    for (let i = 0; i < count; i += 1) {
      const seed = Math.random();
      const speed = 0.035 + Math.random() * 0.05;
      const y = (Math.random() * 2 - 1) * (0.75 + Math.random() * 0.25);
      const z = Math.random();
      for (let k = 0; k < trails; k += 1) {
        const index = i * trails + k;
        seeds[index] = seed;
        speeds[index] = speed;
        scatter[index] = y;
        depth[index] = z;
        trail[index] = k;
      }
    }

    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(position, 3));
    geometry.setAttribute("aSeed", new THREE.BufferAttribute(seeds, 1));
    geometry.setAttribute("aSpeed", new THREE.BufferAttribute(speeds, 1));
    geometry.setAttribute("aScatter", new THREE.BufferAttribute(scatter, 1));
    geometry.setAttribute("aDepth", new THREE.BufferAttribute(depth, 1));
    geometry.setAttribute("aTrail", new THREE.BufferAttribute(trail, 1));

    const uniforms = {
      uTime: { value: 0 },
      uWidth: { value: 20 },
      uHeight: { value: 10 },
      uSize: { value: 2.4 * dpr * (mobile ? 1.35 : 1) },
      uMouse: { value: new THREE.Vector2(0, 0) },
      uAmp: { value: 0 },
      uBoost: { value: mobile ? 1.5 : 1 },
    };

    const material = new THREE.ShaderMaterial({
      uniforms,
      transparent: true,
      depthWrite: false,
      depthTest: false,
      blending: THREE.AdditiveBlending,
      vertexShader: `
        attribute float aSeed;
        attribute float aSpeed;
        attribute float aScatter;
        attribute float aDepth;
        attribute float aTrail;

        uniform float uTime;
        uniform float uWidth;
        uniform float uHeight;
        uniform float uSize;
        uniform vec2 uMouse;
        uniform float uAmp;
        uniform float uBoost;

        varying vec3 vColor;
        varying float vAlpha;

        void main() {
          float u = fract(aSeed + uTime * aSpeed - aTrail * 0.0075);
          float x = (u - 0.5) * uWidth;

          /* the axis reads 0s at the left edge and 60s at the right;
             each particle dies at its own point in the cold tail */
          float tail = 0.80 + fract(aSeed * 173.31 + aDepth * 11.7) * 0.20;
          float life = 1.0 - smoothstep(tail - 0.09, tail, u);
          if (life <= 0.001) {
            gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
            gl_PointSize = 0.0;
            vAlpha = 0.0;
            vColor = vec3(0.0);
            return;
          }

          /* tight and hot at 0s, opening up into scattered ash by 60s */
          float spread = 0.03 + 0.55 * smoothstep(0.10, 0.95, u);
          float y = aScatter * spread * uHeight * 0.5;
          y += sin(uTime * 0.55 + aSeed * 41.0) * (0.22 + u * 1.5);

          vec2 p = vec2(x, y);
          vec2 d = p - uMouse;
          float dist = length(d + vec2(0.0001));
          float infl = exp(-dist * dist / 3.2) * uAmp;
          p += normalize(d + vec2(0.0001)) * infl * 0.85;
          p += vec2(-d.y, d.x) * infl * 0.004;

          float z = (aDepth - 0.5) * 7.0;
          vec4 mv = modelViewMatrix * vec4(p, z, 1.0);
          gl_Position = projectionMatrix * mv;

          gl_PointSize = uSize * (0.55 + aDepth * 1.1) * (1.0 + (1.0 - u) * 0.30)
            * (14.0 / max(-mv.z, 0.1)) * mix(1.0, 0.7, smoothstep(0.45, 1.0, u));

          /* 0s-10s: white-hot amber. 10s-30s: dimming ember. 30s-60s: cool blue-grey. */
          vec3 hot = vec3(1.00, 0.97, 0.92);
          vec3 amber = vec3(1.00, 0.74, 0.40);
          vec3 ember = vec3(0.72, 0.55, 0.44);
          vec3 steel = vec3(0.46, 0.53, 0.64);
          vec3 c = mix(hot, amber, smoothstep(0.02, 0.20, u));
          c = mix(c, ember, smoothstep(0.26, 0.44, u));
          c = mix(c, steel, smoothstep(0.48, 0.68, u));

          float heat = 1.0 - smoothstep(0.22, 0.94, u);
          c *= mix(0.55, 1.30, heat);

          float edge = smoothstep(0.0, 0.045, u) * (1.0 - smoothstep(0.92, 1.0, u));
          float glow = 1.0 + infl * 2.2;
          vAlpha = edge * (0.72 - 0.52 * smoothstep(0.25, 1.0, u)) * life
            * (1.0 - aTrail * 0.22) * glow * (0.45 + aDepth * 0.55) * uBoost;
          vColor = c;
        }
      `,
      fragmentShader: `
        varying vec3 vColor;
        varying float vAlpha;

        void main() {
          vec2 uv = gl_PointCoord - 0.5;
          float d = length(uv);
          if (d > 0.5) discard;
          float core = smoothstep(0.5, 0.0, d);
          float alpha = core * core * vAlpha;
          gl_FragColor = vec4(vColor * (0.55 + core * 0.9), alpha);
        }
      `,
    });

    const points = new THREE.Points(geometry, material);
    scene.add(points);

    const size = () => {
      const rect = hero.getBoundingClientRect();
      const width = Math.max(rect.width, 1);
      const height = Math.max(rect.height, 1);
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      const halfHeight = Math.tan((camera.fov * Math.PI) / 360) * camera.position.z;
      uniforms.uWidth.value = halfHeight * camera.aspect * 2;
      uniforms.uHeight.value = halfHeight * 2;
    };
    size();
    window.addEventListener("resize", size, { passive: true });

    let mouseX = 0;
    let mouseY = 0;
    let inside = false;
    window.addEventListener(
      "pointermove",
      (event) => {
        const rect = hero.getBoundingClientRect();
        const nx = ((event.clientX - rect.left) / Math.max(rect.width, 1)) * 2 - 1;
        const ny = 1 - ((event.clientY - rect.top) / Math.max(rect.height, 1)) * 2;
        mouseX = nx * (uniforms.uWidth.value / 2);
        mouseY = ny * (uniforms.uHeight.value / 2);
        inside =
          event.clientX >= rect.left &&
          event.clientX <= rect.right &&
          event.clientY >= rect.top &&
          event.clientY <= rect.bottom;
      },
      { passive: true }
    );
    document.documentElement.addEventListener("pointerleave", () => {
      inside = false;
    });

    let running = true;
    let frames = 0;
    let elapsed = 0;
    let degraded = false;
    const clock = new THREE.Clock();
    let time = 0;

    const frame = () => {
      const delta = Math.min(clock.getDelta(), 0.05);
      if (running) {
        time += delta;
        frames += 1;
        elapsed += delta;
        if (!degraded && frames >= 120) {
          degraded = true;
          if (frames / elapsed < 45) geometry.setDrawRange(0, Math.floor(count * trails * 0.5));
        }
        uniforms.uTime.value = time;
        uniforms.uAmp.value += ((inside ? 1 : 0) - uniforms.uAmp.value) * 0.06;
        uniforms.uMouse.value.x += (mouseX - uniforms.uMouse.value.x) * 0.12;
        uniforms.uMouse.value.y += (mouseY - uniforms.uMouse.value.y) * 0.12;
          camera.position.y = Math.cos(time * 0.08) * 0.45;
        camera.position.z = 13 + Math.sin(time * 0.06) * 0.35;
        camera.lookAt(0, 0, 0);
        renderer.render(scene, camera);
      }
      requestAnimationFrame(frame);
    };

    const setRunning = (next) => {
      running = next;
    };

    document.addEventListener("visibilitychange", () => setRunning(!document.hidden && !collapsed));
    const watcher = new ResizeObserver(() => {
      const rect = hero.getBoundingClientRect();
      setRunning(rect.height >= 4 && !document.hidden && !collapsed);
    });
    watcher.observe(hero);
    requestAnimationFrame(frame);
  };

  start();
  setTimeout(reveal, 90);
})();
