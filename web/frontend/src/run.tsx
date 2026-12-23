import { useState } from "react";
import { api, type Json, type Page } from "./api";
import { Action, Bar, type Column, duration, List, money, Notice, num, Status, time, useApi } from "./ui";
import { Groups } from "./wizard";

const ACTIVE = ["queued", "running"];
export const RUN_COLUMNS: Column[] = [
  { key: "name", title: "Migration" }, { key: "status", title: "Status", show: (r) => <Status value={r.status} /> },
  { key: "progress", title: "Items", right: true, show: (r) => (r.totals.total ? `${num(r.totals.done)} of ${num(r.totals.total)}` : "") },
  { key: "created_at", title: "Created", show: (r) => time(r.created_at) }, { key: "finished_at", title: "Ended", show: (r) => time(r.finished_at) },
];

export function Run({ id, tab }: { id: string; tab: string }) {
  const [active, setActive] = useState(true);
  const every = active ? 2000 : 0;
  const { data: run, error, reload } = useApi(`/runs/${id}`, {}, every);
  const { data: stages } = useApi<Page>(`/runs/${id}/stages`, { limit: 200 }, every);
  const { data: threads } = useApi<Page>(`/runs/${id}/threads`, { limit: 200 }, every);
  const { data: open } = useApi<Page>(`/runs/${id}/issues`, { resolved: false, limit: 1 }, every);
  if (!run) return <main><Notice>{error}</Notice></main>;
  if (active !== ACTIVE.includes(run.status)) queueMicrotask(() => setActive(ACTIVE.includes(run.status)));
  const act = (action: string, body?: Json) => async () => { await api.post(`/runs/${id}/${action}`, body); reload(); };
  const cost = threads?.items.reduce((sum, t) => sum + Number(t.cost), 0) ?? 0;
  const busy = threads?.items.reduce((sum, t) => sum + t.busy_seconds, 0) ?? 0;
  const seconds = run.started_at ? (new Date(run.finished_at ?? Date.now()).getTime() - new Date(run.started_at).getTime()) / 1000 : 0;
  const perSecond = seconds > 5 ? run.totals.done / seconds : 0;
  const tabs = [["", "Progress"], ["issues", `Issues${open?.total ? ` (${num(open.total)})` : ""}`], ["threads", "Threads and cost"], ["checks", "Start checks"], ["options", "Options"], ["log", "Log"]];
  return <main>
    <header className="title"><div><h1>{run.name}</h1><Status value={run.status} />{run.cancel_requested && run.status === "running" && <span className="muted"> Stopping after the items in progress</span>}</div>
      <div className="actions">
        {(ACTIVE.includes(run.status) || run.status === "needs_input") && !run.cancel_requested && <Action label="Stop" run={act("cancel")} title="It can be resumed later" />}
        {["failed", "cancelled"].includes(run.status) && <Action label="Resume" tone="primary" run={act("start", {})} title="Continues where it stopped" />}
        {run.status === "completed_with_issues" && <Action label="Repeat what failed" tone="primary" run={act("start", {})} title="Finished items are not touched" />}
      </div></header>
    <Notice>{run.error}</Notice>
    <div className="tiles">
      <div><b>{num(run.totals.done)}</b><span>of {num(run.totals.total)} known items</span></div><div><b>{num(run.totals.created)}</b><span>created</span></div><div><b>{num(run.totals.matched)}</b><span>already there</span></div>
      <div><a href={`#/runs/${id}/issues`}><b>{num(open?.total)}</b><span>open issues</span></a></div><div><b>{duration(seconds)}</b><span>{perSecond ? `${perSecond.toFixed(1)} items per second` : "elapsed"}</span></div>
      <div><a href={`#/runs/${id}/threads`}><b>{money(cost, run.currency)}</b><span>{duration(busy)} of thread time</span></a></div>
    </div>
    {run.status === "needs_input" && run.checks && <Decide run={run} done={reload} />}
    <nav className="tabs">{tabs.map(([key, label]) => <a key={key} href={`#/runs/${id}${key && `/${key}`}`} aria-current={tab === key ? "page" : undefined}>{label}</a>)}</nav>
    {tab === "" && <Stages rows={stages?.items ?? []} id={id} />}
    {tab === "issues" && <Issues id={id} every={every} />}
    {tab === "threads" && <Threads rows={threads?.items ?? []} run={run} />}
    {tab === "checks" && <Checks checks={run.checks} />}
    {tab === "options" && <Options run={run} />}
    {tab === "log" && <Logs id={id} every={every} />}
  </main>;
}

