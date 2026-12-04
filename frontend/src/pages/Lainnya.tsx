import { CaretRight, ClockCounterClockwise, Key, Palette, SignOut } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { input } from "../components/crud";
import { PageTitle } from "../components/data";
import { useAuth } from "../lib/auth";
import { settingsFor } from "../lib/nav";
import { THEMES, useTheme, type Theme } from "../lib/theme";

const row = "flex min-h-12 items-center gap-3 px-4 text-base transition-colors duration-150 ease-out motion-reduce:transition-none";

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="entrance mb-5">
      <h2 className="mb-2 px-1 text-xs text-muted">{title}</h2>
      <ul className="divide-y overflow-hidden rounded-xl border border-subtle bg-surface">{children}</ul>
    </section>
  );
}

/** DESIGN 11.1 tab 5: Settings (per role) + Akun. Lebar dibatasi supaya
 *  daftar menu tidak membentang penuh di desktop; di mobile tetap
 *  selebar layar. */
export function Lainnya() {
  const { me, logout } = useAuth();
  const [theme, setTheme] = useTheme();
  return (
    <div className="mx-auto w-full max-w-3xl">
      <PageTitle title="Pengaturan" />
      <Group title="Sistem">
        {settingsFor(me.role).map((i) => {
          const Ic = i.icon;
          return (
            <li key={i.to}>
              {i.soon ? (
                <span className={`${row} text-faint`} aria-disabled>
                  <Ic size={20} /> <span className="flex-1">{i.label}</span> <span className="text-xs">Segera</span>
                </span>
              ) : (
                <Link to={i.to} className={`${row} hover:bg-subtle`}>
                  <Ic size={20} /> <span className="flex-1">{i.label}</span> <CaretRight size={16} className="text-faint" />
                </Link>
              )}
            </li>
          );
        })}
      </Group>
      <Group title="Aktivitas">
        <li>
          <Link to="/logs" className={`${row} hover:bg-subtle`}>
            <ClockCounterClockwise size={20} /> <span className="flex-1">Log</span> <CaretRight size={16} className="text-faint" />
          </Link>
        </li>
      </Group>
      <Group title="Akun">
        <li>
          <Link to="/akun/password" className={`${row} hover:bg-subtle`}>
            <Key size={20} /> <span className="flex-1">Ubah kata sandi</span> <CaretRight size={16} className="text-faint" />
          </Link>
        </li>
        <li className={`${row} py-2`}>
          <Palette size={20} />
          {/* Label terikat ke select lewat htmlFor/id, bukan aria-label
              saja; lebar select tetap w-40 supaya tidak membentang
              selebar daftar di desktop. */}
          <label htmlFor="lainnya-tema" className="flex-1">Tema</label>
          <select
            id="lainnya-tema"
            value={theme}
            onChange={(e) => setTheme(e.target.value as Theme)}
            className={`${input} w-40 shrink-0`}
          >
            {THEMES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </li>
        <li>
          <button onClick={logout} className={`${row} w-full text-down hover:bg-subtle`}>
            <SignOut size={20} /> Keluar
          </button>
        </li>
      </Group>
    </div>
  );
}
