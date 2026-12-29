// The incident as a harbour. This file only draws: replay.js reads the recording
// and passes the state at the current time to update().
//
//   containers   the pods of the three Deployments
//   lights       checkout requests, which turn back where they really failed
//   lighthouse   the agent, which points its beam at whatever a tool call reads
//   crane        a person with their own account: the only thing that moves a container

import * as THREE from "./vendor/three/three.module.min.js";

const { Color, Mesh, Vector3, MathUtils } = THREE;
const { clamp, lerp, smoothstep } = MathUtils;

const QUAYS = {
  "checkout-traffic": new Vector3(-9.5, 0, 4.5),
  "checkout-service": new Vector3(0, 0, 0),
  postgres: new Vector3(9.5, 0, -4.5),
};
const SERVICE = QUAYS["checkout-service"];
const LANTERN = new Vector3(7, 8.35, -15);
const DECK = 0.75; // height of a quay above the water
const BOX = { x: 4.4, y: 1.8, z: 1.7 };
const BARGE_Z = 5.6;

const RED = new Color("#ff3b2f");
const GREEN = new Color("#2fe39a");
const AMBER = new Color("#ffb347");
const WHITE = new Color("#fff3da");
const CORE = new Color("#ffffff");

// The night follows the incident: dusk before it, night during it, dawn after it.
const SKIES = [
  { top: "#0a2a48", horizon: "#d98a5c", glow: "#ff9a57", sea: "#07202f", key: "#ffd2ac", light: 2.2, fill: 1.5, sun: [0.42, 0.015, -1], disc: 0, stars: 0.25 },
  { top: "#040a14", horizon: "#17324a", glow: "#5f86a8", sea: "#04101b", key: "#a9c8ea", light: 1.5, fill: 0.9, sun: [0.17, 0.02, -1], disc: 1, stars: 1 },
  { top: "#1c5a80", horizon: "#e9a878", glow: "#ffc98a", sea: "#104058", key: "#ffe0b8", light: 3, fill: 2, sun: [0.2, 0.014, -1], disc: 1, stars: 0 },
].map((sky) => ({
  ...sky,
  ...Object.fromEntries(["top", "horizon", "glow", "sea", "key"].map((name) => [name, new Color(sky[name])])),
  sun: new Vector3(...sky.sun).normalize(),
}));

const VIEWS = {
  intro: { from: new Vector3(-7, 10.5, 41), to: new Vector3(0, 4.2, -2) },
  replay: { from: new Vector3(-5, 13.5, 40), to: new Vector3(0, 3.6, -2) },
  decide: { from: new Vector3(-4, 11.5, 34), to: new Vector3(0, 3.4, 0) },
};

// ---- Shaders ----

const SEA_LIGHTS = 12;

const skyColor = `
    uniform vec3 top, horizon, glow, sun;
    uniform float disc;
    vec3 skyColor(vec3 way) {
      vec3 color = mix(horizon, top, 1.0 - exp(-max(way.y, 0.0) * 14.0));
      return color + glow * pow(max(dot(way, sun), 0.0), 40.0) * 0.3;
    }`;

