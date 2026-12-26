import { describe, expect, it, vi } from "vitest";
import { latestPreview, parseNumber, sliderValue } from "../dimension";

describe("Изменение размера", () => {
  it("склеивает промежуточные значения и не показывает опоздавший ответ", async () => {
    const loads: number[] = [];
    const shown: number[] = [];
    const fail = vi.fn();
    const queue = latestPreview(async (value: number) => {
      loads.push(value);
      return value;
    }, async result => { shown.push(result); }, fail);
    queue.push(60);
    queue.push(65);
    queue.push(70);
    await vi.waitFor(() => expect(shown).toEqual([70]));
    expect(loads).toEqual([60, 70]);
    expect(fail).not.toHaveBeenCalled();
  });

  it("игнорирует ошибку отменённого запроса и очищает очередь", async () => {
    const fail = vi.fn();
    const load = vi.fn(async () => { throw new Error("отменено"); });
    const queue = latestPreview(load, vi.fn(), fail);
    queue.push(60);
    queue.push(62);
    queue.cancel();
    await Promise.resolve();
    expect(fail).not.toHaveBeenCalled();
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("после загрузки сетки проверяет актуальность размера ещё раз", async () => {
    const results: number[] = [];
    const queue = latestPreview(async (x: number) => x, async (x, current) => {
      await Promise.resolve();
      if (current()) results.push(x);
    }, vi.fn());
    queue.push(50);
    await Promise.resolve();
    queue.push(51);
    await vi.waitFor(() => expect(results).toEqual([51]));
  });

  it("округляет ползунок, сохраняет границы и точный ввод", () => {
    expect(sliderValue(77.24226804, 45, 90)).toBe(77.2);
    expect(sliderValue(-1.2345, -1.2345, 1)).toBe(-1.2345);
    expect(sliderValue(.00885, .001, .00885)).toBe(.00885);
    expect(parseNumber(" 77,24226804 ")).toBe(77.24226804);
    expect(parseNumber("20 мм")).toBeNull();
    expect(parseNumber("1e999")).toBeNull();
  });
});
