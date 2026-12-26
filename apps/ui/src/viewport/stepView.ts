import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";

export interface Surface {
  kind: string;
  area: number;
  radius?: number;
  major?: number;
  cone?: number;
  end: number;
  owner?: number;
}

export interface StepData {
  vertices: number[];
  indices: number[];
  faces: Surface[];
  relation?: { kind: "gap" | "contact" | "overlap"; value: number; points?: Point3[] };
}

export type Point3 = [number, number, number];

export function mountStep(canvas: HTMLCanvasElement, data: StepData, pick: (id: number, point: Point3) => void) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 10000);
  camera.up.set(0, 0, 1);
  const controls = new OrbitControls(camera, canvas);
  const geometry = new THREE.BufferGeometry();
  const bounds = new THREE.Box3();
  const v = new THREE.Vector3();
  for (let i = 0; i < data.vertices.length; i += 3) bounds.expandByPoint(v.fromArray(data.vertices, i));
  const centre = bounds.getCenter(new THREE.Vector3());
  const radius = bounds.getSize(v).length() / 2;
  const positions = new Float32Array(data.indices.length * 3);
  data.indices.forEach((index, i) => v.fromArray(data.vertices, index * 3).sub(centre).toArray(positions, i * 3));
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.computeVertexNormals();
  const colors = new THREE.BufferAttribute(new Float32Array(positions.length), 3);
  geometry.setAttribute("color", colors);
  const material = new THREE.MeshStandardMaterial({ vertexColors: true, side: THREE.DoubleSide, roughness: 0.65 });
  const mesh = new THREE.Mesh(geometry, material);
  scene.add(mesh, new THREE.HemisphereLight(0xffffff, 0xb6c4df, 1.65), camera);
  const light = new THREE.DirectionalLight(0xffffff, 2.2);
  light.position.set(3, 5, 6);
  camera.add(light);
  camera.near = radius / 1000;
  camera.far = radius * 100;
  controls.minDistance = radius * 0.04;
  controls.maxDistance = radius * 40;
  const line = new THREE.Line(new THREE.BufferGeometry(),
    new THREE.LineBasicMaterial({ color: 0xfff89e, depthTest: false }));
  line.renderOrder = 2;
  line.visible = false;
  scene.add(line);
  const draw = () => renderer.render(scene, camera);
  const reset = () => {
    controls.target.set(0, 0, 0);
    camera.position.set(1, -1.5, 1).setLength(radius * 3.8 / Math.min(1, camera.aspect));
    controls.update();
    draw();
  };
  const resize = () => {
    const w = Math.max(1, canvas.clientWidth), h = Math.max(1, canvas.clientHeight);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    draw();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  controls.addEventListener("change", draw);
  let hover = -1;
  let selected: number[] = [];
  let group = new Set<number>();
  function paint(id: number) {
    if (id < 0) return;
    const start = id ? data.faces[id - 1].end : 0;
    const color = new THREE.Color(selected[0] === id || group.has(id) ? 0x47baff : selected[1] === id ? 0xffac42
      : hover === id ? 0x78efdc : data.faces[id].owner ? 0xb9a892 : 0x99acbf);
    for (let i = start * 3; i < data.faces[id].end * 3; i++) colors.setXYZ(i, color.r, color.g, color.b);
    colors.needsUpdate = true;
  }
  data.faces.forEach((_, i) => paint(i));
  resize();
  reset();
  const ray = new THREE.Raycaster();
  const point = new THREE.Vector3();
  function hit(e: PointerEvent) {
    const rect = canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2((e.clientX - rect.left) * 2 / rect.width - 1,
      1 - (e.clientY - rect.top) * 2 / rect.height), camera);
    const contact = ray.intersectObject(mesh, false)[0];
    const tri = contact?.faceIndex;
    if (tri == null) return -1;
    point.copy(contact.point).add(centre);
    // Границы диапазонов треугольников возрастают в порядке граней.
    let low = 0, high = data.faces.length;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (tri < data.faces[mid].end) high = mid;
      else low = mid + 1;
    }
    return low === data.faces.length ? -1 : low;
  }
  function highlight(id: number) {
    if (hover === id) return;
    const previous = hover;
    hover = id;
    paint(previous);
    paint(id);
    draw();
  }
  let down: PointerEvent | undefined;
  canvas.onpointermove = (e) => highlight(e.buttons ? -1 : hit(e));
  canvas.onpointerleave = () => highlight(-1);
  canvas.onpointerdown = (e) => { down = e.button === 0 && e.isPrimary ? e : undefined; };
  canvas.onpointerup = (e) => {
    if (down && down.pointerId === e.pointerId && Math.hypot(e.clientX - down.clientX, e.clientY - down.clientY) < 4) {
      const id = hit(e);
      if (id >= 0) pick(id, point.toArray());
    }
    down = undefined;
  };
  return {
    reset,
    update(ids: number[], points?: Point3[], faces: number[] = []) {
      const old = [...selected, ...group];
      group = new Set(faces);
      selected = ids;
      [...old, ...ids, ...faces].forEach(paint);
      line.visible = !!points;
      if (points) {
        line.geometry.setFromPoints(points.map((p) => new THREE.Vector3(...p).sub(centre)));
        line.geometry.computeBoundingSphere();
      }
      draw();
    },
    dispose() {
      observer.disconnect();
      canvas.onpointerdown = canvas.onpointerup = canvas.onpointermove = canvas.onpointerleave = null;
      controls.dispose();
      geometry.dispose();
      material.dispose();
      line.geometry.dispose();
      line.material.dispose();
      renderer.dispose();
    },
  };
}