const seaShader = {
  vertexShader: `
    varying vec3 vWorld;
    void main() {
      vWorld = (modelMatrix * vec4(position, 1.0)).xyz;
      gl_Position = projectionMatrix * viewMatrix * vec4(vWorld, 1.0);
    }`,
  fragmentShader: `
    ${skyColor}
    uniform float time;
    uniform vec3 sea;
    uniform vec3 lightAt[${SEA_LIGHTS}];
    uniform vec3 lightColor[${SEA_LIGHTS}];
    varying vec3 vWorld;

    float hash(vec2 p) {
      p = fract(p * vec2(123.34, 456.21));
      p += dot(p, p + 45.32);
      return fract(p.x * p.y);
    }
    // Slope of smooth noise.
    vec2 slope(vec2 p) {
      vec2 i = floor(p), f = fract(p);
      vec2 u = f * f * (3.0 - 2.0 * f), du = 6.0 * f * (1.0 - f);
      float a = hash(i), b = hash(i + vec2(1, 0)), c = hash(i + vec2(0, 1)), d = hash(i + vec2(1, 1));
      return du * (vec2(b - a, c - a) + (a - b - c + d) * u.yx);
    }
    void main() {
      vec3 toEye = cameraPosition - vWorld;
      float far = length(toEye);
      vec3 view = toEye / far;
      vec2 p = vWorld.xz;
      vec2 waves = slope(p * 0.55 + time * vec2(0.16, 0.22)) * 0.10
                 + slope(p * vec2(1.3, 1.9) - time * vec2(0.3, -0.24)) * 0.11
                 + slope(p * vec2(3.1, 4.3) + time * vec2(-0.5, 0.6)) * 0.07;
      waves /= 1.0 + far * 0.012;
      vec3 normal = normalize(vec3(-waves.x, 1.0, -waves.y));

      vec3 bounced = reflect(-view, normal);
      float mirror = 0.04 + 0.96 * pow(1.0 - max(dot(normal, view), 0.0), 4.0);
      vec3 color = mix(sea, skyColor(bounced), mirror);
      color += glow * pow(max(dot(bounced, sun), 0.0), 260.0) * 1.6 * disc;

      for (int i = 0; i < ${SEA_LIGHTS}; i++) {
        vec3 toLight = lightAt[i] - vWorld;
        float d = length(toLight);
        float shine = pow(max(dot(bounced, toLight / d), 0.0), 150.0);
        color += lightColor[i] * (shine * 1.5 / (1.0 + d * 0.12) + 0.035 / (0.4 + d * d));
      }
      color = mix(color, skyColor(vec3(-view.x, 0.0, -view.z)), smoothstep(60.0, 260.0, far));
      gl_FragColor = vec4(color, 1.0);
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }`,
};

const skyShader = {
  vertexShader: `
    varying vec3 vWay;
    void main() {
      vWay = position;
      gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    }`,
  fragmentShader: `
    ${skyColor}
    varying vec3 vWay;
    void main() {
      vec3 way = normalize(vWay);
      float near = max(dot(way, sun), 0.0);
      vec3 color = skyColor(way) + glow * pow(near, 260.0) * 0.4 * disc;
      color = mix(color, glow * 1.4 + 0.9, smoothstep(0.99972, 0.99977, near) * disc);
      gl_FragColor = vec4(color, 1.0);
      #include <tonemapping_fragment>
      #include <colorspace_fragment>
    }`,
};

const beamShader = {
  vertexShader: `
    varying float vAlong;
    varying vec3 vNormalView, vView;
    void main() {
      vAlong = position.z;
      vec4 at = modelViewMatrix * vec4(position, 1.0);
      vNormalView = normalMatrix * normal;
      vView = -at.xyz;
      gl_Position = projectionMatrix * at;
    }`,
  fragmentShader: `
    uniform vec3 color;
    uniform float power;
    varying float vAlong;
    varying vec3 vNormalView, vView;
    void main() {
      float soft = pow(abs(dot(normalize(vNormalView), normalize(vView))), 3.0);
      float fade = mix(1.0, 0.16, smoothstep(0.0, 1.0, vAlong)) * smoothstep(1.0, 0.86, vAlong);
      gl_FragColor = vec4(color * soft * fade * power, 1.0);
      #include <colorspace_fragment>
    }`,
};

// ---- Parts ----

const paint = (color, options) => new THREE.MeshStandardMaterial({ color, roughness: 0.85, flatShading: true, ...options });

function block(parent, material, [x, y, z], [px, py, pz]) {
  const mesh = new Mesh(new THREE.BoxGeometry(x, y, z), material);
  mesh.position.set(px, py, pz);
  mesh.castShadow = mesh.receiveShadow = true;
  parent.add(mesh);
  return mesh;
}

/** Corrugated walls: the outline seen from above, pulled upwards. */
function corrugated({ x, y, z }) {
  const outline = [];
  const wall = (length, place) => {
    const ribs = Math.round(length / 0.26);
    for (let rib = 0; rib < ribs; rib++) {
      for (const [part, depth] of [[0, 0], [0.3, 0], [0.5, 0.07], [0.8, 0.07]]) {
        outline.push(place(-length / 2 + ((rib + part) / ribs) * length, depth));
      }
    }
  };
  wall(x, (at, depth) => new THREE.Vector2(at, -z / 2 + depth));
  wall(z, (at, depth) => new THREE.Vector2(x / 2 - depth, at));
  wall(x, (at, depth) => new THREE.Vector2(-at, z / 2 - depth));
  wall(z, (at, depth) => new THREE.Vector2(-x / 2 + depth, -at));
  return new THREE.ExtrudeGeometry(new THREE.Shape(outline), { depth: y, bevelEnabled: false }).rotateX(-Math.PI / 2);
}
const wallGeometry = corrugated({ x: BOX.x - 0.1, y: BOX.y - 0.1, z: BOX.z - 0.06 });