function Stages({ rows, id }: { rows: Json[]; id: string }) {
  const [all, setAll] = useState(false);
  if (!rows.length) return <p className="empty">Waiting for a container to start.</p>;
  const shown = rows.filter((s) => all || s.status !== "skipped" || s.error);
  return <><div className="scroll"><table><thead><tr><th>Stage</th><th>Status</th><th>Progress</th><th className="right">Created</th><th className="right">Updated</th><th className="right">Already there</th><th className="right">Skipped</th><th className="right">Failed</th></tr></thead>
    <tbody>{shown.map((s) => <tr key={s.name}><td>{s.title}{s.error && <small className="inline-error">{s.error}</small>}</td><td><Status value={s.status} /></td>
      <td className="progress">{s.total > 0 && <><Bar value={s.done} of={s.total} tone={s.failed ? "warn" : ""} /> {num(s.done)} / {num(s.total)}</>}</td>
      <td className="right">{num(s.created)}</td><td className="right">{num(s.updated)}</td><td className="right">{num(s.matched)}</td><td className="right">{num(s.skipped)}</td>
      <td className="right">{s.failed ? <a href={`#/runs/${id}/issues`}>{num(s.failed)}</a> : 0}</td></tr>)}</tbody></table></div>
    {shown.length < rows.length || all ? <button className="link" onClick={() => setAll(!all)}>{all ? "Hide" : "Show"} stages that are not used</button> : null}</>;
}

function Issues({ id, every }: { id: string; every: number }) {
  const [severity, setSeverity] = useState("");
  const [resolved, setResolved] = useState("false");
  const [turn, setTurn] = useState(0);
  return <List key={turn} path={`/runs/${id}/issues`} search every={every} filters={{ severity, resolved }} empty="No issues"
    tools={<><select aria-label="Severity" value={severity} onChange={(e) => setSeverity(e.target.value)}><option value="">All severities</option><option value="error">Problems</option><option value="warning">Notes</option><option value="info">Info</option></select>
      <select aria-label="State" value={resolved} onChange={(e) => setResolved(e.target.value)}><option value="false">Open</option><option value="true">Resolved</option><option value="">Both</option></select>
      <Action label="Download CSV" run={() => api.download(`/runs/${id}/issues.csv`, "issues.csv")} /></>}
    columns={[{ key: "severity", title: "", show: (r) => <Status value={r.severity} /> }, { key: "item", title: "Item", show: (r) => <>{r.item}<small>{r.company}</small></> },
      { key: "message", title: "What happened", show: (r) => <>{r.message}{r.action && <small>{r.action}</small>}</> },
      { key: "links", title: "Open in", show: (r) => <>{r.hudu_url && <a href={r.hudu_url} target="_blank" rel="noreferrer">Hudu</a>} {r.itglue_url && <a href={r.itglue_url} target="_blank" rel="noreferrer">IT Glue</a>}</> },
      { key: "done", title: "", show: (r) => <Action label={r.resolved ? "Reopen" : "Mark resolved"} run={async () => { await api.patch(`/runs/${id}/issues/${r.id}`, { resolved: !r.resolved }); setTurn(turn + 1); }} /> }]} />;
}

function Threads({ rows: all, run }: { rows: Json[]; run: Json }) {
  const rows = all.filter((t) => t.busy_seconds > 0 || t.items > 0 || (run.status === "running" && t.current_task));
  if (!rows.length) return <p className="empty">No thread has worked yet.</p>;
  const most = Math.max(...rows.map((t) => t.busy_seconds));
  const attempts = [...new Set(rows.map((t) => t.attempt))];
  return <><p className="muted">{Number(run.thread_hour_rate) ? `Cost is busy time at ${money(run.thread_hour_rate, run.currency)} per thread hour.` : "No rate is set for this tenant, so the cost is zero. The operator sets it with hudutools set-tenant."} Waiting for a rate limit is not counted.</p>
    <div className="scroll"><table><thead><tr><th>Thread</th><th>Doing now</th><th>Busy</th><th className="right">Items</th><th className="right">IT Glue calls</th><th className="right">Hudu calls</th><th className="right">In</th><th className="right">Out</th><th className="right">Cost</th></tr></thead>
      <tbody>{rows.map((t) => <tr key={t.attempt + t.name}><td>{t.name}{attempts.length > 1 && <small>container {attempts.indexOf(t.attempt) + 1}</small>}</td><td className="task">{(run.status === "running" && t.current_task) || <span className="muted">idle</span>}</td><td className="progress"><Bar value={t.busy_seconds} of={most} /> {duration(t.busy_seconds)}</td>
        <td className="right">{num(t.items)}</td><td className="right">{num(t.itglue_calls)}</td><td className="right">{num(t.hudu_calls)}</td><td className="right">{(t.bytes_in / 1048576).toFixed(1)} MB</td><td className="right">{(t.bytes_out / 1048576).toFixed(1)} MB</td><td className="right">{money(t.cost, run.currency)}</td></tr>)}</tbody></table></div></>;
}

