import { Monitor, Moon, Sun } from "@phosphor-icons/react";
import { THEMES, useTheme } from "../../lib/theme";

const THEME_ICON = { system: Monitor, light: Sun, dark: Moon } as const;

/** DESIGN §3/§15.3 (D1): tombol toggle tema di top bar desktop dan di
 *  halaman tanpa top bar (auth, ganti password wajib). Siklus
 *  Sistem → Terang → Gelap, memakai useTheme() + THEMES yang sama
 *  dengan item radio Tema di AvatarMenu. Tinggal di ui/ supaya
 *  lib/auth bisa memakainya tanpa siklus impor dengan Layout. */
export function ThemeToggle({ className = "" }: { className?: string }) {
  const [theme, setTheme] = useTheme();
  const idx = THEMES.findIndex(([v]) => v === theme);
  const [nextValue] = THEMES[(idx + 1) % THEMES.length];
  const [, label] = THEMES[idx] ?? THEMES[0];
  const Ic = THEME_ICON[theme];
  const hint = `Theme: ${label}, click to change`;
  return (
    <button
      type="button"
      onClick={() => setTheme(nextValue)}
      className={`flex size-11 items-center justify-center rounded-sm text-secondary transition duration-[var(--motion-hover)] ease-out hover:bg-subtle hover:text-primary motion-reduce:transition-none active:scale-[0.98] ${className}`}
      aria-label={hint}
      title={hint}
    >
      <Ic size={16} aria-hidden />
    </button>
  );
}
