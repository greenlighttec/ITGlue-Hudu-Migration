import { useEffect, useMemo, useState } from "react";
import { api, type Json, type Page } from "./api";
import { Action, Check, Field, Form, go, Notice, SchemaFields, Text, time, useApi, List } from "./ui";

const STEPS = ["Connect", "Choose", "Check and start"];

export function defaults(schema: Json): Json {
  return Object.fromEntries(Object.entries<Json>(schema.properties).map(([k, p]) => [k, p.default ?? (p.type === "array" ? [] : p.type === "object" ? {} : p.type === "boolean" ? false : "")]));
}

export function Wizard({ tenant }: { tenant: Json }) {
  const [step, setStep] = useState(0);
  const { data: schema, error } = useApi("/options-schema");
  const { data: saved } = useApi<Page>("/connections", { tenant_id: tenant.id, limit: 100 });
  const [form, setForm] = useState({ hudu_url: "", hudu_key: "", itglue_region: "us", itglue_key: "" });
  const [connection, setConnection] = useState<Json>();
  const [result, setResult] = useState<Json>();
  const [options, setOptions] = useState<Json>();
  useEffect(() => { if (schema && !options) setOptions(defaults(schema)); }, [schema, options]);
  const put = (key: string) => (value: string) => { setForm({ ...form, [key]: value }); setResult(undefined); };
  const usable = saved?.items.filter((c) => new Date(c.keys_expire_at) > new Date()) ?? [];
  const ready = result?.hudu.ok && result?.itglue.ok;

  async function test() { setResult(await api.post("/connections/test", form)); }
  async function start() {
    const c = connection ?? await api.post("/connections", { ...form, tenant_id: tenant.id, name: new URL(result!.hudu_url).hostname });
    setConnection(c);
    setForm({ ...form, hudu_key: "", itglue_key: "" });
    const run = await api.post("/runs", { connection_id: c.id, name: `IT Glue to ${new URL(c.hudu_url).hostname}`, options });
    go(`/runs/${run.id}`);
  }

  return <main><h1>Move IT Glue into Hudu</h1>
    <ol className="steps">{STEPS.map((s, i) => <li key={s} aria-current={i === step ? "step" : undefined} className={i < step ? "past" : ""}>{i < step ? <button className="link" onClick={() => setStep(i)}>{s}</button> : s}</li>)}</ol>
    <Notice>{error}</Notice>
    {step === 0 && <>
      {usable.length > 0 && <section><h2>Use a saved connection</h2>{usable.map((c) => <button key={c.id} className="choice" onClick={() => { setConnection(c); setStep(1); }}><b>{c.name}</b><small>{c.hudu_url}, keys kept until {time(c.keys_expire_at)}</small></button>)}<h2>Or connect another</h2></section>}
      <Form label={ready ? "Continue" : "Test connection"} submit={async () => { if (ready) { setConnection(undefined); setStep(1); } else await test(); }}>
        <div className="columns">
          <fieldset><legend>Hudu</legend>
            <Text label="Address" placeholder="https://docs.example.com" required autoFocus value={form.hudu_url} set={put("hudu_url")} />
            <Text label="API key" type="password" autoComplete="off" required value={form.hudu_key} set={put("hudu_key")} help="Hudu: Admin, API Keys. Turn on password access." />
            {result && <Notice tone={result.hudu.ok ? "ok" : "bad"}>{result.hudu.message}</Notice>}
          </fieldset>
          <fieldset><legend>IT Glue</legend>
            <Field label="Region"><select value={form.itglue_region} onChange={(e) => put("itglue_region")(e.target.value)}><option value="us">North America</option><option value="eu">Europe</option><option value="au">Australia</option></select></Field>
            <Text label="API key" type="password" autoComplete="off" required value={form.itglue_key} set={put("itglue_key")} help="IT Glue: Account, Settings, API Keys. Turn on password access." />
            {result && <Notice tone={!result.itglue.ok ? "bad" : result.itglue.password_access ? "ok" : "warn"}>{result.itglue.message}</Notice>}
          </fieldset>
        </div>
        <p className="muted">The keys are stored encrypted, cannot be read back, and are deleted automatically.</p>
      </Form></>}
    {step === 1 && schema && options && <Form label="Continue" submit={async () => setStep(2)} secondary={<button type="button" onClick={() => setStep(0)}>Back</button>}>
      <Organizations all={result?.organizations ?? []} value={options.organization_ids} set={(organization_ids) => setOptions({ ...options, organization_ids })} known={!connection} />
      <Groups schema={schema} options={options} set={setOptions} skip={["Start"]} />
    </Form>}
    {step === 2 && options && schema && <Form label="Run the start checks" disabled={!options.backup_confirmed} submit={start} secondary={<button type="button" onClick={() => setStep(1)}>Back</button>}>
      <SchemaFields schema={schema} names={["backup_confirmed", "autopilot"]} value={options} set={setOptions} />
      <p>The checks read both systems and change nothing: keys, archived companies that block names, layouts that look alike, disk space and the amount of data. {options.autopilot ? "When they pass, the migration starts by itself." : "Then you decide when to start."}</p>
    </Form>}
  </main>;
}