function lettering(name, detail) {
  const canvas = document.createElement("canvas");
  canvas.width = 1024;
  canvas.height = 400;
  const pen = canvas.getContext("2d");
  pen.fillStyle = "rgba(255, 250, 240, 0.92)";
  pen.font = '700 104px "Archivo", sans-serif';
  pen.fillText(name, 60, 190, 900);
  pen.font = '500 76px "Archivo", sans-serif';
  pen.fillText(detail, 60, 300);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 8;
  return texture;
}

function container(color, name, detail) {
  const group = new THREE.Group();
  const frame = paint(new Color(color).multiplyScalar(0.72));
  const walls = new Mesh(wallGeometry, paint(color));
  walls.position.y = 0.05;
  walls.castShadow = walls.receiveShadow = true;
  group.add(walls);
  for (const x of [-1, 1]) {
    for (const z of [-1, 1]) block(group, frame, [0.13, BOX.y, 0.13], [x * (BOX.x / 2 - 0.05), BOX.y / 2, z * (BOX.z / 2 - 0.05)]);
  }
  for (const y of [0.06, BOX.y - 0.06]) {
    for (const z of [-1, 1]) block(group, frame, [BOX.x, 0.13, 0.11], [0, y, z * (BOX.z / 2 - 0.04)]);
    for (const x of [-1, 1]) block(group, frame, [0.11, 0.13, BOX.z], [x * (BOX.x / 2 - 0.04), y, 0]);
  }
  const text = new Mesh(
    new THREE.PlaneGeometry(BOX.x * 0.92, BOX.x * 0.92 * (400 / 1024)),
    new THREE.MeshBasicMaterial({ map: lettering(name, detail), transparent: true, opacity: 0.85, polygonOffset: true, polygonOffsetFactor: -2 }),
  );
  text.position.set(0, BOX.y / 2, BOX.z / 2 + 0.005);
  group.add(text);
  return group;
}

const haloTexture = (() => {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const pen = canvas.getContext("2d");
  const gradient = pen.createRadialGradient(64, 64, 0, 64, 64, 64);
  gradient.addColorStop(0, "rgba(255,255,255,1)");
  gradient.addColorStop(0.12, "rgba(255,255,255,0.55)");
  gradient.addColorStop(0.4, "rgba(255,255,255,0.12)");
  gradient.addColorStop(1, "rgba(255,255,255,0)");
  pen.fillStyle = gradient;
  pen.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(canvas);
})();

/** A lamp: a small bright ball with a halo. */
function lamp(size, halo) {
  const group = new THREE.Group();
  const ball = new Mesh(new THREE.SphereGeometry(size, 12, 8), new THREE.MeshBasicMaterial());
  const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: haloTexture, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true }));
  glow.scale.setScalar(halo);
  group.add(ball, glow);
  group.shine = (color, power = 1) => {
    ball.material.color.copy(color).lerp(CORE, 0.55 * Math.min(power, 1)).multiplyScalar(0.2 + power * 1.6);
    glow.material.color.copy(color).multiplyScalar(power);
  };
  return group;
}

function quay(scene, at, size) {
  const group = new THREE.Group();
  group.position.copy(at);
  const concrete = paint("#8d989c");
  block(group, concrete, [size.x, 0.42, size.z], [0, DECK - 0.21, 0]);
  block(group, paint("#5d686d"), [size.x - 0.5, 0.5, size.z - 0.5], [0, 0.18, 0]);
  for (const x of [-1, 1]) {
    for (const z of [-1, 1]) {
      const post = new Mesh(new THREE.CylinderGeometry(0.13, 0.16, 0.4, 8), paint("#2c363b"));
      post.position.set(x * (size.x / 2 - 0.35), DECK + 0.2, z * (size.z / 2 - 0.35));
      post.castShadow = true;
      group.add(post);
    }
  }
  const mast = block(group, paint("#39454b"), [0.09, 4.2, 0.09], [size.x / 2 - 0.45, DECK + 2.1, -size.z / 2 + 0.45]);
  const light = lamp(0.17, 3.2);
  light.position.set(mast.position.x, DECK + 4.3, mast.position.z);
  group.add(light);
  const spill = new THREE.PointLight("#ffffff", 0, 14, 1.6);
  spill.position.copy(light.position).add(new Vector3(-0.6, -0.2, 0.8));
  group.add(spill);
  scene.add(group);
  return { group, light, spill, lampAt: light.position.clone().add(at) };
}

