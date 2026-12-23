import { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { CodeDialog, SecondFactor, SignIn } from "./account";
import { api, type Json, refresh, session } from "./api";
import { Run, RUN_COLUMNS } from "./run";
import { Settings } from "./settings";
import "./style.css";
import { Dialog, go, List, Notice, useApi } from "./ui";
import { Connection, Wizard } from "./wizard";

const SHORTCUTS: [string, string, string][] = [["h", "Home", "/"], ["n", "New migration", "/new"], ["m", "Migrations", "/runs"], ["s", "Settings", "/settings"]];

function useRoute(): [string[], URLSearchParams] {
  const [hash, set] = useState(location.hash);
  useEffect(() => { const on = () => set(location.hash); addEventListener("hashchange", on); return () => removeEventListener("hashchange", on); }, []);
  const [path, query] = hash.slice(1).split("?");
  return [path.split("/").filter(Boolean), new URLSearchParams(query)];
}

function Home({ tenant }: { tenant: Json }) {
  const { data, error } = useApi("/tools");
  return <main><h1>Hudu tools</h1><Notice>{error}</Notice>
    <div className="tools">{data?.items.map((t: Json) => <a key={t.id} className="tool" href="#/new"><h2>{t.name}</h2><p>{t.description}</p><small>You need: {t.needs.join(", ")}</small><span className="button primary">Start</span></a>)}</div>
    <h2>Recent migrations</h2><List path="/runs" size={5} every={5000} filters={{ tenant_id: tenant.id }} columns={RUN_COLUMNS} open={(r) => `/runs/${r.id}`} empty="None yet" /></main>;
}

function App() {
  const [route, query] = useRoute();
  const [state, setState] = useState<"loading" | "out" | "code" | "in">("loading");
  const [me, setMe] = useState<Json>();
  const [tenantId, setTenantId] = useState(localStorage.getItem("tenant") ?? "");
  const [code, setCode] = useState<{ answer: (ok: boolean) => void }>();
  const [help, setHelp] = useState(false);
  const invite = route[0] === "invite" ? decodeURIComponent(route[1] ?? "") : undefined;

  const enter = useCallback(async () => { const m = await api.get("/auth/me"); setMe(m); setState(m.aal === "aal2" ? "in" : "code"); }, []);
  useEffect(() => {
    session.onSignedOut(() => setState("out"));
    session.onCodeNeeded(() => new Promise((answer) => setCode({ answer })));
    refresh().then((ok) => (ok ? enter() : setState("out"))).catch(() => setState("out"));
  }, [enter]);
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || (e.target as HTMLElement).closest("input,select,textarea,dialog") || state !== "in") return;
      if (e.key === "?") setHelp(true);
      else if (e.key === "/") { const box = document.querySelector<HTMLInputElement>("[data-search]"); if (box) { e.preventDefault(); box.focus(); } }
      else { const hit = SHORTCUTS.find(([k]) => k === e.key); if (hit) go(hit[2]); }
    };
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  }, [state]);

  const signOut = async () => { await api.post("/auth/logout").catch(() => {}); session.clear(); setMe(undefined); setState("out"); };
  if (state === "loading") return null;
  if (state === "out" || invite) return <SignIn invite={invite} done={() => enter()} />;
  if (state === "code" && me) return <SecondFactor enrolled={me.mfa_enrolled} done={enter} signOut={signOut} />;
  if (!me) return null;
  const tenant = me.tenants.find((t: Json) => t.id === tenantId) ?? me.tenants[0];
  if (!tenant) return <main className="center"><div className="card"><p>Your account does not belong to a tenant. Ask an owner for an invitation.</p><button onClick={signOut}>Sign out</button></div></main>;
  const [page, id, tab = ""] = route;
  return <>
    <header className="top"><a className="brand" href="#/">Hudu Tools</a><nav>{SHORTCUTS.slice(1).map(([k, label, to]) => <a key={k} href={`#${to}`} title={`Shortcut: ${k}`} aria-current={to === `/${page}` ? "page" : undefined}>{label}</a>)}</nav>
      <div className="who">{me.tenants.length > 1 ? <select aria-label="Tenant" value={tenant.id} onChange={(e) => { setTenantId(e.target.value); localStorage.setItem("tenant", e.target.value); go("/"); }}>{me.tenants.map((t: Json) => <option key={t.id} value={t.id}>{t.name}</option>)}</select> : <span>{tenant.name}</span>}
        <button className="link" onClick={() => setHelp(true)} title="Shortcut: ?">Keys</button><button className="link" onClick={signOut} title={me.email}>Sign out</button></div></header>
    {!page && <Home tenant={tenant} />}
    {page === "new" && <Wizard key={tenant.id} tenant={tenant} />}
    {page === "runs" && !id && <main><h1>Migrations</h1><List path="/runs" search every={5000} filters={{ tenant_id: tenant.id, connection_id: query.get("connection") ?? "" }} columns={RUN_COLUMNS} open={(r) => `/runs/${r.id}`} /></main>}
    {page === "runs" && id && <Run key={id} id={id} tab={tab} />}
    {page === "connections" && <Connection key={id} id={id} tab={tab} />}
    {page === "settings" && <Settings tenant={tenant} me={me} tab={id ?? ""} />}
    {code && <CodeDialog close={(ok) => { setCode(undefined); code.answer(ok); }} />}
    {help && <Dialog title="Keyboard shortcuts" close={() => setHelp(false)}><dl>{[...SHORTCUTS, ["/", "Search the list", ""], ["?", "This window", ""]].map(([k, l]) => <div key={k}><dt><kbd>{k}</kbd></dt><dd>{l}</dd></div>)}</dl></Dialog>}
  </>;
}

createRoot(document.getElementById("root")!).render(<App />);