function Checks({ checks }: { checks?: Json }) {
  if (!checks) return <p className="empty">The checks have not run yet.</p>;
  return <ul className="checks">{checks.items.map((c: Json) => <li key={c.id}><Status value={c.status} /><div><b>{c.title}</b><p>{c.message}</p>{c.details.length > 0 && <details><summary>{c.details.length === 1 ? "1 name" : `${c.details.length} names`}</summary><ul>{c.details.map((d: string) => <li key={d}>{d}</li>)}</ul></details>}</div></li>)}</ul>;
}

function Logs({ id, every }: { id: string; every: number }) {
  return <><p className="muted">One log per container, saved every minute. Each start or resume uses a new container, and so does recovery from a crash.</p>
    <List path={`/runs/${id}/logs`} every={every} empty="No log has been saved yet" columns={[{ key: "attempt", title: "Container started", show: (r) => time(new Date(r.attempt * 1000).toISOString()) }, { key: "updated_at", title: "Last saved", show: (r) => time(r.updated_at) },
      { key: "bytes", title: "Size", right: true, show: (r) => `${(r.bytes / 1024).toFixed(1)} KB` }, { key: "get", title: "", show: (r) => <Action label="Download" run={() => api.download(`/runs/${id}/logs/${r.attempt}`, `migration-${r.attempt}.log`)} /> }]} /></>;
}

function Decide({ run, done }: { run: Json; done: () => void }) {
  const choices: Json[] = run.checks.layouts;
  const errors = run.checks.items.filter((c: Json) => c.status === "error");
  const [picked, pick] = useState<Json>(run.options.layout_decisions);
  const undecided = choices.filter((c) => !picked[c.key]).length;
  return <section className="decide"><h2>{errors.length ? "Fix this first" : choices.length ? "Choose how to handle these layouts" : "Ready to start"}</h2>
    {errors.map((c: Json) => <Notice key={c.id}><b>{c.title}:</b> {c.message}{c.details.length > 0 && `: ${c.details.join(", ")}`}</Notice>)}
    {choices.map((c) => <fieldset key={c.key}><legend>{c.name}</legend><p>Hudu already has a layout named <b>{c.candidate}</b>. {c.common} of {c.fields.length} fields are the same.</p>
      <label className="check"><input type="radio" name={c.key} checked={picked[c.key]?.action === "merge"} onChange={() => pick({ ...picked, [c.key]: { action: "merge", target: c.candidate } })} /><span>Combine: put the assets into {c.candidate}<small>Missing fields are added. Nothing in Hudu is removed.</small></span></label>
      <label className="check"><input type="radio" name={c.key} checked={picked[c.key]?.action === "separate"} onChange={() => pick({ ...picked, [c.key]: { action: "separate", target: "" } })} /><span>Keep apart: use its own layout<small>Moving assets to another layout later loses the fields that layout lacks.</small></span></label>
      <details><summary>Compare the fields</summary><table><thead><tr><th>IT Glue field</th><th>Type</th><th>In {c.candidate}</th></tr></thead><tbody>{c.fields.map((f: Json) => <tr key={f.label}><td>{f.label}</td><td>{f.incoming}</td><td>{f.existing ? (f.existing === f.incoming ? "same" : `different type: ${f.existing}`) : "will be added"}</td></tr>)}</tbody></table>{c.only_in_hudu.length > 0 && <p>Only in Hudu: {c.only_in_hudu.join(", ")}</p>}</details></fieldset>)}
    {undecided > 0 && <p>{undecided} still to choose.</p>}
    {undecided === 0 && <Action label={errors.length ? "Check again and start" : "Start the migration"} tone="primary" run={async () => { await api.post(`/runs/${run.id}/start`, { options: { ...run.options, layout_decisions: picked } }); done(); }} />}
  </section>;
}

function Options({ run }: { run: Json }) {
  const { data: schema } = useApi("/options-schema");
  return schema ? <fieldset disabled className="plain"><p className="muted">{run.options.organization_ids.length ? `${run.options.organization_ids.length} organizations chosen` : "All organizations"}</p><Groups schema={schema} options={run.options} set={() => {}} /></fieldset> : null;
}
