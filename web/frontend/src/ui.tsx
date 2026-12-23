import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api, type Json, type Page } from "./api";

export const go = (path: string) => { location.hash = path; };
export const time = (v?: string | null) => (v ? new Date(v).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");
export const num = (v: unknown) => Number(v ?? 0).toLocaleString();
export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}
export const money = (v: unknown, currency: string) => new Intl.NumberFormat([], { style: "currency", currency, minimumFractionDigits: 2, maximumFractionDigits: 4 }).format(Number(v ?? 0));

const LABELS: Record<string, [string, string]> = {
  queued: ["Waiting to start", "idle"], running: ["Running", "busy"], needs_input: ["Needs your input", "warn"], succeeded: ["Finished", "ok"], completed_with_issues: ["Finished, with issues", "warn"],
  failed: ["Failed", "bad"], cancelled: ["Stopped", "idle"], waiting: ["Waiting", "idle"], completed: ["Done", "ok"], skipped: ["Not used", "idle"],
  ok: ["OK", "ok"], warning: ["Note", "warn"], error: ["Problem", "bad"], choice: ["Your choice", "warn"], info: ["Info", "idle"],
};
export const Status = ({ value }: { value: string }) => { const [text, tone] = LABELS[value] ?? [value, "idle"]; return <span className={`status ${tone}`}>{text}</span>; };

export function Notice({ tone = "bad", children }: { tone?: "bad" | "warn" | "ok"; children: ReactNode }) {
  return children ? <div className={`notice ${tone}`} role={tone === "bad" ? "alert" : "status"}>{children}</div> : null;
}

/** Loads and optionally repeats. `path` null = do nothing. */
export function useApi<T = Json>(path: string | null, query: Json = {}, every = 0): { data?: T; error?: string; reload: () => void } {
  const [state, set] = useState<{ data?: T; error?: string }>({});
  const [turn, setTurn] = useState(0);
  const key = JSON.stringify(query);
  useEffect(() => {
    if (!path) return;
    let live = true, timer = 0;
    const load = () => api.get(path, JSON.parse(key)).then((data) => live && set({ data }), (e) => live && set((s) => ({ ...s, error: e.message })))
      .finally(() => { if (live && every) timer = window.setTimeout(load, every); });
    load();
    return () => { live = false; clearTimeout(timer); };
  }, [path, key, every, turn]);
  return { ...state, reload: useCallback(() => setTurn((t) => t + 1), []) };
}

export function Form({ submit, label, children, disabled, secondary }: { submit: () => Promise<unknown>; label: string; children?: ReactNode; disabled?: boolean; secondary?: ReactNode }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setBusy(true); setError("");
    try { await submit(); } catch (x) { setError((x as Error).message); } finally { setBusy(false); }
  }
  return <form onSubmit={onSubmit}>{children}<Notice>{error}</Notice><div className="actions"><button className="primary" disabled={busy || disabled}>{busy ? "Working…" : label}</button>{secondary}</div></form>;
}

export function Action({ label, run, tone, title }: { label: string; run: () => Promise<unknown>; tone?: "primary" | "danger"; title?: string }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return <span className="action"><button type="button" title={title} className={tone} disabled={busy} onClick={async () => { setBusy(true); setError(""); try { await run(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); } }}>{label}</button>{error && <span className="inline-error" role="alert">{error}</span>}</span>;
}

export function Field({ label, help, children }: { label: string; help?: ReactNode; children: ReactNode }) {
  return <label className="field"><span>{label}</span>{children}{help && <small>{help}</small>}</label>;
}
export function Text({ label, value, set, help, type = "text", ...rest }: { label: string; value: string; set: (v: string) => void; help?: ReactNode; type?: string } & Omit<React.InputHTMLAttributes<HTMLInputElement>, "value">) {
  return <Field label={label} help={help}><input type={type} value={value} onChange={(e) => set(e.target.value)} {...rest} /></Field>;
}
export function Check({ label, value, set, help }: { label: string; value: boolean; set: (v: boolean) => void; help?: string }) {
  return <label className="check"><input type="checkbox" checked={value} onChange={(e) => set(e.target.checked)} /><span>{label}{help && <small>{help}</small>}</span></label>;
}

