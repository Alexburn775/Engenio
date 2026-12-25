import * as THREE from "three";

// Только простые непрозрачные GLB деталей Engenio. Исходные объекты остаются
// в дереве для выбора лучом, штангенциркуля, сечений и переноса деталей.
type Part = THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial>;
type Member = { root: THREE.Object3D; mesh: Part; offset: THREE.Matrix4; individual?: boolean };
type Batch = { draw: THREE.InstancedMesh; members: Member[] };

function candidate(root: THREE.Object3D): Part | null {
  if (root.children.length !== 1) return null;
  const mesh = root.children[0] as Part;
  if (!mesh.isMesh || mesh instanceof THREE.InstancedMesh || mesh.type !== "Mesh" || mesh.children.length || mesh.morphTargetInfluences) return null;
  const g = mesh.geometry, m = mesh.material;
  const p = g.getAttribute("position");
  if (!p || p.itemSize !== 3 || !(p instanceof THREE.BufferAttribute) ||
      !(p.array instanceof Float32Array) || p.normalized || !p.count ||
      !g.index || g.groups.length || Object.keys(g.attributes).length !== 1 ||
      g.drawRange.start || g.drawRange.count !== Infinity) return null;
  if (m.type !== "MeshStandardMaterial" || !m.flatShading || m.transparent ||
      m.opacity !== 1 || m.vertexColors || m.wireframe || m.alphaTest ||
      Object.values(m).some((v) => v?.isTexture)) return null;
  return mesh;
}

// Быстрый фильтр. Совпадение ключей никогда не заменяет проверку всех данных.
function keyOf(mesh: Part): string {
  const m = mesh.material, g = mesh.geometry, idx = g.index!;
  const p = g.getAttribute("position");
  const parts = [p.count, idx.count, m.color.r, m.color.g, m.color.b,
    m.metalness, m.roughness, m.side, m.depthTest, m.depthWrite, m.emissiveIntensity, mesh.castShadow, mesh.receiveShadow, mesh.renderOrder];
  for (let i = 1; i < 9; i++) {
    const j = Math.floor(p.count * i / 9);
    parts.push(Math.round(Math.hypot(p.getX(j) - p.getX(0), p.getY(j) - p.getY(0),
      p.getZ(j) - p.getZ(0))), idx.getX(Math.floor(idx.count * i / 9)));
  }
  return parts.join("|");
}

// Для GLB с запечённым поворотом выбираем устойчивый базис по трём
// соответствующим вершинам. Проверяем всю сетку, включая индексы.
// Отражение, масштабирование и вырожденный базис не допускаются.
function rotation(a: Part, b: Part): THREE.Matrix4 | null {
  const x = a.geometry.getAttribute("position"), y = b.geometry.getAttribute("position");
  const point = (p: typeof x, i: number) => new THREE.Vector3().fromBufferAttribute(p, i);
  const origin = point(x, 0), v = new THREE.Vector3(), cross = new THREE.Vector3();
  let j = 0, k = 0, span = 0, height = 0;
  for (let i = 1; i < x.count; i++) {
    const d = v.fromBufferAttribute(x, i).distanceToSquared(origin);
    if (d > span) { span = d; j = i; }
  }
  const axis = point(x, j).sub(origin).normalize();
  for (let i = 1; i < x.count; i++) {
    const d = cross.crossVectors(axis, v.fromBufferAttribute(x, i).sub(origin)).lengthSq();
    if (d > height) { height = d; k = i; }
  }
  if (!span || height < span * 1e-12) return null;
  function basis(p: typeof x) {
    const o = point(p, 0), u = point(p, j).sub(o).normalize();
    const w = u.clone().cross(point(p, k).sub(o)).normalize();
    return new THREE.Matrix4().makeBasis(u, w.clone().cross(u), w).setPosition(o);
  }
  const matrix = basis(y).multiply(basis(x).invert());
  const e = matrix.elements;
  if (Math.abs(matrix.determinant() - 1) > 1e-8 ||
      Math.max(Math.abs(1 - e[0]), Math.abs(1 - e[5]), Math.abs(1 - e[10])) < 1e-10) return null;
  for (let i = 0; i < 16; i++) e[i] = Math.fround(e[i]);
  // Допуск только для отрисовки. Измерения и выбор используют исходные GLB.
  const eps = Math.min(1e-5, Math.sqrt(span) * 2e-7);
  for (let i = 0; i < x.count; i++) {
    v.fromBufferAttribute(x, i).applyMatrix4(matrix);
    if (!(Math.abs(v.x - y.getX(i)) <= eps && Math.abs(v.y - y.getY(i)) <= eps &&
          Math.abs(v.z - y.getZ(i)) <= eps)) return null;
  }
  return matrix;
}

