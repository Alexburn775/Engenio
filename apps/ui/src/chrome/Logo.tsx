/** Логотип Engenio: инженерная буква E с тремя уровнями. */
export function Logo() {
  return (
    <div className="logo" aria-label="Engenio">
      <svg className="logo-mark" width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
        <path
          d="M5 4.5 H19 M5 4.5 V19.5 H19 M5 12 H15"
          fill="none"
          stroke="#9cc8ff"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="19" cy="4.5" r="1.5" fill="#ffffff" />
        <circle cx="19" cy="19.5" r="1.5" fill="#ffffff" />
      </svg>
      <span className="logo-word">Engenio</span>
    </div>
  );
}
