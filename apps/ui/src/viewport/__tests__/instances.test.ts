import * as THREE from "three";
import { describe, expect, it, vi } from "vitest";
import { PartInstances } from "../instances";

function fixture(n = 3) {
  const scene = new THREE.Scene(), parts = new THREE.Group();
  scene.add(parts);
  const meshes = Array.from({ length: n }, (_, i) => {
    const geometry = new THREE.BoxGeometry(1, 2, 3).translate(5 * i, 0, 0);
    geometry.clearGroups();
    geometry.deleteAttribute("uv").deleteAttribute("normal");
    const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ flatShading: true }));
    const root = new THREE.Group();
    root.name = "part-" + i;
    root.add(mesh);
    parts.add(root);
    return mesh;
  });
  const instances = new PartInstances();
  const render = (check: (batches: THREE.InstancedMesh[]) => void) =>
    instances.render(scene, parts, () => {
      const draws: THREE.InstancedMesh[] = [];
      scene.traverseVisible(node => { if (node instanceof THREE.InstancedMesh) draws.push(node); });
      check(draws);
    });
  return { scene, parts, meshes, instances, render };
}

describe("Групповая отрисовка деталей", () => {
  it("сохраняет мировые координаты, скрытие, подсветку и выбор лучом", () => {
    const { meshes, parts, instances, render } = fixture();
    instances.rebuild(parts);
    parts.children[1].rotation.z = Math.PI / 2;
    parts.children[1].position.y = 2;
    render(([draw]) => {
      expect(draw.count).toBe(3);
      const m = new THREE.Matrix4();
      draw.getMatrixAt(1, m);
      const centre = new THREE.Vector3().applyMatrix4(m);
      expect(centre.x).toBeCloseTo(0);
      expect(centre.y).toBeCloseTo(7);
      expect(meshes.every(x => !x.visible)).toBe(true);
    });
    const ray = new THREE.Raycaster(new THREE.Vector3(0, 7, 10), new THREE.Vector3(0, 0, -1));
    expect(ray.intersectObject(parts)[0].object.parent?.name).toBe("part-1");
    meshes[0].material.emissive.set(0x779900);
    parts.children[2].visible = false;
    render(([draw]) => {
      expect(draw.count).toBe(1);
      expect(draw.material).toBe(meshes[1].material);
      expect(meshes[0].visible).toBe(true);
    });
    expect(parts.children[2].visible).toBe(false);
    parts.visible = false;
    render(draws => expect(draws).toHaveLength(0));
  });

  it("обновляет границы группы после перемещения и возвращает скрытые экземпляры", () => {
    const { meshes, parts, instances, render } = fixture(2);
    instances.rebuild(parts);
    render(([draw]) => expect(draw.count).toBe(2));
    parts.children[1].position.x = 100;
    render(([draw]) => {
      expect(draw.boundingSphere!.containsPoint(new THREE.Vector3(105, 0, 0))).toBe(true);
    });
    parts.children.forEach(p => { p.visible = false; });
    render(draws => expect(draws).toHaveLength(0));
    parts.children[1].visible = true;
    const plane = new THREE.Plane(new THREE.Vector3(1, 0, 0), 0);
    meshes.forEach(m => { m.material.clippingPlanes = [plane]; });
    render(([draw]) => {
      expect(draw.count).toBe(1);
      expect(draw.material).toBe(meshes[1].material);
      expect(meshes[1].material.clippingPlanes).toEqual([plane]);
    });
  });

  it("отбрасывает несовместимые сетки, материалы и даже малые правки", () => {
    const { meshes, parts, instances, render } = fixture(7);
    meshes[1].geometry.attributes.position.setX(1, 5.50001);
    meshes[2].geometry.index!.setX(1, 0);
    meshes[3].material.color.set(0xff0000);
    meshes[4].material.transparent = true;
    meshes[5].geometry.setAttribute("color", meshes[5].geometry.attributes.position);
    instances.rebuild(parts);
    render(([draw]) => {
      expect(draw.count).toBe(2);
      expect(meshes.slice(1, 6).every(x => x.visible)).toBe(true);
    });
  });

  it("восстанавливает сцену при ошибке и освобождает буфер экземпляров", () => {
    const { scene, parts, meshes, instances, render } = fixture(2);
    const disposed = vi.fn(), geometryDisposed = vi.fn();
    meshes[0].geometry.addEventListener("dispose", geometryDisposed);
    instances.rebuild(parts);
    expect(() => render(([draw]) => {
      draw.addEventListener("dispose", disposed);
      throw new Error("прервано");
    })).toThrow("прервано");
    expect(scene.children).toHaveLength(1);
    expect(meshes.every(x => x.visible)).toBe(true);
    parts.remove(parts.children[1]);
    instances.rebuild(parts);
    instances.clear();
    expect(disposed).toHaveBeenCalledTimes(1);
    expect(geometryDisposed).not.toHaveBeenCalled();
    render(draws => expect(draws).toHaveLength(0));
  });
});

it("объединяет запечённые повороты и сохраняет каждую позицию", () => {
  const { meshes, parts, instances, render } = fixture(20);
  meshes.forEach((mesh, i) => mesh.geometry.translate(-5 * i, 0, 0).rotateZ(i * Math.PI / 10));
  instances.rebuild(parts);
  render(draws => {
    expect(draws).toHaveLength(1);
    expect(draws[0].count).toBe(20);
    const m = new THREE.Matrix4();
    meshes.forEach((mesh, i) => {
      draws[0].getMatrixAt(i, m);
      const points = mesh.geometry.attributes.position;
      for (let j = 0; j < points.count; j++) {
        const p = new THREE.Vector3().fromBufferAttribute(draws[0].geometry.attributes.position, j);
        const q = new THREE.Vector3().fromBufferAttribute(points, j);
        expect(p.applyMatrix4(m).distanceTo(q)).toBeLessThan(1e-6);
      }
    });
  });
  meshes[1].geometry.scale(1.005, 1, 1);
  meshes[2].geometry.scale(-1, 1, 1);
  instances.rebuild(parts);
  render(([draw]) => expect(draw.count).toBe(18));
});