/** Fields built from the API's JSON schema, so the page always shows exactly what the API accepts. */
export function SchemaFields({ schema, names, value, set }: { schema: Json; names: string[]; value: Json; set: (v: Json) => void }) {
  return <>{names.map((name) => {
    const p = schema.properties[name], label = p.title ?? name, put = (v: unknown) => set({ ...value, [name]: v });
    if (p.type === "boolean") return <Check key={name} label={label} help={p.description} value={value[name]} set={put} />;
    if (p.enum) return <Field key={name} label={label} help={p.description}><select value={value[name]} onChange={(e) => put(e.target.value)}>{p.enum.map((o: string) => <option key={o}>{o}</option>)}</select></Field>;
    if (p.type === "integer") return <Text key={name} label={label} help={p.description} type="number" min={p.minimum} max={p.maximum} value={String(value[name])} set={(v) => put(Number(v))} />;
    if (p.type === "array") return <Text key={name} label={label} help={`${p.description}. Separate with commas`} value={value[name].join(", ")} set={(v) => put(v.split(",").map((x) => x.trim()).filter(Boolean))} />;
    return <Text key={name} label={label} help={p.description} value={value[name]} set={put} />;
  })}</>;
}

export interface Column { key: string; title: string; show?: (row: Json) => ReactNode; right?: boolean }
/** Every list in the application: search, filters, paging, rows that open something. */
export function List({ path, columns, filters = {}, search, open, empty = "Nothing here yet", every = 0, size = 50, tools }: {
  path: string; columns: Column[]; filters?: Json; search?: boolean; open?: (row: Json) => string; empty?: string; every?: number; size?: number; tools?: ReactNode;
}) {
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const key = JSON.stringify(filters) + q;
  useEffect(() => setOffset(0), [key]);
  const { data, error } = useApi<Page>(path, { ...filters, q, limit: size, offset }, every);
  return <div className="list">
    {(search || tools) && <div className="toolbar">{search && <input type="search" data-search aria-label="Search" placeholder="Search  ( / )" value={q} onChange={(e) => setQ(e.target.value)} />}{tools}</div>}
    <Notice>{error}</Notice>
    {data && data.items.length === 0 ? <p className="empty">{q ? "No matches" : empty}</p> : data && <div className="scroll"><table>
      <thead><tr>{columns.map((c) => <th key={c.key} className={c.right ? "right" : ""}>{c.title}</th>)}</tr></thead>
      <tbody>{data.items.map((row, i) => <tr key={row.id ?? row.name + i} className={open ? "opens" : ""} onClick={open && ((e) => { if (!(e.target as HTMLElement).closest("a,button,input")) go(open(row)); })}>
        {columns.map((c, n) => { const cell = c.show ? c.show(row) : row[c.key]; return <td key={c.key} className={c.right ? "right" : ""}>{open && n === 0 ? <a href={`#${open(row)}`}>{cell}</a> : cell}</td>; })}</tr>)}</tbody>
    </table></div>}
    {data && data.total > size && <div className="pager"><button disabled={!offset} onClick={() => setOffset(Math.max(0, offset - size))}>Previous</button><span>{num(offset + 1)}–{num(Math.min(offset + size, data.total))} of {num(data.total)}</span><button disabled={offset + size >= data.total} onClick={() => setOffset(offset + size)}>Next</button></div>}
  </div>;
}

export function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog ref={ref} onCancel={close} aria-label={title}><header><h2>{title}</h2><button type="button" aria-label="Close" onClick={close}>×</button></header>{children}</dialog>;
}

export const Bar = ({ value, of, tone = "" }: { value: number; of: number; tone?: string }) => <span className={`bar ${tone}`} role="progressbar" aria-valuenow={value} aria-valuemax={of}><i style={{ width: `${of ? Math.min(100, (value / of) * 100) : 0}%` }} /></span>;