function lighthouse(scene) {
  const group = new THREE.Group();
  group.position.set(LANTERN.x, 0, LANTERN.z);
  const rock = paint("#3c474b");
  for (const [x, z, size, y] of [[0, 0, 2.7, 0.45], [2, 0.8, 1.6, 0.2], [-2.1, 0.5, 1.8, 0.2], [0.7, 1.9, 1.4, 0.1]]) {
    const stone = new Mesh(new THREE.DodecahedronGeometry(size), rock);
    stone.scale.y = 0.5;
    stone.rotation.set(0.2 * x, x + z, 0);
    stone.position.set(x, y, z);
    stone.castShadow = stone.receiveShadow = true;
    group.add(stone);
  }
  const tower = (bottom, top, height, y, material) => {
    const mesh = new Mesh(new THREE.CylinderGeometry(top, bottom, height, 28), material);
    mesh.position.y = y + height / 2;
    mesh.castShadow = mesh.receiveShadow = true;
    group.add(mesh);
  };
  const white = paint("#e9e4d8", { flatShading: false });
  const red = paint("#a8322a", { flatShading: false });
  const dark = paint("#22303a", { flatShading: false });
  tower(1.2, 1.08, 2, 1.5, white);
  tower(1.08, 0.96, 2, 3.5, red);
  tower(0.96, 0.84, 2.1, 5.5, white);
  tower(1.2, 1.2, 0.16, 7.6, dark);
  tower(0.72, 0.1, 0.75, 8.9, dark);
  const glass = new Mesh(new THREE.CylinderGeometry(0.55, 0.55, 1.15, 16), new THREE.MeshBasicMaterial());
  glass.position.y = 8.33;
  group.add(glass);
  const light = lamp(0.3, 9);
  light.position.y = LANTERN.y;
  group.add(light);
  scene.add(group);
  return { light, glass };
}

/** A crane that reaches from the barge to the service quay. */
function crane(scene) {
  const group = new THREE.Group();
  const steel = paint("#d8a13a");
  const dark = paint("#39454b");
  const height = 7.4;
  const [near, back] = [2.3, -2.1];
  for (const x of [-3.1, 3.1]) {
    for (const z of [near, back]) block(group, steel, [0.26, height - DECK, 0.26], [x, (height + DECK) / 2, z]);
    block(group, steel, [0.2, 0.2, near - back], [x, 3.6, (near + back) / 2]);
    block(group, steel, [0.26, 0.34, BARGE_Z + 1.6 - back + 0.6], [x * 0.42, height, (BARGE_Z + 1.6 + back - 0.6) / 2]);
  }
  for (const z of [near, back]) block(group, steel, [6.46, 0.3, 0.3], [0, height - 0.3, z]);
  const trolley = block(group, dark, [3, 0.36, 1], [0, height + 0.3, 0]);
  const spreader = block(group, dark, [BOX.x * 0.9, 0.14, BOX.z * 0.8], [0, 0, 0]);
  const cables = [-1, 1].map((x) => block(group, dark, [0.05, 1, 0.05], [x * 1.2, 0, 0]));
  const light = lamp(0.15, 2.6);
  light.position.set(0, height + 0.75, near);
  group.add(light);
  scene.add(group);

  const barge = new THREE.Group();
  block(barge, paint("#3b4a52"), [6.4, 0.6, 2.7], [0, 0.18, 0]);
  block(barge, paint("#52636c"), [6.1, 0.12, 2.4], [0, 0.52, 0]);
  barge.position.z = BARGE_Z;
  scene.add(barge);

  /** Hang the hook over z, with its underside at y. */
  const place = (z, y) => {
    trolley.position.z = z;
    spreader.position.set(0, y + 0.07, z);
    for (const cable of cables) {
      cable.scale.y = height - y;
      cable.position.set(cable.position.x, (height + y) / 2, z);
    }
  };
  return { light, barge, place };
}

// ---- The scene ----

/**
 * @param {HTMLElement} stage  holds the canvas and the labels
 * @param {HTMLCanvasElement} canvas
 * @param {Record<string, HTMLElement>} labels  by Deployment, plus "agent" and "you"
 */