export function Groups({ schema, options, set, skip = [] }: { schema: Json; options: Json; set: (v: Json) => void; skip?: string[] }) {
  const groups = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const [name, p] of Object.entries<Json>(schema.properties)) if (p["x-group"]) map.set(p["x-group"], [...(map.get(p["x-group"]) ?? []), name]);
    return [...map].filter(([g]) => !skip.includes(g));
  }, [schema]);
  return <>{groups.map(([group, names], i) => <details key={group} open={i === 0}><summary>{group}</summary><div className="grid"><SchemaFields schema={schema} names={names} value={options} set={set} /></div></details>)}</>;
}

function Organizations({ all, value, set, known }: { all: Json[]; value: number[]; set: (v: number[]) => void; known: boolean }) {
  const [some, setSome] = useState(value.length > 0);
  const [q, setQ] = useState("");
  if (!known) return <p className="muted">All organizations are moved. To choose some, connect with the keys instead of a saved connection.</p>;
  const shown = all.filter((o) => o.name.toLowerCase().includes(q.toLowerCase()));
  return <fieldset><legend>Organizations</legend>
    <label className="check"><input type="radio" name="scope" checked={!some} onChange={() => { setSome(false); set([]); }} /><span>All {all.length.toLocaleString()}</span></label>
    <label className="check"><input type="radio" name="scope" checked={some} onChange={() => setSome(true)} /><span>Only some{value.length > 0 && ` (${value.length} chosen)`}</span></label>
    {some && <><div className="toolbar"><input type="search" aria-label="Find an organization" placeholder="Find" value={q} onChange={(e) => setQ(e.target.value)} />
      <button type="button" onClick={() => set([...new Set([...value, ...shown.map((o) => o.id)])])}>Choose all shown</button><button type="button" onClick={() => set([])}>Clear</button></div>
      <div className="picker">{shown.slice(0, 300).map((o) => <Check key={o.id} label={o.name} value={value.includes(o.id)} set={(on) => set(on ? [...value, o.id] : value.filter((x) => x !== o.id))} />)}{shown.length > 300 && <p className="muted">Showing 300 of {shown.length}. Search to narrow down.</p>}</div>
      {value.length === 0 && <Notice tone="warn">None chosen: all organizations will be moved.</Notice>}</>}
  </fieldset>;
}

export function ReconnectForm({ connection, done }: { connection: Json; done: () => void }) {
  const [hudu, setHudu] = useState("");
  const [itglue, setItglue] = useState("");
  return <Form label="Save new keys" submit={async () => { await api.put(`/connections/${connection.id}/keys`, { hudu_key: hudu, itglue_key: itglue }); done(); }}>
    <Text label="Hudu API key" type="password" autoComplete="off" required value={hudu} set={setHudu} /><Text label="IT Glue API key" type="password" autoComplete="off" required value={itglue} set={setItglue} />
  </Form>;
}

const KINDS: [string, string][] = [["organizations", "Organizations"], ["", "Everything"], ["locations", "Locations"], ["contacts", "Contacts"], ["configurations", "Configurations"], ["flexible_assets", "Flexible assets"], ["documents", "Documents"], ["passwords", "Passwords"], ["domains", "Websites"]];
const Tabs = ({ id, tab }: { id: string; tab: string }) => <nav className="tabs">{[["", "Keys"], ["items", "Clients and items"]].map(([k, l]) => <a key={k} href={`#/connections/${id}${k && `/${k}`}`} aria-current={tab === k ? "page" : undefined}>{l}</a>)}</nav>;

function Items({ id, hudu }: { id: string; hudu: string }) {
  const [kind, setKind] = useState("organizations");
  return <List path={`/connections/${id}/items`} search filters={{ kind }} empty="Nothing has been moved yet"
    tools={<select aria-label="Kind" value={kind} onChange={(e) => setKind(e.target.value)}>{KINDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>}
    columns={[{ key: "name", title: "Name", show: (r) => (r.url ? <a href={r.url.startsWith("/") ? hudu + r.url : r.url} target="_blank" rel="noreferrer">{r.name}</a> : r.name) }, { key: "hudu_type", title: "In Hudu" }, { key: "origin", title: "How", show: (r) => ({ created: "Created", matched: "Was already there", embedded: "Part of an asset" })[r.origin as string] },
      { key: "itg_id", title: "IT Glue id" }, { key: "updated_at", title: "When", show: (r) => time(r.updated_at) }]} />;
}

export function Connection({ id, tab }: { id: string; tab: string }) {
  const { data, error, reload } = useApi(`/connections/${id}`);
  if (!data) return <main><Notice>{error}</Notice></main>;
  const expired = new Date(data.keys_expire_at) <= new Date();
  if (tab === "items") return <main><h1>{data.name}</h1><Tabs id={id} tab={tab} /><Items id={id} hudu={data.hudu_url} /></main>;
  return <main><h1>{data.name}</h1><Tabs id={id} tab={tab} /><dl><dt>Hudu</dt><dd><a href={data.hudu_url} target="_blank" rel="noreferrer">{data.hudu_url}</a></dd><dt>IT Glue region</dt><dd>{data.itglue_region.toUpperCase()}</dd><dt>Keys</dt><dd>{expired ? "Deleted" : `Kept until ${time(data.keys_expire_at)}`}</dd></dl>
    <p><a href={`#/runs?connection=${id}`}>Migrations with this connection</a></p>
    {!expired && <Action label="Delete the keys now" tone="danger" run={async () => { await api.del(`/connections/${id}/keys`); reload(); }} />}
    <h2>Replace the keys</h2><ReconnectForm connection={data} done={reload} /></main>;
}
