import { useState } from "react";
import { api, type Json } from "./api";
import { Captcha } from "./account";
import { Action, Check, Field, Form, List, Notice, Status, Text, time } from "./ui";

export function Settings({ tenant, me, tab }: { tenant: Json; me: Json; tab: string }) {
  const owner = tenant.role === "owner";
  const tabs = [["", "Connections"], ...(owner ? [["people", "People"], ["api-keys", "API keys"], ["audit", "Audit log"]] : []), ["password", "Password"]];
  return <main><h1>Settings</h1><nav className="tabs">{tabs.map(([k, l]) => <a key={k} href={`#/settings${k && `/${k}`}`} aria-current={tab === k ? "page" : undefined}>{l}</a>)}</nav>
    {tab === "" && <List path="/connections" search filters={{ tenant_id: tenant.id }} open={(r) => `/connections/${r.id}`} empty="Connections appear here after the first migration" columns={[{ key: "name", title: "Name" }, { key: "hudu_url", title: "Hudu" }, { key: "itglue_region", title: "Region", show: (r) => r.itglue_region.toUpperCase() }, { key: "keys", title: "Keys", show: (r) => (new Date(r.keys_expire_at) > new Date() ? `Kept until ${time(r.keys_expire_at)}` : "Deleted") }]} />}
    {tab === "people" && <People tenant={tenant} me={me} />}
    {tab === "api-keys" && <ApiKeys tenant={tenant} />}
    {tab === "audit" && <List path="/audit" search filters={{ tenant_id: tenant.id }} columns={[{ key: "created_at", title: "When", show: (r) => time(r.created_at) }, { key: "action", title: "Action" }, { key: "target", title: "Target" }, { key: "ip", title: "Address" }]} />}
    {tab === "password" && <Password />}
  </main>;
}

function Once({ text, value }: { text: string; value: string }) {
  return <Notice tone="ok">{text}<br /><code className="secret">{value}</code> <button type="button" onClick={() => navigator.clipboard.writeText(value)}>Copy</button></Notice>;
}

function People({ tenant, me }: { tenant: Json; me: Json }) {
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("member");
  const [link, setLink] = useState("");
  const [turn, setTurn] = useState(0);
  return <><List key={turn} path={`/auth/tenants/${tenant.id}/members`} columns={[{ key: "email", title: "Email" }, { key: "role", title: "Role" }, { key: "mfa", title: "Two-step sign-in", show: (r) => <Status value={r.mfa_enrolled ? "ok" : "warning"} /> }, { key: "last_sign_in_at", title: "Last sign-in", show: (r) => time(r.last_sign_in_at) || "never" },
    { key: "x", title: "", show: (r) => r.id !== me.id && <Action label="Remove" tone="danger" run={async () => { await api.del(`/auth/tenants/${tenant.id}/members/${r.id}`); setTurn(turn + 1); }} /> }]} />
    <h2>Invite someone</h2><Form label="Create invitation" submit={async () => { setLink((await api.post("/auth/invites", { tenant_id: tenant.id, email, role })).link); setEmail(""); }}>
      <Text label="Email" type="email" required value={email} set={setEmail} /><Field label="Role"><select value={role} onChange={(e) => setRole(e.target.value)}><option value="member">Member: runs migrations</option><option value="owner">Owner: also people, API keys and audit log</option></select></Field></Form>
    {link && <Once text="Send this link to them. It works once, for 30 minutes." value={link} />}</>;
}

function ApiKeys({ tenant }: { tenant: Json }) {
  const [name, setName] = useState("");
  const [days, setDays] = useState("90");
  const [scopes, setScopes] = useState<string[]>(["read"]);
  const [key, setKey] = useState("");
  const [turn, setTurn] = useState(0);
  const scope = (id: string, label: string) => <Check label={label} value={scopes.includes(id)} set={(on) => setScopes(on ? [...scopes, id] : scopes.filter((s) => s !== id))} />;
  return <><List key={turn} path="/api-keys" filters={{ tenant_id: tenant.id }} empty="No API keys" columns={[{ key: "name", title: "Name" }, { key: "prefix", title: "Starts with", show: (r) => <code>{r.prefix}</code> }, { key: "scopes", title: "May", show: (r) => r.scopes.join(", ") },
    { key: "last_used_at", title: "Last used", show: (r) => time(r.last_used_at) || "never" }, { key: "expires_at", title: "Expires", show: (r) => time(r.expires_at) }, { key: "x", title: "", show: (r) => (r.revoked_at ? "Revoked" : <Action label="Revoke" tone="danger" run={async () => { await api.del(`/api-keys/${r.id}`); setTurn(turn + 1); }} />) }]} />
    <h2>New API key</h2><Form label="Create key" disabled={!scopes.length} submit={async () => { setKey((await api.post("/api-keys", { tenant_id: tenant.id, name, scopes, expires_in_days: Number(days) })).key); setName(""); setTurn(turn + 1); }}>
      <Text label="Name" required value={name} set={setName} /><Text label="Valid for days" type="number" min={1} max={365} value={days} set={setDays} />{scope("read", "Read")}{scope("connections:write", "Store connections")}{scope("runs:write", "Start and stop migrations")}</Form>
    {key && <Once text="Copy the key now. It is not shown again." value={key} />}</>;
}

function Password() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [captcha, setCaptcha] = useState("");
  return <Form label="Change password" submit={async () => { await api.post("/auth/password", { current, new: next, captcha }); location.reload(); }}><p>You are signed out everywhere afterwards.</p>
    <Text label="Current password" type="password" autoComplete="current-password" required value={current} set={setCurrent} /><Text label="New password" type="password" autoComplete="new-password" minLength={12} maxLength={72} required value={next} set={setNext} help="12 to 72 characters" /><Captcha set={setCaptcha} /></Form>;
}
