/** Число из поля ввода: запятая как десятичный разделитель — тоже число. */
export function parseNumber(text: string): number | null {
  const cleaned = text.trim().replace(",", ".");
  if (!/^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(cleaned)) return null;
  const value = Number(cleaned);
  return Number.isFinite(value) ? value : null;
}

/** Округление только для ползунка. Точный ввод с клавиатуры не меняем. */
export function sliderValue(raw: number, lo: number, hi: number): number {
  if (raw <= lo || raw >= hi) return raw <= lo ? lo : hi;
  const digits = Math.max(0, Math.min(100, 2 - Math.floor(Math.log10(hi - lo))));
  return Math.max(lo, Math.min(hi, Number(raw.toFixed(digits))));
}

/** Одна сборка в работе, один заменяемый запрос в очереди. */
export function latestPreview<T, R>(load: (input: T) => Promise<R>,
                                    show: (result: R, current: () => boolean) => Promise<void>,
                                    fail: (error: unknown) => void) {
  let version = 0;
  let active = false;
  let pending: { input: T; ticket: number } | undefined;

  async function drain() {
    if (active) return;
    active = true;
    while (pending) {
      const { input, ticket } = pending;
      pending = undefined;
      const current = () => ticket === version;
      try {
        const result = await load(input);
        if (current()) await show(result, current);
      } catch (error) {
        if (current()) fail(error);
      }
    }
    active = false;
  }

  return {
    push(input: T) {
      pending = { input, ticket: ++version };
      void drain();
    },
    cancel() {
      version++;
      pending = undefined;
    },
  };
}