function placement(a: Part, b: Part): THREE.Matrix4 | null {
  const x = a.geometry, y = b.geometry;
  const ia = x.index!.array, ib = y.index!.array;
  for (let i = 0; i < ia.length; i++) if (ia[i] !== ib[i]) return null;
  const pa = x.getAttribute("position").array, pb = y.getAttribute("position").array;
  // Координаты GLB и матрицы экземпляров хранятся как Float32. Принимаем
  // сдвиг, только если он воспроизводит каждую координату второго GLB.
  const dx = Math.fround(pb[0] - pa[0]), dy = Math.fround(pb[1] - pa[1]);
  const dz = Math.fround(pb[2] - pa[2]);
  for (let i = 0; i < pa.length; i += 3) {
    if (Math.fround(pa[i] + dx) !== pb[i] || Math.fround(pa[i + 1] + dy) !== pb[i + 1] ||
        Math.fround(pa[i + 2] + dz) !== pb[i + 2]) return rotation(a, b);
  }
  return new THREE.Matrix4().makeTranslation(dx, dy, dz);
}

export class PartInstances {
  private batches: Batch[] = [];
  private hidden: Part[] = [];
  private matrix = new THREE.Matrix4();
  private group = new THREE.Group();

  rebuild(parts: THREE.Group): void {
    this.clear();
    const groups = new Map<string, Member[][]>();
    for (const root of parts.children) {
      const mesh = candidate(root);
      if (!mesh) continue;
      const key = keyOf(mesh);
      const candidates = groups.get(key) ?? [];
      let added = false;
      for (const members of candidates) {
        const offset = placement(members[0].mesh, mesh);
        if (!offset) continue;
        members.push({ root, mesh, offset });
        added = true;
        break;
      }
      // Одинаковая выборка возможна у разных тел. Ограничиваем число полных
      // сравнений, чтобы набор похожих деталей не приводил к квадратичной работе.
      if (!added && candidates.length < 8) {
        candidates.push([{ root, mesh, offset: new THREE.Matrix4() }]);
        groups.set(key, candidates);
      }
    }
    for (const members of Array.from(groups.values()).flat()) {
      if (members.length < 2) continue;
      const first = members[0].mesh;
      // Пока остальные GLB грузились, часть сеток уже могла попасть на GPU.
      // dispose освобождает буферы WebGL, CPU-массивы остаются для измерений.
      for (const { mesh } of members) {
        if (mesh.geometry !== first.geometry) mesh.geometry.dispose();
      }
      const draw = new THREE.InstancedMesh(first.geometry, first.material, members.length);
      draw.castShadow = first.castShadow;
      draw.receiveShadow = first.receiveShadow;
      draw.renderOrder = first.renderOrder;
      draw.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      this.group.add(draw);
      this.batches.push({ draw, members });
    }
  }

  render(scene: THREE.Scene, parts: THREE.Group, paint: () => void): void {
    if (!parts.visible || !this.batches.length) return paint();
    parts.updateWorldMatrix(true, true);
    try {
      for (const { draw, members } of this.batches) {
        let count = 0, changed = false;
        for (const member of members) {
          const { root, mesh, offset } = member;
          // Выбранную деталь с подсветкой рисуем её собственным материалом.
          if (!root.visible || !mesh.visible) continue;
          const glow = mesh.material.emissive;
          if (glow.r || glow.g || glow.b || mesh.matrixWorld.determinant() <= 0) {
            member.individual = true;
            continue;
          }
          if (member.individual && mesh.geometry !== draw.geometry) mesh.geometry.dispose();
          member.individual = false;
          if (!count) draw.material = mesh.material;
          this.matrix.multiplyMatrices(mesh.matrixWorld, offset);
          const data = draw.instanceMatrix.array;
          for (let j = 0; j < 16; j++) {
            if (data[count * 16 + j] !== Math.fround(this.matrix.elements[j])) {
              draw.setMatrixAt(count, this.matrix);
              changed = true;
              break;
            }
          }
          count++;
          mesh.visible = false;
          this.hidden.push(mesh);
        }
        draw.visible = count > 0;
        if (changed) draw.instanceMatrix.needsUpdate = true;
        if (changed || count !== draw.count) {
          draw.count = count;
          if (count) draw.computeBoundingSphere();
        }
      }
      scene.add(this.group);
      paint();
    } finally {
      this.group.removeFromParent();
      for (const mesh of this.hidden) mesh.visible = true;
      this.hidden.length = 0;
    }
  }

  clear(): void {
    // Геометрией и материалами владеет исходная деталь.
    for (const { draw } of this.batches) draw.dispose();
    this.batches = [];
    this.group.clear();
  }
}
