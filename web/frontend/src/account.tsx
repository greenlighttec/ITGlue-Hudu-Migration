import { useEffect, useRef, useState } from "react";
import { api, type Json, session } from "./api";
import { Dialog, Form, Notice, Text, useApi } from "./ui";

declare global { interface Window { turnstile?: { render: (el: HTMLElement, o: Json) => string; remove: (id: string) => void } } }

function Captcha({ set }: { set: (token: string) => void }) {
  const { data } = useApi("/auth/config");
  const box = useRef<HTMLDivElement>(null);
  const key = data?.turnstile_site_key;
  useEffect(() => {
    if (!key) return;
    let id = "";
    const draw = () => { if (box.current && window.turnstile) id = window.turnstile.render(box.current, { sitekey: key, callback: set }); };
    if (window.turnstile) draw();
    else document.head.append(Object.assign(document.createElement("script"), { src: "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit", onload: draw }));
    return () => { if (id) window.turnstile?.remove(id); };
  }, [key, set]);
  return key ? <div ref={box} /> : null;
}

export function SignIn({ done, invite }: { done: (reply: Json) => void; invite?: string }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [captcha, setCaptcha] = useState("");
  return <main className="center"><div className="card"><h1>Hudu Tools</h1>
    <p>{invite ? "Choose a password to accept the invitation. If this email already has an account, enter its current password." : "Sign in to continue."}</p>
    <Form label={invite ? "Accept invitation" : "Sign in"} submit={async () => {
      const reply = invite ? await api.post("/auth/accept-invite", { token: invite, password, captcha }) : await api.post("/auth/login", { email, password, captcha });
      session.set(reply); if (invite) location.hash = "/"; done(reply);
    }}>
      {!invite && <Text label="Email" type="email" autoComplete="username" required autoFocus value={email} set={setEmail} />}
      <Text label="Password" type="password" autoComplete={invite ? "new-password" : "current-password"} minLength={invite ? 12 : 1} help={invite && "At least 12 characters"} required value={password} set={setPassword} />
      <Captcha set={setCaptcha} />
    </Form></div></main>;
}

export function CodeForm({ done }: { done: () => void }) {
  const [code, setCode] = useState("");
  return <Form label="Verify" submit={async () => { session.set(await api.post("/auth/mfa/verify", { code: code.trim() })); done(); }}>
    <Text label="6-digit code from your authenticator app" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required autoFocus value={code} set={setCode} />
  </Form>;
}

export function SecondFactor({ enrolled, done, signOut }: { enrolled: boolean; done: () => void; signOut: () => void }) {
  const [setup, setSetup] = useState<Json>();
  const [error, setError] = useState("");
  const asked = useRef(false);
  useEffect(() => { if (!enrolled && !asked.current) { asked.current = true; api.post("/auth/mfa/enroll").then(setSetup, (e) => setError(e.message)); } }, [enrolled]);
  return <main className="center"><div className="card"><h1>{enrolled ? "Verify it is you" : "Set up two-step sign-in"}</h1><Notice>{error}</Notice>
    {setup && <><p>Scan this with an authenticator app, then enter the code it shows. It protects the API keys stored here.</p>
      <img className="qr" alt="QR code for the authenticator app" src={`data:image/svg+xml,${encodeURIComponent(setup.qr_svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" '))}`} /><p>Or type this key: <code className="secret">{setup.secret}</code></p></>}
    <CodeForm done={done} /><button className="link" onClick={signOut}>Sign out</button></div></main>;
}

export function CodeDialog({ close }: { close: (ok: boolean) => void }) {
  return <Dialog title="Verify it is you" close={() => close(false)}><p>This needs a fresh code.</p><CodeForm done={() => close(true)} /></Dialog>;
}
