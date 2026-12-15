import { CaretRight, ClockCounterClockwise, Key, Palette, SignOut } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { input, metaLabel } from "../components/crud";
import { PageTitle } from "../components/data";
import { useAuth } from "../lib/auth";
import { settingsFor } from "../lib/nav";
import { THEMES, useTheme, type Theme } from "../lib/theme";

/* px-4 sm:px-5: inset baris daftar mengikuti token bantalan
   kartu dan banner (p-5 sm:p-6, px-4 sm:px-5); px-4 rata lama
   membuat ikon dan teks baris 4px lebih menempel ke tepi kartu
   di layar sm ke atas daripada isi kartu lain. */
const row = "flex min-h-12 origin-left items-center gap-3 px-4 text-base transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none sm:px-5";

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="entrance mb-6">
      <h2 className={`${metaLabel} mb-2 px-1`}>{title}</h2>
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
      <PageTitle title="Settings" />
      <Group title="System">
        {settingsFor(me.role).map((i) => {
          const Ic = i.icon;
          return (
            <li key={i.to}>
              {i.soon ? (
                <span className={`${row} text-faint`} aria-disabled>
                  <Ic size={20} /> <span className="flex-1">{i.label}</span> <span className="text-xs">Coming soon</span>
                </span>
              ) : (
                <Link to={i.to} className={`${row} hover:bg-subtle active:bg-subtle active:scale-[0.99]`}>
                  <Ic size={20} /> <span className="flex-1">{i.label}</span> <CaretRight size={16} className="text-faint" />
                </Link>
              )}
            </li>
          );
        })}
      </Group>
      <Group title="Activity">
        <li>
          <Link to="/logs" className={`${row} hover:bg-subtle active:bg-subtle active:scale-[0.99]`}>
            <ClockCounterClockwise size={20} /> <span className="flex-1">Logs</span> <CaretRight size={16} className="text-faint" />
          </Link>
        </li>
      </Group>
      <Group title="Account">
        <li>
          <Link to="/akun/password" className={`${row} hover:bg-subtle active:bg-subtle active:scale-[0.99]`}>
            <Key size={20} /> <span className="flex-1">Change Password</span> <CaretRight size={16} className="text-faint" />
          </Link>
        </li>
        <li className={`${row} py-2`}>
          <Palette size={20} className="shrink-0" />
          {/* Label terikat ke select lewat htmlFor/id, bukan aria-label
              saja; lebar select dibatasi max-w-40, bukan w-40: token
              input membawa w-full yang mengalahkan w-40 di urutan CSS
              Tailwind, sehingga select membentang selebar baris,
              meluber melewati tepi kartu, dan menghimpit ikon Palette
              sampai hilang (tangkapan putaran 430). */}
          <label htmlFor="lainnya-tema" className="min-w-0 flex-1">Theme</label>
          <select
            id="lainnya-tema"
            value={theme}
            onChange={(e) => setTheme(e.target.value as Theme)}
            className={`${input} max-w-40 shrink-0`}
          >
            {THEMES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </li>
        <li>
          <button onClick={logout} className={`${row} w-full text-down hover:bg-subtle`}>
            <SignOut size={20} /> Sign Out
          </button>
        </li>
      </Group>
    </div>
  );
}