export async function createScene(stage, canvas, labels) {
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: "high-performance" });
  renderer.shadowMap.enabled = true;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.15;
  // The lettering on the containers is drawn once, so its font must be ready.
  await Promise.allSettled([document.fonts.load('700 104px "Archivo"'), document.fonts.load('500 76px "Archivo"')]);

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog("#000000", 60, 260);
  const camera = new THREE.PerspectiveCamera(30, 1, 1, 400);

  // Water, sky and light
  const shared = { top: { value: new Color() }, horizon: { value: new Color() }, glow: { value: new Color() }, sun: { value: new Vector3() }, disc: { value: 0 } };
  const seaUniforms = {
    ...shared,
    time: { value: 0 },
    sea: { value: new Color() },
    lightAt: { value: Array.from({ length: SEA_LIGHTS }, () => new Vector3(0, -50, 0)) },
    lightColor: { value: Array.from({ length: SEA_LIGHTS }, () => new Color(0, 0, 0)) },
  };
  const sea = new Mesh(new THREE.CircleGeometry(340, 48).rotateX(-Math.PI / 2), new THREE.ShaderMaterial({ ...seaShader, uniforms: seaUniforms }));
  const sky = new Mesh(new THREE.SphereGeometry(300, 32, 24), new THREE.ShaderMaterial({ ...skyShader, uniforms: shared, side: THREE.BackSide, depthWrite: false }));
  scene.add(sea, sky);

  const starPoints = [];
  for (let index = 0; index < 420; index++) {
    const around = Math.random() * 2 * Math.PI;
    const up = 0.05 + 0.6 * Math.random();
    const flat = Math.sqrt(1 - up * up);
    starPoints.push(Math.cos(around) * flat * 280, up * 280, Math.sin(around) * flat * 280);
  }
  const stars = new THREE.Points(
    new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(starPoints, 3)),
    new THREE.PointsMaterial({ color: "#dfeaf5", size: 1.6, sizeAttenuation: false, transparent: true, fog: false, depthWrite: false }),
  );
  scene.add(stars);

  const key = new THREE.DirectionalLight("#ffffff", 1);
  key.castShadow = true;
  key.shadow.mapSize.set(1024, 1024);
  Object.assign(key.shadow.camera, { left: -18, right: 18, top: 18, bottom: -18, near: 1, far: 90 });
  key.shadow.radius = 5;
  key.shadow.bias = -0.002;
  const fill = new THREE.HemisphereLight("#9cc4dc", "#22333c", 1);
  scene.add(key, key.target, fill);

  // Two ridges on the far shore
  for (const [far, height, turn] of [[-190, 9, 0.4], [-150, 5, 2.6]]) {
    const ridge = new THREE.Shape().moveTo(-260, -2);
    for (let x = -260; x <= 260; x += 6) {
      const rise = Math.sin(x * 0.021 + turn) + 0.5 * Math.sin(x * 0.053 + turn * 3) + 0.22 * Math.sin(x * 0.17 + turn);
      ridge.lineTo(x, Math.max(-1, rise * height * 0.55));
    }
    const shore = new Mesh(new THREE.ShapeGeometry(ridge.lineTo(260, -2)), new THREE.MeshBasicMaterial({ color: "#14303d" }));
    shore.position.z = far;
    scene.add(shore);
  }

  // Quays and pods
  const quays = {
    "checkout-traffic": quay(scene, QUAYS["checkout-traffic"], { x: 6.2, z: 3.8 }),
    "checkout-service": quay(scene, SERVICE, { x: 8.2, z: 5.6 }),
    postgres: quay(scene, QUAYS.postgres, { x: 6.2, z: 4.4 }),
  };
  const onDeck = (name, box, z = 0) => {
    box.position.set(-0.35, DECK, z);
    quays[name].group.add(box);
  };
  onDeck("checkout-traffic", container("#75838a", "checkout-traffic", "sends orders"));
  onDeck("postgres", container("#3f6f94", "postgres", "stores orders"), 0.9);
  for (const x of [-1.7, 0, 1.7]) {
    const tank = new Mesh(new THREE.CylinderGeometry(0.72, 0.72, 2.6, 20), paint("#c9d2d4", { flatShading: false }));
    tank.position.set(x - 0.35, DECK + 1.3, -0.95);
    tank.castShadow = tank.receiveShadow = true;
    quays.postgres.group.add(tank);
  }
  const tower = lighthouse(scene);
  const gantry = crane(scene);
  let versions = []; // [the version that works, the harmful one]

  // The beam
  const beamGeometry = new THREE.CylinderGeometry(2.3, 0.28, 1, 40, 1, true).rotateX(Math.PI / 2).translate(0, 0, 0.5);
  const beam = new Mesh(beamGeometry, new THREE.ShaderMaterial({
    ...beamShader,
    uniforms: { color: { value: WHITE }, power: { value: 0 } },
    blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, side: THREE.DoubleSide,
  }));
  beam.position.copy(LANTERN);
  const spot = new THREE.SpotLight(WHITE, 0, 0, 0.17, 0.7, 0);
  spot.position.copy(LANTERN);
  scene.add(beam, spot, spot.target);

  // Requests
  const curve = (from, to, bend) => new THREE.QuadraticBezierCurve3(from, from.clone().lerp(to, 0.5).add(new Vector3(0, 0, bend)), to);
  const toService = curve(new Vector3(-6.2, 0.12, 4.6), new Vector3(-4.3, 0.12, 0.9), 0.5);
  const toDatabase = curve(new Vector3(4.3, 0.12, -0.9), new Vector3(6.2, 0.12, -4.2), -0.5);
  const hull = new THREE.ConeGeometry(0.17, 0.62, 5).rotateX(Math.PI / 2).scale(1, 0.55, 1);
  const boats = Array.from({ length: 7 }, (_, index) => {
    const group = new THREE.Group();
    const light = lamp(0.1, 1.9);
    light.position.y = 0.32;
    group.add(new Mesh(hull, paint("#c9d2d4")), light);
    group.visible = false;
    scene.add(group);
    return { group, light, leg: "wait", progress: -index * 0.86, color: WHITE };
  });

  let state = null;

  /** One step of a request: out to the service, on to the database, and back. */
  function sail(boat, seconds) {
    boat.progress += seconds / 1.5;
    const next = (leg, color = boat.color) => Object.assign(boat, { leg, color, progress: 0 });
    if (boat.leg === "wait" && boat.progress >= 0) next("toService", WHITE);
    else if (boat.leg === "toService" && boat.progress >= 1) {
      if (state.failing === "service") next("fromService", RED);
      else next("toDatabase");
    } else if (boat.leg === "toDatabase") {
      // The service gave up before the database answered.
      if (state.failing === "database" && boat.progress >= 0.55) Object.assign(boat, { leg: "fromDatabase", color: RED, progress: 1 - boat.progress });
      else if (boat.progress >= 1) next("fromDatabase", GREEN);
    } else if (boat.leg === "fromDatabase" && boat.progress >= 1) next("fromService");
    else if (boat.leg === "fromService" && boat.progress >= 1) next("toService", WHITE);

    boat.group.visible = boat.leg !== "wait";
    if (!boat.group.visible) return;
    const path = boat.leg.endsWith("Service") ? toService : toDatabase;
    const back = boat.leg.startsWith("from");
    const along = clamp(back ? 1 - boat.progress : boat.progress, 0, 1);
    path.getPoint(along, boat.group.position);
    const way = path.getTangent(along).multiplyScalar(back ? -1 : 1);
    boat.group.rotation.y = Math.atan2(way.x, way.z);
    boat.light.shine(boat.color, 1);
  }

  // Everything below eases towards the state, so that jumps on the timeline stay calm.
  const eye = { from: VIEWS.intro.from.clone(), to: VIEWS.intro.to.clone(), shift: 0 };
  const aim = SERVICE.clone();
  const goal = new Vector3();
  const pointer = { x: 0, y: 0 };
  let beamPower = 0, time = 0, shaking = 0, restarts = 0;

  function drawSky(mood) {
    const [a, b] = mood < 1 ? [SKIES[0], SKIES[1]] : [SKIES[1], SKIES[2]];
    const part = mood < 1 ? mood : mood - 1;
    shared.horizon.value.lerpColors(a.horizon, b.horizon, part);
    shared.glow.value.lerpColors(a.glow, b.glow, part);
    shared.sun.value.lerpVectors(a.sun, b.sun, part).normalize();
    shared.disc.value = lerp(a.disc, b.disc, part);
    shared.top.value.lerpColors(a.top, b.top, part);
    seaUniforms.sea.value.lerpColors(a.sea, b.sea, part);
    scene.fog.color.copy(shared.horizon.value);
    key.color.lerpColors(a.key, b.key, part);
    key.intensity = lerp(a.light, b.light, part);
    // From behind the camera's left shoulder: the sun itself would leave every front dark.
    key.position.set(-14, 20, 18);
    fill.intensity = lerp(a.fill, b.fill, part);
    stars.material.opacity = lerp(a.stars, b.stars, part);
  }

  /** load: 0 on the barge, 1 on top of the working version. */
  function drawCrane(load) {
    const [, harmful] = versions;
    const hooked = load > 0.12 && load < 0.88;
    const carried = clamp((load - 0.12) / 0.76, 0, 1);
    const [low, high, top] = [0.58, DECK + BOX.y, 4.9];
    const up = smoothstep(carried, 0, 0.32);
    const down = smoothstep(carried, 0.68, 1);
    const z = lerp(BARGE_Z, 0, smoothstep(carried, 0.25, 0.75));
    const y = down > 0 ? lerp(top, high, down) : lerp(low, top, up);
    harmful.position.set(0, y, z);
    const rest = 5.6;
    const hook = hooked ? y + BOX.y
      : load <= 0.12 ? lerp(rest, low + BOX.y, load / 0.12)
      : lerp(high + BOX.y, rest, (load - 0.88) / 0.12);
    gantry.place(z, Math.max(hook, y + BOX.y));
  }

  function step(seconds) {
    time += seconds;
    const ease = (rate) => (still ? 1 : 1 - Math.exp(-rate * seconds));

    drawSky(state.mood);
    drawCrane(state.load);

    // Lamps show readiness, the same as "kubectl get pods".
    const lights = [];
    for (const [name, { light, spill, lampAt }] of Object.entries(quays)) {
      const pod = state.pods[name];
      const color = pod.tone === "good" ? GREEN : pod.tone === "fail" ? RED : AMBER;
      const power = pod.tone === "fail" && !still ? 0.75 + 0.35 * Math.sin(time * 5) : 0.9;
      light.shine(color, power);
      spill.color.copy(color).lerp(WHITE, 0.6);
      spill.intensity = 14 * power;
      lights.push([lampAt, color, power * 1.3]);
    }

    const service = state.pods["checkout-service"];
    if (service.restarts > restarts && !still) shaking = 1;
    restarts = service.restarts;
    shaking = Math.max(0, shaking - seconds * 1.5);
    if (versions[1]) versions[1].rotation.z = Math.sin(time * 46) * 0.022 * shaking;

    // The agent
    const lit = state.agent !== "off";
    beamPower += ((lit ? 1 : 0) - beamPower) * ease(3);
    if (state.target) goal.copy(QUAYS[state.target]).setY(DECK + (state.target === "checkout-service" ? 2.4 : 1.3));
    else {
      // A call about the whole namespace looks at everything in it.
      const sweep = Math.sin(time * 1.1);
      goal.copy(SERVICE).lerp(sweep < 0 ? QUAYS["checkout-traffic"] : QUAYS.postgres, Math.abs(sweep)).setY(DECK + 1.4);
    }
    aim.lerp(goal, ease(3.4));
    beam.lookAt(aim);
    beam.scale.z = LANTERN.distanceTo(aim) * 1.12;
    beam.material.uniforms.power.value = beamPower * 0.5;
    spot.target.position.copy(aim);
    spot.intensity = beamPower * 3.4;
    tower.light.shine(WHITE, beamPower);
    tower.glass.material.color.copy(WHITE).multiplyScalar(0.06 + beamPower);
    lights.push([LANTERN, WHITE, beamPower * 2]);

    // The person
    const asked = state.waiting ? (still ? 1 : 0.65 + 0.35 * Math.sin(time * 4)) : state.load > 0 && state.load < 1 ? 1 : 0.12;
    gantry.light.shine(AMBER, asked);
    gantry.barge.position.y = Math.sin(time * 0.9) * 0.03;

    for (const boat of boats) {
      sail(boat, still ? 0 : seconds);
      boat.group.position.y += Math.sin(time * 2 + boat.group.position.x * 2) * 0.03;
      if (boat.group.visible) lights.push([boat.group.position, boat.color, 0.7]);
    }

    seaUniforms.time.value = time;
    seaUniforms.lightAt.value.forEach((at, index) => {
      const [from, color, power] = lights[index] || [null, WHITE, 0];
      if (from) at.copy(from);
      if (from && at.y < 0.5) at.y = 0.45;
      seaUniforms.lightColor.value[index].copy(color).multiplyScalar(power);
    });

    // Camera
    const view = VIEWS[state.view];
    const width = stage.clientWidth;
    const wide = width >= 900;
    // A narrow stage needs more distance to show all three quays.
    const back = clamp(1.25 / camera.aspect, 1, 2.3);
    goal.subVectors(view.from, view.to).multiplyScalar(back).add(view.to);
    eye.from.lerp(goal, ease(1.5));
    eye.to.lerp(view.to, ease(1.5));
    eye.shift += ((wide ? state.shift : 0) - eye.shift) * ease(1.5);
    camera.position.copy(eye.from);
    if (!still) camera.position.add(goal.set(pointer.x * 1.1, -pointer.y * 0.5, 0));
    camera.lookAt(eye.to);
    camera.setViewOffset(canvas.clientWidth, canvas.clientHeight, -eye.shift * canvas.clientWidth, 0, canvas.clientWidth, canvas.clientHeight);

    renderer.render(scene, camera);
    drawLabels();
  }

  const anchors = {
    "checkout-traffic": QUAYS["checkout-traffic"].clone().add(new Vector3(0, 0, 2.4)),
    "checkout-service": SERVICE.clone().add(new Vector3(0, 0, 7.2)),
    postgres: QUAYS.postgres.clone().add(new Vector3(0.4, 0, 2.9)),
    agent: LANTERN.clone().add(new Vector3(0, 2, 0)),
    you: new Vector3(-2.6, 9.4, 2.3),
  };
  const spotOnScreen = new Vector3();
  function drawLabels() {
    for (const [name, at] of Object.entries(anchors)) {
      spotOnScreen.copy(at).project(camera);
      const x = (spotOnScreen.x * 0.5 + 0.5) * canvas.clientWidth;
      let y = (-spotOnScreen.y * 0.5 + 0.5) * canvas.clientHeight;
      // On a phone, keep the longest label clear of its neighbours.
      if (name === "checkout-service" && stage.clientWidth < 640) y += 22;
      labels[name].style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, 0)`;
    }
  }

  // ---- Running ----

  let sharpness = 2, slowFrames = 0;
  function resize() {
    const { clientWidth: width, clientHeight: height } = canvas;
    if (!width || !height) return;
    renderer.setPixelRatio(Math.min(devicePixelRatio, sharpness));
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    if (still && state) step(0);
  }
  new ResizeObserver(resize).observe(canvas);
  resize();

  let onScreen = true, last = 0, running = false;
  function frame(at) {
    running = onScreen && !document.hidden;
    if (!running) return;
    const seconds = (at - last) / 1000;
    last = at;
    // Draw fewer pixels on a slow machine.
    slowFrames = Math.max(0, slowFrames + (seconds > 0.03 ? 1 : -1));
    if (slowFrames > 25 && sharpness > 0.6) {
      sharpness = Math.min(devicePixelRatio, sharpness) * 0.75;
      slowFrames = 0;
      resize();
    }
    step(Math.min(seconds, 0.05));
    requestAnimationFrame(frame);
  }
  function wake() {
    if (running || still || !state) return;
    running = true;
    last = performance.now();
    requestAnimationFrame(frame);
  }
  new IntersectionObserver(([entry]) => { onScreen = entry.isIntersecting; wake(); }).observe(canvas);
  document.addEventListener("visibilitychange", wake);
  stage.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse") return;
    pointer.x = event.clientX / innerWidth - 0.5;
    pointer.y = event.clientY / innerHeight - 0.5;
  });

  return {
    /** Paint the two versions of the service. Call it once per recording. */
    setVersions(working, harmful) {
      for (const version of versions) version.removeFromParent();
      versions = [container("#2d7f82", "checkout-service", `revision ${working}`), container("#b5532f", "checkout-service", `revision ${harmful}`)];
      versions[0].position.set(0, DECK, 0);
      scene.add(...versions);
    },
    update(next) {
      const first = !state;
      const changed = first || state.failing !== next.failing;
      state = next;
      // Without motion, show the requests where they would be.
      if (changed && (first || still)) for (let index = 0; index < 60; index++) for (const boat of boats) sail(boat, 0.15);
      if (still) step(0);
      else wake();
    },
  };
}
